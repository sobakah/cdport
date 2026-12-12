"""Output and prompts: in the terminal, or through another front end.

Every message and question of cdport goes through this module. Without a
front end (the default) it writes to the terminal and reads answers there.
With one set by use() - the browser page - each call is handed to it with
its plain content (prompt, options, default; label and value), and how it
looks is the front end's business.
"""

from __future__ import annotations

import glob
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable

from .i18n import tr

# The stdlib module is POSIX-only; on Windows pyreadline3 may stand in, else
# prompts work without prefill and completion.
try:  # pragma: no cover - platform dependent
    import readline as _readline
except ImportError:  # pragma: no cover
    try:
        import pyreadline3 as _readline  # type: ignore[no-redef]
    except ImportError:
        _readline = None

_ANSI = {
    "reset": "\033[0m", "bold": "\033[1m", "dim": "\033[2m", "underline": "\033[4m",
    "red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m", "blue": "\033[34m",
    "cyan": "\033[36m",
}
# Marks at the start of a message, so its kind shows without colour too.
OK, WARN, FAIL, SKIP = "✓", "!", "✗", "–"
# A link never ends in sentence punctuation: "see https://x.org/a." links /a.
_URL = re.compile(r"(?:https?|file)://[^\s)\]]*[^\s)\].,;:!?'\"]")
# Width of the label column in field() and check().
LABEL_WIDTH = 10
_color = False


class Jump(Exception):
    """The user went elsewhere instead of answering (a page's step bar or
    Start button): raised by the open question, or a pause, and caught by
    the flow where *target* begins. Targets: "start" (the start of a run:
    a disc or another album), and the album's "cover", "tags", "lyrics"
    and "finish". Only a front end raises it, and only for a target the
    flow offered with navigation(); the terminal has no such way."""

    def __init__(self, target: str) -> None:
        super().__init__(target)
        self.target = target


class Front:
    """A front end other than the terminal. message() gets every kind of
    output (step, info, success, warn, error, dim, field, check, gap,
    tool_start, tool_end) with its text and details; the questions block
    until they are answered, like input() does."""

    def message(self, kind: str, text: str = "", **details: object) -> None:
        raise NotImplementedError

    def tool_output(self, data: bytes) -> None:
        """Raw output of an external tool (cyanrip), as it comes."""
        raise NotImplementedError

    def handoff(self, url: str) -> bool:
        """The running tool's page is at *url* (lyrembed on a server: cdport
        knows the address, no output names it). True when this front end
        switches its tab there."""
        return False

    def wants_pty(self) -> bool:
        """Whether tools should write to a pseudo-terminal; they buffer their
        progress display in a pipe."""
        return True

    def ask(self, prompt: str, default: str = "") -> str:
        raise NotImplementedError

    def confirm(self, prompt: str, default: bool = True) -> bool:
        raise NotImplementedError

    def choose(self, prompt: str, options: list[tuple[str, str]], default: str | None = None,
               info: dict | None = None) -> str:
        """*info* carries what only a page can show, such as a picture per option."""
        raise NotImplementedError

    def ask_edit(self, prompt: str, prefill: str = "") -> str:
        raise NotImplementedError

    def ask_path(self, prompt: str, prefill: str = "", folders: bool = False) -> str:
        """*folders*: the answer is a folder, which a page lets the user
        pick from a list."""
        raise NotImplementedError

    def wait_for_enter(self, prompt: str) -> None:
        raise NotImplementedError

    def pause(self, seconds: float) -> None:
        """Wait while nothing is asked (polling for a disc). Raises
        KeyboardInterrupt when the front end stops meanwhile, as Ctrl+C
        does in the terminal."""
        time.sleep(seconds)

    def supports(self, feature: str) -> bool:
        """Whether this front end has *feature* ("tag_editor") of its own."""
        return False

    def edit_tags(self, folder: Path, moved: Callable[[Path], None] | None = None) -> tuple[Path, str]:
        """Let the user edit the album's tags; returns the album's folder,
        which follows a changed album name, and what next: "done", or
        "cover" to change the cover first and come back. *moved* gets the
        new folder at once on each save that renames it: the flow may be
        stopped before the editor returns."""
        raise NotImplementedError

    def navigation(self, album: dict | None, targets: tuple[str, ...]) -> None:
        """Where the flow is: the album it works on (folder, name, and each
        step's state) and where the user may go instead of answering (see
        Jump). The terminal has its step headings; a page shows this."""


_front: Front | None = None


def use(front: Front | None) -> None:
    """Send output and questions to *front*; None is the terminal again."""
    global _front
    _front = front


def in_terminal() -> bool:
    """True when no front end is set: output and questions use the terminal."""
    return _front is None


def tool_output(data: bytes) -> None:
    """An external tool's output: copied to the terminal as it is."""
    if _front is not None:
        _front.tool_output(data)
        return
    # Behind a pipe print() buffers: what it holds goes first, or the
    # tool's output would come out above the lines written before it.
    sys.stdout.flush()
    sys.stdout.buffer.write(data)
    sys.stdout.flush()


def pause(seconds: float) -> None:
    """Wait *seconds*; a front end can end it with KeyboardInterrupt."""
    if _front is not None:
        _front.pause(seconds)
        return
    time.sleep(seconds)


def supports(feature: str) -> bool:
    """Whether the front end offers *feature* (the terminal offers none)."""
    return _front is not None and _front.supports(feature)


def edit_tags(folder: Path, moved: Callable[[Path], None] | None = None) -> tuple[Path, str]:
    """The front end's own tag editor; only call it when supports("tag_editor")."""
    if _front is None:
        raise RuntimeError("the terminal has no tag editor of its own")
    return _front.edit_tags(folder, moved)


def navigation(album: Path | None = None, steps: dict[str, str] | None = None, now: str = "",
               targets: tuple[str, ...] = ()) -> None:
    """Tell the front end the album being worked on (None: none), its steps'
    states ("done", "skipped", "open"), the step running *now*, and the
    places the user may jump to (Jump). The terminal shows nothing."""
    if _front is None:
        return
    info = None
    if album is not None:
        info = {"folder": str(album), "name": album.name, "path": tilde(album), "steps": dict(steps or {}), "now": now}
    _front.navigation(info, tuple(targets))


def wants_pty() -> bool:
    if _front is not None:
        return _front.wants_pty()
    return sys.stdout.isatty()


def setup_color(mode: str) -> None:
    """Decide once whether to colour output: "auto", "always" or "never"."""
    global _color
    mode = mode.lower()
    if mode == "always":
        _color = True
    elif mode == "never":
        _color = False
    else:
        # no-color.org: only a non-empty value counts.
        _color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    if _color and sys.platform == "win32":  # pragma: no cover - platform dependent
        os.system("")  # enables ANSI sequences in the Windows console


def style(text: str, *names: str) -> str:
    if not _color:
        return text
    return "".join(_ANSI[n] for n in names) + text + _ANSI["reset"]


# Whether the last line written was empty, so gap() never doubles a blank line.
_blank = True


def _print(text: str = "", *, err: bool = False) -> None:
    global _blank
    print(text, file=sys.stderr if err else sys.stdout)
    _blank = text == ""


def gap() -> None:
    """One blank line between blocks (step, menu, tool output), but never two."""
    if _front is not None:
        _front.message("gap")
        return
    if not _blank:
        _print()


def links(text: str, *outer: str) -> str:
    """Underline web and file links and make them clickable (OSC 8), in
    terminals that support it; others show the plain underlined link.

    outer is the style of the surrounding text, restored after each link.
    """
    if not _color:
        return text
    restore = "".join(_ANSI[n] for n in outer)

    def link(match: re.Match[str]) -> str:
        url = match.group(0)
        return (f"\033]8;;{url}\033\\" + _ANSI["blue"] + _ANSI["underline"] + url
                + _ANSI["reset"] + restore + "\033]8;;\033\\")
    return _URL.sub(link, text)


def _styled(text: str, *names: str) -> str:
    return style(links(text, *names), *names) if names else links(text)


def step(number: int | None, title: str, key: str = "") -> None:
    """A section heading: the numbered steps, and others without a number,
    which a front end tells apart by *key* ("start", "cover", "summary"),
    as the title is translated."""
    if _front is not None:
        _front.message("step", title, number=number, **({"key": key} if key else {}))
        return
    label = f"{number}. {title}" if number is not None else title
    gap()
    _print(style(f"── {label} ", "bold", "cyan") + style("─" * max(0, 53 - len(label)), "dim"))


def _marked(mark: str, msg: str, *names: str) -> str:
    """mark before the first line; later lines indented to the text."""
    first, *rest = msg.split("\n")
    lines = [style(mark, "bold", *names) + " " + _styled(first, *names)]
    lines += ["  " + _styled(line, *names) for line in rest]
    return "\n".join(lines)


def info(msg: str) -> None:
    if _front is not None:
        _front.message("info", msg)
        return
    _print(links(msg))


def success(msg: str, topic: str = "") -> None:
    """*topic* names what succeeded for a front end that reacts to it
    ("cover": the page shows the new cover); the text is no key, it is
    translated."""
    if _front is not None:
        _front.message("success", msg, **({"topic": topic} if topic else {}))
        return
    _print(_marked(OK, msg, "green"))


def warn(msg: str) -> None:
    if _front is not None:
        _front.message("warn", msg)
        return
    _print(_marked(WARN, msg, "yellow"))


def error(msg: str) -> None:
    if _front is not None:
        _front.message("error", msg)
        return
    _print(_marked(FAIL, msg, "red"), err=True)


def dim(msg: str) -> None:
    if _front is not None:
        _front.message("dim", msg)
        return
    _print(_styled(msg, "dim"))


def field(label: str, value: object) -> None:
    """One "label  value" line of an aligned list (summary, folders)."""
    if _front is not None:
        _front.message("field", str(value), label=label)
        return
    # Indented like check()'s labels, so both kinds of line form one list.
    _print("    " + style(_column(label), "dim") + links(str(value)))


def _column(label: str) -> str:
    """*label* padded to the label column, and never without a space after
    it: a translated label can be as long as the column ("Bibliothek")."""
    return f"{label:<{LABEL_WIDTH}}" if len(label) < LABEL_WIDTH else f"{label} "


def check(label: str, value: str, ok: bool | None, note: str = "") -> None:
    """One line of a checklist: ✓ found, ! missing or broken, – skipped.

    note goes on its own dimmed line below, aligned with the value.
    """
    if _front is not None:
        _front.message("check", value, label=label, ok=ok, note=note)
        return
    mark, colour = (OK, "green") if ok else (SKIP, "dim") if ok is None else (WARN, "yellow")
    _print(f"  {style(mark, 'bold', colour)} {style(_column(label), 'bold')}{links(value)}")
    for line in note.split("\n") if note else []:
        _print(" " * (4 + LABEL_WIDTH) + _styled(line, "dim"))


def tool_start(name: str, command: str = "", handoff: bool = False) -> None:
    """A frame line above an external tool's output, which otherwise runs
    straight into cdport's own text. *handoff*: the tool opens a page of
    its own and prints its address, which a front end may switch to."""
    if _front is not None:
        _front.message("tool_start", command, name=name, handoff=handoff)
        return
    gap()
    _print(style("╭─ ", "dim") + style(name, "bold") + (style(f"  {command}", "dim") if command else ""))


def tool_handoff(url: str) -> bool:
    """Hand the tab to the running tool's page at *url*, if a front end
    shows cdport (tool_start with handoff=True); False in the terminal."""
    return _front is not None and _front.handoff(url)


def tool_end(name: str, code: int | None) -> None:
    """The closing frame line, with how the tool ended (None: failed, the
    message follows)."""
    if _front is not None:
        _front.message("tool_end", "", name=name, code=code)
        return
    if code == 0:
        status = style(tr("done"), "green")
    else:
        status = style(tr("failed") if code is None else tr("exit code {code}", code=code), "yellow")
    _print(style("╰─ ", "dim") + style(name, "dim") + " " + status)
    gap()


def _prompt(text: str, default: str = "") -> str:
    """The input prompt: question bold, default dimmed.

    readline counts every byte of the prompt as screen width unless escape
    codes are wrapped in \\001...\\002; without that, editing a long answer
    garbles the line.
    """
    if not _color:
        return f"{text} [{default}]: " if default else f"{text}: "
    def wrap(codes: str) -> str:
        return f"\001{codes}\002" if _readline is not None else codes
    reset = wrap(_ANSI["reset"])
    out = wrap(_ANSI["bold"]) + text + reset
    if default:
        out += " " + wrap(_ANSI["dim"]) + f"[{default}]" + reset
    return out + ": "


def _answered() -> None:
    global _blank
    _blank = False


def ask(prompt: str, default: str = "") -> str:
    """Read one line; EOF (Ctrl+D) counts as Ctrl+C, so a closed stdin
    cannot loop forever on a prompt."""
    if _front is not None:
        return _front.ask(prompt, default)
    try:
        answer = input(_prompt(prompt, default)).strip()
        _answered()
    except EOFError:
        print()
        raise KeyboardInterrupt from None
    return answer or default


def confirm(prompt: str, default: bool = True) -> bool:
    if _front is not None:
        return _front.confirm(prompt, default)
    # Translators: the keys of yes and no, the default's in capitals. Both
    # languages' keys are understood: y and j mean yes.
    hint = tr("Y/n") if default else tr("y/N")
    while True:
        try:
            answer = input(_prompt(prompt, hint)[:-2] + " ").strip().lower()
            _answered()
        except EOFError:
            print()
            raise KeyboardInterrupt from None
        if not answer:
            return default
        if answer in ("y", "yes", "j", "ja", tr("yes").lower()):
            return True
        if answer in ("n", "no", "nein", tr("no").lower()):
            return False
        warn(tr("Please answer y or n."))


def choose(prompt: str, options: list[tuple[str, str]], default: str | None = None,
           info: dict | None = None) -> str:
    """Show lettered options and return the chosen key.

    Options are (key, description). Enter picks the default when there is one.
    *info* is for other front ends (pictures per option, see web.py); the
    terminal shows the descriptions only.
    """
    if _front is not None:
        return _front.choose(prompt, options, default, info)
    gap()
    width = max(len(k) for k, _ in options)
    for key, description in options:
        marker = style("›", "bold", "green") if key == default else " "
        first, *rest = description.split("\n")
        _print(f" {marker} {style(f'{key:<{width}}', 'bold', 'cyan')}  {links(first)}")
        for line in rest:  # details such as a link, aligned with the text
            _print(" " * (width + 5) + _styled(line.strip(), "dim"))
    keys = {k for k, _ in options}
    while True:
        answer = ask(prompt, default or "").lower()
        if answer in keys:
            return answer
        warn(tr("Please type one of: {keys}", keys=", ".join(k for k, _ in options)))


def wait_for_enter(prompt: str) -> None:
    if _front is not None:
        _front.wait_for_enter(prompt)
        return
    ask(prompt)


def _complete_path(text: str, state: int) -> str | None:
    # glob.escape: folder names like "Album [FLAC]" are not character classes.
    matches = sorted(glob.glob(glob.escape(os.path.expanduser(text)) + "*"))
    results = [m + os.sep if os.path.isdir(m) else m for m in matches]
    return results[state] if state < len(results) else None


def ask_edit(prompt: str, prefill: str = "") -> str:
    """Ask for text with the answer prefilled and editable, where an empty
    answer means something: ask() would return its default instead."""
    if _front is not None:
        return _front.ask_edit(prompt, prefill)
    hook = getattr(_readline, "set_startup_hook", None)
    insert = getattr(_readline, "insert_text", None)
    if not (hook and insert):
        if prefill:
            info(tr("Before: {text}", text=prefill))
        return ask(prompt)
    try:
        hook(lambda: insert(prefill))
        try:
            answer = input(_prompt(prompt)).strip()
            _answered()
            return answer
        except EOFError:
            print()
            raise KeyboardInterrupt from None
    finally:
        hook(None)


def ask_path(prompt: str, prefill: str = "", folders: bool = False) -> str:
    """Ask for a path with the answer prefilled and editable, and Tab completion.

    Without readline the prefill is shown in brackets and an empty answer
    accepts it. With readline an empty answer means the user cleared the line.
    *folders*: a folder is asked for; a page offers a list to pick it from.
    """
    if _front is not None:
        return _front.ask_path(prompt, prefill, folders) if folders else _front.ask_path(prompt, prefill)
    hook = getattr(_readline, "set_startup_hook", None)
    insert = getattr(_readline, "insert_text", None)
    if not (hook and insert):
        return ask(prompt, prefill)
    old_completer = _readline.get_completer()
    old_delims = _readline.get_completer_delims()
    try:
        hook(lambda: insert(prefill))
        _readline.set_completer(_complete_path)
        _readline.set_completer_delims("\t\n")  # spaces belong to the path
        _readline.parse_and_bind("tab: complete")
        try:
            answer = input(_prompt(prompt)).strip()
            _answered()
            return answer
        except EOFError:
            print()
            raise KeyboardInterrupt from None
    finally:
        hook(None)
        _readline.set_completer(old_completer)
        _readline.set_completer_delims(old_delims)


def tilde(path: str | os.PathLike[str]) -> str:
    """Show a path under the home folder as ~/..., shorter to read and edit."""
    text = str(path)
    home = os.path.expanduser("~")
    if text == home or text.startswith(home + os.sep):
        return "~" + text[len(home):]
    return text
