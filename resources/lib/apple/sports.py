"""Sports in Apple TV: what is on air, the match schedule, the previous matches and the teams."""

from resources.lib.apple import api, progress, vod
from resources.lib.core import kodi

# The channel of the league included in the subscription
CHANNEL = '/uts/v3/canvases/channels/tvs.sbd.7000'
ON_AIR = '/uts/v3/mcp/apple-tv-live-sports'
UPCOMING = '/uts/v3/mcp/apple-tv-upcoming-sports'
SECONDS = 900
MIN_TITLES = 2
KIND = 'sporting-events'


def _read_shelf(path):
    """Sports of every league; the sections also open without it."""
    try:
        return (api.request(path).get('shelf') or {}).get('items') or []
    except api.SignInNeeded:
        raise
    except Exception as exc:
        kodi.log(f'{api.NAME}: {path} unavailable: {type(exc).__name__}: {exc}')
        return []


def _read_sections():
    return vod.read_sections(CHANNEL, (*vod.TITLES, 'SportingEvent', 'Team'), MIN_TITLES, keep=True)


def get_root():
    events = {entry['id']: entry for path in (ON_AIR, UPCOMING) for entry in _read_shelf(path)}
    sections = vod.cached('sports', (), SECONDS, _read_sections)
    return [
        *vod.to_items(events.values()),
        *(vod.folder('apple_section', entry['title'], id=entry['id'], title=entry['title']) for entry in sections),
    ]


def get_team(team_id):
    data = vod.cached('team', (team_id,), SECONDS, lambda: api.request(f'/uts/v3/canvases/teams/{team_id}'))
    events = {
        entry['id']: entry for shelf in vod.shelves(data) for entry in shelf.get('items') or []
        if entry.get('type') == 'SportingEvent'
    }
    return vod.to_items(events.values())


def _is_playable(copy):
    return bool(copy.get('isEntitledToPlay') and (copy.get('assets') or {}).get('hlsUrl'))


def find_copy(event_id, copy_id):
    """Return (event, copy); an event has several: each language, the full replay and the summaries."""
    data = api.request(f'/uts/v3/{KIND}/{event_id}')
    copies = list((data.get('playables') or {}).values())
    return data.get('content') or {}, next(
        (copy for copy in copies if copy.get('contentId') == copy_id and _is_playable(copy)), None
    )


def get_languages(copy):
    entries = [copy.get('primaryLocale') or {}, *(copy.get('locales') or [])]
    return list(dict.fromkeys(entry['locale'] for entry in entries if entry.get('locale')))


def to_playable(event, copy, entry=None):
    """List item of one copy of an event."""
    is_live = copy.get('airingType') == 'Live'
    name = event.get('shortTitle') or event.get('title') or event['id']
    language = (copy.get('primaryLocale') or {}).get('displayName')
    kind = kodi.lang(35503) if is_live else copy.get('title') or ''
    label = ' - '.join(part for part in (name, kind, language) if part)
    item = vod.to_playable(
        {**event, 'id': copy['contentId'], 'type': 'SportingEvent', 'title': label, 'duration': copy.get('duration'),
         'description': vod.describe_event(event)},
        None if is_live else copy.get('playEvent'), entry=entry,
    )
    item['play_params'] = {'kind': KIND, 'event': event['id']}
    return item


def get_event(event_id):
    data = api.request(f'/uts/v3/{KIND}/{event_id}')
    event, entries = {**(data.get('content') or {}), 'id': event_id}, progress.read()
    copies = {
        copy['contentId']: copy for copy in (data.get('playables') or {}).values()
        if copy.get('contentId') and _is_playable(copy)
    }
    # The full match first, then the summaries
    ordered = sorted(copies.values(), key=lambda copy: -(copy.get('duration') or 0))
    return [to_playable(event, copy, entries.get(copy['contentId'])) for copy in ordered]
