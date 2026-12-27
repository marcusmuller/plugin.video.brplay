"""Free ad-supported (FAST) channels for Brazil, from resources/fast_channels.json."""

import json
import os

from resources.lib.core import kodi, streams
from resources.lib.core.text import sort_key

CHANNELS_FILE = os.path.join('resources', 'fast_channels.json')
STUDIO = 'FAST'
# Group in the file and its name (string id), in the order of the menu
GROUPS = {
    'news': 35474,
    'sports': 35475,
    'movies': 35476,
    'series': 35477,
    'shows': 35478,
    'home': 35479,
    'kids': 35480,
    'music': 35481,
    'nature': 35482,
}


def _load():
    with open(os.path.join(kodi.ADDON_PATH, CHANNELS_FILE), encoding='utf-8') as file:
        return json.load(file)


def get_groups():
    """Folders of the menu: every channel, then one per group."""
    channels = _load()
    folders = [('', kodi.lang(35216), len(channels))]
    folders += [(key, kodi.lang(label), sum(ch['group'] == key for ch in channels)) for key, label in GROUPS.items()]
    return [
        {
            'action': 'fast_channels',
            'params': {'id': key, 'title': name},
            'label': f'{name} ({count})',
            'art': {'thumb': kodi.media('live.png'), 'fanart': kodi.fanart_default()},
        }
        for key, name, count in folders
    ]


def get_live_channels(group=''):
    """Channels of one group, or all of them, in alphabetical order."""
    channels = [
        {**channel, 'plot': kodi.lang(GROUPS[channel['group']])}
        for channel in sorted(_load(), key=lambda entry: sort_key(entry['name']))
        if not group or channel['group'] == group
    ]
    return streams.build_channel_items(channels, 'play_fast', STUDIO)


def play_channel(channel_id, title=''):
    streams.play_hls_channel(_load(), channel_id, STUDIO, title=title)
