"""Finding the MusicBrainz release for a disc cyanrip got none for.

A disc ID that is not attached to a release makes cyanrip's lookup fail,
even when the album is on MusicBrainz. cyanrip takes the tags from a release
given by ID (-R) all the same, so the user only has to find the release.
A disc ripped while MusicBrainz was down is looked up later, from the disc ID
and table of contents cyanrip named (Disc).
Requests go through cover.http_get, which keeps MusicBrainz's rate limit.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass

from . import cover
from .i18n import tr, trn

_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


@dataclass
class Release:
    id: str
    label: str                # "Title - Artist (2025, KR) · CD 6 tracks"
    track_counts: list[int]   # per medium, to compare with the disc

    @property
    def page(self) -> str:
        return release_page(self.id)


@dataclass
class Disc:
    """A disc without the disc, from cyanrip's link to add it to MusicBrainz:
    ".../cdtoc/attach?toc=1+6+<lead-out>+<offsets>&tracks=6&id=<disc ID>"."""
    id: str = ""
    toc: str = ""

    @classmethod
    def from_link(cls, link: str) -> Disc:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
        return cls(query.get("id", [""])[0], query.get("toc", [""])[0].replace(" ", "+"))

    @property
    def tracks(self) -> tuple[int, int] | None:
        """First and last track number."""
        numbers = self.toc.split("+")
        return (int(numbers[0]), int(numbers[1])) if len(numbers) > 3 and all(map(str.isdigit, numbers)) else None


def disc_releases(disc: Disc) -> tuple[list[Release], bool]:
    """The releases with this disc, as cyanrip finds them for one in the
    drive, and True. When MusicBrainz does not have the disc ID, those whose
    tracks are about as long, best first, and False: only suggestions."""
    if not disc.id:
        return [], False
    url = (f"{cover.MB_URL}/discid/{urllib.parse.quote(disc.id)}?inc=artist-credits&cdstubs=no&fmt=json"
           + (f"&toc={disc.toc}" if disc.tracks else ""))
    try:
        data = _json(url)
    except cover.NotFound:
        return [], False
    # Only the answer for a disc ID it has carries one.
    return [_release(r) for r in data.get("releases") or []], "id" in data


def fetch_release(release_id: str) -> dict:
    """The release with all that tags are made of (releasetags)."""
    return _json(f"{cover.MB_URL}/release/{release_id}?inc=recordings+artist-credits+labels+discids&fmt=json")


def _json(url: str) -> dict:
    try:
        data = json.loads(cover.http_get(url))
        if not isinstance(data, dict):
            raise ValueError(type(data).__name__)
    except ValueError as exc:
        raise cover.CoverError(tr("unexpected answer from MusicBrainz: {reason}", reason=exc)) from exc
    return data


def credit(entity: dict) -> str:
    """The artist credit of a release, track or recording as one line."""
    return "".join(c.get("name", "") + c.get("joinphrase", "") for c in entity.get("artist-credit") or [])


def release_page(release_id: str) -> str:
    return f"{cover.MB_SITE}/release/{release_id}"


def parse_release(text: str) -> str:
    """What cyanrip's -R takes, from the user's answer: a list number as it
    is, or the release ID, also out of a pasted MusicBrainz link. "" if neither."""
    text = text.strip()
    if text.isdigit():
        return text
    match = _MBID.search(text)
    return match.group(0).lower() if match else ""


def search_releases(album: str, artist: str = "", limit: int = 10) -> list[Release]:
    """Releases matching the album title (and artist), best first.

    As in cover.search_albums, the search is repeated without a trailing
    edition note like "(Deluxe)" when the full title finds nothing.
    """
    found = _search(album, artist, limit)
    shorter = cover._EDITION_SUFFIX.sub("", album)
    if not found and shorter and shorter != album:
        found = _search(shorter, artist, limit)
    return found


def _search(album: str, artist: str, limit: int) -> list[Release]:
    query = f"release:{cover._phrase(album)}" + (f" AND artist:{cover._phrase(artist)}" if artist else "")
    url = f"{cover.MB_URL}/release/?query={urllib.parse.quote(query)}&limit={limit}&fmt=json"
    return [_release(r) for r in _json(url).get("releases", [])]


def _release(data: dict) -> Release:
    details = ", ".join(filter(None, (data.get("date", "")[:4], data.get("country", ""),
                                      data.get("disambiguation", ""))))
    media = data.get("media", [])
    counts = [m.get("track-count", 0) for m in media]
    formats = " + ".join(f"{m.get('format') or '?'} {_tracks(m.get('track-count'))}" for m in media)
    label = f"{data.get('title', '?')} - {credit(data) or '?'}" + (f" ({details})" if details else "")
    return Release(data["id"], label + (f" · {formats}" if formats else ""), counts)


def _tracks(count: int | None) -> str:
    return tr("? tracks") if count is None else trn("{n} track", "{n} tracks", count)
