"""Apple TV: login and requests. The login is the one of the website, kept in its media-user-token cookie."""

import base64
import hashlib
import json
import re
import time
from urllib.parse import unquote

from resources.lib.core import cache, choice_file, config, http_client, kodi

NAME = 'Apple TV'
SITE = 'https://tv.apple.com'
BASE_URL = 'https://uts-api.itunes.apple.com'
SESSION_FILE = 'apple_session.json'
COOKIE = 'media-user-token'
CHANNEL_ID = 'tvs.sbd.4000'
# What the website sends in Brazil; sf is the store of the country
PARAMS = {'caller': 'web', 'locale': 'pt-BR', 'pfm': 'web', 'sf': '143503', 'v': '102'}
WEB_TOKEN_RE = re.compile(r'eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{20,}')
WEB_TOKEN_SECONDS = 24 * 3600
CONTEXT_SECONDS = 3600
COOKIE_RE = re.compile(r'[\w+/=.-]{40,4096}')


class AppleError(Exception):
    """A refusal from Apple TV."""


class SignInNeeded(AppleError):
    """There is no login, or it is no longer accepted."""


class NotIncluded(AppleError):
    """The account cannot play this title."""


def load_token():
    return choice_file.read(SESSION_FILE).get('token') or ''


def save_token(token):
    choice_file.write(SESSION_FILE, {'token': token})


def clear_session():
    choice_file.write(SESSION_FILE, {})


def is_signed_in():
    return bool(load_token())


def account_key(token=None):
    """Identify the account in the cache without storing what gives access to it."""
    return hashlib.sha256((load_token() if token is None else token).encode()).hexdigest()[:16]


def clean_token(text):
    """The value of the cookie, also when it was copied together with its name; '' when it cannot be one."""
    value = (text or '').strip().strip('"\'')
    if value.lower().startswith(f'{COOKIE}='):
        value = value[len(COOKIE) + 1:]
    value = unquote(value.partition(';')[0].strip())
    return value if COOKIE_RE.fullmatch(value) else ''


def token_from_cookies_text(text):
    """Read the cookie from an exported cookies.txt file."""
    for line in (text or '').splitlines():
        parts = line.strip().split('\t')
        if len(parts) >= 7 and parts[0].lower().endswith('apple.com') and parts[5] == COOKIE:
            return clean_token(parts[6])
    return ''


def _is_current(token):
    try:
        payload = token.split('.')[1]
        data = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        return data.get('exp', 0) > time.time() + 3600
    except (ValueError, IndexError, AttributeError):
        return False


def web_token(renew=False):
    """The public token of the website itself, the same for every visitor; it changes every few weeks."""
    key = cache.make_key('apple_web_token', 1)
    token = '' if renew else (cache.get(key, WEB_TOKEN_SECONDS) or '')
    if not _is_current(token):
        resp = http_client.request(
            'GET', f'{SITE}/br', headers={'User-Agent': config.DEFAULT_USER_AGENT}, timeout=20
        )
        resp.raise_for_status()
        token = next((found for found in WEB_TOKEN_RE.findall(resp.text) if _is_current(found)), '')
        if not token:
            raise AppleError('website token not found')
        cache.set_value(key, token)
    return token


def web_headers():
    return {
        'User-Agent': config.DEFAULT_USER_AGENT,
        'Accept': 'application/json',
        'Authorization': f'Bearer {web_token()}',
        'Origin': SITE,
        'Referer': f'{SITE}/',
    }


def _send(path, params, token):
    for renew in (False, True):
        headers = {**web_headers(), COOKIE: token}
        resp = http_client.request('GET', f'{BASE_URL}{path}', params=params, headers=headers, timeout=20)
        if resp.status_code != 401 or renew:
            break
        web_token(renew=True)
    if resp.status_code == 401:
        raise SignInNeeded('HTTP 401')
    if not resp.ok:
        raise AppleError(f'HTTP {resp.status_code}')
    return resp.json().get('data') or {}


def _read_context(token):
    """What every request needs, and whether the service recognizes the account."""
    data = _send('/uts/v3/configurations', PARAMS, token)
    return {
        'utsk': data['applicationProps']['requiredParamsMap']['Default']['utsk'],
        'active': bool((data.get('userProps') or {}).get('activeUser')),
    }


def is_accepted(token):
    return _read_context(token)['active']


def _context(token):
    key = cache.make_key('apple_context', 1, account_key(token))
    data = cache.get(key, CONTEXT_SECONDS)
    if data is None:
        data = _read_context(token)
        if not data['active']:
            # Without this the service would answer as if nobody had signed in
            raise SignInNeeded('account not recognized')
        cache.set_value(key, data)
    return data


def request(path, **params):
    token = load_token()
    if not token:
        raise SignInNeeded('no account')
    return _send(path, {**PARAMS, 'utsk': _context(token)['utsk'], **params}, token)
