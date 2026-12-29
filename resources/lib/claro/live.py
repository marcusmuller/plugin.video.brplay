"""Claro tv+ live channels, with the logos, pictures and program guide of the service."""

import time

from resources.lib.claro import api
from resources.lib.core import cache, kodi, streams

ONLY_PLAN_SETTING = 'claro_only_plan'
LIST_KEYS = {only_plan: cache.make_key('claro_channels', 1, only_plan) for only_plan in (True, False)}
GUIDE_KEY = cache.make_key('claro_guide', 1)
LIST_SECONDS = 5 * 60
GUIDE_SECONDS = 3 * 3600
# Programs of each channel in the add-on's list: enough for the current and next ones while it is cached
LIST_PROGRAMS = 3
IMAGE_SIZE = '{{image-size-placeholder}}'
THUMB_SIZE, FANART_SIZE = '420_236', '1280_720'
# The logos of the website, made for dark backgrounds; the ones in the 'logo' field are missing or wrong in many channels
LOGO_URL = 'https://mondrian.claro.com.br/channels/inverse/{}@3x.png'
FREE_RATING = '1'
# The service writes them in capitals and without accents
GENRES = {
    'DOCUMENTARIOS': 'Documentários',
    'MUSICA': 'Música',
    'NOTICIAS': 'Notícias',
    'RELIGIOSO HD': 'Religioso',
    'SERIES': 'Séries',
}


def forget():
    """Drop the stored lists, which belong to the account that was connected."""
    for key in (*LIST_KEYS.values(), GUIDE_KEY):
        cache.delete_key(key)


def _program(schedule):
    return {
        'start': int(schedule.get('startTime') or 0),
        'end': int(schedule.get('endTime') or 0),
        'title': (schedule.get('title') or '').strip(),
        'episode_name': (schedule.get('episodeName') or '').strip(),
        'plot': (schedule.get('description') or '').strip(),
        'image': schedule.get('image') or '',
        'rating': (schedule.get('rating') or {}).get('code') or '',
    }


def _fetch(only_plan, **period):
    """Return the channels with the fields used here; the service sends many times more than that."""
    data = api.request(
        '/1.2/epg/livechannels',
        {'includes': 'images', 'order': 'title asc', 'onlyUserContent': 'Y' if only_plan else 'N', **period},
    )
    channels = [
        {
            'id': channel['id'],
            'name': (channel.get('name') or '').strip() or str(channel['id']),
            'genre': GENRES.get(channel.get('type'), (channel.get('type') or '').capitalize()),
            'logo': LOGO_URL.format(channel['mondrianLogo']) if channel.get('mondrianLogo') else '',
            'programs': [_program(entry) for entry in channel.get('schedules') or [] if not entry.get('isGap')],
        }
        for channel in data.get('liveChannels') or []
        if channel.get('hasStreaming')
    ]
    if not channels:
        api.check_session()
    return channels


def _get_channels(only_plan):
    channels = cache.get(LIST_KEYS[only_plan], LIST_SECONDS)
    if channels is None:
        channels = _fetch(only_plan, numberOfSchedules=LIST_PROGRAMS)
        if only_plan:
            for channel in channels:
                channel['in_plan'] = True
        else:
            mine = {channel['id'] for channel in _get_channels(True)}
            for channel in channels:
                channel['in_plan'] = channel['id'] in mine
        cache.set_value(LIST_KEYS[only_plan], channels)
    return channels


def _get_guide(hours):
    """Channels of the plan with the programs of the next hours, for the TV mode."""
    channels = cache.get(GUIDE_KEY, GUIDE_SECONDS)
    if channels is None:
        now = int(time.time())
        channels = _fetch(True, startTime=now - 3600, endTime=now + hours * 3600)
        cache.set_value(GUIDE_KEY, channels)
    return channels


def _image(program, size):
    return (program.get('image') or '').replace(IMAGE_SIZE, size)


def _build_item(channel):
    now = time.time()
    current = next((entry for entry in channel['programs'] if entry['start'] <= now < entry['end']), {})
    name = channel['name']
    in_plan = channel.get('in_plan', True)
    logo = channel['logo'] or kodi.icon_default()
    plot = '\n'.join(text for text in (current.get('episode_name'), current.get('plot')) if text)
    item = {
        'is_playable': True,
        'play_action': 'play_claro',
        'live': True,
        # With a prefix, because other services also number their channels
        'id': f"claro_{channel['id']}",
        'label': f'[B]{name}[/B]' if in_plan else kodi.lang(35485, name),
        'group': api.NAME,
        'meta': {
            'title': name,
            'tvshowtitle': name,
            'plot': plot,
            'studio': api.NAME,
            'genres': [channel['genre']] if channel['genre'] else [],
            'mpaa': 'L' if current.get('rating') == FREE_RATING else current.get('rating') or '',
            'mediatype': 'episode',
        },
        'art': {
            'icon': logo,
            'thumb': _image(current, THUMB_SIZE) or logo,
            'landscape': _image(current, THUMB_SIZE),
            'clearlogo': channel['logo'],
            'fanart': _image(current, FANART_SIZE) or kodi.fanart_default(),
        },
    }
    programs = [(entry['start'], entry['end'], entry['title'], entry['plot']) for entry in channel['programs']]
    return streams.apply_schedule(item, programs)


def get_live_channels():
    """The channels of the add-on's list; raises when the service refuses it."""
    return [_build_item(channel) for channel in _get_channels(kodi.setting_bool(ONLY_PLAN_SETTING, True))]


def get_tv_channels(hours):
    """The channels of the TV mode, always only those of the plan, with the guide."""
    return [_build_item(channel) for channel in _get_guide(hours)]


def play_channel(channel_id, title=''):
    from resources.lib.claro import player
    player.play_live(channel_id, title)
