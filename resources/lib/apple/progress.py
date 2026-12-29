"""Where each title stopped in this Kodi.

The service only accepts the position from its own players, which sign the request; so what is watched here
is kept here and shown together with what the account has.
"""

import threading
import time

from resources.lib.core import choice_file

FILE = 'apple_progress.json'
PLAYING_FILE = 'apple_playing.json'
MAX_ENTRIES = 60
# Less than this was only a look; past this part only the credits are left
MIN_SECONDS = 30
DONE_PART = 0.95
_LOCK = threading.Lock()


def read():
    return choice_file.read(FILE)


def clear():
    choice_file.write(FILE, {})
    choice_file.write(PLAYING_FILE, {})


def set_playing(key, item):
    """Tell the service, which runs apart, what is about to play."""
    choice_file.write(PLAYING_FILE, {'key': key, 'item': item})


def get_playing(address):
    playing = choice_file.read(PLAYING_FILE)
    return playing.get('item') if playing.get('key') and f"&k={playing['key']}" in address else None


def save(item, position, total, ended=False):
    if not total or (position < MIN_SECONDS and not ended):
        return
    entry = {
        'position': int(position),
        'total': int(total),
        'when': int(time.time() * 1000),
        'done': ended or position >= total * DONE_PART,
        'item': item,
    }
    with _LOCK:
        entries = {**read(), item['id']: entry}
        newest = sorted(entries, key=lambda name: entries[name]['when'], reverse=True)[:MAX_ENTRIES]
        choice_file.write(FILE, {name: entries[name] for name in newest})


def merge(event, entry):
    """Return (position, total, done) of a title: the latest between the account's event and this Kodi's entry."""
    event = event or {}
    if entry and entry['when'] >= (event.get('occurredAt') or 0):
        return (0 if entry['done'] else entry['position']), entry['total'], entry['done']
    done = bool(event.get('isDone'))
    position = 0 if done else int(event.get('contentPlayCursorInSeconds') or 0)
    return position, int(event.get('contentMediaLengthInSeconds') or 0), done
