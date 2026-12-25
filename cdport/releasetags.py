"""The tags of a MusicBrainz release for a rip that has none.

A disc ripped while MusicBrainz did not answer carries only cyanrip's
placeholders ("Unknown disc (ABCD)", "Unknown track"). Once its release is
found, this gives the files the tags and names cyanrip would have given them.
Writing is the tag editor's (tageditor.save): checked first, names put back
on failure.

No UI. A release whose discs do not fit the files is `NoFit`.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import musicbrainz, tageditor
from .i18n import tr, trn


class NoFit(Exception):
    """No disc of the release has the album's tracks."""


def _numbers(album: dict) -> dict[str, int]:
    """File -> track number, from tageditor.read_album."""
    numbers = {}
    for track in album["tracks"]:
        match = re.match(r"\d+", track["track"])
        if not match:
            raise NoFit(tr("{file} has no track number, so its title can't be told.", file=track["file"]))
        numbers[track["file"]] = int(match.group(0))
    if not numbers or len(set(numbers.values())) != len(numbers):
        raise NoFit(tr("The files can't be matched to tracks by their numbers."))
    return numbers


def _tracks(medium: dict) -> dict[int, dict]:
    """Track number -> track; a track hidden before the first is number 0."""
    tracks = {t.get("position"): t for t in medium.get("tracks") or []}
    if medium.get("pregap"):
        tracks[0] = medium["pregap"]
    return tracks


def discs(folder: Path, release: dict, disc_id: str = "") -> list[dict]:
    """The release's media the album may be: the one with its disc ID, else
    those with as many tracks, else its only one if that has enough. Raises
    NoFit when there is none."""
    numbers = set(_numbers(tageditor.read_album(folder)).values())
    media = release.get("media") or []
    fitting = [m for m in media if numbers <= set(_tracks(m))]
    count = len(numbers - {0})
    found = ([m for m in fitting if disc_id and any(d.get("id") == disc_id for d in m.get("discs") or [])]
             or [m for m in fitting if len(m.get("tracks") or []) == count]
             or (fitting if len(media) == 1 else []))
    if not found:
        raise NoFit(trn("None of the release's discs fits the album with its {n} track.",
                        "None of the release's discs fits the album with its {n} tracks.", count))
    return found


def apply(folder: Path, release: dict, medium: dict, comment_in_name: bool = True) -> Path:
    """Write the tags and rename what follows them; the folder, which may
    have a new name. *comment_in_name*: the folder is named by cdport's
    scheme, which has the release's disambiguation after the album. Raises
    NoFit, tageditor.TagEditError or audiotags.TagError."""
    album = tageditor.read_album(folder)
    numbers = _numbers(album)
    tracks = _tracks(medium)
    artist = musicbrainz.credit(release)
    several = len(release.get("media") or []) > 1
    disc = str(medium.get("position") or 1)
    label = (release.get("label-info") or [{}])[0]
    shared = {
        "MUSICBRAINZ_ALBUMID": release["id"],
        "TOTALDISCS": str(len(release.get("media") or [])),
        "RELEASECOMMENT": release.get("disambiguation"),
        "BARCODE": release.get("barcode"),
        "PACKAGING": release.get("packaging"),
        "COUNTRY": release.get("country"),
        "RELEASESTATUS": release.get("status"),
        "CATALOGNUMBER": label.get("catalog-number"),
        "LABEL": (label.get("label") or {}).get("name"),
        "DISCNAME": medium.get("title"),
        "FORMAT": medium.get("format"),
    }
    names = tageditor.ReleaseNames(disc if several else "",
                                   (release.get("disambiguation") or "") if comment_in_name else "")
    album.update(album=release.get("title") or "", albumArtist=artist, albumArtists=[],
                 date=release.get("date") or album["date"])
    for entry in album["tracks"]:
        track = tracks[numbers[entry["file"]]]
        recording = track.get("recording") or {}
        entry.update(title=track.get("title") or recording.get("title") or "",
                     artist=musicbrainz.credit(track) or musicbrainz.credit(recording) or artist,
                     artists=[], disc=disc)
        names.tags[entry["file"]] = {key: value or "" for key, value in shared.items()}
        names.tags[entry["file"]]["MUSICBRAINZ_TRACKID"] = recording.get("id") or ""
    return Path(tageditor.save(folder, album, names)["folder"])
