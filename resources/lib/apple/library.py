"""Movies bought or rented in the Apple store, and the extra channels subscribed through Apple TV."""

from resources.lib.apple import api, offers, vod
from resources.lib.core import http_client, kodi

STORE_URL = 'https://amp-api.videos.apple.com'
MOVIES = '/v1/me/purchases/movies'
LOOKUP = '/uts/v3/contents/lookup'
PAGE_SIZE, MAX_PAGES = 100, 8
LOOKUP_SIZE = 25
# The service itself comes first in the add-on, and this one is its old name
OWN_CHANNELS = (api.CHANNEL_ID, 'tvs.sbd.3000')
CHANNEL_SECONDS = 3600


def _is_over(entry):
    """Whether all that is left of the title is a rental that expired."""
    known = (entry.get('attributes') or {}).get('personalizedOffers') or []
    return bool(known) and all(offers.is_expired(offer) for offer in known)


def _read_store():
    """Return [store id], the latest purchases first."""
    found, path = [], f'{MOVIES}?limit={PAGE_SIZE}'
    headers = {**api.web_headers(), api.COOKIE: api.load_token()}
    for _ in range(MAX_PAGES):
        resp = http_client.request('GET', f'{STORE_URL}{path}', headers=headers, timeout=20)
        if resp.status_code in (401, 403):
            raise api.SignInNeeded(f'store: HTTP {resp.status_code}')
        if not resp.ok:
            raise api.AppleError(f'store: HTTP {resp.status_code}')
        data = resp.json()
        found += [str(entry['id']) for entry in data.get('data') or [] if entry.get('id') and not _is_over(entry)]
        path = data.get('next') or ''
        if not path.startswith('/'):
            break
    return list(dict.fromkeys(found))


def _to_contents(store_ids):
    """The store and the catalogue number the titles in different ways."""
    contents = []
    for start in range(0, len(store_ids), LOOKUP_SIZE):
        group = store_ids[start:start + LOOKUP_SIZE]
        found = api.request(LOOKUP, ids=','.join(group), externalIdType='Itunes').get('content') or {}
        contents += [found[name] for name in group if (found.get(name) or {}).get('id')]
    return [{**content, 'type': 'Movie'} for content in contents]


def get_movies():
    # What the account owns is shown even where the subscription does not include it
    return vod.to_items(_to_contents(_read_store()), owned=True)


def get_folders():
    """What the main list shows of the account besides the subscription."""
    folders = [vod.folder('apple_library', kodi.lang(35505), title=kodi.lang(35505))]
    if get_channels():
        folders.append(vod.folder('apple_channels', kodi.lang(35506), title=kodi.lang(35506)))
    return folders


def _read_channels():
    channels = api.request('/uts/v3/channels').get('channels') or {}
    return [
        {'id': entry['id'], 'name': entry.get('name') or entry['id'],
         'subscribed': bool(entry.get('isSubscribed'))}
        for entry in (channels.values() if isinstance(channels, dict) else channels)
        # The others only open in the application of each service
        if entry.get('isApSubscription') and entry['id'] not in OWN_CHANNELS
    ]


def get_channels():
    """The extra channels of the account; the main list also opens without them."""
    try:
        channels = vod.cached('channels', (), CHANNEL_SECONDS, _read_channels)
    except api.SignInNeeded:
        raise
    except Exception as exc:
        kodi.log(f'{api.NAME}: channels unavailable: {type(exc).__name__}: {exc}')
        return []
    only_plan = kodi.setting_bool('apple_only_plan', True)
    return [
        vod.folder(
            'apple_channel', entry['name'] if entry['subscribed'] else kodi.lang(35485, entry['name']),
            id=entry['id'], title=entry['name'],
        )
        for entry in channels if entry['subscribed'] or not only_plan
    ]


def get_channel(channel_id):
    path = f'/uts/v3/canvases/channels/{channel_id}'
    sections = vod.cached('channel', (channel_id,), CHANNEL_SECONDS, lambda: vod.read_sections(path, vod.TITLES, keep=True))
    return [
        vod.folder('apple_section', entry['title'], id=entry['id'], title=entry['title'])
        for entry in sections
    ]
