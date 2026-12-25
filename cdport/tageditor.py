"""The page's tag editor: read and write an album's tags, and rename what follows them.

FLAC, as cdport rips, and MP3, Ogg Vorbis, Opus and M4A (`audiotags` keeps
the formats apart; an album may mix them). Several artists follow Picard:
ARTIST holds the credit as one line ("A feat. B"), ARTISTS the single names,
and the same for ALBUMARTIST and ALBUMARTISTS. cyanrip writes the credit only.

A changed title renames its file, and a changed album the folder, but only
where cyanrip built the name: "{track} - {title}" (with "{disc}." on
multi-disc albums) and "{album}..." with cyanrip's default ("unicode")
replacements for characters a file name cannot hold. Anything else keeps
its name; the editor says so. The .cue sheet names the track files, so its
FILE lines follow; the rip log is never changed, its checksum would fail.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
from pathlib import Path

from . import audiotags, cover as cover_module, tags
from .i18n import mark, tr
from .rip import unique_path

# cyanrip's default sanitation (src/naming.c, crip_char_replacement, with
# CRIP_SANITIZE_UNICODE from cyanrip_main.c): look-alikes, and straight
# double quotes as alternating curly ones.
_CYANRIP_REPLACEMENTS = {"<": "‹", ">": "›", ":": "∶", "|": "│", "?": "？", "*": "∗", "/": "∕", "\\": "⧹"}
_TRACK_PREFIX = re.compile(r"^(?:\d+\.)?\d+ - ")
_CUE_FILE = re.compile(r'^(\s*FILE ")(.*)(".*)$')
_ALBUM_FIELDS = ("album", "albumArtist", "albumArtists", "date", "genre")
NAME_MAX = 255  # bytes in a file name, on Linux file systems


class TagEditError(Exception):
    """An edit that cannot be saved: nothing was written."""


@dataclasses.dataclass
class ReleaseNames:
    """For a save that gives a rip without tags those of its release
    (releasetags): what cyanrip would have put into the names, and the tags
    the editor has no fields for."""
    disc: str = ""     # the disc's number, when the release has several
    comment: str = ""  # the release's disambiguation, in the folder's name
    tags: dict[str, dict[str, str]] = dataclasses.field(default_factory=dict)  # file -> Vorbis name -> value


def cyanrip_name(text: str) -> str:
    """*text* as cyanrip puts it into a file or folder name."""
    out, quote = [], 0
    for char in text:
        if char == '"':
            out.append("“" if quote == 0 else "”")
            quote ^= 1
        else:
            out.append(_CYANRIP_REPLACEMENTS.get(char, char))
    return "".join(out)


def credit_from(names: list[str]) -> str:
    """A credit line for names without join phrases: "A", "A & B", "A, B & C"."""
    names = [n for n in names if n]
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + " & " + names[-1]


def _editable(folder: Path) -> list[Path]:
    return audiotags.editable(tags.audio_files(folder))


def _open(path: Path) -> audiotags.TagFile:
    try:
        return audiotags.open_file(path)
    except audiotags.TagError as exc:
        raise TagEditError(str(exc)) from exc


def _values(audio: audiotags.TagFile, key: str) -> list[str]:
    return [v.strip() for v in audio.get(key) if v.strip()]


def _first(audio: audiotags.TagFile, key: str) -> str:
    values = _values(audio, key)
    return values[0] if values else ""


def _picture(audio: audiotags.TagFile) -> bytes:
    """The embedded front cover, else the first picture; b"" without one."""
    chosen = audiotags.front_cover(audio.pictures())
    return chosen.data if chosen else b""


def _track(path: Path, audio: audiotags.TagFile) -> dict:
    artist = _values(audio, "artist")
    picture = _picture(audio)
    # One ARTIST is a credit; several (some taggers write it so) are names.
    return {
        "file": path.name,
        "format": audio.kind,
        "title": _first(audio, "title"),
        "artist": artist[0] if len(artist) == 1 else credit_from(artist),
        "artists": _values(audio, "artists") or (artist if len(artist) > 1 else []),
        "track": _first(audio, "tracknumber"),
        "disc": _first(audio, "discnumber"),
        "cover": hashlib.sha1(picture).hexdigest()[:12] if picture else "",
        "hasLyrics": audio.has_lyrics(),
        "other": audio.other(),
    }


def _album(audio: audiotags.TagFile) -> dict:
    album_artist = _values(audio, "albumartist")
    return {
        "album": _first(audio, "album"),
        "albumArtist": album_artist[0] if len(album_artist) == 1 else credit_from(album_artist),
        "albumArtists": _values(audio, "albumartists") or (album_artist if len(album_artist) > 1 else []),
        "date": _first(audio, "date"),
        "genre": _first(audio, "genre"),
    }


def read_album(folder: Path) -> dict:
    """The album's tags for the editor: album fields from the first track
    (*differing* names those the tracks do not agree on), and each track."""
    files = tags.audio_files(folder)
    editable = audiotags.editable(files)
    audios = [_open(f) for f in editable]
    albums = [_album(a) for a in audios]
    first = albums[0] if albums else {k: ([] if k == "albumArtists" else "") for k in _ALBUM_FIELDS}
    tracks = [_track(f, a) for f, a in zip(editable, audios)]
    # A tag every track has with the same value is the album's (shown once);
    # the rest stay with their tracks.
    shared = {}
    if len(tracks) > 1:  # with one track, nothing says a tag is the album's
        for key, values in tracks[0]["other"].items():
            if all(t["other"].get(key) == values for t in tracks):
                shared[key] = values
    for t in tracks:
        t["other"] = {k: v for k, v in t["other"].items() if k not in shared}
    covers = {t["cover"] for t in tracks}
    return {
        "folder": str(folder),
        "folderName": folder.name,
        **first,
        "differing": [k for k in _ALBUM_FIELDS if any(a[k] != first[k] for a in albums)],
        "other": shared,
        # One cover in every track is the album's.
        "cover": covers.pop() if len(covers) == 1 else "",
        "tracks": tracks,
        "formats": sorted({t["format"] for t in tracks}),
        "others": len(files) - len(editable),
    }


def cover(folder: Path, name: str) -> tuple[bytes, str]:
    """The embedded cover of track *name* and its type, for the editor."""
    path = next((f for f in _editable(folder) if f.name == name), None)
    if path is None:
        raise TagEditError(tr("No such track in the album."))
    data = _picture(_open(path))
    try:
        return data, cover_module.image_type(data)[0]
    except cover_module.CoverError as exc:
        raise TagEditError(tr("The track has no cover the page can show.")) from exc


COVER_FILES = ("cover.jpg", "cover.png", "folder.jpg", "folder.png")


def album_cover(folder: Path) -> tuple[bytes, str]:
    """A picture of the album for the page (the start's albums, the album
    bar): the first track's embedded cover, else a cover file next to it.
    Only JPEG and PNG. Raises TagEditError when there is none."""
    for path in _editable(folder)[:1]:
        data = _picture(_open(path))
        try:
            return data, cover_module.image_type(data)[0]
        except cover_module.CoverError:
            pass  # none embedded, or not one the page shows: try the files
    for name in COVER_FILES:
        try:
            data = (folder / name).read_bytes()
        except OSError:
            continue
        try:
            return data, cover_module.image_type(data)[0]
        except cover_module.CoverError:
            continue
    raise TagEditError(tr("The album has no cover the page can show."))


# --- checking and planning an edit -----------------------------------------------
# What the page's fields are called in its error messages.
_WHAT = mark({"album": "The album", "albumArtist": "The album artist", "albumArtists": "The album artists",
              "date": "The date", "genre": "The genre", "title": "A title", "artist": "An artist",
              "artists": "The artists", "track": "A track number", "disc": "A disc number"})
def _text(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise TagEditError(tr("{what} must be text.", what=tr(what)))
    return value.strip()


def _names(value: object, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise TagEditError(tr("{what} must be a list of names.", what=tr(what)))
    return [v.strip() for v in value if v.strip()]


def _others(value: object, known: dict[str, list[str]], where: str) -> dict[str, list[str]]:
    """Edited values of tags the file has; no new names, so a typo cannot
    add a stray tag. An empty list removes the tag."""
    if value is None:
        return dict(known)
    if not isinstance(value, dict):
        raise TagEditError(tr("The tags of {where} must be name: values.", where=where))
    clean = {}
    for key, values in value.items():
        if key not in known:
            raise TagEditError(tr("{where} has no tag {tag}; only the file's tags can be changed here.",
                                  where=where, tag=key))
        clean[key] = _names(values, tr("{tag} of {where}", tag=key, where=where))
    return {**known, **clean}


def _checked(folder: Path, edit: dict) -> tuple[dict, dict]:
    """The current tags and the edit, cleaned; raises for an edit that does
    not fit the folder or lacks what lyrembed searches with."""
    current = read_album(folder)
    if not isinstance(edit, dict) or not isinstance(edit.get("tracks"), list):
        raise TagEditError(tr("The edit has no tracks."))
    clean = {
        "album": _text(edit.get("album", ""), _WHAT["album"]),
        "albumArtist": _text(edit.get("albumArtist", ""), _WHAT["albumArtist"]),
        "albumArtists": _names(edit.get("albumArtists", []), _WHAT["albumArtists"]),
        "date": _text(edit.get("date", ""), _WHAT["date"]),
        "genre": _text(edit.get("genre", ""), _WHAT["genre"]),
        "other": _others(edit.get("other"), current["other"], tr("the album")),
        "tracks": [],
    }
    known = {t["file"] for t in current["tracks"]}
    given = {}
    for track in edit["tracks"]:
        if not isinstance(track, dict) or track.get("file") not in known:
            raise TagEditError(tr("The edit names a file that is not in the album (anymore); reload the editor."))
        old = next(t for t in current["tracks"] if t["file"] == track["file"])
        given[track["file"]] = {
            "file": track["file"],
            "title": _text(track.get("title", ""), _WHAT["title"]),
            "artist": _text(track.get("artist", ""), _WHAT["artist"]),
            "artists": _names(track.get("artists", []), _WHAT["artists"]),
            "track": _text(track.get("track", old["track"]), _WHAT["track"]),
            "disc": _text(track.get("disc", old["disc"]), _WHAT["disc"]),
            "other": _others(track.get("other"), old["other"], track["file"]),
        }
    if set(given) != known:
        raise TagEditError(tr("The edit does not cover every track; reload the editor."))
    for t in current["tracks"]:
        edited = given[t["file"]]
        if not edited["title"] or not edited["artist"]:
            number = t["track"] or t["file"]
            raise TagEditError(tr("Track {number} needs a title and an artist: lyrembed searches with both.",
                                  number=number))
        clean["tracks"].append(edited)
    if not clean["album"]:
        raise TagEditError(tr("The album needs a name."))
    _fits_formats(current, clean)
    return current, clean


def _fits_formats(current: dict, clean: dict) -> None:
    """Raise for a value a track's format cannot hold, among those a save
    would write: one an MP3 would drop, or an M4A refuse halfway through."""
    date_written = clean["date"] != current["date"] or "date" in current["differing"]
    for old, new in zip(current["tracks"], clean["tracks"]):
        writes = [("tracknumber", new["track"]) if new["track"] != old["track"] else None,
                  ("discnumber", new["disc"]) if new["disc"] != old["disc"] else None,
                  ("date", clean["date"]) if date_written else None]
        for others, known in ((clean["other"], current["other"]), (new["other"], old["other"])):
            writes += [(key, v) for key, values in others.items() if values != known.get(key) for v in values]
        for key, value in filter(None, writes):
            problem = audiotags.value_problem(old["format"], key, value)
            if problem:
                raise TagEditError(f"{old['file']}: {problem}")


def _renames(folder: Path, current: dict, edit: dict,
             release: ReleaseNames | None = None) -> tuple[list[dict], str | None]:
    """What a save would rename: each track file whose title changed, and the
    folder for a changed album. A release puts its disc number and comment
    into every name, also where the title was right already. A name cyanrip
    did not build stays."""
    disc = f"{release.disc}." if release and release.disc else ""
    comment = f" ({cyanrip_name(release.comment)})" if release and release.comment else ""
    files = []
    for old, new in zip(current["tracks"], edit["tracks"]):
        entry = {"file": old["file"], "newFile": None, "kept": ""}
        if new["title"] != old["title"] or disc:
            match = _TRACK_PREFIX.match(old["file"])
            suffix = Path(old["file"]).suffix
            if match and old["file"] == match.group(0) + cyanrip_name(old["title"]) + suffix:
                number = match.group(0).split(".", 1)[-1] if disc else match.group(0)
                entry["newFile"] = disc + number + cyanrip_name(new["title"]) + suffix
            elif new["title"] != old["title"]:
                entry["kept"] = tr("its name was not made from the title by cyanrip")
        files.append(entry)
    folder_name = None
    if (edit["album"] != current["album"] or comment) and current["album"]:
        prefix = cyanrip_name(current["album"])
        if folder.name.startswith(prefix):
            rest = folder.name[len(prefix):]
            folder_name = cyanrip_name(edit["album"]) + ("" if rest.startswith(comment) else comment) + rest
    return files, folder_name


def _too_long(names: list[str]) -> None:
    """Raise for a new name the file system cannot hold (255 bytes on
    Linux), before anything is written."""
    for name in names:
        if len(os.fsencode(name)) > NAME_MAX:
            raise TagEditError(tr("“{name}…” is too long for a file name; shorten the title or album.", name=name[:40]))


def _new_names(files: list[dict], folder_name: str | None) -> list[str]:
    return [f["newFile"] for f in files if f["newFile"]] + ([folder_name] if folder_name else [])


def _sidecars(folder: Path, old_album: str, new_album: str, disc: str = "") -> list[tuple[Path, Path]]:
    """The .cue and .log files that follow a renamed album: cyanrip names
    them "{album}" and "{album} CD{disc}" (-L, -M)."""
    old_prefix, new_prefix = cyanrip_name(old_album), cyanrip_name(new_album) + (f" CD{disc}" if disc else "")
    if disc and any(side.stem.startswith(new_prefix) for side in folder.iterdir()):
        return []  # named after the disc already
    return [(side, folder / (new_prefix + side.name[len(old_prefix):]))
            for side in sorted(folder.iterdir())
            if side.suffix.lower() in (".cue", ".log") and side.stem.startswith(old_prefix)]


def _same(a: Path, b: Path) -> bool:
    """Whether two names are one file: on a case-insensitive file system
    (exFAT, NTFS, SMB, Windows) "opening" and "Opening" are."""
    try:
        return a.samefile(b)
    except OSError:
        return False


def plan(folder: Path, edit: dict) -> dict:
    """The renames a save would make, for the editor to show while typing.
    An edit that cannot be saved yet still gets a plan, with its problem."""
    try:
        current, clean = _checked(folder, edit)
    except TagEditError as exc:
        return {"problem": str(exc), "files": [], "folderName": None}
    files, folder_name = _renames(folder, current, clean)
    try:
        _too_long(_new_names(files, folder_name))
    except TagEditError as exc:
        return {"problem": str(exc), "files": files, "folderName": folder_name}
    return {"problem": "", "files": files, "folderName": folder_name}


# --- saving ------------------------------------------------------------------------
def save(folder: Path, edit: dict, release: ReleaseNames | None = None) -> dict:
    """Rename what follows the tags, then write the tags.

    Every rename and file is checked before anything changes, so an edit is
    saved whole or not at all. A rename or write that fails anyway puts the
    names back; only a write that fails partway leaves earlier tracks written
    (the error names the file).

    *release*: the edit is a release's tags, not the page's. The folder then
    gets a free name instead of refusing one that is taken, as a rip does."""
    current, clean = _checked(folder, edit)
    files, folder_name = _renames(folder, current, clean, release)
    targets = [f["newFile"] for f in files if f["newFile"] and f["newFile"] != f["file"]]
    if len(set(targets)) != len(targets):
        raise TagEditError(tr("Two tracks would get the same file name; give them different titles."))
    staying = {f["file"] for f in files if not (f["newFile"] and f["newFile"] != f["file"])}
    moving = {f["file"] for f in files} - staying
    for name in targets:
        # A target may be a track that moves away itself (also by a change of
        # case only), never one that stays or another file.
        target = folder / name
        if name in staying or (target.exists() and not any(_same(target, folder / m) for m in moving)):
            raise TagEditError(tr("A file named “{name}” is already there.", name=name))
    new_folder = folder.parent / folder_name if folder_name and folder_name != folder.name else folder
    if release and new_folder != folder and not _same(new_folder, folder):
        new_folder = unique_path(new_folder)
        folder_name = new_folder.name
    if new_folder != folder and new_folder.exists() and not _same(new_folder, folder):
        raise TagEditError(tr("A folder named “{name}” is already there; choose another album name.",
                              name=new_folder.name))
    sidecars = _sidecars(folder, current["album"], clean["album"], release.disc if release else "") \
        if new_folder != folder or (release and release.disc) else []
    _too_long(_new_names(files, folder_name) + [target.name for _, target in sidecars])

    for path in _editable(folder):
        if not os.access(path, os.W_OK):
            raise TagEditError(tr("{file} cannot be written.", file=path.name))

    # The names first: a rename that follows the tags cannot be tried again,
    # as the next save finds the title unchanged. Through temporary names:
    # two tracks that swap titles would otherwise overwrite each other's file.
    moving = [e for e in files if e["newFile"] and e["newFile"] != e["file"]]
    done: list[tuple[Path, Path]] = []
    renamed: list[list[str]] = []
    folder_renamed: list[list[str]] = []
    try:
        for i, entry in enumerate(moving):
            _move(folder / entry["file"], folder / f".cdport-rename-{i}{Path(entry['file']).suffix}", done)
        for i, entry in enumerate(moving):
            _move(folder / f".cdport-rename-{i}{Path(entry['file']).suffix}", folder / entry["newFile"], done)
    except OSError as exc:
        raise TagEditError(tr("Renaming the files failed ({reason}); nothing was saved.", reason=exc) + _undo(done)) from exc
    renamed = [[entry["file"], entry["newFile"]] for entry in moving]
    try:
        if renamed:
            _follow_in_cue_sheets(folder, dict(renamed))
        if new_folder != folder or sidecars:
            try:
                for side, target in sidecars:
                    if target.exists() and not _same(target, side):
                        continue  # never over another file
                    _rename(side, target, done)
                    folder_renamed.append([side.name, target.name])
                if new_folder != folder:
                    _rename(folder, new_folder, done)
            except OSError as exc:
                raise TagEditError(tr("Renaming the folder failed ({reason}); nothing was saved.", reason=exc)) from exc
        album_changed = {k: clean[k] != current[k] or k in current["differing"] for k in _ALBUM_FIELDS}
        changed = 0
        for entry, old, new in zip(files, current["tracks"], clean["tracks"]):
            audio = _open(new_folder / (entry["newFile"] or entry["file"]))
            touched = False
            if new["title"] != old["title"]:
                audio.set("title", [new["title"]])
                touched = True
            if new["artist"] != old["artist"] or new["artists"] != old["artists"]:
                audio.set("artist", [new["artist"]])
                audio.set("artists", new["artists"])
                touched = True
            if album_changed["album"]:
                audio.set("album", [clean["album"]])
                touched = True
            if album_changed["albumArtist"] or album_changed["albumArtists"]:
                audio.set("albumartist", [clean["albumArtist"]] if clean["albumArtist"] else [])
                audio.set("albumartists", clean["albumArtists"])
                touched = True
            for field, key in (("date", "date"), ("genre", "genre")):
                if album_changed[field]:
                    audio.set(key, [clean[field]] if clean[field] else [])
                    touched = True
            for field, key in (("track", "tracknumber"), ("disc", "discnumber")):
                if new[field] != old[field]:
                    audio.set(key, [new[field]] if new[field] else [])
                    touched = True
            # The album's shared tags go to every track, a track's own to it alone.
            try:
                for key, values in clean["other"].items():
                    if values != current["other"].get(key):
                        audio.set_other(key, values)
                        touched = True
                for key, values in new["other"].items():
                    if values != old["other"].get(key):
                        audio.set_other(key, values)
                        touched = True
                for key, value in (release.tags.get(entry["file"], {}) if release else {}).items():
                    audio.add(key, value)
                    touched = True
            except audiotags.TagError as exc:
                raise TagEditError(str(exc)) from exc
            if touched:
                try:
                    audio.save()
                except audiotags.TagError as exc:  # named as before the save, as its renames go back
                    raise TagEditError(tr("Could not write {file}: {reason}", file=entry["file"],
                                          reason=exc.__cause__ or exc)) from exc
                changed += 1

    except TagEditError as exc:
        # A write can fail partway; tracks already written keep their tags.
        raise TagEditError(f"{exc}{_put_back(folder, done, renamed)}") from exc
    return {
        "folder": str(new_folder),
        "changed": changed,
        "renamed": renamed + folder_renamed,
        "folderRenamed": new_folder != folder,
        "kept": [f["file"] for f in files if f["kept"]],
    }


def _move(source: Path, target: Path, done: list[tuple[Path, Path]]) -> None:
    source.rename(target)
    done.append((source, target))


def _rename(source: Path, target: Path, done: list[tuple[Path, Path]]) -> None:
    """A rename that also works when only the case changes: some
    case-insensitive file systems ignore that, so it goes through a
    temporary name, short so that a name near the limit still fits."""
    if _same(source, target):
        temporary = source.with_name(f".cdport-rename-{len(done)}")
        _move(source, temporary, done)
        source = temporary
    _move(source, target, done)


def _undo(done: list[tuple[Path, Path]]) -> str:
    """Put renamed files back, newest first; what stayed under the new name,
    for the error message, or ""."""
    stuck = []
    for source, target in reversed(done):
        try:
            target.rename(source)
        except OSError:
            stuck.append(target.name)
    return " " + tr("These could not be renamed back: {files}.", files=", ".join(stuck)) if stuck else ""


def _put_back(folder: Path, done: list[tuple[Path, Path]], renamed: list[list[str]]) -> str:
    """Undo a save's renames and what the cue sheets say about them; what
    could not be undone, for the error message, or "". """
    stuck = _undo(done)
    if not renamed:
        return stuck
    try:
        _follow_in_cue_sheets(folder, {new: old for old, new in renamed})
    except TagEditError as exc:
        return f"{stuck} {exc}"
    return stuck


def _follow_in_cue_sheets(folder: Path, renamed: dict[str, str]) -> None:
    """Point the cue sheets' FILE lines at the renamed track files."""
    for sheet in folder.glob("*.cue"):
        try:
            text = sheet.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # not one cyanrip wrote; better unchanged than garbled
        lines = []
        for line in text.splitlines(keepends=True):
            match = _CUE_FILE.match(line.rstrip("\r\n"))
            if match and match.group(2) in renamed:
                ending = line[len(line.rstrip("\r\n")):]
                line = match.group(1) + renamed[match.group(2)] + match.group(3) + ending
            lines.append(line)
        try:
            sheet.write_text("".join(lines), encoding="utf-8")
        except OSError as exc:
            raise TagEditError(tr("{file} could not be updated ({reason}); nothing was saved.", file=sheet.name,
                                  reason=exc)) from exc
