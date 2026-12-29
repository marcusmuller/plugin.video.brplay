"""Claro tv+: login and requests. The service is the successor of NOW Online and keeps much of its interface."""

import hashlib
from urllib.parse import urlencode

from resources.lib.core import choice_file, config, http_client, kodi

NAME = 'Claro tv+'
SITE = 'https://www.clarotvmais.com.br'
BASE_URL = f'{SITE}/avsclient'
CHANNEL = 'PCTV'
SESSION_FILE = 'claro_session.json'
# The cookies that identify the account; the others the service sends only measure the visit
SESSION_COOKIES = ('avs_cookie', 'LoginInfo', 'avs_user_info', 'avs_browser_id')
NOT_SIGNED_IN = ('ACN_3147', '403-10100')
NOT_IN_PLAN = 'ACN_3034'
TOO_MANY_SCREENS = 'FRUITION_EXCEED'


class ClaroError(Exception):
    """A refusal from Claro tv+; code is the one it sent."""

    def __init__(self, code, detail=''):
        super().__init__(detail or code)
        self.code = code


class SignInNeeded(ClaroError):
    """There is no login, or it is no longer accepted."""


def load_session():
    return choice_file.read(SESSION_FILE)


def save_session(cookies, xsrf):
    choice_file.write(SESSION_FILE, {'cookies': cookies, 'xsrf': xsrf})


def clear_session():
    choice_file.write(SESSION_FILE, {})


def is_signed_in():
    session = load_session()
    return bool(session.get('xsrf') and (session.get('cookies') or {}).get('avs_cookie'))


def account_key():
    """Something that changes with the account, to keep apart what is stored for each one."""
    text = (load_session().get('cookies') or {}).get('avs_user_info') or ''
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _forget_shared_cookies():
    """The HTTP session is shared and keeps cookies, which would be sent together with the stored ones."""
    for retry in (True, False):
        jar = http_client.get_session(retry).cookies
        for cookie in [entry for entry in jar if 'clarotvmais.com.br' in entry.domain]:
            jar.clear(cookie.domain, cookie.path, cookie.name)


def send(method, path, params=None, payload=None, session=None, retry=True, query=None):
    """Send a request and return (response, its data); raises ClaroError when the service refuses it."""
    # Some requests take part of their parameters from a header; query is what goes there
    session = session or {}
    headers = {'User-Agent': config.DEFAULT_USER_AGENT, 'Accept': 'application/json', 'Referer': f'{SITE}/'}
    if session.get('xsrf'):
        headers['x-xsrf-token'] = session['xsrf']
    if query:
        headers['x-querystring'] = urlencode({'channel': CHANNEL, **(params or {}), **query})
    _forget_shared_cookies()
    resp = http_client.request(
        method, BASE_URL + path, params={'channel': CHANNEL, **(params or {})}, json=payload, headers=headers,
        cookies=session.get('cookies'), timeout=25, retry=retry,
    )
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ClaroError(f'HTTP {resp.status_code}')
    if not resp.ok:
        code = str(data.get('status') or f'HTTP {resp.status_code}')
        error = SignInNeeded if code in NOT_SIGNED_IN or resp.status_code == 401 else ClaroError
        raise error(code, str(data.get('message') or ''))
    return resp, data.get('response') or {}


def request(path, params=None, query=None):
    """Read something with the stored login, which is forgotten when the service no longer accepts it."""
    if not is_signed_in():
        raise SignInNeeded('no session')
    session = load_session()
    try:
        return send('GET', path, params, session=session, query=query)[1]
    except SignInNeeded:
        kodi.log(f'{NAME}: session refused')
        # Another call may have signed in again in the meantime
        if load_session() == session:
            clear_session()
        raise


def check_session():
    """Raise SignInNeeded when the login expired: the channel list answers without channels, not with an error."""
    request('/user/auth')
