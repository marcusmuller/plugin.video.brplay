"""Playback of Claro tv+ channels, movies and episodes, all protected by Widevine."""

import sys

from resources.lib.claro import account, api, screens
from resources.lib.core import config, http_client, kodi, streams

LICENSE_URL = 'https://multidrm.core.verimatrixcloud.net/widevine'
LIVE_PREFIX = 'claro_'


def _signed_address(url):
    """The video's server answers with an address signed for this device; its parts need the same signature."""
    resp = http_client.request(
        'GET', url, headers={'User-Agent': config.DEFAULT_USER_AGENT}, timeout=15, allow_redirects=False
    )
    return resp.headers.get('Location') or url


def _wants_resume():
    """Kodi asks whether to resume, when the list gives the position, and passes the answer in the call."""
    return 'resume:true' in sys.argv[3:]


def _stored_position(content_id):
    rights = api.request(f'/1.2/contents/{content_id}/user/rights')
    return int((rights.get('watch') or {}).get('bookmark') or 0)


def _play(content_id, kind, title, params=None):
    title = title or api.NAME
    if not content_id.isdigit():
        kodi.notify(kodi.lang(34101), icon='ERROR')
        kodi.resolve_url(kodi.create_list_item(title), succeeded=False)
        return
    if not api.is_signed_in():
        kodi.resolve_url(kodi.create_list_item(title), succeeded=False)
        if kodi.yesno_dialog(kodi.lang(35334), heading=api.NAME):
            account.sign_in()
        return
    try:
        position = _stored_position(content_id) if kind == screens.VOD else 0
        data = screens.take(content_id, kind, params, position)
        url, license_token = _signed_address(data['src']), data['vmxToken']
    except Exception as exc:
        kodi.resolve_url(kodi.create_list_item(title), succeeded=False)
        account.report(exc)
        return
    is_open = streams.play_widevine_dash(
        url, LICENSE_URL, title, api.NAME, f'{api.SITE}/', api.SITE,
        license_headers={'Authorization': license_token}, stream_params=url.partition('?')[2],
        start=position if _wants_resume() else 0,
    )
    if not is_open:
        screens.release(screens.current())


def play_live(channel_id, title=''):
    number = channel_id[len(LIVE_PREFIX):] if channel_id.startswith(LIVE_PREFIX) else ''
    _play(number, screens.LIVE, title, {'tvChannelId': number})


def play_vod(content_id, title=''):
    _play(content_id, screens.VOD, title)
