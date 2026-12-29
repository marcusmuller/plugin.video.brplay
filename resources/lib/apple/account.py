"""Apple TV account: the cookie of the website, sent from a browser in the same network."""

from resources.lib.apple import api, progress
from resources.lib.core import choice_file, kodi
from resources.lib.globo import qr_login


def _connect(token):
    token = api.clean_token(token)
    if not token or not api.is_accepted(token):
        return False
    if api.account_key() != api.account_key(token):
        progress.clear()
    api.save_token(token)
    return True


def sign_in():
    page = qr_login.Page(
        title=kodi.lang(35498),
        subtitle=kodi.lang(35499),
        instructions=kodi.lang(35491),
        field=kodi.lang(35492),
        not_found=kodi.lang(35493),
        refused=kodi.lang(35494),
        read_file=api.token_from_cookies_text,
        connect=_connect,
        cookie=api.COOKIE,
        site='tv.apple.com',
    )
    if not qr_login.start_qr_login(timeout_seconds=600, page=page):
        return False
    kodi.notify(kodi.lang(35300, api.NAME))
    choice_file.update_lists()
    return True


def sign_out():
    if not kodi.yesno_dialog(kodi.lang(35302, api.NAME), heading=api.NAME):
        return
    api.clear_session()
    progress.clear()
    kodi.notify(kodi.lang(35301, api.NAME))
    choice_file.update_lists()


def report(exc):
    """Show the reason why Apple TV refused a request."""
    kodi.log_warning(f'{api.NAME}: {type(exc).__name__}: {exc}')
    if isinstance(exc, api.SignInNeeded):
        message = kodi.lang(35335)
    elif isinstance(exc, api.NotIncluded):
        message = kodi.lang(35336)
    elif isinstance(exc, api.AppleError):
        message = kodi.lang(35337, exc)
    else:
        message = kodi.lang(35311, api.NAME)
    kodi.ok_dialog(api.NAME, message)
