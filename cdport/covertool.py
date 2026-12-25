"""Embed missing cover art: step of cdport, and the cdport-cover command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import audiotags, config, cover, tags, ui
from .config import __version__, expand
from .i18n import tr, trn


def offer(folder: Path, release_id: str = "") -> None:
    """Embed a cover in the album's tracks, or change the one they have.

    Tracks without a picture get an offer right away. When all have one, the
    user may keep it (the default) or change it. Covers come from the Cover
    Art Archive (by the release ID in the tags or given, else by searching
    MusicBrainz for the album) or from a file the user names.
    """
    files = tags.audio_files(folder)
    taggable = audiotags.editable(files)
    if not taggable:
        ui.dim(tr("No FLAC, MP3, Ogg, Opus or M4A tracks; only those get covers."))
        return
    try:
        without = cover.missing(files)
        first = tags.read_tags(files[0])
        present = cover.current(taggable) if not without else ""
    except Exception as exc:  # mutagen missing, or one of its many errors for a broken file
        ui.warn(tr("Cover check skipped: {reason}", reason=exc))
        return
    replace = not without
    if replace:
        shown = _show_preview(taggable)
        try:
            answer = ui.choose(tr("Cover ({kind} in every track)", kind=present), [
                ("k", tr("keep it")),
                ("c", tr("change it (replaces the embedded front cover and cover.jpg/.png)")),
            ], default="k", info={"images": {"k": {"file": shown}} if shown else {}})
        finally:
            if shown:
                shown.unlink(missing_ok=True)
        if answer == "k":
            return
    else:
        ui.warn(trn("No front cover is embedded in {n} track.", "No front cover is embedded in {n} tracks.",
                    len(without)))
    release = release_id or first.get("musicbrainz_albumid", "")
    found = _lookup(release, first)
    failed = False  # the last try: Enter then goes on instead of failing again
    while True:
        unanswered = found is None  # as opposed to: there is no cover
        found = found or []
        options = [(str(i), f"{c.description}\n      {c.page}") for i, c in enumerate(found, 1)]
        if unanswered:
            options.append(("a", tr("look for covers again")))
        options += [("f", tr("a picture file of your own (JPEG or PNG)")),
                    ("s", tr("keep the current cover") if replace else tr("go on without a cover"))]
        covers = {str(i): {"url": c.url} for i, c in enumerate(found, 1)}
        answer = ui.choose(tr("Cover"), options, default="1" if found and not failed else "s", info={"images": covers})
        if answer == "s":
            return
        if answer == "a":
            found = _lookup(release, first)
            continue
        try:
            if answer == "f":
                path = ui.ask_path(tr("Picture file (empty to go back)"))
                if not path:
                    continue
                data = expand(path).read_bytes()
            else:
                data = cover.http_get(found[int(answer) - 1].url)
            changed = cover.embed(files, data, replace=replace)
            saved = cover.save_file(folder, data, replace=replace)
        except (cover.CoverError, audiotags.TagError, OSError) as exc:
            ui.error(tr("Cover not embedded: {reason}", reason=exc))
            failed = True
            continue
        if replace:
            text = trn("Cover changed in {n} track.", "Cover changed in {n} tracks.", changed)
        else:
            text = trn("Cover embedded in {n} track.", "Cover embedded in {n} tracks.", changed)
        if saved:
            text += " " + tr("Also saved as {file}.", file=saved.name)
        ui.success(text, topic="cover")
        return


def _show_preview(files: list[Path]) -> Path | None:
    """A link to the embedded cover, like the one each downloadable cover
    gets; returns the preview file, to delete once the question is answered."""
    try:
        path = cover.preview(files)
    except (OSError, audiotags.TagError) as exc:
        ui.warn(tr("Cannot show the current cover: {reason}", reason=exc))
        return None
    if path and ui.in_terminal():  # a page shows the picture itself; it cannot open file:// links
        ui.info(tr("Current cover: {link}", link=path.as_uri()))
    return path


def _lookup(release_id: str, first_tags: dict[str, str]) -> list[cover.Candidate] | None:
    """Covers for the release, or for the album the user picks from a search;
    None when MusicBrainz or the archive could not be asked."""
    try:
        if release_id:
            return cover.candidates(release_id)
        album = first_tags.get("album", "")
        artist = first_tags.get("albumartist") or first_tags.get("artist", "")
        if not album or tags.is_placeholder(album):
            ui.dim(tr("The tracks have neither a MusicBrainz release ID nor an album tag to search for."))
            return []
        ui.dim(tr("No MusicBrainz release ID in the tags; searching for “{album}” by {artist} …", album=album,
                  artist=artist) if artist
               else tr("No MusicBrainz release ID in the tags; searching for “{album}” …", album=album))
        albums = cover.search_albums(album, artist)
        if not albums:
            ui.dim(tr("MusicBrainz found no such album."))
            return []
        options = [(str(i), f"{label}\n      {cover.group_page(group)}")
                   for i, (group, label) in enumerate(albums, 1)] + [("n", tr("none of these"))]
        covers = {str(i): {"url": cover.group_thumbnail(group)} for i, (group, _) in enumerate(albums, 1)}
        answer = ui.choose(tr("Which album is it"), options, default="1", info={"images": covers})
        if answer == "n":
            return []
        return cover.group_candidates(albums[int(answer) - 1][0])
    except cover.CoverError as exc:
        ui.warn(tr("Cannot ask MusicBrainz or the Cover Art Archive: {reason}", reason=exc))
        return None


def album_folders(paths: list[Path], recursive: bool) -> list[Path]:
    """The given folders, or with recursive every folder below them that holds audio files."""
    found: list[Path] = []
    for path in paths:
        candidates = [path] + (sorted(p for p in path.rglob("*") if p.is_dir()) if recursive else [])
        for folder in candidates:
            if folder not in found and tags.audio_files(folder):
                found.append(folder)
    return found


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cdport-cover",
        description="Embed cover art in albums (FLAC, MP3, Ogg, Opus, M4A), from the Cover Art Archive or a picture "
                    "file. Albums with a cover can keep it or change it.",
    )
    parser.add_argument("folders", nargs="+", type=Path, metavar="FOLDER", help="album folder(s)")
    parser.add_argument("-r", "--recursive", action="store_true",
                        help="also every album folder below the given ones")
    parser.add_argument("--release", metavar="MBID",
                        help="MusicBrainz release ID to take the cover from (one album only)")
    parser.add_argument("--version", action="version", version=f"cdport-cover {__version__}")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto",
                        help="colour handling (default: auto)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config.choose_language()
    ui.setup_color(args.color)
    paths = [config.expand(p) for p in args.folders]
    missing = [p for p in paths if not p.is_dir()]
    if missing:
        parser.error("not a folder: " + ", ".join(str(p) for p in missing))
    folders = album_folders(paths, args.recursive)
    if not folders:
        ui.error(tr("No audio files found.") if args.recursive
                 else tr("No audio files found; add -r to look in subfolders."))
        return 2
    if args.release and len(folders) > 1:
        parser.error("--release applies to one album, but there are several folders")
    try:
        for folder in folders:
            ui.gap()
            ui.info(ui.style(ui.tilde(folder), "bold"))
            offer(folder, args.release or "")
    except KeyboardInterrupt:
        print()
        ui.warn(tr("Stopped."))
        return 130
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
