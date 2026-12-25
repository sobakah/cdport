"""Configuration: built-in defaults merged with the user's config file."""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import i18n
from .i18n import tr

__version__ = "1.6.0"

NAME = "cdport"
# The old name. The command stays as an alias: other programs (Jewelcase) may
# start it, and read lines in its wording (program_name).
OLD_NAME = "cdimport"

# File names cdport owns inside the rip folder and album folders. They
# keep the old name: Jewelcase looks for .cdimport.json to find unfinished
# imports, and older rips carry these names.
STATE_FILE_NAME = ".cdimport.json"
STAGING_PREFIX = ".cdimport-rip-"

DEFAULT_CONFIG: dict[str, Any] = {
    "work_dir": "",
    "library_dir": "",
    "library_layout": "{albumartist}/{folder}",
    "lyrics_mode": "ask",
    "editor": "eartag",
    "editors": {
        "eartag": {
            "name": "Ear Tag",
            # Ear Tag's sandbox only sees ~/Downloads and ~/Music, so the files
            # are passed through the document portal (--file-forwarding, @@).
            "commands": [
                ["flatpak", "run", "--file-forwarding", "app.drey.EarTag", "@@", "{files}", "@@"],
            ],
        },
        "kid3": {
            "name": "Kid3",
            "commands": [
                ["kid3", "{dir}"],
                ["flatpak", "run", "--file-forwarding", "org.kde.kid3", "@@", "{dir}", "@@"],
            ],
        },
        "picard": {
            "name": "MusicBrainz Picard",
            "commands": [
                ["picard", "{files}"],
                ["flatpak", "run", "--file-forwarding", "org.musicbrainz.Picard", "@@", "{files}", "@@"],
            ],
        },
    },
    "cyanrip": {
        "channel": "release",
        "path": "",
        "device": "",
        "offset": None,
        "mode": "fast",
        "deemphasis": True,
        "replaygain": True,
        "eject": True,
        # cyanrip's default without the " [FLAC]" suffix.
        "dir_scheme": "{album}{if #releasecomment# > #0# (|releasecomment|)}",
        "extra_args": [],
    },
    "lyrembed": {
        "path": "",
        "extra_args": [],
        "server": "",
        "server_key": "",
    },
    "cyanrip_source_dir": "",
    "cyanrip_build_dir": "",
    "language": "system",
    "color": "auto",
    "check_for_updates": True,
}

# What each setting does: the single place for it, written next to each value
# into config.example.json. A dict documents a section key by key; a string
# documents a whole section at once.
SETTING_HELP: dict[str, Any] = {
    "work_dir": (
        "Rip folder: where rips land first, until Finish moves them into the library, and where "
        "unfinished albums are looked for. Only rips are moved; an album opened from anywhere else "
        "stays where it is. Empty: cdport asks at the first rip and saves the answer here. "
        "-w DIR overrides it for one run."
    ),
    "library_dir": (
        "Your music library; at the end cdport offers to move a rip there. It must exist: cdport "
        "never creates it, so a library on a NAS that is not mounted gets nothing. Empty: cdport "
        "asks on first use (suggesting the desktop's music folder) and saves the answer here. "
        "-l DIR overrides it for one run."
    ),
    "library_layout": (
        "Where an album goes inside the library: {albumartist} comes from the tags, {folder} is "
        "the album folder's own name. '/' separates folder levels; the values are made safe as "
        "folder names, so 'AC/DC' cannot add a level."
    ),
    "lyrics_mode": (
        "\"ask\" (each run, automatic preselected), \"auto\" (lyrembed --auto: embed confident "
        "matches without questions), \"interactive\" (choose for each track on lyrembed's page in "
        "the browser) or \"skip\"."
    ),
    "editor": "Tag editor to offer by default: a key from \"editors\", or \"skip\".",
    "editors": (
        "Tag editors, by key. \"commands\" lists alternatives; the first whose program (and, "
        "for 'flatpak run', the app) is installed is used. An argument that is exactly "
        "\"{files}\" becomes one argument per track; \"{dir}\" is replaced by the album folder. "
        "Flatpak editors get the files via --file-forwarding and @@ ... @@, because their sandbox "
        "may not see the rip folder. Add your own entries here; the built-in ones stay."
    ),
    "cyanrip": {
        "channel": (
            "\"release\" installs the latest release (a distribution package where there is one, "
            "else a source build of the newest vX.Y.Z tag). \"master\" builds the master branch "
            "from source into ~/.local, also on systems with a package; use it when the release does "
            "not build against your FFmpeg. At start cdport offers to update an outdated cyanrip, "
            "and to switch a release to master."
        ),
        "path": (
            "Path to the cyanrip program. Empty: search PATH, then ~/.local/bin (with channel "
            "master ~/.local/bin first, where that build goes)."
        ),
        "device": "CD drive, e.g. /dev/sr0. Empty: the drive cdport finds an audio CD in.",
        "offset": (
            "Drive read offset in samples (-s). cyanrip refuses to rip without one, so with null "
            "cdport asks before the first rip: measure it with cyanrip -f (needs a disc in the "
            "AccurateRip database; saved without asking when at least 4 tracks confirm it), type "
            "it in, or use 0 for one rip."
        ),
        "mode": (
            "\"fast\" rips without paranoia (-P none), checks every track against AccurateRip "
            "and rips the tracks that do not match again with -P max; discs not in the "
            "AccurateRip database are ripped securely. \"secure\" always uses cyanrip's paranoia "
            "(-P max): about twice as slow, every block read in overlapping, verified pieces. "
            "--rip-mode overrides it for one run, p in the disc menu for one disc."
        ),
        "deemphasis": (
            "true (cyanrip's default) undoes preemphasis on discs flagged with it, since players "
            "ignore the flag. false passes -W: bit-exact, but such discs then sound too bright."
        ),
        "replaygain": "Write ReplayGain tags (tags only, the audio is unchanged). false passes -K.",
        "eject": "Eject the disc after a successful rip (-Q).",
        "dir_scheme": (
            "Album folder naming scheme (-D), relative to the rip folder; see cyanrip's README. "
            "Empty: cyanrip's own default, which adds \" [FLAC]\"."
        ),
        "extra_args": "More cyanrip options, one list element per argument, e.g. [\"-H\"].",
    },
    "lyrembed": {
        "path": "Path to the lyrembed program. Empty: search PATH, then ~/.local/bin.",
        "extra_args": "More lyrembed options, e.g. [\"--color\", \"never\"].",
        "server": (
            "A lyrembed running as a server, e.g. on a NAS that holds the music library: its "
            "address, such as \"https://nas.local:8443\". Empty: the lyrembed on this computer. With "
            "a server the lyrics step comes after the move into the library, which the server can "
            "see; an album outside the library (kept in the rip folder, or opened from elsewhere) gets its lyrics from the lyrembed here, if "
            "there is one."
        ),
        "server_key": (
            "cdport's key for that server: a line \"NAME KEY\" in the server's "
            "LYREMBED_API_KEYS_FILE (see lyrembed's README, \"The network API\")."
        ),
    },
    "cyanrip_source_dir": (
        "Source checkout of a cyanrip built by cdport (Fedora). Set by the installer; "
        "prefilled when rebuilding."
    ),
    "cyanrip_build_dir": "Meson build folder of that source build. Set by the installer.",
    "language": (
        "The language of the page and of the messages in the terminal: \"system\" follows the system's, "
        "\"en\" is English, \"de\" German. --help, D-Bus and the lines other programs read stay English."
    ),
    "color": "\"auto\", \"always\" or \"never\". auto honours NO_COLOR and non-terminal output.",
    "check_for_updates": (
        "Look for a newer cdport at every start, in the background (asks GitHub through git), "
        "and offer to update it with pipx at the next start. cdport --update looks right away."
    ),
}

EXAMPLE_ABOUT = [
    "cdport does NOT read this file. It lists every setting with its built-in default.",
    "To change settings, create ~/.config/cdport/config.json (or pass --config FILE)",
    "with only the keys you want to change; everything else keeps its default. Example:",
    "{ \"library_dir\": \"~/Music\", \"cyanrip\": { \"offset\": 6 } }",
    "Keys starting with an underscore, like this one, are comments and ignored.",
]

# Settings whose default is None but which accept a value of this type.
_NULLABLE: dict[tuple[str, ...], type] = {("cyanrip", "offset"): int}
# What an entry in "editors" holds; a user's own editor is checked against it.
_EDITOR_KEYS = ("name", "commands")
# bool is a subclass of int in Python, but "offset": true is no offset.
_NOT_NULLABLE_TYPES = (bool,)

LYRICS_MODES = ("ask", "auto", "interactive", "skip")
RIP_MODES = ("fast", "secure")


class ConfigError(Exception):
    """A config file exists but cannot be used."""


def example_config() -> dict[str, Any]:
    """The content of config.example.json: the defaults, each value preceded by
    an '_<key>' explanation, which load_config ignores, so a copy still works."""
    example: dict[str, Any] = {"_about": EXAMPLE_ABOUT}
    for key, default in DEFAULT_CONFIG.items():
        help_text = SETTING_HELP[key]
        if isinstance(help_text, dict):
            section: dict[str, Any] = {}
            for sub_key, value in default.items():
                section[f"_{sub_key}"] = help_text[sub_key]
                section[sub_key] = copy.deepcopy(value)
            example[key] = section
        else:
            example[f"_{key}"] = help_text
            example[key] = copy.deepcopy(default)
    return example


def write_example(path: Path) -> None:
    """Regenerate the example after changing a default or its help text:

        python -c 'from pathlib import Path; from cdport import config;
                   config.write_example(Path("config.example.json"))'

    test_example_config_is_current fails until that is done.
    """
    path.write_text(_dump(example_config()) + "\n", encoding="utf-8")


def _dump(value: Any, level: int = 0) -> str:
    """JSON with short lists of plain values on one line, so each editor
    command reads as one command instead of one argument per line."""
    pad, inner = "  " * level, "  " * (level + 1)
    if isinstance(value, dict) and value:
        items = [f"{inner}{json.dumps(k, ensure_ascii=False)}: {_dump(v, level + 1)}" for k, v in value.items()]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(value, list) and value:
        one_line = json.dumps(value, ensure_ascii=False)
        if all(not isinstance(v, (dict, list)) for v in value) and len(one_line) <= 100:
            return one_line
        return "[\n" + ",\n".join(inner + _dump(v, level + 1) for v in value) + "\n" + pad + "]"
    return json.dumps(value, ensure_ascii=False)


def _config_base() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base)
    base = os.environ.get("XDG_CONFIG_HOME")
    return Path(base) if base else Path.home() / ".config"


def old_config_dir() -> Path:
    """Where cdimport (the old name) kept its settings."""
    return _config_base() / OLD_NAME


def config_dir() -> Path:
    """Per-user config folder: XDG on Linux, %APPDATA% on Windows. Until
    move_old_config has moved cdimport's folder, that one, so settings are
    never lost to a move that failed."""
    new, old = _config_base() / NAME, old_config_dir()
    # A symlink there (a dotfile manager's) counts too: it is not moved, but
    # its settings must not be dropped.
    if not new.exists() and old.is_dir():
        return old
    return new


def move_old_config() -> tuple[bool, str] | None:
    """Move cdimport's config folder to cdport's, once, and leave a symlink
    in its place: Jewelcase may read ~/.config/cdimport/config.json. Returns
    (worked, what to tell the user), or None when there was nothing to move.
    A failed move leaves everything where it was, and config_dir keeps
    using the old folder."""
    old, new = old_config_dir(), _config_base() / NAME
    if new.exists() or new.is_symlink() or old.is_symlink() or not old.is_dir():
        return None
    try:
        old.rename(new)
    except OSError as exc:
        return False, tr("Could not move your settings from {old} to {new} ({reason}); using them where they are.",
                         old=old, new=new, reason=exc)
    if sys.platform == "win32":
        return True, tr("cdimport is now cdport: moved your settings from {old} to {new}.", old=old, new=new)
    try:
        old.symlink_to(NAME, target_is_directory=True)
    except OSError as exc:
        return False, tr("cdimport is now cdport: moved your settings from {old} to {new}, but could not leave a "
                         "link at the old place ({reason}); Jewelcase looks for them there.", old=old, new=new, reason=exc)
    return True, tr("cdimport is now cdport: moved your settings from {old} to {new} (the old place links there).",
                    old=old, new=new)


def program_name() -> str:
    """The name this was started under: the old command (other programs may
    start that one) gets the old wording in the lines other programs read
    (web.serve's address and finished lines), everything else the new."""
    return OLD_NAME if Path(sys.argv[0]).stem == OLD_NAME else NAME


def default_config_path() -> Path:
    return config_dir() / "config.json"


def runtime_dir() -> Path:
    """cdport's per-user folder for short-lived files (drive locks, the
    cover preview): shared by every cdport of that user whatever its
    rip folder (-w), private to the user, and emptied at logout. It
    keeps the old name, cdimport, so an install under that name still
    ripping and cdport see each other's drive locks (disc.hold)."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_dir():
        return Path(runtime) / OLD_NAME
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"{OLD_NAME}-{uid}"


def make_runtime_dir() -> Path:
    path = runtime_dir()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _merge(base: dict[str, Any], override: dict[str, Any], path: tuple[str, ...],
           problems: list[str]) -> None:
    """Merge override into base in place, checking each value's type.

    Type checks happen here because a wrong type (a string where a list
    belongs) would otherwise surface as a confusing crash deep inside a step.
    """
    for key, value in override.items():
        if str(key).startswith("_"):
            continue  # comment
        where = ".".join(path + (key,))
        # "editors" is open-ended: users add their own entries.
        if key not in base and path != ("editors",):
            problems.append(tr("unknown setting '{setting}'", setting=where))
            continue
        current = base.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            _merge(current, value, path + (key,), problems)
            continue
        if path == ("editors",) and current is None:
            # An editor of the user's own: the same keys as the built-in ones.
            if not isinstance(value, dict):
                problems.append(tr("'{setting}' must be an object with \"name\" and \"commands\"", setting=where))
                continue
            unknown = [k for k in value if not str(k).startswith("_") and k not in _EDITOR_KEYS]
            if unknown:
                problems.extend(tr("unknown setting '{setting}'", setting=f"{where}.{k}") for k in unknown)
                value = {k: v for k, v in value.items() if k not in unknown}
        elif current is None:
            expected = _NULLABLE.get(path + (key,))
            if expected and value is not None and (not isinstance(value, expected)
                                                   or isinstance(value, _NOT_NULLABLE_TYPES)):
                problems.append(tr("'{setting}' must be {type} or null", setting=where, type=expected.__name__))
                continue
        elif type(value) is not type(current):
            problems.append(tr("'{setting}' must be {type}, not {given}", setting=where, type=type(current).__name__,
                               given=type(value).__name__))
            continue
        base[key] = copy.deepcopy(value)


def validate(cfg: dict[str, Any]) -> list[str]:
    """Check values whose type is right but whose content is not."""
    return [message for _, message in _value_problems(cfg)]


def _value_problems(cfg: dict[str, Any]) -> list[tuple[tuple[str, ...], str]]:
    """validate()'s problems, each with the setting it is about."""
    problems: list[tuple[tuple[str, ...], str]] = []
    if cfg["cyanrip"]["channel"] not in ("release", "master"):
        problems.append((("cyanrip", "channel"), tr("'cyanrip.channel' must be \"release\" or \"master\"")))
    if cfg["cyanrip"]["mode"] not in RIP_MODES:
        problems.append((("cyanrip", "mode"), tr("'cyanrip.mode' must be \"fast\" or \"secure\"")))
    if cfg["language"] not in (i18n.SYSTEM, *i18n.languages()):
        problems.append((("language",), tr("'language' must be one of {choices}",
                                           choices=", ".join((i18n.SYSTEM, *i18n.languages())))))
    if cfg["lyrics_mode"] not in LYRICS_MODES:
        problems.append((("lyrics_mode",), tr("'lyrics_mode' must be one of {choices}", choices=", ".join(LYRICS_MODES))))
    for key, entry in cfg["editors"].items():
        commands = entry.get("commands") if isinstance(entry, dict) else None
        if not (isinstance(commands, list) and commands
                and all(isinstance(c, list) and c and all(isinstance(a, str) for a in c) for c in commands)):
            problems.append((("editors", key), tr("'{setting}' must be a list of commands, each a list of strings",
                                                  setting=f"editors.{key}.commands")))
        elif not isinstance(entry.get("name", key), str):
            problems.append((("editors", key), tr("'{setting}' must be a string", setting=f"editors.{key}.name")))
    if cfg["editor"] != "skip" and cfg["editor"] not in cfg["editors"]:
        problems.append((("editor",), tr("'editor' is '{editor}', which is not in 'editors' (or use \"skip\")",
                                         editor=cfg["editor"])))
    try:
        cfg["library_layout"].format(albumartist="a", folder="f")
    except (KeyError, IndexError, ValueError) as exc:
        problems.append((("library_layout",), tr("'library_layout' may only use {names} ({reason})",
                                                 names="{albumartist}, {folder}", reason=exc)))
    scheme = cfg["cyanrip"]["dir_scheme"]
    # cdport finds the rip inside its own staging folder; an absolute
    # scheme would put it somewhere else.
    if scheme and (os.path.isabs(scheme) or scheme.startswith("~")):
        problems.append((("cyanrip", "dir_scheme"),
                         tr("'cyanrip.dir_scheme' must be relative (it is placed in the rip folder)")))
    server = cfg["lyrembed"]["server"]
    if server and not re.fullmatch(r"https?://[^/\s]+/?", server):
        problems.append((("lyrembed", "server"),
                         tr("'lyrembed.server' must be an address such as \"https://nas.local:8443\"")))
    elif server and not cfg["lyrembed"]["server_key"]:
        # Attributed to "server": its default (the lyrembed here) settles it,
        # an empty key's default would not.
        problems.append((("lyrembed", "server"),
                         tr("'lyrembed.server' needs 'lyrembed.server_key', cdport's key for that server")))
    for tool in ("cyanrip", "lyrembed"):
        if not all(isinstance(a, str) for a in cfg[tool]["extra_args"]):
            problems.append(((tool, "extra_args"), tr("'{setting}' must contain strings only", setting=f"{tool}.extra_args")))
    return problems


def _restore_default(cfg: dict[str, Any], where: tuple[str, ...]) -> None:
    """Undo one setting: back to its default, or gone if it has none (a user's editor)."""
    default: Any = DEFAULT_CONFIG
    for key in where:
        default = default.get(key, _MISSING) if isinstance(default, dict) else _MISSING
    parent = cfg
    for key in where[:-1]:
        parent = parent[key]
    if default is _MISSING:
        parent.pop(where[-1], None)
    else:
        parent[where[-1]] = copy.deepcopy(default)


_MISSING = object()


def load_config(path: Path | None = None) -> tuple[dict[str, Any], list[str]]:
    """Return the merged config and warnings.

    An explicit path that cannot be used is fatal (the user asked for that
    file). At the default location a typo never blocks ripping a CD: a file
    that is not JSON only warns and falls back to the defaults, and a
    setting with a wrong value is reported and replaced by its default,
    while the others (folders, drive offset) still apply.
    """
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    explicit = path is not None
    path = path or default_config_path()
    if not path.exists():
        if explicit:
            raise ConfigError(tr("config file not found: {file}", file=path))
        return cfg, []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(tr("the top level must be an object"))
    except (OSError, ValueError) as exc:
        message = tr("cannot read config file {file}: {reason}", file=path, reason=exc)
        if explicit:
            raise ConfigError(message) from exc
        return copy.deepcopy(DEFAULT_CONFIG), [tr("{problem} - using the defaults", problem=message)]

    problems: list[str] = []
    _merge(cfg, loaded, (), problems)  # leaves a value of the wrong type at its default
    found = _value_problems(cfg)
    if explicit and (problems or found):
        raise ConfigError(tr("problems in {file}:", file=path) + "\n  " + "\n  ".join(problems + [m for _, m in found]))
    # Restoring one setting can uncover another ("editor" naming a removed
    # editor), so check again until nothing is left.
    while found:
        problems += [message for _, message in found]
        for where, _ in found:
            _restore_default(cfg, where)
        found = _value_problems(cfg)
    if problems:
        return cfg, [tr("problems in {file}:", file=path) + "\n  " + "\n  ".join(problems)
                     + "\n  " + tr("These settings use their defaults; the others apply.")]
    return cfg, []


def choose_language(path: Path | None = None) -> None:
    """Use the setting's language, else the system's. The config is read
    here only for that: its problems are reported when it is read for the
    run, then in that language."""
    i18n.set_default(i18n.choose(i18n.SYSTEM, i18n.environment()))
    try:
        cfg, _ = load_config(path)
    except ConfigError:
        return
    i18n.set_default(i18n.choose(cfg["language"], i18n.environment()))


def remember(path: Path, values: dict[str, Any]) -> None:
    """Save settings in the user's config file, keeping everything else.

    Nested dicts are merged, so {"cyanrip": {"offset": 6}} keeps the user's
    other cyanrip settings. Raises ValueError for a file that is not a JSON
    object: rewriting it would destroy whatever the user meant to write there.
    """
    data: dict[str, Any] = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(tr("the top level is not an object"))
    _update_nested(data, values)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _update_nested(target: dict[str, Any], values: dict[str, Any]) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _update_nested(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def music_dir_suggestion() -> str:
    """The desktop's music folder (XDG_MUSIC_DIR, e.g. ~/Musik on a German
    system), else ~/Music. Only a suggestion for the first-run question."""
    base = os.environ.get("XDG_CONFIG_HOME")
    dirs_file = (Path(base) if base else Path.home() / ".config") / "user-dirs.dirs"
    try:
        lines = dirs_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []  # not a freedesktop system, or no such file
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key == "XDG_MUSIC_DIR":
            value = value.strip().strip('"')
            if value.startswith("$HOME"):
                return "~" + value[len("$HOME"):]
            return value
    return "~/Music"


def expand(path: str | Path) -> Path:
    """Expand ~ and environment variables; config paths are written by hand."""
    return Path(os.path.expandvars(os.path.expanduser(str(path))))
