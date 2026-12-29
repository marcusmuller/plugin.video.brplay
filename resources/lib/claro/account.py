"""Claro tv+ account: sign-in with the code of the smart TVs and sign-out."""

from resources.lib.claro import api, live, screens
from resources.lib.core import choice_file, kodi
from resources.lib.ui import code_login

SIGN_IN_ADDRESS = 'www.clarotvmais.com.br/usuario/minha-conta/conectar-tv'
# How long a code is shown before a new one replaces it
CODE_SECONDS = 290


def _request_code():
    _, data = api.send('POST', '/auth/token', payload={'channel': api.CHANNEL}, retry=False)
    return str(data['token']), CODE_SECONDS, str(data['token'])


def _poll(code):
    try:
        resp, _ = api.send('GET', f'/auth/token/{code}', retry=False)
    except api.ClaroError as exc:
        # The code exists but nobody confirmed it yet, or it is gone; anything else may be a passing failure
        return None if exc.code == 'TOKEN_NOT_FOUND' else False
    except Exception as exc:
        kodi.log(f'{api.NAME}: no answer about the code: {type(exc).__name__}')
        return False
    received = {cookie.name: cookie.value for cookie in resp.cookies}
    xsrf = resp.headers.get('x-xsrf-token')
    if not xsrf or not received.get('avs_cookie'):
        # Names only, never values
        raise RuntimeError(f'confirmed without a session (cookies {sorted(received)}, xsrf={bool(xsrf)})')
    api.save_session({name: received[name] for name in api.SESSION_COOKIES if received.get(name)}, xsrf)
    live.forget()
    return True


def sign_in():
    """Return True when the account is connected, with the lists updated; tell the user otherwise."""
    try:
        result = code_login.run(kodi.lang(35305, api.NAME), SIGN_IN_ADDRESS, _request_code, _poll)
    except Exception as exc:
        kodi.log_warning(f'{api.NAME}: code sign-in failed: {type(exc).__name__}: {exc}')
        kodi.notify(kodi.lang(35304, api.NAME), icon='ERROR', time_ms=6000)
        return False
    if result == code_login.TIMED_OUT:
        kodi.notify(kodi.lang(35303, api.NAME), icon='WARNING')
    if result != code_login.CONFIRMED:
        return False
    kodi.notify(kodi.lang(35300, api.NAME))
    choice_file.update_lists()
    return True


def sign_out():
    if not kodi.yesno_dialog(kodi.lang(35302, api.NAME), heading=api.NAME):
        return
    screens.release(screens.current())
    api.clear_session()
    live.forget()
    kodi.notify(kodi.lang(35301, api.NAME))
    choice_file.update_lists()


def report(exc):
    """Show the reason why Claro tv+ refused a request."""
    kodi.log_warning(f'{api.NAME}: {type(exc).__name__}: {getattr(exc, "code", "")} {exc}')
    if isinstance(exc, api.SignInNeeded):
        message = kodi.lang(35335)
    elif getattr(exc, 'code', '') == api.NOT_IN_PLAN:
        message = kodi.lang(35336)
    elif getattr(exc, 'code', '') == api.TOO_MANY_SCREENS:
        message = kodi.lang(35488)
    elif isinstance(exc, api.ClaroError):
        message = kodi.lang(35337, exc)
    else:
        message = kodi.lang(35311, api.NAME)
    kodi.ok_dialog(api.NAME, message)
