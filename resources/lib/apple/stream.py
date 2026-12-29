"""What the local server changes in Apple TV videos so that inputstream.adaptive can play them.

The list of qualities has hundreds of entries for every Apple device: only the ones the player can use stay.
Each video also has an opening and dubbing credits without protection around it, which the player does not
take together with the protected part: only the main part stays. The license request is wrapped in JSON.
"""

import base64
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urljoin, urlsplit

import xbmc

from resources.lib.apple import api
from resources.lib.core import config, http_client, kodi

MASTER, MEDIA, INIT, LICENSE = 'master.m3u8', 'media.m3u8', 'init.mp4', 'license'
PLAYLIST_TYPE = 'application/vnd.apple.mpegurl'
WEB_QUERY = 'webbrowser=true&vsgn=all&xapsub=accepts-css&drmUsed=com.widevine.alpha'
WIDEVINE_ID = 'edef8ba9-79d6-4ace-a3c8-27dcd51d21ed'
# The levels of protection that the service writes next to each quality
SOFTWARE, HARDWARE = 'WIDEVINE_SOFTWARE', 'WIDEVINE_HARDWARE'
# Kinds of video; HIGH takes the best without HDR
BASIC, HIGH, HDR, DOLBY_VISION, HEVC, H264 = '0', '1', '2', '3', '4', '5'
STEREO, SURROUND, ATMOS = '0', '1', '2'
MAX_HD_HEIGHT, MAX_HDR_HEIGHT = 1080, 2160
MIN_HD_WIDTH, MAX_HD_WIDTH = 1000, 1920
SERVER = 'ap'
SURROUND_GROUP = 'audio-ac3'
ATMOS_GROUP, ATMOS_MARK = 'audio-atmos', '/JOC'
ATMOS_CODEC, SURROUND_CODEC, STEREO_CODEC = 'ec-3', 'ac-3', 'mp4a.40.2'
AUDIO_GROUPS = ('audio-stereo-160', 'audio-stereo-128', 'audio-HE-stereo-64')
LANGUAGES = ('pt-BR', 'en')
PSSH_HEADER_BYTES = 32
KID_MARK = b'\x12\x10'
MASTER_SECONDS = 120
MAX_KEYS = 40
# The first Kodi whose player asks for the key of the sound apart on Android
SEPARATE_KEYS_KODI = 22
_ATTRIBUTE_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_URI_RE = re.compile(r'URI="([^"]*)"')
_HEADER_TAGS = (
    '#EXTM3U', '#EXT-X-VERSION', '#EXT-X-TARGETDURATION', '#EXT-X-PLAYLIST-TYPE', '#EXT-X-INDEPENDENT-SEGMENTS',
    '#EXT-X-MEDIA-SEQUENCE',
)
# Pieces of low delay, which the player does not use and whose addresses are relative
_LIVE_TAGS = (
    '#EXT-X-PART', '#EXT-X-PRELOAD-HINT', '#EXT-X-SERVER-CONTROL', '#EXT-X-RENDITION-REPORT', '#EXT-X-SKIP',
)
_keys = {}
_masters = {}
_lock = threading.Lock()


def _attributes(line):
    return {name: value.strip('"') for name, value in _ATTRIBUTE_RE.findall(line)}


def _is_apple(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and (parts.hostname or '').endswith('.apple.com')


def _download(url):
    resp = http_client.request('GET', url, headers={'User-Agent': config.DEFAULT_USER_AGENT}, timeout=20)
    resp.raise_for_status()
    resp.encoding = 'utf-8'  # guessing it takes seconds on these lists
    return resp


def _pathway(attributes):
    return attributes.get('PATHWAY-ID') or SERVER


def _is_wanted(language, names):
    """Whether a track is in one of the languages; a name without a region, as in en, accepts any, as en-US."""
    language = language.lower()
    return language in names or language.partition('-')[0] in names


def _pick_languages(tracks, wanted):
    """The tracks in the wanted languages, or all of them when there is none."""
    names = {name.replace('_', '-').lower() for name in wanted}
    names |= {name.partition('-')[0] for name in names if not name.startswith('pt')}
    kept = [track for track in tracks if _is_wanted(track[0].get('LANGUAGE', ''), names)]
    return kept or tracks


def _read_variants(lines, level, codec_name, is_hdr, max_height):
    """Return {server: [(attributes, video codec, address)]} for one kind of video."""
    variants, marked = {}, any('ALLOWED-CPC' in line for line in lines)
    for line, address in zip(lines, lines[1:]):
        if not line.startswith('#EXT-X-STREAM-INF:'):
            continue
        entry = _attributes(line)
        codec = next((name for name in entry.get('CODECS', '').split(',') if name.startswith(codec_name)), '')
        height = int(entry.get('RESOLUTION', '0x0').partition('x')[2] or 0)
        # Basic quality also needs no protection of the cable, which computers without L1 cannot give
        allowed = (level in entry.get('ALLOWED-CPC', '') or not marked) and (
            level != SOFTWARE or entry.get('HDCP-LEVEL', 'NONE') == 'NONE'
        )
        if codec and allowed and 0 < height <= max_height and is_hdr == (entry.get('VIDEO-RANGE', 'SDR') != 'SDR'):
            variants.setdefault(_pathway(entry), []).append((entry, codec, address))
    return variants


def _top_width(variants):
    return max((_width(variant) for entries in variants.values() for variant in entries), default=0)


def _pick_variants(lines, quality, max_height):
    """Return (is_hdr, variants) of the wanted kind of video or, when the title does not have it, of the next one."""
    if quality == BASIC:
        return False, _read_variants(lines, SOFTWARE, 'avc1', False, MAX_HD_HEIGHT)
    for codec_name in {DOLBY_VISION: ('dvh1', 'hvc1'), HDR: ('hvc1',)}.get(quality, ()):
        variants = _read_variants(lines, HARDWARE, codec_name, True, max_height)
        if variants:
            return True, variants
    # HEVC needs about half of the rate of H.264; 4K without HDR is only for who asks for it
    hevc = _read_variants(lines, HARDWARE, 'hvc1', False, max_height if quality == HEVC else MAX_HD_HEIGHT)
    h264 = _read_variants(lines, HARDWARE, 'avc1', False, MAX_HD_HEIGHT)
    if quality == H264:
        return False, h264 or hevc
    return False, hevc if _top_width(hevc) >= _top_width(h264) else h264


def _width(variant):
    return int(variant[0]['RESOLUTION'].partition('x')[0])


def _with_one_key(video, read_key):
    """The key may change with the resolution, and the player may stop when the key changes: keep the best group."""
    best = max(video, key=_width)
    if _width(best) > MAX_HD_WIDTH:
        return [variant for variant in video if _width(variant) > MAX_HD_WIDTH]
    addresses = {_width(variant): variant[2] for variant in video if _width(variant) >= MIN_HD_WIDTH}
    if len(addresses) < 2:
        return [variant for variant in video if _width(variant) == _width(best)]
    with ThreadPoolExecutor(max_workers=len(addresses)) as executor:
        keys = dict(zip(addresses, executor.map(read_key, addresses.values())))
    return [variant for variant in video if keys.get(_width(variant), '') == keys[_width(best)]]


def _pick_audio(media, variants, sound, languages):
    """Return [(group, codec, tracks)]: for each language the best kind of sound up to the wanted one.

    The groups of Atmos and 5.1 also bring the languages that do not have it, with another codec: these come
    from the group of their own kind. The service writes the server of the answer in every track, so the group
    decides."""
    groups = list(dict.fromkeys(entry['AUDIO'] for entry, _, _ in variants if entry.get('AUDIO')))
    wanted, found, known = (*LANGUAGES, *languages), [], set()
    # Any group serves when none of the known ones is there
    kinds = [((*AUDIO_GROUPS, 'audio-HE', 'audio-stereo', ''), STEREO_CODEC, lambda channels: True)]
    if sound in (SURROUND, ATMOS):
        kinds.insert(0, ((SURROUND_GROUP,), SURROUND_CODEC, lambda channels: channels == '6'))
    if sound == ATMOS:
        kinds.insert(0, ((ATMOS_GROUP,), ATMOS_CODEC, lambda channels: channels.endswith(ATMOS_MARK)))
    for prefixes, codec, accepts in kinds:
        group = next((name for prefix in prefixes for name in groups if name.startswith(prefix)), None)
        tracks = [
            track for track in media
            if track[0].get('TYPE') == 'AUDIO' and track[0].get('GROUP-ID') == group
            and 'describes-video' not in track[0].get('CHARACTERISTICS', '')
        ]
        tracks = [
            track for track in _pick_languages(tracks, wanted)
            if track[0].get('LANGUAGE') not in known and accepts(track[0].get('CHANNELS', ''))
        ]
        if tracks:
            found.append((group, codec, tracks))
            known |= {track[0].get('LANGUAGE') for track in tracks}
    return found


def _describe_atmos(line):
    """Atmos is 5.1 with additions: announced as 16 channels, Android may refuse to open the protected sound."""
    line = re.sub(r'CHANNELS="[^"]*"', 'CHANNELS="6"', line)
    return re.sub(r'([:,]NAME=")([^"]*)"', r'\1\2 (Atmos)"', line)


def filter_master(text, base, link, languages=(), quality=BASIC, max_height=MAX_HD_HEIGHT, sound=STEREO,
                  read_key=None):
    """Keep one server, one kind of video and of sound, and the wanted languages."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    is_hdr, variants = _pick_variants(lines, quality, max_height)
    if not variants:
        raise ValueError('no quality for this device')
    video = variants.get(SERVER) or next(iter(variants.values()))
    media = [(_attributes(line), line) for line in lines if line.startswith('#EXT-X-MEDIA:')]
    audio = _pick_audio(media, video, sound, languages)
    if quality != BASIC:
        video = _with_one_key(video, lambda address: (read_key or _read_key)(urljoin(base, address)))
    captions = {entry.get('SUBTITLES') for entry, _, _ in video}
    wanted = {name.lower() for name in LANGUAGES}
    subtitles = [
        track for track in media
        if track[0].get('TYPE') == 'SUBTITLES' and track[0].get('GROUP-ID') in captions
        and _is_wanted(track[0].get('LANGUAGE', ''), wanted)
    ]

    out = ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-INDEPENDENT-SEGMENTS']
    sounds = [
        _describe_atmos(line) if codec == ATMOS_CODEC else line for _, codec, tracks in audio for _, line in tracks
    ]
    for line in sounds + [line for _, line in subtitles]:
        out.append(_URI_RE.sub(lambda found: f'URI="{link(urljoin(base, found.group(1)))}"', line))
    extra = ''
    if subtitles:
        extra = f",SUBTITLES=\"{subtitles[0][0]['GROUP-ID']}\""
    if is_hdr:
        extra += ',VIDEO-RANGE=PQ'
    seen, kept = set(), []
    for entry, codec, address in sorted(video, key=lambda variant: -int(variant[0].get('BANDWIDTH') or 0)):
        # The same video comes once for each kind of sound; in HD each resolution has several rates, and without
        # the lower ones the player would go down to the next resolution
        name = entry['RESOLUTION'] if quality == BASIC else address
        if name in seen:
            continue
        seen.add(name)
        kept.append((entry, codec, link(urljoin(base, address))))
    # The player learns the codec of a group from a video that uses it: the second group repeats only the last one
    for number, (group, codec_name, _) in enumerate(audio or [('', STEREO_CODEC, [])]):
        for entry, codec, address in kept[-1:] if number else kept:
            out.append(
                f"#EXT-X-STREAM-INF:BANDWIDTH={entry['BANDWIDTH']},CODECS=\"{codec},{codec_name}\","
                f"RESOLUTION={entry['RESOLUTION']},FRAME-RATE={entry.get('FRAME-RATE', '24')}"
                f"{f',AUDIO={chr(34)}{group}{chr(34)}' if group else ''}{extra}"
            )
            out.append(address)
    return '\n'.join(out) + '\n'


def _main_part(lines):
    parts = [[]]
    for line in lines:
        if line == '#EXT-X-DISCONTINUITY':
            parts.append([])
        else:
            parts[-1].append(line)

    def seconds(part):
        return sum(float(line[len('#EXTINF:'):].partition(',')[0]) for line in part if line.startswith('#EXTINF:'))

    return max(parts, key=seconds)


def _shows_key_id():
    """Whether the player needs the key id in the list.

    On Android, up to Kodi 21, a stream with a known key id takes the session of the first one, without asking
    for its own license: the sound has another key and would stay encrypted, silent and stopping the video.
    Without the id, the player compares the protection data and opens one session for each key. On the other
    systems the id is necessary, and the session is only shared when it has the key.
    """
    if not xbmc.getCondVisibility('System.Platform.Android'):
        return True
    version = re.match(r'\d+', xbmc.getInfoLabel('System.BuildVersion') or '')
    return bool(version) and int(version.group()) >= SEPARATE_KEYS_KODI


def _remember_key(uri):
    """Keep the name the service gives to a key, which the license request has to repeat; return the key id."""
    payload = base64.b64decode(uri.partition('base64,')[2])[PSSH_HEADER_BYTES:]
    start = payload.index(KID_MARK) + len(KID_MARK)
    with _lock:
        _keys.pop(payload, None)
        _keys[payload] = uri
        while len(_keys) > MAX_KEYS:
            del _keys[next(iter(_keys))]
    return payload[start:start + 16].hex()


def filter_media(text, base, init_link):
    """Keep the main part of a video, sound or subtitle, with only the Widevine key and its id.

    A live broadcast stays whole: its list is a window that moves, and the parts in it change.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header = [line for line in lines if line.startswith(_HEADER_TAGS)]
    body = [line for line in lines if not line.startswith((*_HEADER_TAGS, '#EXT-X-ENDLIST', '#EXT-X-BITRATE'))]
    is_live = '#EXT-X-ENDLIST' not in lines
    if is_live:
        header, body = [], [line for line in lines if not line.startswith(_LIVE_TAGS)]
    out, key_id, shows_key_id = list(header), '', _shows_key_id()
    for line in body if is_live else _main_part(body):
        if line.startswith('#EXT-X-KEY:') and 'METHOD=NONE' in line:
            key_id = ''
        elif line.startswith('#EXT-X-KEY:'):
            if WIDEVINE_ID not in line.lower():
                continue
            key_id = _remember_key(_attributes(line)['URI'])
            if shows_key_id:
                line = f'{line},KEYID=0x{key_id.upper()}'
        elif line.startswith('#EXT-X-MAP:'):
            address = urljoin(base, _attributes(line)['URI'])
            address = init_link(address, key_id) if key_id else address
            line = _URI_RE.sub(lambda _, target=address: f'URI="{target}"', line)
        elif not line.startswith('#'):
            line = urljoin(base, line)
        out.append(line)
    return '\n'.join(out if is_live else [*out, '#EXT-X-ENDLIST']) + '\n'


def _read_key(url):
    """The id of the key of the main part of a video."""
    resp, found = _download(url), []
    filter_media(resp.text, resp.url, lambda address, key_id: found.append(key_id) or address)
    return found[-1] if found else ''


def write_key_id(data, key_id):
    """The start of the video leaves the key id blank, and the player looks the key up by it."""
    data, position = bytearray(data), data.find(b'tenc')
    while position >= 0:
        start = position + 12
        if data[start:start + 16] == bytes(16):
            data[start:start + 16] = bytes.fromhex(key_id)
        position = data.find(b'tenc', position + 4)
    return bytes(data)


def get_license(challenge, url, names):
    """Ask the server of the video, on demand or live, for the license; names identify the video there."""
    if not _is_apple(url):
        raise ValueError('address not allowed')
    with _lock:
        known = list(_keys.items())
    if not known:
        raise ValueError('license asked before the video')
    # A renewal does not repeat the key; the last one used is the right one
    uri = next((uri for payload, uri in known if payload in challenge), known[-1][1])
    key = {
        **names,
        'id': 0,
        'uri': uri,
        'challenge': base64.b64encode(challenge).decode(),
        'key-system': 'com.widevine.alpha',
        'lease-action': 'start',
    }
    headers = {**api.web_headers(), 'X-Apple-Music-User-Token': api.load_token(), 'X-Apple-Renewal': 'true'}
    resp = http_client.request(
        'POST', url, json={'streaming-request': {'version': 1, 'streaming-keys': [key]}}, headers=headers,
        timeout=20,
    )
    try:
        data = resp.json()
    except ValueError:
        data = {}
    answer = ((data.get('streaming-response') or {}).get('streaming-keys') or [data])[0]
    if not answer.get('license'):
        kodi.log_warning(f"{api.NAME}: license refused: HTTP {resp.status_code}, status {answer.get('status')}")
        kodi.notify(kodi.lang(35497), heading=api.NAME, icon='ERROR', time_ms=8000)
        raise ValueError('license refused')
    # The end of the address is the name of the key: the video and the sound have one each
    name = base64.b64decode(uri.partition('base64,')[2])[-14:].decode('ascii', 'ignore')
    kodi.log(f"{api.NAME}: license granted for key {re.sub(r'[^a-z0-9]', '', name)[-4:] or '?'}")
    return base64.b64decode(answer['license'])


def hide_atmos(data):
    """Take the mark of Atmos out of the start of the sound, which would announce 16 channels; the sound is the same."""
    data, position = bytearray(data), data.find(b'dec3')
    if position >= 4:
        end = position - 4 + int.from_bytes(data[position - 4:position], 'big')
        start = position + 4
        extension = start + 2
        for _ in range((data[start + 1] & 7) + 1 if end <= len(data) else 0):
            extension += 4 if extension + 2 < end and data[extension + 2] >> 1 & 15 else 3
        if start + 2 < extension < end:
            data[extension:end] = bytes(end - extension)
    return bytes(data)


def _get_master(url):
    """The player asks for it right after the check made before playing."""
    now = time.monotonic()
    with _lock:
        for name in [name for name, entry in _masters.items() if now - entry[0] > MASTER_SECONDS]:
            del _masters[name]
        if url in _masters:
            return _masters[url][1:]
    resp = _download(f"{url}{'&' if '?' in url else '?'}{WEB_QUERY}")
    with _lock:
        _masters[url] = (now, resp.text, resp.url)
    return resp.text, resp.url


def answer(kind, query, prefix, body=b''):
    """Return (content type, bytes) of one request from the player."""
    def value(name):
        return (query.get(name) or [''])[0]

    if kind == LICENSE:
        return 'application/octet-stream', get_license(body, value('u'), json.loads(value('n')))
    url = value('u')
    if not _is_apple(url):
        raise ValueError('address not allowed')
    if kind == INIT:
        return 'video/mp4', hide_atmos(write_key_id(_download(url).content, value('i')))
    if kind == MASTER:
        text, base = _get_master(url)
        text = filter_master(
            text, base, lambda address: f"{prefix}/{MEDIA}?u={quote(address, safe='')}",
            [name for name in value('l').split(',') if name], value('q'),
            MAX_HDR_HEIGHT if value('m') == '4k' else MAX_HD_HEIGHT, value('s'),
        )
    else:
        resp = _download(url)
        text = filter_media(
            resp.text, resp.url, lambda address, key_id: f"{prefix}/{INIT}?i={key_id}&u={quote(address, safe='')}"
        )
    return PLAYLIST_TYPE, text.encode('utf-8')
