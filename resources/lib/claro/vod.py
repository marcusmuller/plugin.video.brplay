"""Claro video, the on-demand catalogue included in Claro tv+: sections, movies, series and episodes."""

from resources.lib.claro import api
from resources.lib.core import cache, kodi

STUDIO = 'Claro video'
HOME_ID = 3068
PAGE_SIZE = 50
CATALOG_SECONDS = 3600
RIGHTS_SECONDS = 3600
FREE_RATING = '1'
# The image server refuses addresses without a width
POSTER_WIDTH, WIDE_WIDTH = 500, 1280


def _cached(name, parts, seconds, read):
    key = cache.make_key(f'claro_vod_{name}', 1, *parts)
    data = cache.get(key, seconds)
    if data is None:
        data = read()
        cache.set_value(key, data)
    return data


def _has_right(packages, content_id):
    """Whether the account includes these packages; asked once for each group of packages, not for each title."""
    account = api.account_key()

    def read():
        rights = api.request(f'/1.2/contents/{int(content_id)}/user/rights')
        return {'available': bool((rights.get('watch') or {}).get('available'))}

    return _cached('rights', (account, sorted(packages)), RIGHTS_SECONDS, read)['available']


def _in_plan(content):
    return _has_right(content.get('packages') or [], content['id'])


def _art(images):
    images = images or {}

    def first(width, *names):
        url = next((images[name] for name in names if images.get(name)), '')
        return f'{url}?w={width}' if url else ''

    poster = first(POSTER_WIDTH, 'portraitTitle', 'coverPortrait', 'portraitClean', 'bannerPortrait')
    wide = first(WIDE_WIDTH, 'landscapeTitle', 'coverLandscape', 'landscapeClean', 'bannerLandscape')
    return {
        'poster': poster,
        'thumb': poster or wide,
        'landscape': wide,
        'clearlogo': first(POSTER_WIDTH, 'logo'),
        'fanart': first(WIDE_WIDTH, 'landscapeClean', 'landscapeFrame', 'bannerLandscape', 'frameLandscape')
        or kodi.fanart_default(),
    }


def _meta(content, mediatype):
    rating = (content.get('rating') or {}).get('code') or ''
    return {
        'title': content.get('title') or '',
        'plot': content.get('description') or '',
        'genres': content.get('genres') or [],
        'directors': content.get('directors') or [],
        'year': content.get('releaseYear') or None,
        'duration': content.get('duration'),
        'mpaa': 'L' if rating == FREE_RATING else rating,
        'studio': STUDIO,
        'mediatype': mediatype,
    }


def _label(content, in_plan):
    title = content.get('title') or str(content['id'])
    return title if in_plan else kodi.lang(35485, title)


def _get_watching():
    """What the account started and did not finish, the most recent first."""
    return api.request('/user/watching').get('bookmarks') or []


def _get_positions():
    """Where the account stopped in each title; the lists also open without it."""
    try:
        return {entry['content']['id']: entry['bookmark'] for entry in _get_watching()}
    except api.SignInNeeded:
        raise
    except Exception as exc:
        kodi.log(f'{STUDIO}: positions unavailable: {type(exc).__name__}: {exc}')
        return {}


def _playable(content, mediatype, in_plan=True, position=0, **extra):
    meta = {**_meta(content, mediatype), **extra}
    if position and content.get('duration'):
        meta.update(resume_time=position, total_time=content['duration'])
    return {
        'is_playable': True,
        'play_action': 'play_claro_vod',
        'id': str(content['id']),
        'label': _label(content, in_plan),
        'meta': meta,
        'art': _art(content.get('images')),
    }


def _folder(action, label, art=None, meta=None, **params):
    return {
        'action': action,
        'params': params,
        'label': label,
        'meta': meta or {},
        'art': art or {'thumb': kodi.media('ondemand.png'), 'fanart': kodi.fanart_default()},
    }


def get_root():
    """The live channels and the sections of Claro video; the channels stay when the catalogue fails."""
    live = _folder('claro_live', kodi.lang(35487), {'thumb': kodi.media('live.png'), 'fanart': kodi.fanart_default()})
    try:
        watching = _folder('claro_watching', kodi.lang(35098), title=kodi.lang(35098))
        return [live, watching, *get_sections()]
    except api.SignInNeeded:
        raise
    except Exception as exc:
        kodi.log_warning(f'{STUDIO}: sections unavailable: {type(exc).__name__}: {exc}')
        return [live]


def get_watching():
    only_plan = kodi.setting_bool('claro_only_plan', True)
    items = []
    for entry in _get_watching():
        content = entry['content']
        in_plan = _in_plan(content)
        if only_plan and not in_plan:
            continue
        extra = {}
        if content.get('type') == 'episode':
            extra = {
                'title': content.get('episodeTitle') or content.get('title') or '',
                'tvshowtitle': content.get('seriesTitle') or '',
                'season': content.get('seasonNumber'),
                'episode': content.get('episodeNumber'),
            }
        items.append(
            _playable(content, 'episode' if extra else 'movie', in_plan, position=entry.get('bookmark'), **extra)
        )
    return items


def get_sections():
    data = _cached('home', (), CATALOG_SECONDS, lambda: api.request(f'/1.2/categories/{HOME_ID}/categories'))
    return [
        _folder('claro_section', f"{STUDIO}: {section['title']}", id=section['id'], title=section['title'])
        for section in data.get('categories') or []
        if section.get('contents') and section.get('title')
    ]


def get_section(section_id, title='', page=1):
    # The service counts from 1
    offset = (page - 1) * PAGE_SIZE + 1
    # The service reads the page from the address and the rest from this header
    query = {'shouldUseNewImageMethod': 'true', 'businessTags': 'otts', 'onlyUserContent': 'N'}
    data = _cached(
        'section', (section_id, page), CATALOG_SECONDS,
        lambda: api.request(
            f'/1.2/categories/{int(section_id)}/contents', {'limit': PAGE_SIZE, 'offset': offset}, query=query
        ),
    )
    contents = data.get('contents') or []
    only_plan = kodi.setting_bool('claro_only_plan', True)
    positions = _get_positions()
    items = []
    for content in contents:
        in_plan = _in_plan(content)
        if only_plan and not in_plan:
            continue
        if content.get('type') == 'tvshow':
            name = content.get('title') or ''
            items.append(
                _folder(
                    'claro_series', _label(content, in_plan), _art(content.get('images')), _meta(content, 'tvshow'),
                    id=content['id'], title=name,
                )
            )
        elif content.get('type') in ('movie', 'episode'):
            items.append(_playable(content, content['type'], in_plan, position=positions.get(content['id'])))
    if len(contents) == PAGE_SIZE:
        items.append(_folder('claro_section', kodi.lang(34136), {'thumb': kodi.media('next.png')}, id=section_id, title=title, page=page + 1))
    return items


def get_series(series_id, title='', season=None):
    """The seasons of a series or, when there is only one or it was chosen, the episodes."""
    data = _cached(
        'series', (series_id,), CATALOG_SECONDS, lambda: api.request(f'/1.2/contents/{int(series_id)}/editorial/details')
    )
    title = data.get('title') or title
    seasons = [entry for entry in data.get('seasons') or [] if entry.get('episodes')]
    if season is None and len(seasons) > 1:
        art, meta = _art(data.get('images')), _meta(data, 'season')
        return [
            _folder(
                'claro_series', f"{kodi.lang(35217)} {entry['seasonNumber']}", art, {**meta, 'season': entry['seasonNumber']},
                id=series_id, title=title, season=entry['seasonNumber'],
            )
            for entry in seasons
        ]
    positions = _get_positions()
    return [
        _playable(
            episode, 'episode', position=positions.get(episode['id']), tvshowtitle=title,
            season=episode.get('seasonNumber'), episode=episode.get('episodeNumber'),
        )
        for entry in seasons
        if season is None or entry['seasonNumber'] == season
        for episode in entry['episodes']
    ]
