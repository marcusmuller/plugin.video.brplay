"""Adapt an HBO Max manifest to what the device can play.

Without the hardware protection (Widevine L1) the service only gives the keys of the lower qualities, and one
refused key stops the whole video. The qualities out of reach leave the manifest, and so do their keys.
"""

import base64
import struct
import uuid
from urllib.parse import urljoin
from xml.dom.minidom import parseString

from resources.lib.core import kodi, streams

WIDEVINE_ID = 'edef8ba9-79d6-4ace-a3c8-27dcd51d21ed'
WIDEVINE_URI = f'urn:uuid:{WIDEVINE_ID}'
# Above this height the service refuses the keys to devices without hardware protection
BASIC_MAX_HEIGHT = 580
STEREO, SURROUND, ATMOS = 0, 1, 2


def _varint(data, position):
    value = shift = 0
    while True:
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, position


def _fields(data):
    """Yield (field number, value of a byte field or None, raw bytes) of a protobuf message."""
    position = 0
    while position < len(data):
        start = position
        tag, position = _varint(data, position)
        value = None
        if tag & 7 == 0:
            _, position = _varint(data, position)
        elif tag & 7 == 2:
            size, position = _varint(data, position)
            value = data[position:position + size]
            position += size
        elif tag & 7 in (1, 5):
            position += 8 if tag & 7 == 1 else 4
        else:
            raise ValueError('unknown protobuf field')
        if position > len(data):
            raise ValueError('incomplete protobuf field')
        yield tag >> 3, value, data[start:position]


def keep_keys(pssh, kids):
    """Return a Widevine pssh box (base64) that only asks for these keys, given as 32 hex digits."""
    box = base64.b64decode(pssh)
    if box[4:8] != b'pssh' or box[12:28] != uuid.UUID(WIDEVINE_ID).bytes:
        return pssh
    position = 28
    if box[8]:
        position += 4 + 16 * struct.unpack('>I', box[28:32])[0]
    size = struct.unpack('>I', box[position:position + 4])[0]
    data = box[position + 4:position + 4 + size]
    fields = list(_fields(data))
    kept = [raw for number, value, raw in fields if number != 2 or value.hex() in kids]
    if len(kept) == len(fields) or not any(number == 2 and value.hex() in kids for number, value, _ in fields):
        return pssh
    data = b''.join(kept)
    body = b'pssh' + b'\0\0\0\0' + uuid.UUID(WIDEVINE_ID).bytes + struct.pack('>I', len(data)) + data
    return base64.b64encode(struct.pack('>I', len(body) + 4) + body).decode('ascii')


def _protections(node):
    return [
        entry
        for entry in node.getElementsByTagName('ContentProtection')
        if entry.getAttribute('schemeIdUri').lower() == WIDEVINE_URI
    ]


def _height(video):
    heights = [video.getAttribute('maxHeight'), video.getAttribute('height')]
    heights += [entry.getAttribute('height') for entry in video.getElementsByTagName('Representation')]
    return max([int(height) for height in heights if height.isdigit()] or [0])


def _is_video(adaptation):
    kind = adaptation.getAttribute('contentType') or adaptation.getAttribute('mimeType')
    if not kind:
        kind = next((r.getAttribute('mimeType') for r in adaptation.getElementsByTagName('Representation')), '')
    return kind.startswith('video')


def _codecs(adaptation):
    entries = [adaptation, *adaptation.getElementsByTagName('Representation')]
    return ','.join(filter(None, (entry.getAttribute('codecs').lower() for entry in entries)))


def _properties(adaptation):
    """Return {(scheme, value)} of everything that describes the tracks."""
    names = ('SupplementalProperty', 'EssentialProperty', 'AudioChannelConfiguration')
    return {
        (entry.getAttribute('schemeIdUri').lower(), entry.getAttribute('value').upper())
        for name in names for entry in adaptation.getElementsByTagName(name)
    }


def _video_kind(adaptation):
    codecs = _codecs(adaptation)
    if 'dvh' in codecs:
        return streams.DOLBY_VISION
    if 'hvc1' not in codecs and 'hev1' not in codecs:
        return streams.H264
    # The transfer of the colors: 16 is HDR10 and 18 is HLG
    is_hdr = any(
        'transfercharacteristics' in scheme and value in ('16', '18') for scheme, value in _properties(adaptation)
    )
    return streams.HDR10 if is_hdr else streams.HEVC


def _pick_kinds(kinds, video):
    """The kinds to use in order, when the title has them; kinds is {kind: greatest height}."""
    hevc, h264 = streams.HEVC, streams.H264
    if video == streams.H264 or (video != streams.HEVC and kinds.get(h264, 0) > kinds.get(hevc, 0)):
        order = [h264, hevc]
    else:
        order = [hevc, h264]
    hdr = {streams.DOLBY_VISION: [streams.DOLBY_VISION, streams.HDR10], streams.HDR10: [streams.HDR10]}
    return hdr.get(video, []) + order


def _keep_video(root, video):
    """Leave only one kind of video, the same in all periods; the player would show the others as more tracks."""
    periods = []
    for period in root.getElementsByTagName('Period'):
        kinds = {}
        for entry in period.getElementsByTagName('AdaptationSet'):
            if _is_video(entry):
                kinds.setdefault(_video_kind(entry), []).append(entry)
        periods.append(kinds)
    common = set.intersection(*(set(kinds) for kinds in periods)) if periods else set()
    heights = {kind: max(_height(entry) for kinds in periods for entry in kinds[kind]) for kind in common}
    chosen = next((kind for kind in _pick_kinds(heights, video) if kind in common), None)
    if not chosen:
        return
    for kinds in periods:
        for entry in [entry for kind, entries in kinds.items() if kind != chosen for entry in entries]:
            entry.parentNode.removeChild(entry)
    kodi.log(f'HBO Max: video {chosen}, up to {heights[chosen]} lines')


def _channels(value):
    """The number of channels: a count, or a mask of 4 digits in the scheme of Dolby."""
    if len(value) == 4:
        try:
            return bin(int(value, 16)).count('1')
        except ValueError:
            return 2
    return int(value) if value.isdigit() else 2


def _sound_kind(adaptation):
    properties = _properties(adaptation)
    if 'ec+3' in _codecs(adaptation) or any(value == 'JOC' for _, value in properties):
        return ATMOS
    channels = max([_channels(value) for scheme, value in properties if 'channel' in scheme] or [2])
    return SURROUND if channels >= 5 else STEREO


def _keep_sound(root, sound):
    """Leave, for each language and purpose, the best kind of sound up to the wanted one."""
    for period in root.getElementsByTagName('Period'):
        tracks = {}
        for entry in period.getElementsByTagName('AdaptationSet'):
            if entry.getAttribute('contentType') != 'audio':
                continue
            purpose = sorted(
                (name, node.getAttribute('value'))
                for name in ('Role', 'Accessibility') for node in entry.getElementsByTagName(name)
            )
            kinds = tracks.setdefault((entry.getAttribute('lang'), str(purpose)), {})
            kinds.setdefault(_sound_kind(entry), []).append(entry)
        for kinds in tracks.values():
            best = max((kind for kind in kinds if kind <= sound), default=min(kinds))
            for entry in [entry for kind, entries in kinds.items() if kind != best for entry in entries]:
                entry.parentNode.removeChild(entry)


def adapt(text, address, secure, video='', sound=None):
    """Return the manifest ready for the player; address is where it came from."""
    document = parseString(text.encode('utf-8'))
    root = document.documentElement

    # The player does not mix protected and open periods; the open ones are only the opening vignette
    periods = root.getElementsByTagName('Period')
    if any(_protections(period) for period in periods):
        start = periods[0].getAttribute('start')
        kept = [period for period in periods if _protections(period)]
        for period in periods:
            if period not in kept:
                period.parentNode.removeChild(period)
        if kept[0] is not periods[0] and start:
            kept[0].setAttribute('start', start)

    if video:
        _keep_video(root, video)
    if sound is not None:
        _keep_sound(root, sound)

    for period in root.getElementsByTagName('Period'):
        videos = [entry for entry in period.getElementsByTagName('AdaptationSet') if _is_video(entry)]
        high = [entry for entry in videos if _protections(entry) and _height(entry) >= BASIC_MAX_HEIGHT]
        if secure:
            for entry in high:
                for protection in _protections(entry):
                    protection.setAttribute('xmlns:widevine', 'urn:mpeg:widevine:2013')
                    level = document.createElement('widevine:license')
                    level.setAttribute('robustness_level', 'HW_SECURE_CODECS_REQUIRED')
                    protection.appendChild(level)
        elif len(high) < len(videos):
            for entry in high:
                entry.parentNode.removeChild(entry)

    kids = {
        entry.getAttribute('cenc:default_KID').replace('-', '').lower()
        for entry in root.getElementsByTagName('ContentProtection')
    } - {''}
    if kids:
        for protection in _protections(root):
            for box in protection.getElementsByTagName('cenc:pssh'):
                if box.firstChild:
                    box.firstChild.nodeValue = keep_keys(box.firstChild.nodeValue.strip(), kids)

    # The player reads this from another address, so the relative ones need their origin
    bases = [entry for entry in root.childNodes if entry.nodeName == 'BaseURL']
    if bases:
        for base in bases:
            if base.firstChild:
                base.firstChild.nodeValue = urljoin(address, base.firstChild.nodeValue.strip())
    else:
        base = document.createElement('BaseURL')
        base.appendChild(document.createTextNode(urljoin(address, '.')))
        root.insertBefore(base, root.firstChild)
    return root.toxml()
