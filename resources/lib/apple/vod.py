"""Apple TV catalogue: sections, movies, series, episodes, search and what the account was watching."""

import time
from concurrent.futures import ThreadPoolExecutor

from resources.lib.apple import api, offers, progress
from resources.lib.core import cache, kodi

SPORTS_LABEL = 35475
HOME = f'/uts/v3/canvases/channels/{api.CHANNEL_ID}'
WATCHING = 'uts.col.ChannelUpNext.'
WATCHING_ID = f'{WATCHING}{api.CHANNEL_ID}'
MAX_HOME_PAGES = 8
MAX_EPISODES = 500
CATALOG_SECONDS = 3600
DETAIL_SECONDS = 24 * 3600
# What cannot be played may be bought or subscribed at any moment
UNAVAILABLE_SECONDS = 600
WATCHING_SECONDS = 60
WORKERS = 8
PATHS = {'Movie': 'movies', 'Show': 'shows', 'Episode': 'episodes'}
POSTER_SIZE, WIDE_SIZE, LOGO_SIZE = (600, 900), (1280, 720), (800, 310)
# What opens as a film or a series; the lists also bring people, clips and rooms
TITLES = ('Movie', 'Show', 'Episode')
DROPPED = ('metrics', 'secondaryActions', 'backgroundVideo', 'previewVideoTall', 'previewVideoWide')


def cached(name, parts, seconds, read):
    key = cache.make_key(f'apple_{name}', 1, api.account_key(), *parts)
    data = cache.get(key, seconds)
    if data is None:
        data = read()
        cache.set_value(key, data)
    return data


def pick_playable(playables):
    """The copy the account can play: of the subscription, of an extra channel or, last, bought or rented."""
    playables = list(playables.values() if isinstance(playables, dict) else playables or [])
    included = [
        entry for entry in playables if entry.get('isEntitledToPlay') and (entry.get('assets') or {}).get('hlsUrl')
    ]
    included.sort(key=lambda entry: entry.get('channelId') != api.CHANNEL_ID)
    return next(iter(included), None) or next(filter(None, map(offers.to_owned_copy, playables)), None)


def _image(images, size, *names, portrait=None, kind='jpg'):
    for name in names:
        image = images.get(name) or {}
        width, height = image.get('width') or 0, image.get('height') or 0
        if not image.get('url') or not width or not height:
            continue
        if portrait is not None and portrait != (height > width):
            continue
        scale = min(size[0] / width, size[1] / height, 1)
        return (
            image['url'].replace('{w}', str(round(width * scale))).replace('{h}', str(round(height * scale)))
            .replace('{f}', kind)
        )
    return ''


def _art(content):
    images = content.get('images') or {}
    poster = _image(images, POSTER_SIZE, 'showPosterArt', 'shelfItemImage', 'posterArt', 'contentImageTall', portrait=True)
    wide = _image(
        images, WIDE_SIZE, 'contentImage16X9', 'posterArt', 'contentImage', 'shelfItemImage', 'shelfImageBackground',
        portrait=False,
    )
    fanart = _image(images, WIDE_SIZE, 'contentImage16X9', 'contentImage', 'shelfImageBackground', portrait=False)
    is_episode = content.get('type') == 'Episode'
    return {
        'poster': poster,
        'thumb': (wide or poster) if is_episode else (poster or wide),
        'landscape': wide,
        'clearlogo': _image(images, LOGO_SIZE, 'contentLogo', kind='png'),
        'fanart': fanart or kodi.fanart_default(),
    }


def _meta(content, mediatype):
    released = content.get('releaseDate')
    roles = content.get('rolesSummary') or {}
    day = time.gmtime(released / 1000) if released and released > 0 else None
    return {
        'title': content.get('title') or '',
        'plot': content.get('description') or '',
        'genres': [genre['name'] for genre in content.get('genres') or [] if genre.get('name')],
        'directors': roles.get('directors') or [],
        'cast': roles.get('cast') or [],
        'year': day.tm_year if day else None,
        'duration': content.get('duration'),
        'mpaa': (content.get('rating') or {}).get('displayName') or '',
        'studio': api.NAME,
        'mediatype': mediatype,
    }


def _label(content, in_plan):
    title = content.get('title') or content['id']
    if content.get('type') == 'Episode' and content.get('episodeNumber'):
        title = f"{content['episodeNumber']}. {title}"
    if in_plan and content.get('rented_until'):
        return kodi.lang(35507, title, _clock(content['rented_until'] * 1000))
    return title if in_plan else kodi.lang(35485, title)


def to_playable(content, event=None, in_plan=True, entry=None):
    """List item of a movie or an episode, with the position where it stopped."""
    is_episode = content.get('type') == 'Episode'
    meta = _meta(content, 'episode' if is_episode else 'movie')
    if is_episode:
        meta.update(
            tvshowtitle=content.get('showTitle') or '', season=content.get('seasonNumber'),
            episode=content.get('episodeNumber'),
        )
    position, total, done = progress.merge(event, entry)
    if position and total:
        meta.update(resume_time=position, total_time=total)
    if done:
        meta['playcount'] = 1
    return {
        'is_playable': True,
        'play_action': 'play_apple',
        'id': content['id'],
        'play_params': {'kind': PATHS['Episode' if is_episode else 'Movie']},
        'label': _label(content, in_plan),
        'meta': meta,
        'art': _art(content),
    }


def folder(action, label, art=None, meta=None, **params):
    return {
        'action': action,
        'params': params,
        'label': label,
        'meta': meta or {},
        'art': art or {'thumb': kodi.media('ondemand.png'), 'fanart': kodi.fanart_default()},
    }


def _read_details(content):
    data = api.request(f"/uts/v3/{PATHS[content['type']]}/{content['id']}")
    details = {name: value for name, value in (data.get('content') or {}).items() if name not in DROPPED}
    playables = data.get('playables') or data.get('smartEpisodePlayables')
    seasons, playable = data.get('seasons') or {}, pick_playable(playables)
    return {
        **details,
        'type': content['type'],
        'in_plan': bool(playable),
        'rented_until': offers.rental_end((playable or {}).get('rental') or {}),
        'seasons': sorted(
            season['seasonNumber'] for season in (seasons.values() if isinstance(seasons, dict) else seasons)
            if season.get('seasonNumber') is not None
        ),
    }


def get_details(content):
    def read(seconds):
        return cached('details', (content['id'],), seconds, lambda: _read_details(content))

    details = read(DETAIL_SECONDS)
    until = details.get('rented_until')
    return details if details['in_plan'] and (not until or until > time.time()) else read(UNAVAILABLE_SECONDS)


def _complete(content):
    """Add what the lists do not bring: synopsis, cast, logo and whether the account can play it."""
    try:
        details = get_details(content)
    except api.SignInNeeded:
        raise
    except Exception as exc:
        kodi.log(f'{api.NAME}: details unavailable: {type(exc).__name__}: {exc}')
        return {**content, 'in_plan': True}
    images = {**(content.get('images') or {}), **(details.get('images') or {})}
    return {**content, **details, 'images': images}


def _clock(milliseconds):
    return time.strftime('%d/%m/%Y %H:%M', time.localtime(milliseconds / 1000))


def start_of(event):
    return (event.get('eventTime') or {}).get('gameKickOffStartTime') or 0


def opening_of(event):
    """When the broadcast opens, a little before the match."""
    return ((event.get('eventTime') or {}).get('tuneInTime') or {}).get('startTime') or start_of(event)


def is_on_air(event):
    end = ((event.get('eventTime') or {}).get('tuneInTime') or {}).get('endTime') or 0
    return event.get('airingType') == 'Live' and opening_of(event) <= time.time() * 1000 < end


def describe_event(event):
    start = start_of(event)
    lines = [event.get('leagueName'), _clock(start) if start else '', event.get('venueName')]
    return '\n'.join(line for line in lines if line)


def _to_event(event):
    """Folder of a match, with its copies: live, full replay and summaries."""
    title, start = event.get('title') or event['id'], start_of(event)
    if is_on_air(event):
        label = kodi.lang(35502, title)
    else:
        label = f'{_clock(start)} - {title}' if start else title
    meta = {**_meta(event, 'video'), 'title': label, 'plot': describe_event(event)}
    return folder('apple_event', label, _art(event), meta, id=event['id'], title=title)


def to_items(contents, owned=False):
    """List items of any kind; what is owned is shown even when it cannot be played."""
    contents = [
        content for content in contents
        if content.get('type') in (*TITLES, 'SportingEvent', 'Team') and content.get('id')
    ]
    if not contents:
        return []

    def complete(content):
        return _complete(content) if content['type'] in TITLES else {**content, 'in_plan': True}

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        contents = list(executor.map(complete, contents))
    only_plan = not owned and kodi.setting_bool('apple_only_plan', True)
    events, entries = _get_events(), progress.read()
    items = []
    for content in contents:
        in_plan = content['in_plan']
        if only_plan and not in_plan:
            continue
        if content['type'] == 'SportingEvent':
            items.append(_to_event(content))
        elif content['type'] == 'Team':
            title = content.get('title') or content['id']
            items.append(folder('apple_team', title, _art(content), id=content['id'], title=title))
        elif content['type'] == 'Show':
            items.append(
                folder(
                    'apple_series', _label(content, in_plan), _art(content), _meta(content, 'tvshow'),
                    id=content['id'], title=content.get('title') or '',
                )
            )
        else:
            items.append(to_playable(content, events.get(content['id']), in_plan, entries.get(content['id'])))
    return items


def shelves(data):
    return (data.get('canvas') or {}).get('shelves') or []


def _kept_key(section_id):
    return cache.make_key('apple_kept', 1, api.account_key(), section_id)


def _slim(content):
    return {name: value for name, value in content.items() if name not in (*DROPPED, 'playable')}


def read_sections(path, types, minimum=1, keep=False):
    """The lists of a page that have enough entries of the types the add-on opens.

    keep: some lists are only complete in the page, and not in the address of the list itself."""
    sections, token = [], None
    for _ in range(MAX_HOME_PAGES):
        data = api.request(path, **({'nextToken': token} if token else {}))
        for shelf in shelves(data):
            title = (shelf.get('header') or {}).get('title')
            entries = [entry for entry in shelf.get('items') or [] if entry.get('type') in types]
            if title and len(entries) >= minimum and not shelf['id'].startswith(WATCHING):
                if keep:
                    cache.set_value(_kept_key(shelf['id']), [_slim(entry) for entry in entries])
                sections.append({'id': shelf['id'], 'title': title.replace('\xa0', ' ')})
        token = (data.get('canvas') or {}).get('nextToken')
        if not token:
            break
    return sections


def get_root(account_folders=()):
    sections = cached('home', (), CATALOG_SECONDS, lambda: read_sections(HOME, ('Movie', 'Show')))
    return [
        folder('apple_watching', kodi.lang(35098), title=kodi.lang(35098)),
        folder('apple_search', kodi.lang(32010), {'thumb': kodi.media('search.png'), 'fanart': kodi.fanart_default()}),
        *account_folders,
        folder('apple_sports', kodi.lang(SPORTS_LABEL), title=kodi.lang(SPORTS_LABEL)),
        *(
            # The service calls the first section by a name that is not translated
            folder('apple_section', title, id=entry['id'], title=title)
            for entry in sections
            for title in [kodi.lang(35500) if entry['title'] == 'Featured' else entry['title']]
        ),
    ]


def get_section(section_id, title='', token=''):
    data = cached(
        'section', (section_id, token), CATALOG_SECONDS,
        lambda: api.request(f'/uts/v3/shelves/{section_id}', **({'nextToken': token} if token else {})),
    )
    shelf = data.get('shelf') or {}
    contents, kept = shelf.get('items') or [], []
    if not token:
        kept = cache.get(_kept_key(section_id), DETAIL_SECONDS) or []
    if len(kept) > len(contents):
        return to_items(kept)
    items = to_items(contents)
    if contents and shelf.get('nextToken'):
        items.append(
            folder(
                'apple_section', kodi.lang(34136), {'thumb': kodi.media('next.png')},
                id=section_id, title=title, token=shelf['nextToken'],
            )
        )
    return items


def _read_watching():
    shelf = next((shelf for shelf in shelves(api.request(HOME)) if shelf['id'] == WATCHING_ID), {})
    return [
        {
            'content': _slim(entry),
            'event': (entry.get('playable') or {}).get('playEvent'),
            'in_plan': bool(pick_playable([entry.get('playable') or {}])),
        }
        for entry in shelf.get('items') or []
        if entry.get('type') in ('Movie', 'Episode')
    ]


def _get_watching():
    return cached('watching', (), WATCHING_SECONDS, _read_watching)


def _get_events():
    """Where the account stopped in each title; the lists also open without it."""
    try:
        return {entry['content']['id']: entry['event'] for entry in _get_watching()}
    except api.SignInNeeded:
        raise
    except Exception as exc:
        kodi.log(f'{api.NAME}: positions unavailable: {type(exc).__name__}: {exc}')
        return {}


def _with_show(item):
    """In a list that mixes series, the name of the series comes first."""
    show = item['meta'].get('tvshowtitle')
    if show:
        item['label'] = item['meta']['title'] = f"{show} - {item['label']}"
    return item


def get_watching():
    only_plan = kodi.setting_bool('apple_only_plan', True)
    entries, known, items = progress.read(), set(), []
    for watching in _get_watching():
        content, event = watching['content'], watching['event']
        entry = entries.get(content['id'])
        known.add(content['id'])
        if (only_plan and not watching['in_plan']) or progress.merge(event, entry)[2]:
            continue
        item = to_playable(content, event, watching['in_plan'], entry)
        items.append(((entry or {}).get('when') or 0, _with_show(item)))
    for name, entry in entries.items():
        if name not in known and not entry['done']:
            item = entry['item']
            item['meta'].update(resume_time=entry['position'], total_time=entry['total'])
            items.append((entry['when'], _with_show(item)))
    # What was last watched here comes first; the others stay in the order of the account
    return [item for _, item in sorted(items, key=lambda pair: -pair[0])]


def get_series(series_id, title='', season=None):
    """The seasons of a series or, when there is only one or it was chosen, the episodes."""
    details = get_details({'type': 'Show', 'id': series_id})
    if season is None and len(details['seasons']) > 1:
        art, meta = _art(details), _meta(details, 'season')
        return [
            folder(
                'apple_series', f'{kodi.lang(35217)} {number}', art, {**meta, 'season': number},
                id=series_id, title=title, season=number,
            )
            for number in details['seasons']
        ]
    data = api.request(f'/uts/v3/shows/{series_id}/episodes', nextToken=f'0:{MAX_EPISODES}')
    playables = {}
    for playable in (data.get('playables') or {}).values():
        playables.setdefault(playable.get('canonicalId'), []).append(playable)
    only_plan = kodi.setting_bool('apple_only_plan', True)
    entries, now, items = progress.read(), time.time() * 1000, []
    for episode in data.get('episodes') or []:
        if season is not None and episode.get('seasonNumber') != season:
            continue
        copies = playables.get(episode['id']) or []
        in_plan = bool(pick_playable(copies))
        # The episodes to come are also listed
        if not in_plan and (only_plan or (episode.get('releaseDate') or 0) > now):
            continue
        event = next((copy['playEvent'] for copy in copies if copy.get('playEvent')), None)
        item = to_playable({'type': 'Episode', **episode}, event, in_plan, entries.get(episode['id']))
        item['art']['fanart'] = _art(details)['fanart']
        items.append(item)
    return items


def search(query):
    data = api.request('/uts/v3/search', searchTerm=query)
    contents = {
        entry['id']: entry for shelf in shelves(data) for entry in shelf.get('items') or [] if entry.get('id')
    }
    return to_items(contents.values())
