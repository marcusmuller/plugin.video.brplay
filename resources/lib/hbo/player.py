
import re
from urllib.parse import quote

from resources.lib.core import http_client, kodi, stream_server, streams
from resources.lib.globo import playback
from resources.lib.hbo import account, api, manifest

# The options of the settings
SOUNDS = {0: manifest.ATMOS, 1: manifest.SURROUND, 2: manifest.STEREO}
HDR_FORMATS = {streams.DOLBY_VISION: ('hdr10', 'dolbyvision', 'hlg'), streams.HDR10: ('hdr10', 'hlg')}
PLAY_ID_RE = re.compile(r'(show|edit):([0-9a-fA-F-]{36})')


def _is_secure():
    """Whether the device protects the video in hardware, which HBO Max requires above the basic quality."""
    return not kodi.setting_bool('hbo_basic_quality', False) and streams.has_hardware_widevine('HBO Max')


def _local_manifest(url, secure, video):
    """Address of the adapted manifest in the add-on's own server, or the original one if that fails."""
    sound = SOUNDS.get(kodi.setting_int('hbo_audio', 1), manifest.SURROUND)
    try:
        resp = http_client.request('GET', url, headers={'User-Agent': api.USER_AGENT}, timeout=15)
        resp.raise_for_status()
        resp.encoding = 'utf-8'
        return stream_server.publish_manifest(manifest.adapt(resp.text, resp.url, secure, video, sound)) or url
    except Exception as exc:
        kodi.log_warning(f'HBO Max: manifest not adapted: {type(exc).__name__}: {exc}')
        return url


def _fail(title):
    kodi.resolve_url(kodi.create_list_item(title), succeeded=False)


def play(play_id, title='', live=False):
    title = title or account.NAME
    match = PLAY_ID_RE.fullmatch(play_id or '')
    if not match:
        kodi.notify(kodi.lang(34101), icon='ERROR')
        _fail(title)
        return
    if not api.is_signed_in():
        _fail(title)
        if kodi.yesno_dialog(kodi.lang(35334), heading=account.NAME):
            account.sign_in()
        return
    if not streams.is_widevine_ready(account.NAME):
        _fail(title)
        return

    secure = _is_secure()
    video, allows_4k = streams.pick_video_format(account.NAME, 'hbo_video_format') if secure else ('', False)
    if video == streams.HIGH and allows_4k:
        allows_4k = streams.allows_protected_4k(account.NAME)
    max_height = 2160 if allows_4k and video != streams.H264 else 1080
    try:
        kind, item_id = match.groups()
        edit_id = api.edit_id_of_show(item_id) if kind == 'show' else item_id
        info = api.playback(
            edit_id, max_height, HDR_FORMATS.get(video, ()), secure and video != streams.H264, secure
        )
        url = info['manifest']['url']
        license_url = (((info.get('drm') or {}).get('schemes') or {}).get('widevine') or {}).get('licenseUrl') or ''
    except Exception as exc:
        _fail(title)
        account.report(exc)
        return

    # The manifest of a live event changes all the time, so the player reads it at the source
    if license_url and not live:
        url = _local_manifest(url, secure, video)
    headers = f'User-Agent={quote(api.USER_AGENT, safe="")}'
    item = kodi.create_list_item(title, meta={'title': title, 'studio': account.NAME}, is_playable=True)
    item.setPath(url)
    item.setContentLookup(False)
    item.setMimeType('application/dash+xml')
    item.setProperty('inputstream', 'inputstream.adaptive')
    item.setProperty('inputstream.adaptive.stream_headers', headers)
    item.setProperty('inputstream.adaptive.manifest_headers', headers)
    playback.apply_fixed_quality(item)
    if license_url:
        streams.apply_widevine(item, license_url, headers)
    kodi.log(f'HBO Max: playing (protected={bool(license_url)}, L1={secure}, live={live})')
    kodi.resolve_url(item, succeeded=True)
