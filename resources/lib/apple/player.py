"""Playback of Apple TV movies and episodes, protected by Widevine, through the add-on's local server."""

import re
import secrets
import sys
import time

from resources.lib.apple import account, api, progress, sports, stream, vod
from resources.lib.core import config, kodi, stream_server, streams

ID_RE = re.compile(r'umc\.[a-z]{3}\.[0-9a-z.]+')
KINDS = {'movies': 'Movie', 'episodes': 'Episode'}
VIDEO_FORMATS = {
    streams.HIGH: stream.HIGH,
    streams.DOLBY_VISION: stream.DOLBY_VISION,
    streams.HDR10: stream.HDR,
    streams.HEVC: stream.HEVC,
    streams.H264: stream.H264,
}
SOUNDS = {0: stream.ATMOS, 1: stream.SURROUND, 2: stream.STEREO}


class NotStarted(Exception):
    """The broadcast has not opened yet."""


def _fail(title):
    kodi.resolve_url(kodi.create_list_item(title), succeeded=False)


def _load_event(event_id, copy_id):
    event, copy = sports.find_copy(event_id, copy_id)
    if not copy:
        raise api.NotIncluded('no copy in the subscription')
    if copy.get('airingType') == 'Live' and time.time() * 1000 < vod.opening_of(event):
        raise NotStarted(event)
    return {**event, 'id': event_id}, copy


def _load(content_id, kind):
    """Return (content, playable) with fresh addresses, which only work for the account and for a short time."""
    data = api.request(f'/uts/v3/{kind}/{content_id}')
    playable = vod.pick_playable(data.get('playables'))
    if not playable:
        raise api.NotIncluded('no copy in the subscription')
    content = {name: value for name, value in (data.get('content') or {}).items() if name not in vod.DROPPED}
    return {**content, 'type': KINDS[kind], 'id': content_id}, playable


def _confirm_rental(title, rental):
    """The first playback starts a period that cannot be stopped."""
    hours = round((rental.get('playbackDurationInMilliseconds') or 48 * 3600000) / 3600000)
    return kodi.yesno_dialog(kodi.lang(35508, hours), heading=title)


def _pick_quality():
    """Return (quality, height) for this device; the service reserves high definition for hardware protection."""
    if not kodi.setting_bool('apple_hd', True) or not streams.has_hardware_widevine(api.NAME):
        return stream.BASIC, ''
    video, allows_4k = streams.pick_video_format(api.NAME, 'apple_video')
    return VIDEO_FORMATS[video], '4k' if allows_4k else ''


def play(content_id, kind='', title='', event_id=''):
    title = title or api.NAME
    is_event = kind == sports.KIND
    if not ID_RE.fullmatch(content_id or '') or not (ID_RE.fullmatch(event_id or '') if is_event else kind in KINDS):
        kodi.notify(kodi.lang(34101), icon='ERROR')
        _fail(title)
        return
    if not api.is_signed_in():
        _fail(title)
        if kodi.yesno_dialog(kodi.lang(35496), heading=api.NAME):
            account.sign_in()
        return
    try:
        content, playable = _load_event(event_id, content_id) if is_event else _load(content_id, kind)
    except NotStarted as exc:
        _fail(title)
        kodi.ok_dialog(title, kodi.lang(35504, vod.describe_event(exc.args[0])))
        return
    except Exception as exc:
        _fail(title)
        account.report(exc)
        return
    rental = playable.get('rental')
    if rental and not rental.get('startedWatchingTimestamp') and not _confirm_rental(title, rental):
        _fail(title)
        return
    assets, key = playable['assets'], secrets.token_hex(6)
    languages = [entry['locale'] for entry in content.get('originalSpokenLanguages') or [] if entry.get('locale')]
    quality, height = _pick_quality()
    url, license_url = stream_server.apple_urls(
        assets, key, q=quality, m=height, s=SOUNDS.get(kodi.setting_int('apple_audio'), stream.ATMOS),
        l=','.join(languages + sports.get_languages(playable) if is_event else languages),
    )
    # The first answer takes the longest: the list of the service has hundreds of entries
    error = streams.probe_stream(url, timeout=30) if url else kodi.lang(35313)
    if error:
        streams.notify_channel_down(title, error)
        return
    if not streams.is_widevine_ready(api.NAME):
        _fail(title)
        return

    entry = progress.read().get(content_id)
    if is_event:
        item, saved = sports.to_playable(content, playable, entry), sports.to_playable(content, playable)
    else:
        item, saved = vod.to_playable(content, playable.get('playEvent'), entry=entry), vod.to_playable(content)
    position = item['meta'].get('resume_time') or 0
    # A live broadcast has no position to keep
    is_live = playable.get('airingType') == 'Live'
    progress.set_playing('' if is_live else key, saved)
    list_item = kodi.create_list_item(label=title, meta=saved['meta'], art=saved['art'], is_playable=True)
    list_item.setPath(url)
    list_item.setContentLookup(False)
    list_item.setMimeType('application/vnd.apple.mpegurl')
    list_item.setProperty('inputstream', 'inputstream.adaptive')
    list_item.setProperty('inputstream.adaptive.stream_headers', f'User-Agent={config.DEFAULT_USER_AGENT}')
    # Kodi asks whether to resume, when the list gives the position, and passes the answer in the call
    if position and 'resume:true' in sys.argv[3:]:
        list_item.setProperty('StartOffset', str(position))
    streams.playback.apply_fixed_quality(list_item)
    streams.apply_widevine(list_item, license_url, 'Accept=%2A%2F%2A')
    kodi.log(f'{api.NAME}: playing {content_id}')
    kodi.resolve_url(list_item, succeeded=True)
