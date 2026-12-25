"""The interactive run: tools, disc, rip, tags, lyrics, finish."""

from __future__ import annotations

import re
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (audiotags, config, container, cover, covertool, disc, install, isrc, library, lyrembed_server, lyrics,
               musicbrainz, proc, releasetags, rip, selfupdate, state, tageditor, tags, tools, ui)
from .config import expand
from .i18n import mark, tr, trn
from .state import AlbumState

POLL_SECONDS = 2


class Quit(Exception):
    """The user chose to stop; carries the exit code."""

    def __init__(self, code: int = 0) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Options:
    """This run's choices from the command line; empty means "use the config"."""
    folder: Path | None = None
    device: str = ""
    lyrics: str = ""
    editor: str = ""
    install_cyanrip: bool = False
    rip_mode: str = ""  # "fast" or "secure"; empty: config cyanrip.mode
    step: str = ""  # with folder: begin with this step ("cover", "tags", "lyrics", "finish")
    edit_tags: bool = False  # with folder: only edit its tags, then end (no state file, no tools step)
    # A newer cdport: "start" (config check_for_updates: at every start,
    # without waiting), "now" (--update: waits for GitHub's answer) or "never"
    # (switched off, or started by another program's page).
    self_update: str = "never"


@dataclass
class Session:
    cfg: dict[str, Any]
    options: Options
    work_dir: Path | None    # None until set: asked on first use
    library_dir: Path | None
    config_path: Path
    cyanrip: str | None = None
    cyanrip_version: str | None = None  # None when cyanrip -h says nothing readable
    lyrembed: str | None = None
    lyrembed_problem: str = ""  # found, but does not start
    # lyrembed on a server (config lyrembed.server): the lyrics step asks it,
    # after the album has moved into the library, which is all it sees.
    lyrembed_server: lyrembed_server.Server | None = None
    page_url: str = ""  # cdport's own page, when it runs on one (web.serve)
    album: AlbumState | None = None  # the album being worked on, for the Ctrl+C message
    # The newest album of any run that got through its steps, so the page's
    # "cdport finished" line names it: a stopped one is not finished, and
    # lyrembed would announce its folder in the rip folder as imported.
    last_album: AlbumState | None = None
    update_check: UpdateCheck | None = None  # GitHub asked in the background since the start
    update_offered: str | None = None  # the newer cdport offered in step 0
    failed: bool = False
    logs: list[Path] = field(default_factory=list)  # rip logs moved out of the library
    one_time_offset: bool = False  # cfg's offset is "0 for this rip only", not saved

    def forget_one_time_offset(self) -> None:
        """After that rip, the next disc asks for the offset again."""
        if self.one_time_offset:
            self.cfg["cyanrip"]["offset"] = None
            self.one_time_offset = False


def new_session(cfg: dict[str, Any], options: Options, config_path: Path | None = None) -> Session:
    return Session(cfg, options,
                   expand(cfg["work_dir"]) if cfg["work_dir"] else None,
                   expand(cfg["library_dir"]) if cfg["library_dir"] else None,
                   config_path or config.default_config_path())


def run(session: Session) -> int:
    """The whole program after argument parsing; returns the exit code.

    A run begins at the start (a disc to rip, an unfinished album, any album
    folder, or only an album's tags) and comes back there after each album,
    until the user quits. Within an album the steps follow in order, but a
    front end may jump to any of them (ui.Jump), and the order goes on from
    there."""
    if session.options.edit_tags:
        return edit_tags_run(session)
    if session.options.self_update != "never":
        session.update_check = UpdateCheck()
    ask_missing_folders(session)
    check_tools(session)

    folder, first = session.options.folder, session.options.step or None
    returning = False
    while True:
        offer_staging_cleanup(session)
        session.album = None
        session.logs = []
        session.forget_one_time_offset()
        ui.navigation()
        if folder:
            album = open_folder(folder)
            folder = None  # the folder from the command line is for the first run only
        else:
            album = start(session, returning)
            first = None
        if album is None:
            break
        returning = True
        session.album = album
        try:
            continue_album(session, album, first)
        except ui.Jump:  # back to the start: the album stays as it is
            if album.next_step() is not None and album.path.exists():
                ui.info(tr("{album} keeps its finished steps; continue it from the start any time.",
                           album=album.folder.name))
            continue
        if album.next_step() is None:
            session.last_album = album
        summary(session, album)
    late_self_update(session)
    return 1 if session.failed else 0


def edit_tags_run(session: Session) -> int:
    """cdport FOLDER --edit-tags: the tag editor on one album, nothing else
    (Jewelcase's "Edit Tags", over D-Bus). No tools step, no update offer,
    and no state file: the album may be one in the library."""
    folder = session.options.folder
    if folder is None:
        ui.error(tr("--edit-tags needs an album folder."))
        return 2
    album = edit_tags_only(session, folder)
    if album is None:
        return 1
    # The folder follows a changed album name; the "finished" line names it.
    session.last_album = album
    return 0


# Suggestions for the first-run question; nothing is used without asking.
WORK_DIR_SUGGESTION = "~/Temp"


def ask_missing_folders(session: Session) -> None:
    """Ask for the music library when the config has none, and save the
    answer, so this happens only on first use. The rip folder is asked
    only when a disc is ripped (ask_rip_folder): a run that only opens
    albums or edits tags never needs it."""
    if session.library_dir is None:
        ask_folders(session, [("library_dir", tr("Music library (your rips are moved here at the end)"),
                               config.music_dir_suggestion())])


def ask_rip_folder(session: Session) -> None:
    """Ask where rips land when the config does not say, before the first rip."""
    if session.work_dir is None:
        ask_folders(session, [("work_dir", tr("Rip folder (rips land here first, until they are moved "
                                              "into the library)"), WORK_DIR_SUGGESTION)])


def ask_folders(session: Session, questions: list[tuple[str, str, str]]) -> None:
    """Ask for folders and save the answers in the config. The library must
    exist: cdport never creates it (library.move_album), so a mistyped path
    or a NAS that is not mounted shows here rather than at the end of a rip.
    The rip folder is created when needed."""
    ui.gap()
    ui.info(tr("cdport needs to know where to put albums. The answer is saved in {file}; change it there later.",
               file=ui.tilde(session.config_path)))
    ui.dim(tr("Edit the suggestion or press Enter to accept it."))
    answers = {}
    for key, prompt, suggestion in questions:
        while True:
            answer = ui.ask_path(prompt, suggestion)
            if not answer:
                ui.warn(tr("A folder is needed."))
                continue
            path = expand(answer)
            if path.exists() and not path.is_dir():
                ui.warn(tr("{path} is a file, not a folder.", path=ui.tilde(path)))
                continue
            if key == "library_dir" and not path.is_dir():
                ui.warn(tr("{path} does not exist; cdport does not create the library. "
                           "Create or mount it first, or name another folder.", path=ui.tilde(path)))
                suggestion = answer
                continue
            break
        if not path.exists():
            ui.dim(tr("{path} does not exist yet; it is created when needed.", path=ui.tilde(path)))
        answers[key] = ui.tilde(path)
        session.cfg[key] = answers[key]
        setattr(session, key, path)
    try:
        config.remember(session.config_path, answers)
        ui.success(tr("Saved in {file}.", file=ui.tilde(session.config_path)))
    except (OSError, ValueError) as exc:
        ui.warn(tr("Used for this run, but saving failed: {reason}", reason=exc))


# --- 0. Tools ----------------------------------------------------------------
# Notes under a checklist line start where its text does.
INDENT = " " * (4 + ui.LABEL_WIDTH)


def check_tools(session: Session) -> None:
    ui.step(0, tr("Tools"))
    cfg = session.cfg
    session.cyanrip = tools.find_cyanrip(cfg)
    session.lyrembed = tools.find_lyrembed(cfg)

    if session.cyanrip and (problem := tools.start_problem([session.cyanrip, install.VERSION_OPTION])):
        ui.check("cyanrip", tr("{path} does not start: {reason}", path=ui.tilde(session.cyanrip), reason=problem),
                 False)
        session.cyanrip = None
    if session.cyanrip:
        installed = install.installed_version(session.cyanrip)
        session.cyanrip_version = installed.version if installed else None
        version = f" ({installed.version})" if installed else ""
        ui.check("cyanrip", f"{ui.tilde(session.cyanrip)}{version}", True)
        if installed and not session.options.install_cyanrip:
            offer_cyanrip_update(session, installed)
    else:
        ui.check("cyanrip", tr("not found: only albums ripped earlier can be continued"), False)
    if session.options.install_cyanrip or not session.cyanrip:
        offer_cyanrip_install(session)

    editor_key = session.options.editor or cfg["editor"]
    if editor_key == "skip":
        ui.check(tr("editor"), tr("skipped (config)"), None)
    else:
        editor = tools.editor_or_fallback(cfg, editor_key)
        name = cfg["editors"].get(editor_key, {}).get("name", editor_key)
        if editor and editor.key == editor_key:
            ui.check(tr("editor"), editor.name, True)
        elif editor:
            ui.check(tr("editor"), tr("{editor} ({wanted} not found)", editor=editor.name, wanted=name), True)
        else:
            ui.check(tr("editor"), tr("{editor} not found", editor=name), False)

    if session.lyrembed and (problem := tools.start_problem([session.lyrembed, "--version"])):
        if not cfg["lyrembed"]["server"]:
            ui.check("lyrembed", tr("{path} does not start: {reason}", path=ui.tilde(session.lyrembed),
                                    reason=problem), False)
        session.lyrembed, session.lyrembed_problem = None, problem
    if cfg["lyrembed"]["server"]:
        check_lyrembed_server(session)
    elif session.lyrembed:
        ui.check("lyrembed", ui.tilde(session.lyrembed), True)
    elif not session.lyrembed_problem:
        ui.check("lyrembed", tr("not found: the lyrics step is disabled"), False,
                 tr("To install: {command}", command=tools.lyrembed_install_hint()))
    offer_self_update(session)
    ui.gap()
    ui.field(tr("Rips"), ui.tilde(session.work_dir) if session.work_dir else tr("- (asked at the first rip)"))
    ui.field(tr("Library"), ui.tilde(session.library_dir) if session.library_dir else "-")


def check_lyrembed_server(session: Session) -> None:
    """lyrembed on a server: asked now, so a wrong address or key shows at
    the start; the lyrics step asks again whatever this says."""
    cfg = session.cfg["lyrembed"]
    server = session.lyrembed_server = lyrembed_server.Server(cfg["server"], cfg["server_key"])
    here = (tr("Here: {path}, for albums it cannot see.", path=ui.tilde(session.lyrembed))
            if session.lyrembed else "")
    try:
        info = server.info()
    except lyrembed_server.ServerError as exc:
        ui.check("lyrembed", str(exc), False,
                 tr("The lyrics step tries again; check lyrembed.server and lyrembed.server_key.") + "\n" + here)
        return
    ui.check("lyrembed", tr("on {server} ({version})", server=server.address, version=info.get("version", "?")), True,
             tr("Lyrics after the move into the library, which it sees as {folder}.", folder=info["musicFolder"])
             + "\n" + here)


class Restart(Exception):
    """A newer cdport is installed: start it in this process's place.
    *address*: "PORT:TOKEN" of the page it takes over (cli.RESTART_ENV)."""

    def __init__(self, argv: list[str], address: str = "") -> None:
        super().__init__(argv)
        self.argv = argv
        self.address = address


def self_update_state() -> Path:
    return install.cache_dir() / "self-update.json"


# How long --update waits for GitHub in step 0, and a run at its end for a
# check that hasn't answered yet; a normal start never waits.
UPDATE_TIMEOUT_S = 30
LATE_UPDATE_WAIT_S = 3


class UpdateCheck:
    """GitHub asked for the newest cdport in a thread, from the start on, so
    nothing waits for it; the answer is remembered for the next start."""

    def __init__(self) -> None:
        self.found: str | None = None
        self.error: str | None = None
        self.thread = threading.Thread(target=self._ask, name="cdport-update-check", daemon=True)
        self.thread.start()

    def _ask(self) -> None:
        try:
            self.found = selfupdate.latest()
        except selfupdate.UpdateError as exc:
            self.error = str(exc)
            return
        selfupdate.remember(self_update_state(), self.found)  # a failure: only next time's offer is missing

    def answered(self, timeout: float = 0) -> bool:
        self.thread.join(timeout)
        return not self.thread.is_alive()


def offer_self_update(session: Session) -> None:
    """A newer cdport, as picktag does it: the release tags on GitHub, asked
    at every start in the background; step 0 offers what an earlier check found
    (or this one, if it has answered already) and doesn't wait. --update waits
    for the answer. pipx updates it and cdport starts again, on the page at
    the same address. Only here and at the end of a run, where nothing runs
    yet: pipx replaces files a running rip still imports from."""
    mode = session.options.self_update
    if mode == "never":
        return
    check = session.update_check = session.update_check or UpdateCheck()
    if mode == "now":
        if not check.answered(UPDATE_TIMEOUT_S):
            check.error = tr("GitHub didn't answer")
        if check.error is not None:
            ui.check("cdport", tr("{version}; could not look for a newer one: {reason}", version=config.__version__,
                                     reason=check.error), False)
            return
        found = check.found
    else:
        answered = check.answered()
        found = check.found if answered and check.found else selfupdate.known(self_update_state())
        if found is None or not selfupdate.newer(found):
            # Always a line, so a start shows that it looked (asked by the
            # maintainer, 2026-11-08: nothing at all read as a check that
            # didn't run). It doesn't wait: a late answer comes at the end.
            if not answered:
                ui.check("cdport", tr("{version}; still asking GitHub for a newer one", version=config.__version__), None)
            elif check.error is not None:
                ui.check("cdport", tr("{version}; could not look for a newer one: {reason}", version=config.__version__,
                                     reason=check.error), False)
            else:
                ui.check("cdport", tr("{version}, the newest version", version=config.__version__), True)
            return
    if found is None or not selfupdate.newer(found):
        ui.check("cdport", tr("{version}, the newest version", version=config.__version__), True)
        return
    session.update_offered = found
    how = selfupdate.how_installed(found)
    ui.check("cdport", tr("{new} is available (this is {version})", new=found, version=config.__version__), False,
             tr("What's new: {link}", link=f"{selfupdate.RELEASES}/tag/{found}"))
    if _update_now(found, how):
        ui.success(tr("cdport {version} is installed; starting it again.", version=found))
        raise Restart([arg for arg in selfupdate.restart_argv() if arg != "--update"])


def _update_now(found: str, how: selfupdate.Install) -> bool:
    """Offer the update and run it, where it can run; True once installed.
    Otherwise says what to do instead."""
    if how.argv is None or not (ui.in_terminal() or ui.supports("self_update")):
        ui.dim(INDENT + tr("To update: {command}", command=how.command))
        if how.argv is not None:
            ui.dim(INDENT + tr("Run it in a terminal, then start cdport again."))
        return False
    if not ui.confirm(tr("Update cdport to {version} now?", version=found), default=True):
        return False
    ui.tool_start("pipx", how.command)
    code = proc.run_shown(how.argv)
    ui.tool_end("pipx", code)
    if code != 0:
        ui.error(tr("The update did not work (exit code {code}); cdport stays at {version}. To try again: {command}",
                    code=code, version=config.__version__, command=how.command))
        return False
    return True


def late_self_update(session: Session) -> None:
    """A newer cdport the background check found after step 0: offered at
    the end of the run. No restart: the same arguments would begin a run
    nobody asked for, so the next start uses it."""
    check = session.update_check
    if session.options.self_update != "start" or check is None or not check.answered(LATE_UPDATE_WAIT_S):
        return
    if check.found and selfupdate.newer(check.found) and check.found != session.update_offered:
        ui.gap()
        ui.info(tr("cdport {new} is available (this is {version}). What's new: {link}", new=check.found,
                   version=config.__version__, link=f"{selfupdate.RELEASES}/tag/{check.found}"))
        if _update_now(check.found, selfupdate.how_installed(check.found)):
            ui.success(tr("cdport {version} is installed; the next start uses it.", version=check.found))


def offer_cyanrip_install(session: Session) -> None:
    """Install cyanrip when it is missing, or (re)build it on request. On the
    page as in the terminal: a page leaves only the package manager's
    commands, which ask for a password, to a terminal (install.run_package_manager)."""
    route = install.choose_route(channel=session.cfg["cyanrip"]["channel"])
    if route.kind == "elsewhere":
        ui.info(f"{INDENT}{route.description}")
        return
    if not session.options.install_cyanrip:
        ui.dim(INDENT + tr("To install: {command}", command=install.route_hint(route)))
        if route.kind == "download" or not ui.confirm(tr("Install cyanrip now?"), default=True):
            return
    ui.gap()
    found = install.install_cyanrip(session.cfg, session.config_path)
    if found:
        session.cyanrip = found
    elif not session.cyanrip:
        ui.warn(tr("Continuing without cyanrip."))


def offer_cyanrip_update(session: Session, installed: install.Installed) -> None:
    """Compare the installed cyanrip with GitHub and the configured channel."""
    assert session.cyanrip
    try:
        remote = install.remote_info()
    except install.UpdateCheckError as exc:
        ui.dim(INDENT + tr("Update check skipped: {reason}", reason=exc))
        return
    offer = install.update_offer(session.cfg["cyanrip"]["channel"], installed, remote,
                                 install.is_self_built(session.cyanrip))
    if offer is None or not install.should_show(offer):
        return
    ui.info(f"{INDENT}{ui.style(offer.message, 'yellow')}")
    if not offer.can_build:
        ui.dim(INDENT + tr("Your package manager updates it once the distribution packages the new version."))
        return
    if not ui.confirm(tr("Build the new cyanrip now?"), default=True):
        return
    ui.gap()
    found = install.build_from_source(session.cfg, session.config_path, tools.read_os_release())
    if found:
        session.cyanrip = found


def offer_staging_cleanup(session: Session) -> None:
    """Interrupted rips leave a staging folder behind; deleting it needs a yes."""
    if session.work_dir is None:
        return
    for staging in state.leftover_staging(session.work_dir):
        busy = rip.in_use(staging)
        if busy:
            ui.dim(tr("A rip is running in another cdport ({folder}); leaving it alone.", folder=staging.name))
            continue
        if busy is None:  # pragma: no cover - Windows
            ui.dim(tr("Found {folder}; cannot tell whether a rip still uses it, so it stays.", folder=staging.name))
            continue
        files = [p for p in staging.rglob("*") if p.is_file()]
        if not files and rip.remove_empty_dirs(staging):
            ui.dim(tr("Removed the empty folder of an earlier rip: {folder}", folder=staging.name))
            continue
        ui.gap()
        ui.warn(trn("An interrupted rip left {n} file in {folder}", "An interrupted rip left {n} files in {folder}",
                    len(files), folder=staging))
        for f in files[:5]:
            ui.dim(f"  {f.relative_to(staging)}")
        if len(files) > 5:
            ui.dim("  " + tr("… and {count} more", count=len(files) - 5))
        if ui.confirm(tr("Delete this folder?"), default=False):
            shutil.rmtree(staging)
            rip.lock_path(staging).unlink(missing_ok=True)
            ui.success(tr("Deleted."))


# Where the user may jump to (ui.Jump): back to the start from a disc, and
# also to each of an album's steps while one is worked on.
START = "start"
ALBUM_TARGETS = (START, "cover", "tags", "lyrics", "finish")
# The steps of an album (state.STEPS, and the cover) as people read them.
STEP_NAMES = mark({"rip": "Rip", "release": "Release", "cover": "Cover", "tags": "Tags", "lyrics": "Lyrics", "finish": "Finish"})


def step_name(step: str | None) -> str:
    return tr(STEP_NAMES[step]) if step in STEP_NAMES else str(step)


def start(session: Session, returning: bool = False) -> AlbumState | None:
    """The start of a run, and where it comes back after each album: rip a
    disc, continue an unfinished album, open any album folder, or only edit
    an album's tags. None: quit.

    The default follows what is there: a disc in the drive is ripped; else
    the first unfinished album; else, after an album, quitting.
    """
    while True:
        ui.step(None, tr("Start"), key="start")
        ui.navigation()
        unfinished = state.unfinished_albums(session.work_dir) if session.work_dir else []
        drive = ready_drive(session) if session.cyanrip else None
        options = []
        if session.cyanrip:
            options.append(("d", tr("rip the disc in {drive}", drive=drive.device) if drive
                            else tr("rip a disc (cdport waits for one)")))
        else:
            ui.dim(tr("cyanrip is missing, so ripping is off; step 0 above says how to install it."))
        images = {}
        for i, album in enumerate(unfinished, 1):
            options.append((str(i), tr("continue {album}", album=album.folder.name) + "\n      "
                            + tr("next: {step}", step=step_name(
                                "release" if release_wanted(album) else album.next_step()))))
            images[str(i)] = {"album": str(album.folder)}
        options += [("o", tr("open an album folder, to continue with its open steps")),
                    ("t", tr("edit the tags of an album folder")),
                    ("q", tr("quit"))]
        if drive:
            default = "d"
        elif returning:
            default = "q"
        else:
            default = "1" if unfinished else "d" if session.cyanrip else "o"
        answer = ui.choose(tr("What next"), options, default=default, info={"images": images})
        if answer == "q":
            return None
        if answer.isdigit():
            return unfinished[int(answer) - 1]
        if answer == "d":
            try:
                album = disc_and_rip(session)
            except ui.Jump:  # back to the start
                continue
            if album is not None:
                return album
            continue
        folder = ask_folder()
        if folder is None:
            continue
        if answer == "o":
            album = open_folder(folder)
            if album is not None:
                return album
            continue
        try:
            edit_tags_only(session, folder, back=True)
        except ui.Jump:
            continue


def ready_drive(session: Session) -> disc.Drive | None:
    """A free drive with an audio CD, the start's default; None when there
    is none, or detection is not available here."""
    wanted = _wanted_device(session)
    drives = disc.find_drives() or []
    return next((d for d in drives if d.has_audio and (not wanted or d.device == wanted)
                 and not disc.busy(d.device)), None)


def open_folder(folder: Path, transient: bool = False) -> AlbumState | None:
    """An album ripped earlier: continue with tags, lyrics and finish.
    *transient*: only looked at (its tags edited), so no state file is written."""
    folder = expand(folder).resolve()
    if not folder.is_dir():
        ui.error(tr("Not a folder: {folder}", folder=folder))
        return None
    if not tags.audio_files(folder):
        ui.error(tr("No audio files in {folder}", folder=folder))
        return None
    try:
        album = state.load(folder)
    except ValueError as exc:
        ui.error(str(exc))
        return None
    album.transient = transient
    album.save()
    return album


def ask_folder() -> Path | None:
    """An album folder (one with audio files) the user names; None to go back."""
    while True:
        answer = ui.ask_path(tr("Album folder (empty to go back)"), folders=True)
        if not answer:
            return None
        folder = expand(answer)
        if not folder.is_dir():
            ui.error(tr("Not a folder: {folder}", folder=folder))
        elif not tags.audio_files(folder):
            ui.error(tr("No audio files in {folder}", folder=folder))
        else:
            return folder.resolve()


def edit_tags_only(session: Session, folder: Path, back: bool = False) -> AlbumState | None:
    """Edit an album's tags (and its cover), nothing else; None when the
    folder is no album. No state file is written or changed. *back*: the
    start is a jump target (from the start's "t")."""
    album = open_folder(folder, transient=True)
    if album is None:
        return None
    while True:
        ui.navigation(album.folder, {}, now="tags", targets=(START, "cover") if back else ("cover",))
        try:
            tags_step(session, album, direct=True)
            return album
        except ui.Jump as jump:
            if jump.target != "cover":
                raise
            ui.step(None, tr("Cover"), key="cover")
            offer_cover(album.folder)


# --- 1. Disc -----------------------------------------------------------------
def disc_and_rip(session: Session) -> AlbumState | None:
    """Find a disc and rip it; None: back to the start."""
    ui.step(1, tr("Disc"))
    if not session.cyanrip:
        ui.warn(tr("cyanrip is missing, so only an album ripped earlier can be continued."))
        return None
    ask_rip_folder(session)  # before the start is a jump target: a folder question offers none
    ui.navigation(targets=(START,))

    while True:
        found = find_disc(session)
        if found is None:
            return None
        try:
            with disc.hold(found):
                album = preview_and_rip(session, found)
        except disc.DriveBusy as exc:  # taken between the check and here
            ui.warn(f"{exc}.")
            continue
        if album is not None:
            return album


def _wanted_device(session: Session) -> str:
    return session.options.device or session.cfg["cyanrip"]["device"]


def find_disc(session: Session) -> str | None:
    """Wait for an audio CD; returns its device ("" = cyanrip's default
    drive), or None to go back to the start."""
    while True:
        drives = disc.find_drives()
        wanted = _wanted_device(session)
        if drives is None:
            ui.info(tr("Disc detection is not available on this platform yet."))
            answer = ui.choose(tr("What now"), [("r", tr("rip from {drive}", drive=wanted) if wanted
                                                  else tr("rip from the default drive")),
                                                ("b", tr("back to the start (an album ripped earlier)")),
                                                ("q", tr("quit"))], default="r")
            if answer == "r":
                return wanted
        else:
            if wanted:
                drives = [d for d in drives if d.device == wanted]
            taken = {d.device: why for d in drives if (why := disc.busy(d.device))}
            for why in taken.values():
                ui.warn(tr("{reason}; leaving it alone.", reason=why))
            drives = [d for d in drives if d.device not in taken]
            audio = [d for d in drives if d.has_audio]
            if len(audio) == 1:
                ui.success(audio[0].describe())
                return audio[0].device
            if len(audio) > 1:
                options = [(str(i), d.describe()) for i, d in enumerate(audio, 1)]
                return audio[int(ui.choose(tr("Drive"), options, default="1")) - 1].device
            if not drives and not taken:
                ui.warn(tr("Drive {drive} not found.", drive=wanted) if wanted else tr("No optical drive found."))
            for d in drives:
                ui.info(d.describe())
            answer = ui.choose(tr("No free drive with an audio CD") if taken else tr("No audio CD"), [
                ("c", tr("check again")),
                ("w", tr("wait for a disc or a free drive (Ctrl+C to stop waiting)") if ui.in_terminal()
                 else tr("wait for a disc or a free drive")),
                ("b", tr("back to the start (an album ripped earlier)")),
                ("q", tr("quit"))], default="c")
            if answer == "w":
                device = wait_for_disc(wanted)
                if device is not None:
                    return device
                continue
            if answer == "c":
                continue
        if answer == "q":
            raise Quit(0)
        return None


def wait_for_disc(wanted: str) -> str | None:
    ui.dim(tr("Waiting for an audio CD ..."))
    try:
        while True:
            drives = disc.find_drives() or []
            for d in drives:
                if d.has_audio and (not wanted or d.device == wanted) and not disc.busy(d.device):
                    ui.success(d.describe())
                    return d.device
            ui.pause(POLL_SECONDS)
    except KeyboardInterrupt:
        if ui.in_terminal():  # the cursor is still after ^C
            print()
        return None


# --- 2. Rip ------------------------------------------------------------------
def describe_rip_settings(cfg: dict[str, Any], mode: str) -> str:
    opts = cfg["cyanrip"]
    parts = [tr(MODE_LABELS[mode]),
             tr("deemphasis on (changes the audio of preemphasised discs)") if opts["deemphasis"]
             else tr("deemphasis off (bit-exact)"),
             tr("ReplayGain tags on") if opts["replaygain"] else tr("ReplayGain tags off"),
             tr("eject on") if opts["eject"] else tr("eject off")]
    if opts["offset"] is not None:
        parts.append(tr("offset {offset}", offset=opts["offset"]))
    return ", ".join(parts)


def preview_and_rip(session: Session, device: str) -> AlbumState | None:
    """Show the MusicBrainz match, let the user correct it, then rip.

    For a disc MusicBrainz does not know, the user can search for the release
    (cyanrip takes its tags by ID), type the tags in, or rip without any.
    A failed rip is reported with cyanrip's reason and offered again; None
    means back to disc detection.
    """
    assert session.cyanrip
    release = ""
    no_mb = False
    typed: rip.ManualTags | None = None
    mode = session.options.rip_mode or session.cfg["cyanrip"]["mode"]
    shown: rip.Preview | None = None
    refresh = False
    # What the first preview learned about the disc itself: a preview with
    # -N (no MusicBrainz) prints no submission link, which holds the tracks.
    disc_tracks: tuple[int, int] | None = None
    submission_url = ""
    no_cover = False  # after a rip that failed only because of cyanrip's cover download
    # MusicBrainz did not answer: the disc is ripped without it, and disc_link
    # goes into the album's state, to find the release once it does.
    offline = False
    disc_link = ""
    again = False  # rip without asking: the answer after such a rip
    while True:
        if shown is None or refresh:  # the first time, and after another release or tags
            refresh = False
            ui.tool_start("cyanrip", tr("disc info and MusicBrainz match"))
            shown = rip.preview(session.cyanrip, session.cfg, device=device, release=release,
                                no_musicbrainz=no_mb, tags=typed)
            ui.tool_end("cyanrip", shown.code)
            disc_tracks = shown.tracks or disc_tracks
            disc_link = shown.submission_url or disc_link
            if shown.musicbrainz_down and not no_mb:
                # Asked first: cyanrip names the disc's ID only without
                # MusicBrainz (-N), which is also how it can be ripped now.
                offline, no_mb, release, refresh = True, True, "", True
                ui.warn(tr("MusicBrainz doesn't answer. You can rip the disc all the same: the album stays in the "
                           "rip folder, and cdport remembers the disc to look its release up later."))
                continue
            if shown.disc_unknown and shown.submission_url:
                submission_url = shown.submission_url
            elif not (release or no_mb or typed) and (shown.code == 0 or shown.releases):
                # A plain lookup found the disc: it was added to MusicBrainz meanwhile.
                if submission_url:
                    ui.success(tr("MusicBrainz knows this disc now."))
                submission_url = ""
        if shown.needs_tags:
            ui.warn(tr("MusicBrainz does not know this disc, and cyanrip does not rip it without tags."))
        elif shown.releases:
            ui.warn(tr("Several MusicBrainz releases have this disc; pick one to see its tags."))
        elif shown.code != 0:
            ui.warn(tr("cyanrip -I exited with code {code}:", code=shown.code)
                    + (rip.explain(shown.tail) or " " + tr("see above.")))
        if submission_url and not no_mb:
            explain_submission(submission_url)
        ui.dim(tr("Rip settings: {settings}", settings=describe_rip_settings(session.cfg, mode)))
        options = [(str(i), f"{label}\n      {musicbrainz.release_page(mbid)}")
                   for i, (mbid, label) in enumerate(shown.releases, 1)]
        covers = {str(i): {"url": cover.release_thumbnail(mbid)} for i, (mbid, _) in enumerate(shown.releases, 1)}
        if not (shown.needs_tags or shown.releases):
            options.append(("r", tr("rip now, and look the release up later") if offline else tr("rip")))
        by_release = not shown.disc_unknown or install.takes_release_for_unknown_disc(session.cyanrip_version)
        if offline:
            options.append(("l", tr("ask MusicBrainz again")))
        elif by_release:
            options += [
                ("s", tr("search MusicBrainz for the release (album and artist)")),
                ("m", tr("pick a MusicBrainz release (list number, release ID or link)")),
            ]
        else:
            ui.dim(tr("cyanrip {version} takes a MusicBrainz release only for discs MusicBrainz knows "
                      "({newer} or newer: for any disc); type the tags in instead.",
                      version=session.cyanrip_version, newer=install.RELEASE_FOR_UNKNOWN_DISC))
        if submission_url and not offline:
            options.append(("l", tr("look the disc up on MusicBrainz again (after adding it there)")))
        options.append(("t", tr("type in the tags (album, artist, year, track titles)")))
        if not offline:
            options.append(("n", tr("rip without MusicBrainz metadata")))
        options += [
            ("p", tr("rip securely with paranoia instead (about twice as slow)") if mode == "fast"
             else tr("rip fast instead (checked with AccurateRip)")),
            ("b", tr("back to disc detection")),
            ("q", tr("quit")),
        ]
        default = "1" if shown.releases else ("s" if by_release else "t") if shown.needs_tags else "r"
        answer = "r" if again else ui.choose(tr("Rip this disc"), options, default=default, info={"images": covers})
        again = False
        if answer == "p":
            mode = "secure" if mode == "fast" else "fast"
            continue
        # Only "p" keeps the preview; everything else may change what cyanrip shows.
        refresh = True
        if answer.isdigit():
            release, no_mb = shown.releases[int(answer) - 1][0], False
            continue
        if answer == "s":
            found = search_release(typed, disc_tracks)
            if found:
                release, no_mb = found, False
            continue
        if answer == "m":
            text = ui.ask(tr("Release number, ID or link (empty to go back)"))
            if text:
                found = musicbrainz.parse_release(text)
                if found:
                    release, no_mb = found, False
                else:
                    ui.warn(tr("That is neither a list number nor a MusicBrainz release ID or link."))
            continue
        if answer == "l":
            # As a new disc detection would: by the disc ID alone.
            release, no_mb, typed, offline = "", False, None, False
            continue
        if answer == "t":
            typed = ask_tags(typed, disc_tracks)
            continue
        if answer == "n":
            no_mb = True
            continue
        if answer == "b":
            return None
        if answer == "q":
            raise Quit(0)
        if not ensure_offset(session, device):
            continue

        ui.step(2, tr("Rip"))
        fast = mode == "fast" and shown.accuraterip == "found"
        if mode == "fast" and shown.accuraterip == "error":
            ui.info(tr("AccurateRip doesn't answer, so a fast rip could not be checked: ripping securely "
                       "with paranoia."))
        elif mode == "fast" and not fast:
            ui.info(tr("This disc is not in the AccurateRip database, so a fast rip could not be "
                       "checked: ripping securely with paranoia."))
        session.work_dir.mkdir(parents=True, exist_ok=True)
        ui.tool_start("cyanrip", tr("ripping fast (no paranoia)") if fast else tr("ripping securely (paranoia)"))
        try:
            # A fast rip keeps the disc in: tracks that fail the check are read again.
            folder, leftover = rip.rip(session.cyanrip, session.cfg, session.work_dir,
                                       device=device, release=release, no_musicbrainz=no_mb, tags=typed,
                                       paranoia="none" if fast else "max",
                                       eject=False if fast else None, no_cover=no_cover)
        except rip.RipError as exc:
            ui.tool_end("cyanrip", None)
            ui.error(str(exc))
            options = [("r", tr("back to the disc preview, to try again")),
                       ("b", tr("back to disc detection")),
                       ("q", tr("quit"))]
            if exc.cover:
                options.insert(0, ("c", tr("rip without the cover cyanrip downloads (the cover step comes "
                                           "after the rip)")))
            answer = ui.choose(tr("Then"), options, default="c" if exc.cover else "r")
            if answer == "c":
                no_cover, again, refresh = True, True, False
                continue
            if answer == "b":
                return None
            if answer == "q":
                raise Quit(1)
            continue
        ui.tool_end("cyanrip", 0)
        album = AlbumState(folder, disc=disc_link if offline else None)
        album.mark("rip")
        ui.success(tr("Ripped to {folder}", folder=ui.tilde(folder)))
        if leftover:
            ui.warn(tr("cyanrip also left files in {folder}; check them.", folder=leftover))
        if fast:
            check_fast_rip(session, folder, device, release=release, no_mb=no_mb, typed=typed,
                           no_cover=no_cover)
        add_isrcs(folder)
        session.forget_one_time_offset()
        if submission_url:
            ui.info(tr("To add this disc to MusicBrainz later: {link}", link=submission_url))
        return album


def check_fast_rip(session: Session, folder: Path, device: str, *, release: str, no_mb: bool,
                   typed: rip.ManualTags | None, no_cover: bool = False) -> None:
    """After a fast rip: read the tracks AccurateRip does not confirm again,
    securely, in place of the fast ones; then eject as configured."""
    assert session.cyanrip
    eject = session.cfg["cyanrip"]["eject"]
    log = rip.rip_log(folder)
    try:
        results = rip.accuraterip_results(log.read_text(encoding="utf-8", errors="replace")) if log else {}
    except OSError as exc:
        results = {}
        ui.warn(tr("Cannot read the rip log: {reason}", reason=exc))
    unconfirmed = sorted(n for n, ok in results.items() if not ok)
    if not results:
        ui.warn(tr("The rip log says nothing about AccurateRip, so the fast rip is unchecked. "
                   "Rip the disc again with p (secure) if in doubt."))
    elif not unconfirmed:
        ui.success(trn("AccurateRip confirms the {n} track.", "AccurateRip confirms all {n} tracks.", len(results)))
    else:
        listed = ", ".join(str(n) for n in unconfirmed)
        ui.warn(trn("AccurateRip does not confirm track {tracks}; ripping it again securely.",
                    "AccurateRip does not confirm tracks {tracks}; ripping them again securely.",
                    len(unconfirmed), tracks=listed))
        ui.tool_start("cyanrip", trn("secure re-rip of track {tracks}", "secure re-rip of tracks {tracks}",
                                     len(unconfirmed), tracks=listed))
        try:
            replaced, relog, leftover = rip.rerip(session.cyanrip, session.cfg, folder, session.work_dir,
                                                  unconfirmed, device=device, release=release,
                                                  no_musicbrainz=no_mb, tags=typed, eject=eject,
                                                  no_cover=no_cover)
        except rip.RipError as exc:
            # cyanrip failed, so nothing was replaced, and its -Q did not eject.
            ui.tool_end("cyanrip", None)
            ui.error(f"{exc}\n" + trn("The fast-ripped track {tracks} stays, unconfirmed.",
                                       "The fast-ripped tracks {tracks} stay, unconfirmed.",
                                       len(unconfirmed), tracks=listed))
            eject_disc(device, eject)
            return
        ui.tool_end("cyanrip", 0)
        again = {}
        if relog:
            again = rip.accuraterip_results(relog.read_text(encoding="utf-8", errors="replace"))
        still = [n for n in unconfirmed if not again.get(n)]
        ui.success(trn("Replaced {n} track with the secure rip.", "Replaced {n} tracks with the secure rip.",
                       len(replaced)))
        if leftover:
            ui.warn(tr("The secure re-rip also left files that do not belong to the album in {folder}; "
                       "check them.", folder=leftover))
        if still:
            ui.warn(trn("AccurateRip does not confirm track {tracks} after the secure rip either: a pressing "
                        "AccurateRip does not know, or a damaged disc. The secure rip is kept; its log says more.",
                        "AccurateRip does not confirm tracks {tracks} after the secure rip either: a pressing "
                        "AccurateRip does not know, or a damaged disc. The secure rip is kept; its log says more.",
                        len(still), tracks=", ".join(map(str, still))))
        else:
            ui.success(tr("AccurateRip now confirms every track."))
        return  # the re-rip ejected the disc (-Q) if configured
    eject_disc(device, eject)


def add_isrcs(folder: Path) -> None:
    """After a rip (and its secure re-rip): ISRCs from MusicBrainz for the
    tracks cyanrip left without one. A failed lookup costs only the ISRCs."""
    tracks, problems = isrc.read(sorted(folder.iterdir()))
    for problem in problems:
        ui.warn(tr("No ISRC for this file: {reason}", reason=problem))
    for release in isrc.releases_to_look_up(tracks):
        ui.dim(tr("Looking up the tracks' ISRCs on MusicBrainz…"))
        try:
            found = isrc.fetch(release, on_busy=lambda seconds: ui.dim(tr(
                "MusicBrainz is limiting requests (MusicBrainz Picard working at the same time counts too); "
                "asking again in {seconds} s…", seconds=f"{seconds:g}")))
        except cover.NotFound:
            ui.warn(tr("MusicBrainz does not have the release {release} (any more), so the tracks get no ISRCs.",
                       release=release))
            continue
        except cover.CoverError as exc:
            ui.warn(tr("Cannot look up ISRCs on MusicBrainz, so the tracks get none: {reason}", reason=exc))
            continue
        plan = isrc.match(tracks, release, found)
        written, problems = isrc.write(plan)
        for problem in problems:
            ui.warn(tr("No ISRC written: {reason}", reason=problem))
        if written:
            ui.success(trn("Added ISRCs from MusicBrainz to {n} track.", "Added ISRCs from MusicBrainz to {n} tracks.",
                           len(written)))
        if plan.without:
            ui.dim(trn("MusicBrainz has no ISRC for {n} track.", "MusicBrainz has no ISRC for {n} tracks.",
                       len(plan.without)))
        if plan.unmatched:
            ui.warn(tr("No ISRC for {files}: no track of the MusicBrainz release has that recording, or disc, "
                       "number and title.", files=", ".join(p.name for p in plan.unmatched)))


def eject_disc(device: str, eject: bool) -> None:
    if eject and (problem := disc.eject(device)):
        ui.warn(tr("Cannot eject the disc ({reason}); take it out with the drive's button.", reason=problem))


def explain_submission(url: str) -> None:
    """How to tell MusicBrainz about the disc, so the next lookup finds it."""
    ui.gap()
    ui.info(tr("MusicBrainz has no release with this disc's ID. To add it (needs a MusicBrainz account):"))
    ui.info("  " + tr("1. Open this link while logged in:") + f"\n     {url}")
    ui.info("  " + tr("2. Search for the release by artist or title. If it is listed, select it (the edition "
                      "with the same number of tracks) and attach the disc ID. If it is not, add the release there."))
    ui.info("  " + tr("3. Enter an edit note (e.g. barcode or catalog number) and submit."))
    ui.dim(tr("Once MusicBrainz has the disc ID, l below looks the disc up again. An edit that attaches it to "
              "an existing release may need up to 7 days of voting; until then, s or m below rips with the "
              "release's tags all the same."))


def search_release(typed: rip.ManualTags | None, tracks: tuple[int, int] | None) -> str:
    """A release ID from a MusicBrainz search, or "" when none was picked."""
    album = ui.ask_edit(tr("Album title (empty to go back)"), typed.album if typed else "")
    if not album:
        return ""
    artist = ui.ask(tr("Artist (optional)"), typed.artist if typed else "")
    try:
        found = musicbrainz.search_releases(album, artist)
    except cover.CoverError as exc:
        ui.warn(tr("Cannot search MusicBrainz: {reason}", reason=exc))
        return ""
    if not found:
        ui.warn(tr("MusicBrainz found no such release."))
        return ""
    options, covers = release_options(found, tracks)
    options.append(("n", tr("none of these")))
    answer = ui.choose(tr("Which release is it"), options, default="1", info={"images": covers})
    return "" if answer == "n" else found[int(answer) - 1].id


def release_options(found: list[musicbrainz.Release], tracks: tuple[int, int] | None
                    ) -> tuple[list[tuple[str, str]], dict[str, dict[str, str]]]:
    """Releases to choose from, numbered from 1, and their covers for a page."""
    count = tracks[1] - tracks[0] + 1 if tracks else None
    options = []
    for i, r in enumerate(found, 1):
        same = "  ← " + tr("same track count as the disc") if count in r.track_counts else ""
        options.append((str(i), f"{r.label}{same}\n      {r.page}"))
    return options, {str(i): {"url": cover.release_thumbnail(r.id)} for i, r in enumerate(found, 1)}


def ask_tags(previous: rip.ManualTags | None, tracks: tuple[int, int] | None) -> rip.ManualTags | None:
    """Tags for cyanrip's -a/-t; None when the user leaves the album empty.

    Only what cyanrip needs to name the folder and files. The tag step can
    add the rest (per-track artists, genre) afterwards.
    """
    prev = previous or rip.ManualTags()
    album = ui.ask_edit(tr("Album (empty: no tags of your own)"), prev.album)
    if not album:
        return None
    artist = ui.ask(tr("Album artist"), prev.artist)
    date = ui.ask(tr("Year or date (optional)"), prev.date)
    if tracks:
        numbers = range(tracks[0], tracks[1] + 1)
    else:
        count = ui.ask(tr("Number of tracks (empty: no track titles)"))
        numbers = range(1, int(count) + 1) if count.isdigit() else range(0)
    titles = {}
    if numbers:
        # cyanrip's name for such a track, not cdport's: it stays English.
        ui.dim(tr("A track without a title is called “{name}”.", name="Unknown track"))
    for n in numbers:
        title = ui.ask(tr("Track {n} title", n=n), prev.titles.get(n, ""))
        if title:
            titles[n] = title
    return rip.ManualTags(album, artist, date, titles)


MODE_LABELS = mark({
    "fast": "fast (no paranoia, checked with AccurateRip, mismatches ripped again securely)",
    "secure": "secure (paranoia)",
})


# cyanrip's confidence is the number of tracks that confirmed the offset.
# From this many on, a measured offset is saved without asking.
MIN_OFFSET_CONFIDENCE = 4
# cyanrip -f's last line, e.g. "Drive offset of +6 found (confidence: 4)!"
# (src/cyanrip_main.c, master b40c1f0).
_OFFSET_FOUND = re.compile(r"Drive offset of ([+-]\d+) found \(confidence: (\d+)\)")


def parse_offset(lines: list[str]) -> tuple[int, int] | None:
    """(offset, confidence) from cyanrip -f's output, if it found one."""
    for line in reversed(lines):
        match = _OFFSET_FOUND.search(line)
        if match:
            return int(match.group(1)), int(match.group(2))
    return None


def ensure_offset(session: Session, device: str) -> bool:
    """Get the drive's read offset: cyanrip refuses to rip without one.

    False when the user goes back instead.
    """
    if session.cfg["cyanrip"]["offset"] is not None:
        return True
    assert session.cyanrip
    ui.gap()
    ui.warn(tr("cyanrip needs the drive's read offset before it rips. Once set, it is saved in the config."))
    ui.dim(tr("Drives are listed at {link}; one marked [Purged] has no fixed offset and must be measured.",
              link="https://www.accuraterip.com/driveoffsets.htm"))
    while True:
        answer = ui.choose(tr("Offset"), [
            ("f", tr("measure it with cyanrip -f (needs a disc that is in the AccurateRip database)")),
            ("e", tr("enter it")),
            ("0", tr("use 0 for this rip only (shifted by a few samples, inaudible, "
                     "but AccurateRip cannot verify the rip)")),
            ("b", tr("back")),
        ], default="f")
        if answer == "b":
            return False
        if answer == "0":
            session.cfg["cyanrip"]["offset"] = 0
            session.one_time_offset = True
            return True
        if answer == "f":
            offset = measure_offset(session, device)
        else:
            offset = ask_offset(tr("Offset in samples, e.g. +6 (empty to go back)"))
        if offset is None:
            continue
        save_offset(session, offset)
        return True


def measure_offset(session: Session, device: str) -> int | None:
    """Run cyanrip -f; the offset to save, or None to choose again."""
    assert session.cyanrip
    cmd = [session.cyanrip, "-f"] + (["-d", device] if device else [])
    ui.tool_start("cyanrip", proc.format_command(cmd))
    # cyanrip writes nothing here as far as seen, but runs in a throwaway
    # folder in case a version does.
    with tempfile.TemporaryDirectory(prefix="cdport-offset-") as scratch:
        code, tail = proc.run_tail(cmd, cwd=Path(scratch), lines=10)
    ui.tool_end("cyanrip", code)
    found = parse_offset(tail)
    if found is None:
        if code != 0:
            ui.warn(tr("cyanrip could not measure the offset:") + (rip.explain(tail[-3:]) or " " + tr("see above."))
                    + "\n" + tr("A widely sold CD is most likely to be in the AccurateRip database."))
            return None
        # Output not captured (no terminal) or worded differently.
        return ask_offset(tr("Offset cyanrip reported (empty to go back)"))
    offset, confidence = found
    if confidence >= MIN_OFFSET_CONFIDENCE:
        ui.success(tr("Drive offset {offset} confirmed by {count} tracks.", offset=f"{offset:+d}", count=confidence))
        return offset
    ui.warn(trn("cyanrip found {offset}, but only {n} track confirms it; cdport saves an offset on its own "
                "from {minimum} on. Another disc with more tracks in the AccurateRip database gives more certainty.",
                "cyanrip found {offset}, but only {n} tracks confirm it; cdport saves an offset on its own "
                "from {minimum} on. Another disc with more tracks in the AccurateRip database gives more certainty.",
                confidence, offset=f"{offset:+d}", minimum=MIN_OFFSET_CONFIDENCE))
    answer = ui.choose(tr("Then"), [("u", tr("use {offset} and save it", offset=f"{offset:+d}")),
                                ("b", tr("back to the offset choices"))], default="b")
    return offset if answer == "u" else None


def save_offset(session: Session, offset: int) -> None:
    session.cfg["cyanrip"]["offset"] = offset
    try:
        config.remember(session.config_path, {"cyanrip": {"offset": offset}})
        ui.success(tr("Offset {offset} saved in {file}", offset=f"{offset:+d}", file=session.config_path))
    except (OSError, ValueError) as exc:
        ui.warn(tr("Offset {offset} is used for this rip, but saving it failed: {reason}", offset=f"{offset:+d}",
                   reason=exc))


def ask_offset(prompt: str) -> int | None:
    """An offset in samples; None when the answer is empty or not a number."""
    answer = ui.ask(prompt)
    if not answer:
        return None
    try:
        return int(answer)
    except ValueError:
        ui.warn(tr("“{answer}” is not a whole number of samples.", answer=answer))
        return None


# --- The release of a disc ripped while MusicBrainz did not answer -------------
MAX_SUGGESTIONS = 10


def release_wanted(album: AlbumState) -> bool:
    """Whether the album still waits for its release. Not once its tags are
    done: the user has typed them in or settled for what is there."""
    return album.disc is not None and album.is_open("tags")


def release_step(session: Session, album: AlbumState) -> None:
    """Look the disc up as if it were in the drive, and give the album the
    tags and names of the release the user picks. Raises ui.Jump(START) to
    leave it for later."""
    assert album.disc is not None
    ui.step(None, tr("Release"), key="release")
    disc_info = musicbrainz.Disc.from_link(album.disc)
    found: list[musicbrainz.Release] = []
    exact = answered = False
    look_up = True
    while True:
        if look_up:
            look_up = False
            ui.dim(tr("Looking the disc up on MusicBrainz…"))
            try:
                found, exact = musicbrainz.disc_releases(disc_info)
                answered = True
            except cover.CoverError as exc:
                found, exact, answered = [], False, False
                ui.warn(tr("MusicBrainz still doesn't answer: {reason}", reason=exc))
            if found and not exact:
                found = found[:MAX_SUGGESTIONS]
                ui.warn(tr("MusicBrainz doesn't know this disc. These releases have tracks of about the same "
                           "length; compare them with what you have."))
            elif answered and not found:
                ui.warn(tr("MusicBrainz doesn't know this disc. Search for its release."))
            if answered and not exact and album.disc:
                ui.info(tr("To add this disc to MusicBrainz later: {link}", link=album.disc))
        options, covers = release_options(found, disc_info.tracks)
        options += [("s", tr("search MusicBrainz for the release (album and artist)")),
                    ("m", tr("enter a MusicBrainz release (ID or link)")),
                    ("l", tr("look the disc up again")),
                    ("c", tr("go on without a release (type the tags in yourself)")),
                    ("b", tr("leave the album for later (back to the start)"))]
        default = "1" if exact and found else "s" if answered else "b"
        answer = ui.choose(tr("Which release is it"), options, default=default, info={"images": covers})
        if answer == "b":
            raise ui.Jump(START)
        if answer == "c":
            return
        if answer == "l":
            look_up = True
            continue
        if answer == "s":
            release = search_release(_known_tags(album.folder), disc_info.tracks)
        elif answer == "m":
            text = ui.ask(tr("Release ID or link (empty to go back)"))
            release = musicbrainz.parse_release(text)
            if text and (not release or release.isdigit()):
                ui.warn(tr("That is not a MusicBrainz release ID or link."))
                continue
        else:
            release = found[int(answer) - 1].id
        if release and use_release(session, album, release, disc_info.id):
            return


def _known_tags(folder: Path) -> rip.ManualTags | None:
    """What was typed in before the rip, to search with."""
    try:
        first = tags.read_tags(tags.audio_files(folder)[0])
    except (tags.TagReadError, IndexError):
        return None
    album = first.get("album", "")
    return None if tags.is_placeholder(album) else rip.ManualTags(album, first.get("albumartist", ""))


def use_release(session: Session, album: AlbumState, release_id: str, disc_id: str) -> bool:
    """Tag the album from the release; False (said why) to choose again."""
    try:
        release = musicbrainz.fetch_release(release_id)
        discs = releasetags.discs(album.folder, release, disc_id)
        medium = discs[0]
        if len(discs) > 1:
            options = [(str(i), tr("disc {number}", number=m.get("position"))
                        + (f": {m['title']}" if m.get("title") else "")
                        + "\n      " + " / ".join(t.get("title", "") for t in (m.get("tracks") or [])[:3]) + " …")
                       for i, m in enumerate(discs, 1)]
            medium = discs[int(ui.choose(tr("Which of its discs is it"), options, default="1")) - 1]
        scheme = session.cfg["cyanrip"]["dir_scheme"]
        folder = releasetags.apply(album.folder, release, medium,
                                   comment_in_name=scheme in ("", config.DEFAULT_CONFIG["cyanrip"]["dir_scheme"]))
    except cover.NotFound:
        ui.warn(tr("MusicBrainz has no release with this ID."))
        return False
    except cover.CoverError as exc:
        ui.warn(tr("Cannot get the release from MusicBrainz: {reason}", reason=exc))
        return False
    except (releasetags.NoFit, tageditor.TagEditError, audiotags.TagError, OSError) as exc:
        ui.error(tr("The album did not get the release's tags: {reason}", reason=exc))
        return False
    album.folder = folder
    album.disc = None
    album.save()
    ui.success(tr("Tagged as {release}; the album is now in {folder}", release=release.get("title", ""),
                  folder=ui.tilde(folder)))
    add_isrcs(folder)
    return True


# --- 3.-5. -------------------------------------------------------------------
def show_album(album: AlbumState, now: str) -> None:
    """The album and its steps for a front end, which lets the user jump."""
    ui.navigation(album.folder, album.step_states(), now=now, targets=ALBUM_TARGETS)


def continue_album(session: Session, album: AlbumState, first: str | None = None) -> None:
    """The album's open steps in order, from *first* (a step the user picked)
    or the next open one. A jump (ui.Jump, from a front end) runs that step
    instead, and the order goes on after it; the cover returns to the step
    it interrupted. Jump("start") is left to the caller."""
    handlers = {"tags": tags_step, "lyrics": lyrics_step, "finish": finish_step}
    guided = first in (None, "cover")
    resume = album.next_step() if guided else first
    if first is None and resume is None:
        return
    # The cover comes first every time an album is worked on in order: after
    # a rip, and whenever it is opened again (resumed, or given as a folder).
    # Before it only the release a rip without MusicBrainz still lacks: the
    # cover and the lyrics are found by its tags.
    step = "release" if first is None and release_wanted(album) else "cover" if guided else first
    jumped = not guided
    while step is not None:
        show_album(album, step)
        try:
            if step == "release":
                release_step(session, album)
                step = "cover"
                continue
            if step == "cover":
                ui.step(None, tr("Cover"), key="cover")
                offer_cover(album.folder)
                step = resume
                continue
            if step == "rip":  # unreachable: folders without a rip have no state file
                album.mark("rip")
            elif step == "tags":
                if not tags_step(session, album, direct=jumped):
                    return
            elif not handlers[step](session, album):
                return  # the step failed or the user stopped; state stays resumable
            jumped = False
            step = resume = album.next_step(after=step) or deferred_lyrics(session, album)
        except ui.Jump as jump:
            if jump.target not in ALBUM_TARGETS or jump.target == START:
                raise
            if jump.target == "cover":
                resume = step if step not in ("release", "cover") else resume
            else:
                jumped = True
            step = jump.target


def tags_step(session: Session, album: AlbumState, direct: bool = False) -> bool:
    """*direct*: the user asked for the tags (a jump, or only the tags): a
    front end's own editor opens without the menu first."""
    ui.step(3, tr("Tags"))
    cfg = session.cfg
    key = session.options.editor or cfg["editor"]
    editor = tools.editor_or_fallback(cfg, key) if key != "skip" else None
    edited = False
    builtin = ui.supports("tag_editor")
    only = album.transient  # nothing comes after; "continue" ends the editing
    while True:
        options = []
        if builtin:
            options.append(("w", tr("edit the tags here")))
        if editor:
            options.append(("o", tr("open {editor}", editor=editor.name)))
        others = [e for e in tools.available_editors(cfg) if not editor or e.key != editor.key]
        if others:
            options.append(("e", tr("use another editor")))
        if only:
            options += [("c", tr("done"))]
        else:
            options += [("c", tr("continue without editing") if not edited else tr("continue")),
                        ("q", tr("stop here (continue later)"))]
        first_choice = "w" if builtin else "o" if editor else "c"
        if direct and builtin and not edited:
            answer = "w"
        else:
            answer = ui.choose(tr("Tags"), options, default=first_choice if not edited else "c")
        if answer == "q":
            raise Quit(0)
        if answer == "w":
            # The folder follows a changed album name; the state file is in it.
            # Each save that renames it tells at once: the run may be stopped
            # before the editor returns, and its resume hint needs the folder.
            def follow(folder: Path) -> None:
                old, album.folder = album.folder, folder
                if session.work_dir:
                    try:
                        state.renamed_waiting(session.work_dir, old, folder)
                    except OSError as exc:
                        ui.warn(tr("Could not note the album's new folder for its lyrics: {reason}", reason=exc))
            while True:
                album.folder, then = ui.edit_tags(album.folder, moved=follow)
                if then != "cover":
                    break
                # Back to the cover step from the editor, then into it again.
                offer_cover(album.folder)
            edited = True
            # The editor's own button means "continue": straight to the check,
            # unlike an outside editor, after which the user comes back here.
            answer = "c"
        if answer == "e":
            picked = ui.choose(tr("Editor"), [(str(i), e.name) for i, e in enumerate(others, 1)], default="1")
            editor = others[int(picked) - 1]
            answer = "o"
        if answer == "o" and editor:
            if run_editor(editor, album.folder):
                edited = True
            continue
        # "c": check before lyrembed needs the tags.
        if check_tags(album.folder) or only or ui.confirm(tr("Continue anyway?"), default=False):
            album.mark("tags", skipped=not edited)
            return True


def offer_cover(folder: Path) -> None:
    covertool.offer(folder)


def run_editor(editor: tools.Editor, folder: Path) -> bool:
    cmd = tags.expand_command(editor.command, folder, tags.audio_files(folder))
    ui.dim(f"$ {proc.format_command(cmd)}")
    try:
        launched = tags.open_editor(editor, folder)
    except OSError as exc:
        ui.error(tr("Cannot start {editor}: {reason}", editor=editor.name, reason=exc))
        return False
    try:
        problem = launched.failure()
        if problem:
            ui.error(tr("{editor} failed to start:", editor=editor.name) + f"\n{problem}")
            return False
        # Single-instance apps return at once, so the process says nothing about
        # when editing is done; only the user knows.
        ui.wait_for_enter(tr("Edit and save in {editor}, then press Enter here", editor=editor.name))
        problem = launched.failure()
        if problem:
            ui.warn(tr("{editor} reported an error:", editor=editor.name) + f"\n{problem}")
        return True
    finally:
        launched.close()


def check_tags(folder: Path) -> bool:
    """Warn about tracks lyrembed cannot search for; True when all are fine."""
    try:
        problems = tags.missing_tags(tags.audio_files(folder))
    except tags.TagReadError as exc:
        ui.warn(tr("Tag check skipped: {reason}", reason=exc))
        return True
    if not problems:
        ui.success(tr("Every track has an artist and a title."))
        return True
    ui.warn(tr("Tracks missing tags that the lyrics search needs:"))
    for path, missing in problems:
        if len(missing) > 1:
            ui.warn("  " + tr("{file}: no artist or title", file=path.name))
        else:
            ui.warn("  " + (tr("{file}: no artist", file=path.name) if "artist" in missing
                            else tr("{file}: no title", file=path.name)))
    if any("artist" in missing and tags.album_artist([path]) for path, missing in problems):
        ui.dim(tr("A track with an album artist but no artist is found when lyrembed's "
                  "settings.prefer_album_artist is true."))
    return False


def in_library(session: Session, album: AlbumState) -> bool:
    return session.library_dir is not None and _inside(album.folder, session.library_dir)


def is_rip(session: Session, album: AlbumState) -> bool:
    """A rip still in the rip folder: the only kind of album Finish moves into
    the library. One opened anywhere else (the library on a NAS, a download)
    stays where it is."""
    return session.work_dir is not None and _inside(album.folder, session.work_dir)


def deferred_lyrics(session: Session, album: AlbumState) -> str | None:
    """After Finish, the lyrics a server adds once the album is in the
    library (lyrics_step left them open for that)."""
    if (session.lyrembed_server is not None and album.is_open("lyrics") and not album.is_open("finish")
            and in_library(session, album)):
        return "lyrics"
    return None


def lyrics_step(session: Session, album: AlbumState, local: bool = False) -> bool:
    """*local*: the lyrembed on this computer even with a server set (an
    album kept in the rip folder, which the server cannot see)."""
    done = _lyrics_step(session, album, None if local else session.lyrembed_server)
    if (session.lyrembed_server is not None and not local and not album.is_open("lyrics")
            and not album.is_open("finish") and in_library(session, album)):
        # The last step of an album finished before its lyrics: now it is done.
        album.remove()
        if session.work_dir:
            state.forget_waiting(session.work_dir, album.folder)
    return done


def _lyrics_step(session: Session, album: AlbumState, server: lyrembed_server.Server | None) -> bool:
    ui.step(4, tr("Lyrics"))
    if server is not None and not in_library(session, album) and is_rip(session, album):
        # The server sees the library only: the lyrics come after the move.
        if (session.options.lyrics or session.cfg["lyrics_mode"]) == "skip":
            album.mark("lyrics", skipped=True)
            return True
        ui.info(tr("lyrembed runs on {server}, which sees only the music library: "
                   "the lyrics come after the album is moved there (Finish).", server=server.address))
        return True
    if server is not None and not in_library(session, album):
        # Not in the library and never moved there (not a rip): the server
        # never sees it, so the lyrembed here does it, if there is one.
        ui.dim(tr("lyrembed on {server} sees only the music library; "
                  "this album is outside it, so the lyrembed on this computer does its lyrics.", server=server.address))
        server = None
    if server is None and not session.lyrembed and session.lyrembed_problem:
        ui.error(tr("lyrembed does not start: {reason}", reason=session.lyrembed_problem))
        answer = ui.choose(tr("Then"), [("q", tr("stop here; repair lyrembed and run cdport again to continue")),
                                        ("s", tr("skip lyrics for this album"))], default="q")
        if answer == "q":
            raise Quit(1)
        album.mark("lyrics", skipped=True)
        return True
    if server is None and not session.lyrembed:
        ui.warn(tr("lyrembed is not installed, skipping. To install: {command}", command=tools.lyrembed_install_hint()))
        album.mark("lyrics", skipped=True)
        return True
    mode = session.options.lyrics or session.cfg["lyrics_mode"]
    files = tags.audio_files(album.folder)
    taggable = [f for f in files if lyrics.lyrembed_can_tag(f)]
    if not taggable:
        ui.warn(tr("lyrembed only handles FLAC, MP3, Ogg, Opus and M4A files, and this album has none; "
                   "skipping lyrics."))
        album.mark("lyrics", skipped=True)
        return True
    if len(taggable) < len(files):
        ui.dim(trn("lyrembed leaves {n} file in another format alone.",
                   "lyrembed leaves {n} files in other formats alone.", len(files) - len(taggable)))
    if mode == "ask":
        options = [("a", tr("automatic: embed confident matches, no questions")),
                   ("i", tr("interactive: choose for each track on lyrembed's page in the browser")),
                   ("s", tr("skip"))]
        mode = {"a": "auto", "i": "interactive", "s": "skip"}[ui.choose(tr("Lyrics"), options, default="a")]
    romanize = ask_romanize(session) if mode == "auto" else None
    while True:
        if mode == "skip":
            album.mark("lyrics", skipped=True)
            return True
        code = run_lyrics(session, album, mode, romanize, server)
        if code == lyrics.EXIT_INTERRUPTED:
            raise KeyboardInterrupt
        if code == lyrics.EXIT_OK and mode != "auto":
            album.mark("lyrics")
            return True
        if mode == "auto" and code in (lyrics.EXIT_OK, lyrics.EXIT_BATCH_FAILURES):
            if code == lyrics.EXIT_BATCH_FAILURES:
                ui.warn(tr("lyrembed could not read or write some files (see its output above)."))
            if after_automatic_lyrics(session, album, taggable, server):
                return True
            mode = "interactive"
            continue
        reasons = {lyrics.EXIT_UNUSABLE_INPUT: tr("it could not use the folder"),
                   proc.CANNOT_START: tr("it could not be started (see above)"),
                   lyrics.SERVER_FAILED: tr("the server did not do it (see above)")}
        ui.error(tr("lyrembed failed: {reason}.", reason=reasons.get(code) or tr("exit code {code}", code=code)))
        answer = ui.choose(tr("Then"), [("r", tr("try again")), ("s", tr("skip lyrics")),
                                        ("q", tr("stop here (continue later)"))], default="r")
        if answer == "s":
            mode = "skip"
        elif answer == "q":
            session.failed = True
            return False


def run_lyrics(session: Session, album: AlbumState, mode: str, romanize: bool | None,
               server: lyrembed_server.Server | None) -> int:
    """lyrembed on the album, here or on the server; its exit code."""
    if server is not None:
        return server_lyrics(session, album, server, mode, romanize)
    back = handoff_url(session) if mode == "interactive" else ""
    cmd = lyrics.lyrembed_command(session.lyrembed, session.cfg, album.folder, mode, romanize, back)
    if mode == "interactive":
        page_hint(session)
    ui.tool_start("lyrembed", proc.format_command(cmd), handoff=bool(back))
    code = lyrics.run_lyrembed(session.lyrembed, session.cfg, album.folder, mode, romanize, back)
    ui.tool_end("lyrembed", code)
    return code


# How often the server is asked how its run goes, or whether its page is done.
SERVER_POLL_S = 1.0


def server_lyrics(session: Session, album: AlbumState, server: lyrembed_server.Server, mode: str,
                  romanize: bool | None) -> int:
    """The album's lyrics from lyrembed on the server: --auto as a run, or
    the album on its page. lyrembed's exit code, or lyrics.SERVER_FAILED
    when the server could not be reached or refused (said here)."""
    try:
        folder = server.folder_for(album.folder, session.library_dir or album.folder.parent)
        if mode == "auto":
            return _server_run(server, folder, romanize)
        return _server_page(session, server, folder)
    except lyrembed_server.ServerError as exc:
        ui.error(str(exc))
        return lyrics.SERVER_FAILED


def _server_run(server: lyrembed_server.Server, folder: str, romanize: bool | None) -> int:
    run = server.start_run(folder, romanize)
    flag = "" if romanize is None else " --romanize" if romanize else " --no-romanize"
    ui.tool_start("lyrembed", f"{server.address}: --auto{flag} {folder}")
    since, code = 0, None
    try:
        while True:
            view = server.run(run["run"], since)
            for row in view.get("rows") or []:
                ui.tool_output((lyrembed_server.row_text(row) + "\n").encode())
            since = view.get("count", since)
            if not view.get("running"):
                code = view.get("exitCode")
                break
            ui.pause(SERVER_POLL_S)
    except KeyboardInterrupt:
        # As Ctrl+C on a lyrembed here: it finishes its current track.
        try:
            server.stop(run["run"])
            ui.warn(tr("lyrembed on the server stops after its current track."))
        except lyrembed_server.ServerError as exc:
            ui.warn(tr("Could not stop the run on the server: {reason}", reason=exc))
        ui.tool_end("lyrembed", lyrics.EXIT_INTERRUPTED)
        raise
    except lyrembed_server.ServerError:
        ui.tool_end("lyrembed", None)
        raise
    ui.tool_end("lyrembed", code)
    return code if isinstance(code, int) else lyrics.SERVER_FAILED


def _server_page(session: Session, server: lyrembed_server.Server, folder: str) -> int:
    """The album on lyrembed's page on the server. On cdport's page the tab
    goes there and its Done comes back (the page then ends on the server);
    in the terminal the browser opens it, and Enter here says it's done."""
    back = handoff_url(session)
    page = server.open_page(folder, back, "cdport" if back else "")
    if back:
        ui.dim(tr("This tab now switches to lyrembed's page on the server, with the album. When you're done "
                  "there, “{button}” brings you back here.", button=tr("Done – back to cdport")))
    ui.tool_start("lyrembed", tr("{server}: the album's page", server=server.address), handoff=bool(back))
    try:
        if back and ui.tool_handoff(page["url"]):
            while server.page_open(page["page"]):
                ui.pause(SERVER_POLL_S)
        else:
            opened = container.open_url(page["url"])
            ui.info(tr("The album on lyrembed's page: {link}", link=page["url"]) if opened
                    else tr("The album on lyrembed's page: {link} (open it in your browser)", link=page["url"]))
            ui.wait_for_enter(tr("Choose the lyrics there, then press Enter here"))
    except KeyboardInterrupt:
        ui.tool_end("lyrembed", lyrics.EXIT_INTERRUPTED)
        raise
    except lyrembed_server.ServerError:
        ui.tool_end("lyrembed", None)
        raise
    ui.tool_end("lyrembed", lyrics.EXIT_OK)
    return lyrics.EXIT_OK


def after_automatic_lyrics(session: Session, album: AlbumState, files: list[Path],
                           server: lyrembed_server.Server | None = None) -> bool:
    """After lyrembed --auto: say which tracks are still without lyrics.

    lyrembed's batch mode exits 0 also when it found nothing for a track
    (that counts as skipped there), so cdport reads the tracks itself.
    True when the step is done; False to go through the album interactively.
    """
    try:
        left = lyrics.without_lyrics(files)
    except tags.TagReadError as exc:
        ui.warn(tr("Cannot check which tracks got lyrics: {reason}", reason=exc))
        left = None
    if not left:
        if left == []:
            ui.success(tr("Every track has lyrics ({count}).", count=len(files)))
        album.mark("lyrics")
        offer_lyrics_check(session, album, server)
        return True
    ui.warn(trn("{n} of {total} tracks has no lyrics:", "{n} of {total} tracks have no lyrics:", len(left),
                total=len(files)))
    for f in left:
        ui.dim(f"  {f.name}")
    ui.dim(tr("lyrembed's output above says why. Instrumental tracks stay without lyrics."))
    answer = ui.choose(tr("Then"), [("i", tr("go through them interactively (its page in the browser shows every track)")),
                                ("c", tr("continue without them"))], default="i")
    if answer == "i":
        return False
    album.mark("lyrics")
    return True


def offer_lyrics_check(session: Session, album: AlbumState, server: lyrembed_server.Server | None = None) -> None:
    """After automatic mode, let the user look over what it embedded.

    Interactive lyrembed (its page) shows every track, including those that
    now have lyrics, so it doubles as the review. The step is already marked
    done: the lyrics are embedded whatever happens in the check.
    """
    answer = ui.choose(tr("Lyrics embedded"), [
        ("c", tr("continue")),
        ("l", tr("check them: open the album on lyrembed's page in the browser")),
    ], default="c")
    if answer == "c":
        return
    code = run_lyrics(session, album, "interactive", None, server)
    if code == lyrics.EXIT_INTERRUPTED:
        raise KeyboardInterrupt
    if code != lyrics.EXIT_OK:
        ui.warn(tr("lyrembed ended with exit code {code}; the lyrics embedded before stay.", code=code))


def handoff_url(session: Session) -> str:
    """cdport's page, for lyrembed's to lead back to: only when cdport
    runs on a page."""
    return session.page_url


def page_hint(session: Session) -> None:
    """Interactive lyrembed opens a page and waits; without this the terminal
    only shows an address, and it is not obvious how to get back to cdport."""
    if handoff_url(session):
        ui.dim(tr("This tab now switches to lyrembed's page with the album. When you're done there, "
                  "“{button}” brings you back here.", button=tr("Done – back to cdport")))
    else:
        ui.dim(tr("lyrembed opens the album on its page in your browser. "
                  "Quit it there, or close the tab, to continue here."))


def ask_romanize(session: Session) -> bool | None:
    """Whether automatic mode romanizes; None (Enter) leaves it to lyrembed's
    own settings.auto_romanize, so its config stays the default."""
    answer = ui.choose(tr("Romanize the lyrics"), [
        ("l", tr("as set in lyrembed (settings.auto_romanize, off unless changed there)")),
        ("y", tr("yes: romanized, layout from lyrembed's settings.romanization_layout")),
        ("n", tr("no: as found")),
    ], default="l")
    return {"l": None, "y": True, "n": False}[answer]


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def skip_open_steps(album: AlbumState) -> None:
    """Steps the user jumped past count as skipped once the album is finished."""
    for name in ("tags", "lyrics"):
        if album.is_open(name):
            album.skipped.append(name)


def close_album(session: Session, album: AlbumState, waiting: bool) -> None:
    """Finish is done. Usually the album's state file goes; an album in the
    library still waiting for its lyrics from the server keeps it, and the
    rip folder's list names it (state.remember_waiting)."""
    if waiting and in_library(session, album):
        if album.is_open("tags"):
            album.skipped.append("tags")
        album.mark("finish")
        if session.work_dir:
            state.remember_waiting(session.work_dir, album.folder)
        return
    skip_open_steps(album)
    album.mark("finish")
    album.remove()


def finish_step(session: Session, album: AlbumState) -> bool:
    ui.step(5, tr("Finish"))
    server = session.lyrembed_server
    # The server's lyrics come after the move: they stay open, not skipped.
    # An album that is not a rip is not moved, so the server never sees it.
    waiting = (server is not None and album.is_open("lyrics")
               and (in_library(session, album) or is_rip(session, album)))
    passed = [name for name in ("tags", "lyrics") if album.is_open(name) and not (waiting and name == "lyrics")]
    if passed:
        if len(passed) == 1:
            ui.dim(tr("Not done: {step}. Finishing the album skips it.", step=step_name(passed[0])))
        else:
            ui.dim(tr("Not done: {step} and {other}. Finishing the album skips them.",
                      step=step_name(passed[0]), other=step_name(passed[1])))
    if waiting:
        ui.dim(tr("The lyrics follow in the library, from lyrembed on {server}.", server=server.address))
    if _inside(album.folder, session.library_dir):
        ui.info(tr("The album is already in the music library."))
        close_album(session, album, waiting)
        return True
    if not is_rip(session, album):
        # Moving is for rips: an album opened from anywhere else is where its
        # owner keeps it (a second library, a NAS cdport's library is not on).
        ui.info(tr("The album stays where it is: {folder}", folder=ui.tilde(album.folder)))
        close_album(session, album, False)
        return True
    files = tags.audio_files(album.folder)
    try:
        artist = tags.album_artist(files)
    except tags.TagReadError as exc:
        ui.warn(tr("Cannot read the album artist: {reason}", reason=exc))
        artist = ""
    target = library.destination(session.library_dir, session.cfg["library_layout"], album.folder, artist)

    def local_lyrics() -> bool:
        """For an album the server won't see; False when the user stops there."""
        if session.lyrembed:
            ui.info(tr("The lyrembed on this computer does the lyrics instead."))
            if not lyrics_step(session, album, local=True):
                return False
            ui.step(5, tr("Finish"))
        return True

    while True:
        exists = target.exists()
        merge = None
        ui.info(tr("Library folder: {folder}", folder=ui.tilde(target)))
        missing = not session.library_dir.is_dir()
        if missing:
            ui.warn(tr("The music library {folder} is not there (is it mounted?); cdport does not create it.",
                       folder=ui.tilde(session.library_dir)))
        if exists:
            try:
                merge = library.plan_disc_merge(album.folder, target)
            except (library.MoveError, tags.TagReadError, OSError) as exc:
                ui.warn(tr("That folder holds this album, but this disc cannot join it: {reason}", reason=exc))
            if merge:
                ui.info(tr("It holds disc {discs} of this album; this is disc {this}.",
                           discs=", ".join(merge.discs_there), this=", ".join(merge.discs_here)))
            else:
                ui.warn(tr("That folder already exists; cdport will not overwrite it."))
        if merge:
            options = [("a", tr("add disc {discs} to that folder", discs=", ".join(merge.discs_here)))]
        else:
            options = [] if exists else [("m", tr("move the album there"))]
        options += [("e", tr("enter another folder")), ("k", tr("keep it in the rip folder"))]
        answer = ui.choose(tr("Move"), options, default="a" if merge else "k" if exists or missing else "m")
        if answer == "e":
            entered = ui.ask_path(tr("Folder"), ui.tilde(target))
            if entered:
                target = expand(entered)
            continue
        if answer == "k":
            if waiting:
                ui.warn(tr("lyrembed on {server} can't see the rip folder, so no lyrics from it.", server=server.address))
                if not local_lyrics():
                    return False
            close_album(session, album, False)
            return True
        if waiting and not _inside(target, session.library_dir):
            # Before the move: an album stopped here is still found in the rip folder.
            ui.warn(tr("{folder} is outside the music library, so no lyrics from lyrembed on {server}.",
                       folder=ui.tilde(target), server=server.address))
            if not local_lyrics():
                return False
            waiting = False
        try:
            if merge:
                library.merge_disc(merge, target)
            else:
                root = session.library_dir if _inside(target, session.library_dir) else target.parent
                library.move_album(album.folder, target, root)
        except (library.MoveError, OSError) as exc:
            ui.error(tr("Move failed: {reason}", reason=exc))
            continue
        if merge:
            # The disc is in the library now; what is left here is not part of it.
            try:
                album.remove()  # the state file stays behind in the rip folder otherwise
                album.folder.rmdir()
            except OSError as exc:
                ui.warn(tr("{folder} stayed in the rip folder ({reason}); the disc's files are in the library.",
                           folder=ui.tilde(album.folder), reason=exc.strerror or exc))
        album.folder = target
        close_album(session, album, waiting)
        ui.success(tr("Added disc {discs} to {folder}", discs=", ".join(merge.discs_here), folder=ui.tilde(target))
                   if merge else tr("Moved to {folder}", folder=ui.tilde(target)))
        try:
            session.logs = library.keep_logs_out(target, session.work_dir / LOG_FOLDER)
        except OSError as exc:
            ui.warn(tr("The rip log stayed in the library folder: {reason}", reason=exc))
        return True


# Rip logs of albums moved into the library, inside the rip folder.
LOG_FOLDER = "logs"


def summary(session: Session, album: AlbumState) -> None:
    ui.step(None, tr("Summary"), key="summary")
    ui.field(tr("Album"), ui.tilde(album.folder))
    ui.field(tr("Tracks"), len(tags.audio_files(album.folder)))
    for name in ("rip", "tags", "lyrics", "finish"):
        if name in album.done:
            ui.check(step_name(name), tr("done"), True)
        elif name in album.skipped:
            ui.check(step_name(name), tr("skipped"), None)
        else:
            ui.check(step_name(name), tr("open: run cdport again to continue"), False)
    logs = session.logs or sorted(album.folder.glob("*.log"))
    if logs:
        ui.field(tr("Log"), ui.tilde(logs[0]))
