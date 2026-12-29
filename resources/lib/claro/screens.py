"""The simultaneous screens of a Claro tv+ account.

Every video opened takes one, until the service is told that it stopped or, minutes later, gives up waiting for it. Two
cookies received when the video opens identify the screen. Used by the player and by the background service.
"""

from resources.lib.claro import api
from resources.lib.core import choice_file, kodi

FILE_NAME = 'claro_screen.json'
SCREEN_COOKIES = ('playback_token', 'up')
LIVE, VOD = 'LIVE', 'VOD'


def current():
    return choice_file.read(FILE_NAME)


def _is_current(screen):
    return current().get('cookies') == screen['cookies']


def _session(screen):
    session = api.load_session()
    return {**session, 'cookies': {**(session.get('cookies') or {}), **screen['cookies']}}


def take(content_id, kind, params=None, position=0):
    """Open a video in the service, giving back first the screen this device still holds; return the video's data.

    position is where the service says the video stopped; it is sent back if nothing newer is known.
    """
    release(current())
    # Never sent twice: a repeated request could take a second screen
    try:
        resp, data = api.send(
            'GET', '/playback/getcdn', {'id': content_id, 'type': kind, 'player': 'bitmovin', **(params or {})},
            session=api.load_session(), retry=False,
        )
    except api.SignInNeeded:
        api.clear_session()
        raise
    cookies = {cookie.name: cookie.value for cookie in resp.cookies if cookie.name in SCREEN_COOKIES}
    choice_file.write(FILE_NAME, {'id': content_id, 'kind': kind, 'cookies': cookies, 'position': position})
    return data


def release(screen, position=0, duration=0):
    """Tell the service that a video stopped; for movies and episodes it also keeps the position.

    A position of zero erases the progress of the account, so without one the last known is sent.
    """
    if not screen.get('cookies'):
        return
    position = int(position) or screen.get('position') or 0
    params = {
        'scId': '', 'contentId': screen['id'], 'type': screen['kind'], 'bookmark': position,
        'deltaThreshold': position, 'duration': int(duration) or None,
    }
    try:
        api.send('GET', '/playback/stopcontent', params, session=_session(screen), retry=False)
    except Exception as exc:
        kodi.log(f'{api.NAME}: screen not released: {type(exc).__name__}: {getattr(exc, "code", "")}')
        return
    if _is_current(screen):
        choice_file.write(FILE_NAME, {})


def keep(screen, position=0):
    """Tell the service that the video is still open, and store the position for when the player cannot tell it."""
    if position and _is_current(screen):
        choice_file.write(FILE_NAME, {**screen, 'position': int(position)})
    try:
        api.send('GET', '/playback/keepalive', {'scId': '', 'noRefresh': 'N'}, session=_session(screen), retry=False)
    except Exception as exc:
        kodi.log(f'{api.NAME}: screen not renewed: {type(exc).__name__}: {getattr(exc, "code", "")}')
