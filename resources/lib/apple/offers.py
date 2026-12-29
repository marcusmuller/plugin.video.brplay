"""What the account bought or rented in the Apple store, as the catalogue describes it."""

import calendar
import time

# The address of the licenses of what comes from the store; the subscription brings its own in each title
LICENSE_URL = 'https://play.itunes.apple.com/WebObjects/MZPlay.woa/wa/fpsRequest'
OWNED_KINDS = ('redownload', 'purchased')
DATE_FORMAT = '%Y-%m-%dT%H:%M:%S'


def _read_date(text):
    try:
        return calendar.timegm(time.strptime((text or '')[:19], DATE_FORMAT))
    except ValueError:
        return None


def rental_end(offer):
    """When the rental expires, in seconds, or None: there is a period to start watching and another to finish."""
    ends = [
        start + offer[length] / 1000
        for date, length in (
            ('purchasedTimestamp', 'rentalDurationInMilliseconds'),
            ('startedWatchingTimestamp', 'playbackDurationInMilliseconds'),
        )
        for start in [_read_date(offer.get(date))]
        if start and offer.get(length)
    ]
    return min(ends, default=None)


def is_expired(offer):
    return bool(offer.get('rentalId')) and (rental_end(offer) or float('inf')) <= time.time()


def get_owned(offers):
    """The offers that are already of the account; what was bought comes before what was rented, and HD before SD."""
    owned = [
        offer for offer in offers or []
        if (offer.get('kind') in OWNED_KINDS or offer.get('rentalId')) and not is_expired(offer)
    ]
    return sorted(owned, key=lambda offer: (bool(offer.get('rentalId')), offer.get('variant') != 'HD'))


def to_owned_copy(copy):
    """The copy of the store with the addresses to play it, or None when the account does not have it."""
    if not copy.get('isItunes') or not copy.get('isEntitledToPlay') or copy.get('contentType') == 'Extra':
        return None
    offers = get_owned((copy.get('itunesMediaApiData') or {}).get('personalizedOffers'))
    offer = next((offer for offer in offers if offer.get('hlsUrl')), None)
    store_id = (copy.get('videoAssetId') or copy.get('externalId') or '').partition('_')[0]
    if not offer or not store_id:
        return None
    assets = {
        'hlsUrl': offer['hlsUrl'],
        'fpsKeyServerUrl': LICENSE_URL,
        'fpsKeyServerQueryParameters': {'adamId': store_id, 'svcId': copy.get('serviceId')},
    }
    return {**copy, 'assets': assets, 'rental': offer if offer.get('rentalId') else None}
