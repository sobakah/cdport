"""Tests for cdport. No network, no drive, no real external tools."""

import copy
import os
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cdport import app, cli, config, cover, covertool, disc, install, library, lyrics, musicbrainz, proc, rip, selfupdate, state, tags, tools, ui  # noqa: E402
from cdport.config import STAGING_PREFIX, STATE_FILE_NAME  # noqa: E402


@pytest.fixture(autouse=True)
def in_english(monkeypatch):
    """The suite runs alike under every locale: English, unless a test asks
    for another language (lyrembed's fixture)."""
    from cdport import i18n
    for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "C.UTF-8")
    i18n.set_default("en")
    yield
    i18n.set_default("en")
    i18n.use("")


@pytest.fixture(autouse=True)
def private_dirs(tmp_path, tmp_path_factory, monkeypatch):
    """Keep the update-check cache, config search and drive locks away from
    the real home, so a test run never sees (or blocks) a real rip."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config-home"))
    # Not inside tmp_path: some tests expect it to hold only what they made.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path_factory.mktemp("runtime")))


# Real programs a test must never start: they read the drive, eject it, go
# online or change the system. Test doubles are started by path, not by name.
REAL_TOOLS = {"cyanrip", "eject", "udevadm", "lyrembed", "flatpak", "kid3", "picard", "git",
              "dnf", "sudo", "apt", "pacman", "zypper", "meson", "ninja", "pipx", "pkg-config"}


@pytest.fixture(autouse=True)
def no_real_tools(monkeypatch, tmp_path_factory):
    """Fail a test that would run one of the real tools (a fake that no
    longer matched once let cyanrip open the drive)."""
    real_popen = subprocess.Popen
    test_dirs = tmp_path_factory.getbasetemp().resolve()

    class GuardedPopen(real_popen):
        def __init__(self, args, *rest, **kwargs):
            program = Path(str(args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]))
            if program.name in REAL_TOOLS and not program.resolve().is_relative_to(test_dirs):
                raise AssertionError(f"test tried to run the real {program}: {args}")
            super().__init__(args, *rest, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)


@pytest.fixture(autouse=True)
def no_real_drive(monkeypatch, tmp_path_factory):
    """Fail a test that would open the real drive's tray: disc.eject tries
    the ioctl before util-linux's eject, which no_real_tools catches, so a
    fast rip whose eject was not faked once reached /dev/sr0."""
    real_ioctl_eject = disc._ioctl_eject
    test_dirs = tmp_path_factory.getbasetemp().resolve()

    def guarded(device):
        if not Path(device).resolve().is_relative_to(test_dirs):
            raise AssertionError(f"test tried to eject the real drive {device}")
        return real_ioctl_eject(device)
    monkeypatch.setattr(disc, "_ioctl_eject", guarded)


@pytest.fixture(autouse=True)
def no_update_check(monkeypatch):
    """The check for a newer cdport asks GitHub: never in tests, unless a
    test fakes its answer itself (the cache is private_dirs' business)."""
    def offline(timeout=30):
        raise selfupdate.UpdateError("no network in tests")
    monkeypatch.setattr(selfupdate, "latest", offline)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail a test that would reach MusicBrainz or the Cover Art Archive:
    since a rip looks up ISRCs, any ripped file with a release ID would.
    Tests fake cover.http_get, or urlopen themselves to test http_get."""
    def offline(request, timeout=None):
        raise AssertionError(f"test tried to go online: {getattr(request, 'full_url', request)}")
    monkeypatch.setattr(cover.urllib.request, "urlopen", offline)


@pytest.fixture(autouse=True)
def not_in_a_container(monkeypatch, tmp_path):
    """The suite runs alike on the host and in a toolbox: no container and
    no image-based host, unless a test makes them (toolbox)."""
    from cdport import container
    for name in ("TOOLBOX_ENV", "CONTAINER_ENV", "HOST_ROOT", "OSTREE_BOOTED"):
        monkeypatch.setattr(container, name, tmp_path / f"not-{name.lower()}")
    monkeypatch.delenv("CONTAINER_ID", raising=False)


@pytest.fixture
def toolbox(monkeypatch, tmp_path):
    """Running in a toolbox called "my box", with toolbox in the host's /usr/bin."""
    from cdport import container
    (tmp_path / "toolboxenv").touch()
    (tmp_path / "containerenv").write_text('engine="podman-5.6"\nname="my box"\nid="abc"\n')
    host_bin = tmp_path / "host" / "usr" / "bin"
    host_bin.mkdir(parents=True)
    (host_bin / "toolbox").touch()
    monkeypatch.setattr(container, "TOOLBOX_ENV", tmp_path / "toolboxenv")
    monkeypatch.setattr(container, "CONTAINER_ENV", tmp_path / "containerenv")
    monkeypatch.setattr(container, "HOST_ROOT", tmp_path / "host")
    return container


def default_cfg():
    return copy.deepcopy(config.DEFAULT_CONFIG)


def make_flac(path: Path, **tag_values: str) -> Path:
    """A header-only FLAC file mutagen can tag."""
    import mutagen.flac

    streaminfo = (4096).to_bytes(2, "big") * 2 + b"\0" * 6
    packed = (44100 << 44) | (1 << 41) | (15 << 36)  # rate, channels-1, bits-1, 0 samples
    streaminfo += packed.to_bytes(8, "big") + b"\0" * 16
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(streaminfo).to_bytes(3, "big") + streaminfo)
    audio = mutagen.flac.FLAC(path)
    for key, value in tag_values.items():
        audio[key] = value
    audio.save()
    return path


def feed_input(monkeypatch, answers):
    """Answer prompts in order; running out fails the test instead of hanging."""
    answers = list(answers)

    def fake_input(prompt=""):
        if not answers:
            raise AssertionError(f"unexpected prompt: {prompt!r}")
        return answers.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    return answers


# --- config ------------------------------------------------------------------
def test_partial_config_keeps_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"work_dir": "~/Rips", "cyanrip": {"offset": 6}}', encoding="utf-8")
    cfg, warnings = config.load_config(path)
    assert warnings == []
    assert cfg["work_dir"] == "~/Rips"
    assert cfg["cyanrip"]["offset"] == 6
    assert cfg["cyanrip"]["eject"] is True
    assert config.DEFAULT_CONFIG["cyanrip"]["offset"] is None  # defaults not mutated


@pytest.mark.parametrize("content, fragment", [
    ('{"cyanrip": {"offset": "6"}}', "cyanrip.offset"),
    ('{"cyanrip": {"extra_args": "-H"}}', "cyanrip.extra_args"),
    ('{"lyrics_mode": "sometimes"}', "lyrics_mode"),
    ('{"editor": "audacity"}', "editor"),
    ('{"workdir": "~/x"}', "unknown setting 'workdir'"),
    ('{"cyanrip": {"dir_scheme": "/music/{album}"}}', "dir_scheme"),
    ('{"library_layout": "{artist}/{folder}"}', "library_layout"),
    ('{"editors": {"mine": {"commands": "tageditor"}}}', "editors.mine.commands"),
])
def test_invalid_explicit_config_is_fatal(tmp_path, content, fragment):
    path = tmp_path / "config.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(config.ConfigError, match=fragment.replace("{", r"\{").replace(".", r"\.")):
        config.load_config(path)


def test_broken_default_config_warns_and_uses_defaults(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(config, "default_config_path", lambda: path)
    cfg, warnings = config.load_config()
    assert warnings and "using the defaults" in warnings[0]
    assert cfg == config.DEFAULT_CONFIG


def test_bad_settings_fall_back_alone(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "work_dir": "~/Rips", "library_dir": "~/Musik", "lyrics_mode": "sometimes",
        "cyanrip": {"offset": 6, "mode": "quick", "eject": "yes"},
        "editors": {"mine": {"commands": "tageditor"}, "named": {"name": 3, "commands": [["x"]]}},
        "editor": "mine"}), encoding="utf-8")
    monkeypatch.setattr(config, "default_config_path", lambda: path)
    cfg, warnings = config.load_config()
    # The folders and the offset still apply: no first-run questions, no new measurement.
    assert (cfg["work_dir"], cfg["library_dir"], cfg["cyanrip"]["offset"]) == ("~/Rips", "~/Musik", 6)
    assert cfg["lyrics_mode"] == "ask" and cfg["cyanrip"]["mode"] == "fast" and cfg["cyanrip"]["eject"] is True
    assert "mine" not in cfg["editors"] and "named" not in cfg["editors"] and cfg["editor"] == "eartag"
    for fragment in ("lyrics_mode", "cyanrip.mode", "cyanrip.eject", "editors.mine.commands",
                     "editors.named.name", "'editor' is 'mine'", "the others apply"):
        assert fragment in warnings[0]


@pytest.mark.parametrize("content, fragment", [
    ('{"cyanrip": {"offset": true}}', "cyanrip.offset"),
    ('{"editors": {"mine": {"name": null, "commands": [["x"]]}}}', "editors.mine.name"),
    ('{"lyrembed": {"extra_args": [1]}}', "lyrembed.extra_args"),
])
def test_more_invalid_values(tmp_path, content, fragment):
    path = tmp_path / "config.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(config.ConfigError, match=fragment.replace(".", r"\.")):
        config.load_config(path)


def test_missing_explicit_config_is_fatal(tmp_path):
    with pytest.raises(config.ConfigError):
        config.load_config(tmp_path / "missing.json")


def test_user_can_add_editor_and_comments_are_ignored(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"_note": "mine", "editor": "puddletag",
                                "editors": {"puddletag": {"name": "puddletag", "commands": [["puddletag", "{dir}"]]}}}),
                    encoding="utf-8")
    cfg, warnings = config.load_config(path)
    assert cfg["editor"] == "puddletag"
    assert "eartag" in cfg["editors"]


def test_example_config_is_current():
    path = Path(__file__).resolve().parent.parent / "config.example.json"
    expected = config._dump(config.example_config()) + "\n"
    assert path.read_text(encoding="utf-8") == expected, (
        "config.example.json is out of date; regenerate it as described in config.write_example")


def test_copied_example_config_loads_as_defaults(tmp_path):
    source = Path(__file__).resolve().parent.parent / "config.example.json"
    copy_path = tmp_path / "config.json"
    copy_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    cfg, warnings = config.load_config(copy_path)
    assert warnings == []
    assert cfg == config.DEFAULT_CONFIG


def test_every_setting_has_help_and_no_help_is_stale():
    assert set(config.SETTING_HELP) == set(config.DEFAULT_CONFIG)
    for key, help_text in config.SETTING_HELP.items():
        if isinstance(help_text, dict):
            assert set(help_text) == set(config.DEFAULT_CONFIG[key]), key


# --- terminal output ---------------------------------------------------------
def test_marks_lists_and_menus_without_colour(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_color", False)
    monkeypatch.setattr(ui, "_blank", True)
    ui.warn("first\nsecond")
    ui.check("lyrembed", "not found", False, "To install: pipx")
    ui.check("Lyrics", "skipped", None)
    ui.field("Album", "~/Musik/A")
    ui.gap()
    ui.gap()
    feed_input(monkeypatch, ["s"])
    ui.choose("Rip this disc", [("10", "a release\n      https://musicbrainz.org/release/x"), ("s", "search")])
    assert capsys.readouterr().out.split("\n") == [
        "! first",
        "  second",
        "  ! lyrembed  not found",
        "              To install: pipx",
        "  – Lyrics    skipped",
        "    Album     ~/Musik/A",
        "",                       # one gap, not two; choose() adds none after it
        "   10  a release",
        "       https://musicbrainz.org/release/x",
        "   s   search",
        "",
    ]


def test_colour_links_and_readline_safe_prompt(monkeypatch):
    monkeypatch.setattr(ui, "_color", True)
    linked = ui.links("see https://x.org/a here", "dim")
    assert "\x1b]8;;https://x.org/a\x1b\\" in linked and linked.endswith("\x1b]8;;\x1b\\ here")
    assert "\x1b[0m\x1b[2m" in linked  # the dim text after the link stays dim
    if ui._readline is not None:
        assert ui._prompt("Rip", "r").count("\x01") == 4  # every escape code is wrapped
    monkeypatch.setattr(ui, "_color", False)
    assert ui.links("https://x.org") == "https://x.org" and ui._prompt("Rip", "r") == "Rip [r]: "


def test_links_leave_sentence_punctuation_out(monkeypatch):
    monkeypatch.setattr(ui, "_color", True)
    text = ui.links("Drives are listed at https://www.accuraterip.com/driveoffsets.htm; one marked. "
                    "See https://x.org/a/b. (https://y.org/c?d=1+2)")
    assert "\033]8;;https://www.accuraterip.com/driveoffsets.htm\033\\" in text
    assert "\033]8;;https://x.org/a/b\033\\" in text and "\033]8;;https://y.org/c?d=1+2\033\\" in text


# --- disc --------------------------------------------------------------------
def test_udev_audio_disc():
    props = disc.parse_udev_properties(
        "ID_CDROM=1\nID_CDROM_MEDIA=1\nID_CDROM_MEDIA_TRACK_COUNT_AUDIO=12\nID_VENDOR=ASUS\nID_MODEL=SDRW-08D2S-U\n")
    drive = disc.drive_from_udev("/dev/sr0", props)
    assert drive.has_audio and drive.status == "audio" and drive.audio_tracks == 12
    assert "12 tracks" in drive.describe() and "ASUS" in drive.describe()


@pytest.mark.parametrize("props, status", [
    ({"ID_CDROM": "1"}, "empty"),
    ({"ID_CDROM": "1", "ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_TRACK_COUNT_DATA": "1"}, "data"),
    ({"ID_CDROM": "1", "ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_TRACK_COUNT_AUDIO": "10",
      "ID_CDROM_MEDIA_TRACK_COUNT_DATA": "1"}, "mixed"),
])
def test_udev_other_states(props, status):
    assert disc.drive_from_udev("/dev/sr0", props).status == status


def test_linux_drives_falls_back_to_ioctl_without_udevadm(tmp_path, monkeypatch):
    (tmp_path / "sr0").mkdir()
    (tmp_path / "sda").mkdir()
    monkeypatch.setattr(disc.proc, "capture", lambda cmd, timeout=10: None)
    monkeypatch.setattr(disc, "_ioctl_status", lambda device: "audio")
    drives = disc._linux_drives(tmp_path)
    assert [(d.device, d.status) for d in drives] == [("/dev/sr0", "audio")]


def test_linux_drives_uses_udev(tmp_path, monkeypatch):
    (tmp_path / "sr1").mkdir()
    out = "ID_CDROM=1\nID_CDROM_MEDIA=1\nID_CDROM_MEDIA_TRACK_COUNT_AUDIO=3\n"
    monkeypatch.setattr(disc.proc, "capture",
                        lambda cmd, timeout=10: subprocess.CompletedProcess(cmd, 0, out, ""))
    monkeypatch.setattr(disc, "_ioctl_status", lambda device: pytest.fail("ioctl used despite udev"))
    assert disc._linux_drives(tmp_path)[0].audio_tracks == 3


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="fcntl backend is Linux-only")
def test_ioctl_status_maps_codes(monkeypatch):
    import fcntl
    monkeypatch.setattr(disc.os, "open", lambda path, flags: 99)
    monkeypatch.setattr(disc.os, "close", lambda fd: None)
    monkeypatch.setattr(fcntl, "ioctl", lambda fd, req, arg: 105)
    assert disc._ioctl_status("/dev/sr0") == "mixed"

    def denied(path, flags):
        raise PermissionError("denied")
    monkeypatch.setattr(disc.os, "open", denied)
    assert disc._ioctl_status("/dev/sr0") == "unknown"


def test_drive_lock_keeps_a_second_cdport_off_the_drive(tmp_path):
    assert disc.busy("/dev/sr0") is None
    with disc.hold("/dev/sr0"):
        assert disc.busy("/dev/sr0") == f"/dev/sr0 is in use by another cdport (process {os.getpid()})"
        assert disc.busy("/dev/sr1") is None
        with pytest.raises(disc.DriveBusy):
            with disc.hold("/dev/sr0"):
                pass
    assert disc.busy("/dev/sr0") is None
    # Another name for the same drive shares its lock.
    (tmp_path / "sr7").write_text("")
    (tmp_path / "cdrom").symlink_to(tmp_path / "sr7")
    with disc.hold(str(tmp_path / "sr7")):
        assert disc.busy(str(tmp_path / "cdrom"))


def test_drive_lock_held_by_another_process(tmp_path):
    import subprocess
    child = ("import sys, time; from cdport import disc\n"
             "with disc.hold('/dev/sr0'):\n    print('locked', flush=True); time.sleep(30)\n")
    proc_ = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE, text=True,
                             cwd=Path(__file__).resolve().parent.parent)
    try:
        assert proc_.stdout.readline().strip() == "locked"
        assert f"(process {proc_.pid})" in disc.busy("/dev/sr0")
    finally:
        proc_.kill()
        proc_.wait()
    assert disc.busy("/dev/sr0") is None  # the lock ends with the process


def test_find_disc_leaves_a_busy_drive_alone(tmp_path, monkeypatch, capsys):
    session = offset_session(tmp_path)
    drives = [disc.Drive("/dev/sr0", "ASUS", "audio", 6), disc.Drive("/dev/sr1", "LG", "audio", 10)]
    monkeypatch.setattr(app.disc, "find_drives", lambda: list(drives))
    with disc.hold("/dev/sr0"):
        assert app.find_disc(session) == "/dev/sr1"  # the only free one, no question
        drives.pop()
        feed_input(monkeypatch, ["q"])
        with pytest.raises(app.Quit):
            app.find_disc(session)
    out = capsys.readouterr().out
    assert "/dev/sr0 is in use by another cdport" in out and "wait for a disc or a free drive" in out


def test_disc_step_holds_the_drive_until_the_rip_is_done(tmp_path, monkeypatch):
    session = offset_session(tmp_path)
    monkeypatch.setattr(app, "find_disc", lambda s: "/dev/sr0")
    seen = []

    def preview_and_rip(session, device):
        seen.append(disc.busy(device))
        return state.AlbumState(tmp_path)
    monkeypatch.setattr(app, "preview_and_rip", preview_and_rip)
    app.disc_and_rip(session)
    assert seen[0] and "another cdport" in seen[0]
    assert disc.busy("/dev/sr0") is None


def test_eject_waits_for_a_busy_drive_then_falls_back(tmp_path, monkeypatch):
    import errno as errno_
    import fcntl
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux backend")
    device = tmp_path / "sr0"
    device.write_text("")
    answers = []

    def ioctl(fd, request, arg):
        assert request == disc.CDROMEJECT
        code = answers.pop(0)
        if code:
            raise OSError(code, os.strerror(code))
    monkeypatch.setattr(fcntl, "ioctl", ioctl)
    monkeypatch.setattr(disc.time, "sleep", lambda s: None)
    fallback = []
    monkeypatch.setattr(disc.shutil, "which", lambda name: "/usr/bin/eject")
    monkeypatch.setattr(disc.proc, "capture", lambda cmd, timeout=10: fallback.append(cmd) or
                        SimpleNamespace(returncode=fallback_code[0], stderr="eject: unable to eject"))
    fallback_code = [0]
    answers[:] = [errno_.EBUSY, errno_.EBUSY, 0]  # busy twice (udev looking), then free
    assert disc.eject(str(device)) is None and fallback == []
    answers[:] = [errno_.EIO]  # not a busy drive: no waiting, straight to util-linux eject
    assert disc.eject(str(device)) is None and fallback == [["eject", str(device)]]
    answers[:] = [errno_.EBUSY] * disc.EJECT_ATTEMPTS
    fallback_code[0] = 1
    problem = disc.eject(str(device))
    assert "busy" in problem.lower() and "eject: unable to eject" in problem


# --- tools -------------------------------------------------------------------
def test_os_release_parsing(tmp_path):
    path = tmp_path / "os-release"
    path.write_text('# comment\nID=fedora\nID_LIKE="rhel centos"\nVERSION_ID=45\n', encoding="utf-8")
    assert tools.read_os_release(path) == {"ID": "fedora", "ID_LIKE": "rhel centos", "VERSION_ID": "45"}


def test_flatpak_command_needs_installed_app(monkeypatch):
    calls = []
    monkeypatch.setattr(tools.shutil, "which", lambda name: f"/usr/bin/{name}")

    def capture(cmd, timeout=10):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "not installed")
    monkeypatch.setattr(tools.proc, "capture", capture)
    cmd = config.DEFAULT_CONFIG["editors"]["eartag"]["commands"][0]
    assert not tools.command_available(cmd)
    assert calls == [["flatpak", "info", "app.drey.EarTag"]]
    assert tools.command_available(["kid3", "{dir}"])  # not flatpak: PATH is enough


def test_flatpak_app_id_skips_option_values():
    assert tools._flatpak_app_id(["flatpak", "run", "--arch", "x86_64", "org.musicbrainz.Picard", "{dir}"]) \
        == "org.musicbrainz.Picard"
    assert tools._flatpak_app_id(["flatpak", "run", "--arch=x86_64", "--user", "app.drey.EarTag"]) == "app.drey.EarTag"
    assert tools._flatpak_app_id(["flatpak", "run", "--branch"]) is None


def test_find_editor_takes_first_available_command(monkeypatch):
    monkeypatch.setattr(tools, "command_available", lambda cmd: cmd[0] == "flatpak")
    editor = tools.find_editor(default_cfg(), "kid3")
    assert editor.command[0] == "flatpak" and editor.name == "Kid3"



def test_a_missing_editor_falls_back_to_an_installed_one(monkeypatch):
    monkeypatch.setattr(tools, "command_available", lambda cmd: cmd[0] == "kid3")
    cfg = default_cfg()
    assert tools.find_editor(cfg, "eartag") is None
    assert tools.editor_or_fallback(cfg, "eartag").key == "kid3"
    monkeypatch.setattr(tools, "command_available", lambda cmd: False)
    assert tools.editor_or_fallback(cfg, "eartag") is None

def test_executable_found_in_local_bin(tmp_path, monkeypatch):
    local = tmp_path / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "cyanrip").write_text("")
    monkeypatch.setattr(tools.shutil, "which", lambda name: None)
    monkeypatch.setattr(tools.Path, "home", lambda: tmp_path)
    assert tools.find_cyanrip(default_cfg()) == str(local / "cyanrip")
    cfg = default_cfg()
    cfg["cyanrip"]["path"] = str(tmp_path / "missing")
    assert tools.find_cyanrip(cfg) is None  # a configured path is not second-guessed


# --- rip ---------------------------------------------------------------------
def test_cyanrip_args_defaults():
    args = rip.cyanrip_args(default_cfg(), device="/dev/sr0")
    assert args[:2] == ["-d", "/dev/sr0"]
    assert "-Q" in args and "-W" not in args and "-K" not in args  # cyanrip's deemphasis stays on
    assert args[args.index("-D") + 1] == config.DEFAULT_CONFIG["cyanrip"]["dir_scheme"]


def test_cyanrip_args_options():
    cfg = default_cfg()
    cfg["cyanrip"].update(deemphasis=False, replaygain=False, eject=False, offset=6, dir_scheme="",
                          extra_args=["-H"])
    args = rip.cyanrip_args(cfg, release="2")
    assert args == ["-s", "6", "-R", "2", "-W", "-K", "-H"]
    info = rip.cyanrip_args(cfg, release="2", no_musicbrainz=True, info_only=True)
    assert info == ["-s", "6", "-N", "-I", "-H"]


def fake_cyanrip(files, code=0):
    """proc.run_tail stand-in that creates files relative to cwd, like cyanrip."""
    def run_tail(cmd, cwd=None, lines=3, keep_bytes=8192):
        for name in files:
            target = Path(cwd) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x")
        return code, []
    return run_tail


def test_rip_moves_album_out_of_staging(tmp_path, monkeypatch):
    monkeypatch.setattr(rip.proc, "run_tail", fake_cyanrip(["Album/01 - A.flac", "Album/Album.log"]))
    folder, leftover = rip.rip("cyanrip", default_cfg(), tmp_path)
    assert folder == tmp_path / "Album"
    assert (folder / "01 - A.flac").exists() and (folder / "Album.log").exists()
    assert leftover is None
    assert not list(tmp_path.glob(STAGING_PREFIX + "*"))


def test_rip_never_overwrites_existing_album(tmp_path, monkeypatch):
    (tmp_path / "Album").mkdir()
    monkeypatch.setattr(rip.proc, "run_tail", fake_cyanrip(["Album/01.flac"]))
    folder, _ = rip.rip("cyanrip", default_cfg(), tmp_path)
    assert folder.name == "Album (2)"


def test_rip_keeps_leftovers_and_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(rip.proc, "run_tail", fake_cyanrip(["Artist/Album/01.flac", "stray.log"]))
    folder, leftover = rip.rip("cyanrip", default_cfg(), tmp_path)
    assert folder == tmp_path / "Album"
    assert leftover is not None and (leftover / "stray.log").exists()

    monkeypatch.setattr(rip.proc, "run_tail", fake_cyanrip(["Other/01.flac"], code=1))
    with pytest.raises(rip.RipError, match="exit code 1"):
        rip.rip("cyanrip", default_cfg(), tmp_path)
    assert not (tmp_path / "Other").exists()  # partial rip stays in staging


def test_rip_without_audio_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(rip.proc, "run_tail", fake_cyanrip(["Album/cover.jpg"]))
    with pytest.raises(rip.RipError, match="no audio files"):
        rip.rip("cyanrip", default_cfg(), tmp_path)


# --- tags --------------------------------------------------------------------
def test_expand_command(tmp_path):
    files = [tmp_path / "1.flac", tmp_path / "2.flac"]
    cmd = tags.expand_command(["flatpak", "run", "app", "@@", "{files}", "@@", "--dir={dir}"], tmp_path, files)
    assert cmd == ["flatpak", "run", "app", "@@", str(files[0]), str(files[1]), "@@", f"--dir={tmp_path}"]


def test_missing_tags_and_album_artist(tmp_path):
    good = make_flac(tmp_path / "01.flac", artist="IU", title="Love wins all", albumartist="IU")
    bad = make_flac(tmp_path / "02.flac", artist="IU")
    (tmp_path / "cover.jpg").write_text("x")
    files = tags.audio_files(tmp_path)
    assert files == [good, bad]
    assert tags.missing_tags(files) == [(bad, ["title"])]
    assert tags.album_artist(files) == "IU"


def test_tag_check_mentions_album_artist_setting(tmp_path, capsys):
    make_flac(tmp_path / "01.flac", title="Blueming", albumartist="IU")  # no track artist
    assert not app.check_tags(tmp_path)
    out = capsys.readouterr().out
    assert "01.flac: no artist" in out and "prefer_album_artist" in out


def test_broken_file_raises_tag_read_error(tmp_path):
    broken = tmp_path / "01.flac"
    broken.write_bytes(b"fLaC garbage")
    with pytest.raises(tags.TagReadError):
        tags.read_tags(broken)


# --- state -------------------------------------------------------------------
def test_state_round_trip_and_discovery(tmp_path):
    album_dir = tmp_path / "Album"
    album_dir.mkdir()
    album = state.AlbumState(album_dir)
    album.mark("rip")
    album.mark("tags", skipped=True)
    loaded = state.load(album_dir)
    assert loaded.done == ["rip"] and loaded.skipped == ["tags"]
    assert loaded.next_step() == "lyrics"
    assert [a.folder for a in state.unfinished_albums(tmp_path)] == [album_dir]
    loaded.mark("tags")  # done later after all
    assert state.load(album_dir).skipped == []


def test_folder_without_state_starts_after_rip(tmp_path):
    assert state.load(tmp_path).next_step() == "tags"


def test_leftover_staging(tmp_path):
    (tmp_path / f"{STAGING_PREFIX}20261011-120000").mkdir()
    (tmp_path / "Album").mkdir()
    assert [p.name for p in state.leftover_staging(tmp_path)] == [f"{STAGING_PREFIX}20261011-120000"]


# --- library / lyrics --------------------------------------------------------
def test_destination_sanitises_tag_values(tmp_path):
    dest = library.destination(tmp_path, "{albumartist}/{folder}", Path("/x/Back in Black"), "AC/DC")
    assert dest == tmp_path / "AC_DC" / "Back in Black"
    assert library.destination(tmp_path, "{folder}", Path("/x/A"), "") == tmp_path / "A"


def test_move_refuses_existing(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / "dest").mkdir()
    with pytest.raises(library.MoveError):
        library.move_album(src, tmp_path / "dest", tmp_path)
    (tmp_path / "lib").mkdir()
    library.move_album(src, tmp_path / "lib" / "Artist" / "Album", tmp_path / "lib")
    assert (tmp_path / "lib" / "Artist" / "Album").is_dir() and not src.exists()


def test_move_never_creates_the_library_itself(tmp_path):
    # A NAS that is not mounted leaves an empty mount point; "~/mnt/nas" for
    # "/mnt/nas" a new local folder. Neither may quietly take the album.
    src = tmp_path / "src"
    src.mkdir()
    library_dir = tmp_path / "mnt" / "nas" / "Music"
    with pytest.raises(library.MoveError, match="does not exist"):
        library.move_album(src, library_dir / "Artist" / "Album", library_dir)
    assert src.is_dir() and not (tmp_path / "mnt").exists()
    with pytest.raises(library.MoveError, match="not inside"):
        library.move_album(src, tmp_path / "elsewhere", src)


def test_lyrembed_command(tmp_path):
    cfg = default_cfg()
    cfg["lyrembed"]["extra_args"] = ["--color", "never"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "auto") == [
        "lyrembed", str(tmp_path), "--auto", "--color", "never"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "interactive")[2:] == ["--color", "never"]


# --- proc --------------------------------------------------------------------
def test_run_waits_for_child_after_ctrl_c(monkeypatch):
    class FakePopen:
        waits = 0

        def __init__(self, cmd, cwd=None):
            pass

        def wait(self, timeout=None):
            FakePopen.waits += 1
            if FakePopen.waits == 1:
                raise KeyboardInterrupt
            return 130

        def terminate(self):
            pytest.fail("child terminated although it exited in time")

    monkeypatch.setattr(proc.subprocess, "Popen", FakePopen)
    with pytest.raises(KeyboardInterrupt):
        proc.run(["cyanrip"])
    assert FakePopen.waits == 2


def test_launch_reports_early_failure():
    launched = proc.launch([sys.executable, "-c", "import sys; sys.stderr.write('no display'); sys.exit(1)"],
                           settle_seconds=10)
    assert launched.failure() == "no display"
    ok = proc.launch([sys.executable, "-c", "pass"], settle_seconds=10)
    assert ok.failure() is None  # single-instance apps exit 0 at once


# --- whole runs --------------------------------------------------------------
@pytest.fixture
def album_dir(tmp_path):
    folder = tmp_path / "work" / "Album"
    folder.mkdir(parents=True)
    make_flac(folder / "01.flac", artist="IU", title="Blueming", albumartist="IU")
    return folder


def run_cli(tmp_path, monkeypatch, argv, *, lyrembed=None, editor=None):
    monkeypatch.setattr(tools, "find_cyanrip", lambda cfg: None)
    # A route that never prompts, so these runs skip the install offer.
    monkeypatch.setattr(install, "choose_route", lambda *a, **k: install.Route("download", "later"))
    # The fake tools only exist as names, and the cover offer has tests of its own.
    monkeypatch.setattr(tools, "start_problem", lambda cmd: None)
    monkeypatch.setattr(app, "offer_cover", lambda folder: None)
    monkeypatch.setattr(tools, "find_lyrembed", lambda cfg: lyrembed)
    monkeypatch.setattr(tools, "find_editor", lambda cfg, key: editor)
    monkeypatch.setattr(tools, "available_editors", lambda cfg: [editor] if editor else [])
    (tmp_path / "lib").mkdir(exist_ok=True)  # cdport never creates the library
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"work_dir": str(tmp_path / "work"), "library_dir": str(tmp_path / "lib")}),
                        encoding="utf-8")
    return cli.main(["--config", str(cfg_path), "--color", "never"] + argv)


RELEASE_ID = "c4716917-5064-48a8-a63b-00d024f57743"


def disc_folder(folder, disc, tracks, release=RELEASE_ID, cover=b"same cover"):
    """One disc of a two-disc album as cyanrip names it."""
    folder.mkdir(parents=True)
    for n in range(1, tracks + 1):
        make_flac(folder / f"{disc}.{n:02} - T{n}.flac", album="Young Forever", albumartist="BTS",
                  artist="BTS", title=f"T{n}", discnumber=str(disc), totaldiscs="2",
                  musicbrainz_albumid=release)
    (folder / f"Young Forever CD{disc}.cue").write_text(f"cue {disc}")
    (folder / "cover.jpg").write_bytes(cover)
    return folder


def test_second_disc_joins_the_first_in_the_library(tmp_path, monkeypatch, capsys):
    library_folder = disc_folder(tmp_path / "lib" / "BTS" / "Young Forever", 1, 2)
    second = disc_folder(tmp_path / "work" / "Young Forever", 2, 2)
    (second / "Young Forever CD2.log").write_text("log 2")
    state.AlbumState(second, done=["rip", "tags", "lyrics"]).save()
    session = app.new_session(dict(default_cfg(), library_dir=str(tmp_path / "lib")), app.Options(),
                              tmp_path / "config.json")
    session.work_dir = tmp_path / "work"
    session.library_dir = tmp_path / "lib"
    album = state.load(second)
    answers = feed_input(monkeypatch, [""])  # Enter: add the disc
    assert app.finish_step(session, album) and answers == []
    names = sorted(p.name for p in library_folder.iterdir())
    assert names == ["1.01 - T1.flac", "1.02 - T2.flac", "2.01 - T1.flac", "2.02 - T2.flac",
                     "Young Forever CD1.cue", "Young Forever CD2.cue", "cover.jpg"]
    assert not second.exists()  # nothing left in the working folder, not even the state file
    assert (tmp_path / "work" / "logs" / "Young Forever CD2.log").read_text() == "log 2"
    assert "It holds disc 1 of this album; this is disc 2." in capsys.readouterr().out


def test_disc_merge_is_only_offered_when_it_is_safe(tmp_path):
    there = disc_folder(tmp_path / "lib", 1, 1)
    assert library.plan_disc_merge(disc_folder(tmp_path / "same-disc", 1, 1), there) is None
    assert library.plan_disc_merge(disc_folder(tmp_path / "other", 2, 1, release="x"), there) is None
    with pytest.raises(library.MoveError, match="cover.jpg already exists with other content"):
        library.plan_disc_merge(disc_folder(tmp_path / "new-cover", 2, 1, cover=b"other"), there)
    plan = library.plan_disc_merge(disc_folder(tmp_path / "ok", 2, 1), there)
    assert plan.discs_there == ["1"] and plan.discs_here == ["2"]
    assert [f.name for f in plan.duplicates] == ["cover.jpg"]
    # Without release IDs, album and album artist decide.
    no_id = tmp_path / "no-id"
    no_id.mkdir()
    make_flac(no_id / "2.01 - A.flac", album="Young Forever", albumartist="BTS", discnumber="2/2")
    assert library.plan_disc_merge(no_id, there).discs_here == ["2"]


def test_disc_merge_without_album_artist_compares_every_track(tmp_path):
    there, here = tmp_path / "lib", tmp_path / "work"
    there.mkdir()
    here.mkdir()
    make_flac(there / "1.01 - A.flac", album="Mix", artist="IU feat. Suga", discnumber="1")
    make_flac(there / "1.02 - B.flac", album="Mix", artist="IU", discnumber="1")
    make_flac(here / "2.01 - C.flac", album="Mix", artist="Zico", discnumber="2")
    make_flac(here / "2.02 - D.flac", album="Mix", artist="IU", discnumber="2")
    assert library.plan_disc_merge(here, there).discs_here == ["2"]  # IU is on both
    make_flac(here / "2.02 - D.flac", album="Mix", artist="Psy", discnumber="2")
    assert library.plan_disc_merge(here, there) is None  # no artist in common


def test_failed_disc_merge_moves_everything_back(tmp_path, monkeypatch):
    there = disc_folder(tmp_path / "lib", 1, 1)
    here = disc_folder(tmp_path / "work", 2, 2)
    plan = library.plan_disc_merge(here, there)
    real_move = library.shutil.move
    moves = []

    def move(source, destination):
        moves.append(source)
        if len(moves) == 2:
            raise OSError(28, "No space left on device")
        return real_move(source, destination)
    monkeypatch.setattr(library.shutil, "move", move)
    with pytest.raises(library.MoveError, match="No space left on device.*stays where it was"):
        library.merge_disc(plan, there)
    assert sorted(p.name for p in there.iterdir()) == ["1.01 - T1.flac", "Young Forever CD1.cue", "cover.jpg"]
    assert len(list(here.glob("*.flac"))) == 2 and (here / "cover.jpg").exists()


def test_existing_folder_to_library(tmp_path, monkeypatch, album_dir):
    # Tags: continue; Finish: move (default); no other run (default).
    answers = feed_input(monkeypatch, ["c", "", ""])
    code = run_cli(tmp_path, monkeypatch, [str(album_dir), "--lyrics", "skip"])
    assert code == 0 and answers == []
    moved = tmp_path / "lib" / "IU" / "Album"
    assert (moved / "01.flac").exists()
    assert not (moved / STATE_FILE_NAME).exists()


def test_an_album_opened_from_elsewhere_stays_where_it_is(tmp_path, monkeypatch, capsys):
    # Only rips are moved: an album from a NAS cdport's library is not on
    # (or anywhere else) is finished where it is. Tags: continue; no move
    # question; then the start's default ends the run.
    folder = tmp_path / "nas" / "Music" / "IU" / "Album"
    folder.mkdir(parents=True)
    make_flac(folder / "01.flac", artist="IU", title="Blueming", albumartist="IU")
    answers = feed_input(monkeypatch, ["c", ""])
    assert run_cli(tmp_path, monkeypatch, [str(folder), "--lyrics", "skip"]) == 0
    assert answers == []
    assert (folder / "01.flac").exists() and not (folder / STATE_FILE_NAME).exists()
    assert list((tmp_path / "lib").iterdir()) == []
    out = capsys.readouterr().out
    assert "stays where it is" in out and "Library folder" not in out


def test_a_library_that_is_not_there_keeps_the_rip(tmp_path, monkeypatch, album_dir, capsys):
    cfg = {**default_cfg(), "work_dir": str(tmp_path / "work"), "library_dir": str(tmp_path / "mnt" / "Music")}
    session = app.new_session(cfg, app.Options(), tmp_path / "config.json")
    album = state.load(album_dir)
    answers = feed_input(monkeypatch, ["m", ""])  # move anyway: refused; then the default, keep
    assert app.finish_step(session, album)
    assert answers == [] and (album_dir / "01.flac").exists() and not (tmp_path / "mnt").exists()
    out, err = capsys.readouterr()
    assert "is not there (is it mounted?)" in out + err and "Move failed" in out + err


def test_after_the_summary_the_start_comes_back(tmp_path, monkeypatch, album_dir, capsys):
    # First the folder; then the start (no ripping: cyanrip is missing),
    # where "o" asks for an album folder, empty goes back, and q ends.
    answers = feed_input(monkeypatch, ["c", "k", "o", "q"])
    monkeypatch.setattr(app.ui, "ask_path", lambda prompt, prefill="", folders=False: "")
    assert run_cli(tmp_path, monkeypatch, [str(album_dir), "--lyrics", "skip"]) == 0
    assert answers == []
    out = capsys.readouterr().out
    assert out.count("Summary") == 1 and out.count("── Start") == 2 and "ripping is off" in out


def test_auto_lyrics_failure_falls_back_to_interactive(tmp_path, monkeypatch, album_dir):
    modes = []

    def fake_run(lyrembed, cfg, folder, mode, romanize=None, return_url=''):
        modes.append(mode)
        return lyrics.EXIT_BATCH_FAILURES if mode == "auto" else lyrics.EXIT_OK
    monkeypatch.setattr(app.lyrics, "run_lyrembed", fake_run)
    # Tags: continue; lyrics: auto; romanize: lyrembed's setting; then: interactive; finish: keep.
    feed_input(monkeypatch, ["c", "a", "", "i", "k", ""])
    code = run_cli(tmp_path, monkeypatch, [str(album_dir)], lyrembed="lyrembed")
    assert code == 0
    assert modes == ["auto", "interactive"]
    assert album_dir.exists() and not (album_dir / STATE_FILE_NAME).exists()


def test_ctrl_c_leaves_resumable_state(tmp_path, monkeypatch, album_dir, capsys):
    def interrupted(lyrembed, cfg, folder, mode, romanize=None, return_url=''):
        raise KeyboardInterrupt
    monkeypatch.setattr(app.lyrics, "run_lyrembed", interrupted)
    feed_input(monkeypatch, ["c", ""])  # tags: continue; romanize: lyrembed's setting
    code = run_cli(tmp_path, monkeypatch, [str(album_dir), "--lyrics", "auto"], lyrembed="lyrembed")
    assert code == 130
    assert "continue with Album" in capsys.readouterr().out
    saved = state.load(album_dir)
    assert saved.next_step() == "lyrics"

    # Next run without a folder offers the unfinished album first.
    monkeypatch.setattr(app.lyrics, "run_lyrembed", lambda *a: lyrics.EXIT_OK)
    feed_input(monkeypatch, ["1", "", "", "k", ""])  # resume; romanize; lyrics: continue; keep; no other run
    assert run_cli(tmp_path, monkeypatch, ["--lyrics", "auto"], lyrembed="lyrembed") == 0
    assert not (album_dir / STATE_FILE_NAME).exists()


def test_editor_is_opened_and_tags_rechecked(tmp_path, monkeypatch, album_dir):
    make_flac(album_dir / "02.flac", artist="IU")  # no title
    editor = tools.Editor("eartag", "Ear Tag", ["eartag", "{files}"])
    launched_with, closed = [], []

    def fake_launch(cmd, settle_seconds=2.0):
        launched_with.append(cmd)
        return SimpleNamespace(failure=lambda: None, close=lambda: closed.append(True))
    monkeypatch.setattr(app.tags.proc, "launch", fake_launch)
    # Tags: open (default), Enter when done, continue, refuse "continue anyway",
    # continue again and accept; finish: keep.
    feed_input(monkeypatch, ["", "", "c", "n", "c", "y", "k", ""])
    code = run_cli(tmp_path, monkeypatch, [str(album_dir), "--lyrics", "skip"], editor=editor)
    assert code == 0
    assert launched_with == [["eartag", str(album_dir / "01.flac"), str(album_dir / "02.flac")]]
    assert closed == [True]                               # its error output is not left open


LS_REMOTE = (
    "b40c1f006a000a8bbd2d7ccc438a17006b9b71a0\trefs/heads/master\n"
    "11fe09435e289f6522ea9e7f8829308472b15704\trefs/tags/v0.9.3\n"
    "171b01effbab83e90919787e3912575b1b650fd1\trefs/tags/v0.9.3.1\n"
    "063d848000000000000000000000000000000000\trefs/tags/v0.10.0-rc1\n"
    "c79e5461ad0c3e339b985d08786f7d096e4b0f1a\trefs/tags/v0.9.2\n"
)


# --- installing cyanrip ------------------------------------------------------
@pytest.mark.parametrize("release, which, kind, command", [
    ({"ID": "fedora"}, {}, "source", None),
    ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, {}, "package", ["apt", "install", "cyanrip"]),
    ({"ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"}, {}, "package", ["zypper", "install", "cyanrip"]),
    ({"ID": "opensuse-leap", "ID_LIKE": "suse opensuse"}, {}, "source", None),
    ({"ID": "endeavouros", "ID_LIKE": "arch"}, {"paru"}, "package", ["paru", "-S", "cyanrip"]),
    ({"ID": "arch"}, set(), "source", None),
])
def test_install_route(monkeypatch, release, which, kind, command):
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    route = install.choose_route(release, platform="linux", which=lambda name: name if name in which else None)
    assert route.kind == kind
    if command:
        assert route.command[-len(command):] == command
        # sudo only for system package managers, never for AUR helpers.
        assert (route.command[0] == "sudo") == (command[0] in ("apt", "zypper"))


def test_install_route_windows():
    assert install.choose_route({}, platform="win32").kind == "download"


def test_missing_libs_asks_pkg_config(monkeypatch):
    asked = []

    def capture(cmd, timeout=10):
        asked.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 1 if "musicbrainz" in cmd[-1] else 0, "", "")
    monkeypatch.setattr(install.proc, "capture", capture)
    assert install.missing_libs(install.REQUIRED_LIBS) == ["libmusicbrainz5"]
    assert "libavcodec >= 59.24.100" in asked
    monkeypatch.setattr(install.proc, "capture", lambda cmd, timeout=10: None)  # no pkg-config
    assert len(install.missing_libs(install.REQUIRED_LIBS)) == len(install.REQUIRED_LIBS)


@pytest.mark.parametrize("rpmfusion, ffmpeg_package", [(True, "ffmpeg-devel"), (False, "pkgconfig(libavcodec)")])
def test_fedora_packages(monkeypatch, rpmfusion, ffmpeg_package):
    monkeypatch.setattr(install.proc, "capture",
                        lambda cmd, timeout=10: subprocess.CompletedProcess(cmd, 0 if rpmfusion else 1, "", ""))
    packages = install.fedora_packages(["meson", "ninja", "libavcodec", "libavutil", "libmusicbrainz5", "libcurl"])
    assert packages[:2] == ["meson", "ninja-build"]
    assert ffmpeg_package in packages and "libmusicbrainz5-devel" in packages and "libcurl-devel" in packages
    if rpmfusion:
        assert packages.count("ffmpeg-devel") == 1


def test_check_source_dir(tmp_path, monkeypatch):
    assert install.check_source_dir(tmp_path / "new") == "clone"
    assert install.check_source_dir(tmp_path) == "clone"  # empty
    (tmp_path / "file.txt").write_text("x")
    assert "not empty" in install.check_source_dir(tmp_path)
    (tmp_path / ".git").mkdir()
    remote = "https://github.com/cyanreg/cyanrip.git\n"
    monkeypatch.setattr(install.proc, "capture", lambda cmd, timeout=10: subprocess.CompletedProcess(cmd, 0, remote, ""))
    assert install.check_source_dir(tmp_path) == "update"
    monkeypatch.setattr(install.proc, "capture",
                        lambda cmd, timeout=10: subprocess.CompletedProcess(cmd, 0, "git@example.org:me/x\n", ""))
    assert "other than cyanrip" in install.check_source_dir(tmp_path)


def test_build_commands(tmp_path):
    source, build = tmp_path / "cyanrip", tmp_path / "out"
    git = ["git", "-C", str(source)]
    release = install.build_commands(source, "clone", build, tag="v0.9.3.1")
    assert [c for c, _ in release[:2]] == [["git", "clone", install.REPO_URL, str(source)],
                                           git + ["checkout", "--detach", "v0.9.3.1"]]
    setup = release[2][0]
    assert setup[:3] == ["meson", "setup", str(build)] and f"--prefix={Path.home() / '.local'}" in setup
    assert "--reconfigure" not in setup

    master_clone = install.build_commands(source, "clone", build)
    assert master_clone[1][0][:2] == ["meson", "setup"]  # a fresh clone is on master already

    (build / "meson-private").mkdir(parents=True)
    update = install.build_commands(source, "update", build)
    assert [c for c, _ in update[:3]] == [git + ["fetch", "--tags", "origin"], git + ["checkout", "master"],
                                          git + ["merge", "--ff-only", "origin/master"]]
    assert "--reconfigure" in update[3][0]
    assert [c[0] for c in update[4:]] == [["meson", "compile", "-C", str(build)],
                                          ["meson", "install", "-C", str(build)]]
    assert all(cwd == source for _, cwd in update[3:])


def test_check_build_dir(tmp_path):
    source = tmp_path / "src"
    assert install.check_build_dir(source / "build", source) is None
    assert "differ" in install.check_build_dir(source, source)
    other = tmp_path / "other"
    (other / "x").mkdir(parents=True)
    assert "not a meson build folder" in install.check_build_dir(other, source)
    (other / "meson-private").mkdir()
    assert install.check_build_dir(other, source) is None


def test_dirs_are_prefilled_with_defaults_and_remembered_folders(monkeypatch):
    asked = []

    def accept(prompt, prefill=""):
        asked.append(prefill)
        return prefill  # the user presses Enter
    monkeypatch.setattr(install.ui, "ask_path", accept)
    monkeypatch.setattr(install, "check_source_dir", lambda path: "clone")
    monkeypatch.setattr(install, "check_build_dir", lambda build, source: None)

    source, state, build = install.ask_dirs(default_cfg())
    assert asked == ["~/.local/src/cyanrip", "~/.local/src/cyanrip/build"]
    assert source == Path.home() / ".local/src/cyanrip" and build == source / "build"

    cfg = default_cfg()
    cfg.update(cyanrip_source_dir="~/Software/Git-Repos/cyanrip", cyanrip_build_dir="/tmp/cyanrip-build")
    asked.clear()
    install.ask_dirs(cfg)
    assert asked == ["~/Software/Git-Repos/cyanrip", "/tmp/cyanrip-build"]


def test_build_prefill_follows_a_changed_source(tmp_path):
    cfg = default_cfg()
    cfg.update(cyanrip_source_dir="/old/cyanrip", cyanrip_build_dir="/old/out")
    assert install._build_prefill(cfg, Path("/new/cyanrip"), "/new/cyanrip") == "/new/cyanrip/build"


def test_cleared_line_cancels(monkeypatch):
    monkeypatch.setattr(install.ui, "ask_path", lambda prompt, prefill="": "")
    assert install.ask_dirs(default_cfg()) is None


def test_ask_path_without_readline_accepts_prefill(monkeypatch):
    monkeypatch.setattr(ui, "_readline", None)
    feed_input(monkeypatch, [""])
    assert ui.ask_path("Folder", "~/x") == "~/x"


def test_tilde():
    assert ui.tilde(Path.home() / "Musik") == "~/Musik"
    assert ui.tilde("/tmp/x") == "/tmp/x"


def test_source_build_on_fedora(tmp_path, monkeypatch):
    """Whole flow with every command mocked: deps via dnf, clone, build, remember."""
    state = {"installed": False}
    ran = []

    def capture(cmd, timeout=10):
        if cmd[0] == "pkg-config":
            ok = state["installed"] or not any(n in cmd[-1] for n in ("musicbrainz", "curl", "qrencode", "chromaprint"))
            return subprocess.CompletedProcess(cmd, 0 if ok else 1, "", "")
        if cmd[:2] == ["git", "ls-remote"]:
            return subprocess.CompletedProcess(cmd, 0, LS_REMOTE, "")
        return subprocess.CompletedProcess(cmd, 0, "", "")  # rpm -q ffmpeg-libs: installed

    def run(cmd, cwd=None):
        ran.append((cmd, cwd))
        if "dnf" in cmd:
            state["installed"] = True
        if cmd[:2] == ["git", "clone"]:
            Path(cmd[-1]).mkdir(parents=True)
        return 0

    monkeypatch.setattr(install.proc, "capture", capture)
    monkeypatch.setattr(install.proc, "run", run)
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(install, "missing_tools", lambda which=None: [] if state["installed"] else ["meson", "ninja"])
    monkeypatch.setattr(install.tools, "find_cyanrip", lambda cfg: "/home/u/.local/bin/cyanrip")
    source = tmp_path / "src" / "cyanrip"
    build = tmp_path / "build" / "cyanrip"
    config_path = tmp_path / "config.json"
    config_path.write_text('{"work_dir": "~/Rips"}', encoding="utf-8")
    # optional libs: no; run dnf: yes; source folder; build folder; run build: yes
    feed_input(monkeypatch, ["n", "", str(source), str(build), ""])

    cfg = default_cfg()
    found = install.install_cyanrip(cfg, config_path, os_release={"ID": "fedora"}, platform="linux")
    assert found == "/home/u/.local/bin/cyanrip"
    assert ran[0][0] == ["sudo", "dnf", "install", "meson", "ninja-build", "libmusicbrainz5-devel", "libcurl-devel"]
    assert [c[0][:2] for c in ran[1:]] == [["git", "clone"], ["git", "-C"], ["meson", "setup"],
                                           ["meson", "compile"], ["meson", "install"]]
    assert ran[2][0][-2:] == ["--detach", "v0.9.3.1"]  # channel "release": the newest tag
    assert all(cwd == source for _, cwd in ran[3:])
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved == {"work_dir": "~/Rips", "cyanrip_source_dir": str(source), "cyanrip_build_dir": str(build)}
    assert ran[3][0][2] == str(build)  # meson setup <build>



def test_build_dependencies_for_each_package_manager(monkeypatch):
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    names = ["ninja", "pkg-config", "libavcodec", "libavutil", "libcdio_paranoia", "libcurl"]
    mint = install.dependency_command({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, names)
    assert mint == ("apt", ["sudo", "apt", "install", "ninja-build", "pkgconf", "libavcodec-dev",
                            "libavutil-dev", "libcdio-paranoia-dev", "libcurl4-openssl-dev"])
    manjaro = install.dependency_command({"ID": "manjaro", "ID_LIKE": "arch"}, names)
    assert manjaro == ("pacman", ["sudo", "pacman", "-S", "--needed", "ninja", "pkgconf", "ffmpeg",
                                  "libcdio-paranoia", "curl"])  # FFmpeg once
    leap = install.dependency_command({"ID": "opensuse-leap", "ID_LIKE": "suse opensuse"}, ["meson", "libavcodec"])
    assert leap == ("zypper", ["sudo", "zypper", "install", "meson", "pkgconfig(libavcodec) >= 59.24.100"])
    assert install.dependency_command({"ID": "gentoo"}, names) is None
    monkeypatch.setattr(install.os, "geteuid", lambda: 0)
    assert install.dependency_command({"ID": "debian"}, ["git"]) == ("apt", ["apt", "install", "git"])


def test_build_dependencies_without_a_known_package_manager_are_listed(monkeypatch, capsys):
    state = {"installed": False}
    monkeypatch.setattr(install, "missing_tools", lambda which=None: [] if state["installed"] else ["meson"])
    monkeypatch.setattr(install, "missing_libs", lambda libs: [])
    ran = []
    monkeypatch.setattr(install.proc, "run", lambda cmd, cwd=None: ran.append(cmd) or 0)

    def enter(prompt=""):
        state["installed"] = True
        return ""
    monkeypatch.setattr("builtins.input", enter)
    assert install.install_dependencies({"ID": "gentoo"})
    assert ran == [] and "program meson" in capsys.readouterr().out


def test_build_dependencies_on_debian_run_apt(monkeypatch):
    state = {"installed": False}
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(install, "missing_tools", lambda which=None: [] if state["installed"] else ["meson"])
    monkeypatch.setattr(install, "missing_libs",
                        lambda libs: [] if state["installed"] or libs is install.OPTIONAL_LIBS else ["libmusicbrainz5"])
    ran = []

    def run(cmd, cwd=None):
        ran.append(cmd)
        state["installed"] = True
        return 0
    monkeypatch.setattr(install.proc, "run", run)
    feed_input(monkeypatch, [""])  # run it: yes
    assert install.install_dependencies({"ID": "debian"})
    assert ran == [["sudo", "apt", "install", "meson", "libmusicbrainz5-dev"]]

def test_source_build_stops_at_failed_command(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "install_dependencies", lambda os_release: True)
    monkeypatch.setattr(install, "remote_info", lambda max_age=0: install.Remote("v0.9.3.1", "b40c1f0aa"))
    monkeypatch.setattr(install.proc, "run", lambda cmd, cwd=None: 1 if cmd[1] == "compile" else 0)
    monkeypatch.setattr(install.proc, "capture", lambda cmd, timeout=10: None)
    feed_input(monkeypatch, [str(tmp_path / "cyanrip"), str(tmp_path / "cyanrip" / "build"), ""])
    config_path = tmp_path / "config.json"
    assert install.build_from_source(default_cfg(), config_path, {"ID": "fedora"}) is None
    assert not config_path.exists()  # nothing remembered for a failed build


def test_remember_keeps_other_settings_and_refuses_broken_files(tmp_path):
    path = tmp_path / "sub" / "config.json"
    config.remember(path, {"cyanrip_source_dir": "~/src/cyanrip"})
    config.remember(path, {"cyanrip_build_dir": "~/src/cyanrip/build"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"cyanrip_source_dir": "~/src/cyanrip",
                                                            "cyanrip_build_dir": "~/src/cyanrip/build"}
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        config.remember(path, {"cyanrip_build_dir": "x"})
    assert path.read_text(encoding="utf-8") == "{broken"


def test_step_0_offers_install_when_cyanrip_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_cyanrip", lambda cfg: None)
    monkeypatch.setattr(tools, "find_lyrembed", lambda cfg: None)
    monkeypatch.setattr(tools, "find_editor", lambda cfg, key: None)
    monkeypatch.setattr(tools, "available_editors", lambda cfg: [])
    monkeypatch.setattr(install, "choose_route", lambda *a, **k: install.Route("source", "build"))
    calls = []
    monkeypatch.setattr(install, "install_cyanrip", lambda cfg, path: calls.append(path) or "/x/cyanrip")
    feed_input(monkeypatch, [""])  # Install cyanrip now? -> yes
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    app.check_tools(session)
    assert calls == [tmp_path / "config.json"] and session.cyanrip == "/x/cyanrip"



# --- a newer cdport ----------------------------------------------------------
REAL_LATEST = selfupdate.latest  # before no_update_check replaces it


def fake_ls_remote(monkeypatch, stdout="", code=0, stderr=""):
    asked = []

    def run(cmd, **kwargs):
        asked.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    monkeypatch.setattr(selfupdate.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(selfupdate.subprocess, "run", run)
    return asked


def test_the_newest_release_tag(monkeypatch):
    refs = "".join(f"abc\trefs/tags/{tag}\n" for tag in ("0.1.0", "0.10.0", "0.9.2", "1.0.0-rc1", "v2.0.0", "x"))
    asked = fake_ls_remote(monkeypatch, refs)
    assert REAL_LATEST() == "0.10.0"  # by number, only plain x.y.z tags
    cmd, kwargs = asked[0]
    assert cmd[-1] == selfupdate.REPO and kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_no_releases_or_no_access(monkeypatch):
    fake_ls_remote(monkeypatch, "abc\trefs/tags/testing\n")
    with pytest.raises(selfupdate.UpdateError, match="no releases"):
        REAL_LATEST()
    fake_ls_remote(monkeypatch, code=128, stderr="fatal: could not read Username for 'https://github.com'\n")
    with pytest.raises(selfupdate.UpdateError, match="^could not read Username"):
        REAL_LATEST()


def test_newer_versions():
    assert selfupdate.newer("1.0.1", "1.0.0") and selfupdate.newer("1.10.0", "1.9.9")
    assert not selfupdate.newer("1.0.0", "1.0.0") and not selfupdate.newer("0.6.0", "1.0.0")
    assert not selfupdate.newer("rubbish", "1.0.0")


def pipx_venv(tmp_path, url, pip_args=()):
    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "pipx_metadata.json").write_text(json.dumps({
        "main_package": {"package": "cdport", "package_or_url": url, "pip_args": list(pip_args)},
        "venv_args": []}), encoding="utf-8")
    return venv


def test_a_pipx_install_is_upgraded_or_stays_pinned(tmp_path):
    how = selfupdate.how_installed("1.1.0", pipx_venv(tmp_path, "git+https://github.com/sobakah/cdport.git"))
    assert how.kind == "pipx" and how.argv[1:] == ["upgrade", "cdport"] and how.command == "pipx upgrade cdport"
    (tmp_path / "venv" / "pipx_metadata.json").unlink()
    (tmp_path / "venv").rmdir()
    how = selfupdate.how_installed("1.1.0", pipx_venv(tmp_path, "git+https://github.com/sobakah/cdport.git@0.6.3"))
    assert how.command == "pipx install --force git+https://github.com/sobakah/cdport.git@1.1.0"


def test_a_checkout_or_another_install_gets_a_command(tmp_path):
    top = tmp_path / "checkout"
    (top / ".git").mkdir(parents=True)
    how = selfupdate.how_installed("1.1.0", tmp_path / "no-venv", top / "cdport")
    assert how.kind == "checkout" and how.argv is None and how.command == f"git -C {top} pull"
    how = selfupdate.how_installed("1.1.0", tmp_path / "no-venv", tmp_path / "site" / "cdport")
    assert how.kind == "other" and how.argv is None and how.command.endswith("cdport.git@1.1.0")


def test_the_answer_is_remembered_for_the_next_start(tmp_path):
    state_file = tmp_path / "self-update.json"
    assert selfupdate.known(state_file) is None
    state_file.write_text("not json", encoding="utf-8")
    assert selfupdate.known(state_file) is None
    assert selfupdate.remember(state_file, "9.0.0") is None
    assert selfupdate.known(state_file) == "9.0.0"
    assert selfupdate.remember(state_file, config.__version__) is None
    assert selfupdate.known(state_file) is None  # not newer than this cdport


def test_restart_command(monkeypatch, tmp_path):
    script = tmp_path / "cdport"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(script), "--web"])
    assert selfupdate.restart_argv() == [str(script), "--web"]
    monkeypatch.setattr(sys, "argv", ["/somewhere/cdport/__main__.py"])
    assert selfupdate.restart_argv() == [sys.executable, "-m", "cdport"]
    monkeypatch.setattr(sys, "argv", ["run.py"])
    assert selfupdate.restart_argv() == [sys.executable, "run.py"]


def update_session(tmp_path, monkeypatch, mode, found="9.0.0", argv=("/usr/bin/pipx", "upgrade", "cdport"),
                   latest=None):
    # latest: a fake for GitHub's answer, in place before the session's
    # background check starts (patching it afterwards is a race).
    monkeypatch.setattr(selfupdate, "latest", latest or (lambda timeout=30: found))
    monkeypatch.setattr(selfupdate, "how_installed", lambda version: selfupdate.Install(
        "pipx", "pipx upgrade cdport", list(argv) if argv else None))
    return app.new_session(default_cfg(), app.Options(self_update=mode), tmp_path / "config.json")


def test_a_newer_cdport_is_installed_and_started_again(tmp_path, monkeypatch, capsys):
    session = update_session(tmp_path, monkeypatch, "now")
    ran = []
    monkeypatch.setattr(app.proc, "run", lambda cmd, cwd=None: ran.append(cmd) or 0)
    monkeypatch.setattr(sys, "argv", ["/home/u/.local/bin/cdport", "--update", "-w", "x"])
    monkeypatch.setattr(selfupdate.shutil, "which", lambda name: name)
    feed_input(monkeypatch, [""])  # update now? yes
    with pytest.raises(app.Restart) as restart:
        app.offer_self_update(session)
    assert ran == [["/usr/bin/pipx", "upgrade", "cdport"]]
    assert restart.value.argv == ["/home/u/.local/bin/cdport", "-w", "x"]  # without --update
    out = capsys.readouterr().out
    assert "9.0.0 is available" in out and "releases/tag/9.0.0" in out


def test_a_failed_update_goes_on_with_this_version(tmp_path, monkeypatch, capsys):
    session = update_session(tmp_path, monkeypatch, "start")
    selfupdate.remember(app.self_update_state(), "9.0.0")  # found by an earlier start
    monkeypatch.setattr(app.proc, "run", lambda cmd, cwd=None: 1)
    feed_input(monkeypatch, [""])
    app.offer_self_update(session)
    out = capsys.readouterr()
    assert "did not work (exit code 1)" in out.out + out.err


def test_every_start_asks_without_waiting(tmp_path, monkeypatch, capsys):
    """Not once a day, and the start never waits for GitHub: step 0 offers what
    an earlier check found; a newer answer comes at the end of the run, and the
    next start offers it."""
    answer = threading.Event()

    def slow(timeout=30):
        answer.wait(10)
        return "9.0.0"
    session = update_session(tmp_path, monkeypatch, "start", latest=slow)
    feed_input(monkeypatch, [])
    started = time.monotonic()
    app.offer_self_update(session)  # nothing known yet, and GitHub hasn't answered: only says so
    assert time.monotonic() - started < 1
    assert "still asking GitHub for a newer one" in capsys.readouterr().out
    answer.set()
    feed_input(monkeypatch, ["n"])  # update now? no
    app.late_self_update(session)
    assert "cdport 9.0.0 is available" in capsys.readouterr().out   # at the end of the run
    asked, looked = [], threading.Event()

    def after_step_0(timeout=30):
        # Held back until step 0 has looked: an answer before that is fresher
        # than the cache, and step 0 rightly goes by it (a race, seen 2026-11-09).
        looked.wait(10)
        asked.append(1)
        return config.__version__
    session = update_session(tmp_path, monkeypatch, "start", latest=after_step_0)
    feed_input(monkeypatch, ["n"])  # update now? no
    app.offer_self_update(session)  # the next start: what the last one found
    looked.set()
    assert "9.0.0 is available" in capsys.readouterr().out
    assert session.update_check.answered(5) and asked == [1]  # and GitHub asked again
    never = update_session(tmp_path, monkeypatch, "never")
    monkeypatch.setattr(selfupdate, "latest", lambda timeout=30: pytest.fail("asked although never"))
    app.offer_self_update(never)
    app.late_self_update(never)
    assert never.update_check is None


def test_step_0_always_says_what_the_update_check_found(tmp_path, monkeypatch, capsys):
    """A start shows that it looked, also when nothing is newer."""
    session = update_session(tmp_path, monkeypatch, "start", found=config.__version__)
    session.update_check = app.UpdateCheck()
    assert session.update_check.answered(5)
    feed_input(monkeypatch, [])                                                 # asks nothing
    app.offer_self_update(session)
    assert f"{config.__version__}, the newest version" in capsys.readouterr().out

    def offline(timeout=30):
        raise selfupdate.UpdateError("GitHub can't be reached")
    session = update_session(tmp_path, monkeypatch, "start")
    monkeypatch.setattr(selfupdate, "latest", offline)
    session.update_check = app.UpdateCheck()
    assert session.update_check.answered(5)
    app.offer_self_update(session)
    assert "could not look for a newer one: GitHub can't be reached" in capsys.readouterr().out

    never = update_session(tmp_path, monkeypatch, "never")                      # lyrembed's Import a CD
    app.offer_self_update(never)
    assert capsys.readouterr().out == ""


def test_other_front_ends_and_installs_get_the_command(tmp_path, monkeypatch, front):
    session = update_session(tmp_path, monkeypatch, "now")
    monkeypatch.setattr(app.proc, "run", lambda cmd, cwd=None: pytest.fail("updated without a way to restart"))
    recorder = front()
    app.offer_self_update(session)
    assert any("To update: pipx upgrade cdport" in text for _, text, _ in recorder.messages)
    assert recorder.questions == []
    ui.use(None)
    session = update_session(tmp_path, monkeypatch, "now", argv=None)
    feed_input(monkeypatch, [])
    app.offer_self_update(session)


def test_update_options_on_the_command_line(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "run_session", lambda session: seen.append(session.options.self_update) or 0)
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{}", encoding="utf-8")
    assert cli.main(["--config", str(cfg_path)]) == 0
    assert cli.main(["--config", str(cfg_path), "--update"]) == 0
    cfg_path.write_text('{"check_for_updates": false}', encoding="utf-8")
    assert cli.main(["--config", str(cfg_path)]) == 0
    assert seen == ["start", "now", "never"]
    with pytest.raises(SystemExit):
        cli.main(["--config", str(cfg_path), "--web", "--update", "--return-url", "http://127.0.0.1:5/"])


def test_after_an_update_cdport_starts_again(tmp_path, monkeypatch):
    def restart(session):
        raise app.Restart(["/home/u/.local/bin/cdport", "-w", "x"])
    monkeypatch.setattr(cli, "run_session", restart)
    started = []
    monkeypatch.setattr(cli.os, "execvp", lambda file, argv: started.append((file, argv)))
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text("{}", encoding="utf-8")
    cli.main(["--config", str(cfg_path)])
    assert started == [("/home/u/.local/bin/cdport", ["/home/u/.local/bin/cdport", "-w", "x"])]

# --- drive offset ------------------------------------------------------------
def offset_session(tmp_path, offset=None):
    cfg = default_cfg()
    cfg["cyanrip"]["offset"] = offset
    cfg["work_dir"] = str(tmp_path / "work")
    session = app.new_session(cfg, app.Options(), tmp_path / "config.json")
    session.cyanrip = "cyanrip"
    return session


def test_offset_already_set_asks_nothing(tmp_path, monkeypatch):
    feed_input(monkeypatch, [])
    assert app.ensure_offset(offset_session(tmp_path, offset=6), "/dev/sr0")


def test_entered_offset_is_saved_next_to_other_settings(tmp_path, monkeypatch):
    session = offset_session(tmp_path)
    session.config_path.write_text('{"cyanrip": {"eject": false}, "work_dir": "~/Rips"}', encoding="utf-8")
    feed_input(monkeypatch, ["e", "+6"])
    assert app.ensure_offset(session, "/dev/sr0")
    assert session.cfg["cyanrip"]["offset"] == 6
    saved = json.loads(session.config_path.read_text(encoding="utf-8"))
    assert saved == {"cyanrip": {"eject": False, "offset": 6}, "work_dir": "~/Rips"}
    assert rip.cyanrip_args(session.cfg)[:2] == ["-s", "6"]


def test_offset_zero_is_for_this_rip_only(tmp_path, monkeypatch):
    session = offset_session(tmp_path)
    feed_input(monkeypatch, ["0"])
    assert app.ensure_offset(session, "")
    assert session.cfg["cyanrip"]["offset"] == 0
    assert not session.config_path.exists()
    # The next disc (another run) asks again instead of ripping with 0 silently.
    session.forget_one_time_offset()
    assert session.cfg["cyanrip"]["offset"] is None
    feed_input(monkeypatch, ["b"])
    assert not app.ensure_offset(session, "")


def test_failed_measurement_offers_the_choice_again(tmp_path, monkeypatch):
    commands = []

    def run_tail(cmd, cwd=None, lines=3, keep_bytes=8192):
        commands.append(cmd)
        return 1, ["No track had AccuRip entry, cannot find offset!"]
    monkeypatch.setattr(app.proc, "run_tail", run_tail)
    feed_input(monkeypatch, ["f", "b"])
    assert not app.ensure_offset(offset_session(tmp_path), "/dev/sr0")
    assert commands == [["cyanrip", "-f", "-d", "/dev/sr0"]]


def test_measured_offset_is_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(app.proc, "run_tail", lambda cmd, cwd=None, lines=3: (0, []))
    session = offset_session(tmp_path)
    feed_input(monkeypatch, ["f", "x", "f", "-12"])  # a typo, then measure again
    assert app.ensure_offset(session, "")
    assert json.loads(session.config_path.read_text(encoding="utf-8")) == {"cyanrip": {"offset": -12}}


def test_rip_failing_before_any_file_removes_staging(tmp_path, monkeypatch):
    monkeypatch.setattr(rip.proc, "run_tail", lambda cmd, cwd=None: (1, []))
    with pytest.raises(rip.RipError, match="before writing anything"):
        rip.rip("cyanrip", default_cfg(), tmp_path)
    assert list(tmp_path.iterdir()) == []


# --- showing why a tool failed -----------------------------------------------
def test_last_lines_strips_progress_and_colours():
    out = (b"Opening drive...\r\n\x1b[33mOffset is unset! To continue with an offset of 0, "
           b"run with -s 0!\x1b[0m\r\n\r\n")
    assert proc.last_lines(out, 1) == ["Offset is unset! To continue with an offset of 0, run with -s 0!"]
    assert proc.last_lines(b"Ripping 10%\rRipping 55%\rRipping 99%", 1) == ["Ripping 99%"]


@pytest.mark.skipif(sys.platform == "win32", reason="pseudo-terminals are POSIX-only")
def test_run_tail_passes_output_through_and_keeps_the_end(monkeypatch, capsys):
    monkeypatch.setattr(proc, "_use_pty", lambda: True)
    child = ("import sys; print('Opening drive...'); "
             "print('Offset is unset!', file=sys.stderr); sys.exit(1)")
    code, tail = proc.run_tail([sys.executable, "-c", child])
    assert code == 1
    assert tail[-1] == "Offset is unset!" and "Opening drive..." in tail
    assert "Offset is unset!" in capsys.readouterr().out  # the user saw it live too


def test_run_tail_without_a_terminal_still_keeps_the_end(monkeypatch, capsys):
    monkeypatch.setattr(proc, "_use_pty", lambda: False)
    child = ("import sys; print('Multiple releases found'); "
             "print('    1 (ID: x): Album', file=sys.stderr); sys.exit(1)")
    code, tail = proc.run_tail([sys.executable, "-c", child], lines=10)
    # A pipe makes the tool buffer stdout but not stderr, so the order may change.
    assert code == 1 and sorted(tail) == ["1 (ID: x): Album", "Multiple releases found"]
    assert "Multiple releases found" in capsys.readouterr().out
    assert proc.run_tail(["/nonexistent/tool"])[0] == proc.CANNOT_START


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child differ on Windows")
def test_run_tail_keeps_reading_while_the_tool_cleans_up(monkeypatch, capsys):
    # After Ctrl+C the tool writes more than a terminal buffer holds; it
    # must still be able to finish within the grace period.
    monkeypatch.setattr(proc, "_use_pty", lambda: True)
    child = ("import signal, sys, time\n"
             "def bye(*a):\n"
             "    sys.stdout.write('x' * 200000 + '\\ncleaned up\\n'); sys.stdout.flush(); sys.exit(3)\n"
             "signal.signal(signal.SIGINT, bye)\n"
             "print('ready', flush=True)\n"
             "time.sleep(30)\n")
    real_copy = []
    started = subprocess.Popen

    def popen(*args, **kwargs):
        child_proc = started(*args, **kwargs)
        real_copy.append(child_proc)
        return child_proc
    monkeypatch.setattr(proc.subprocess, "Popen", popen)
    monkeypatch.setattr(proc, "INTERRUPT_GRACE_SECONDS", 10)
    real_write = sys.stdout.buffer.write
    interrupted = []

    def write(data):
        # Ctrl+C reaches the tool and cdport together, as from the terminal.
        if b"ready" in data and not interrupted:
            interrupted.append(1)
            real_copy[0].send_signal(2)
            real_write(data)
            raise KeyboardInterrupt
        return real_write(data)
    monkeypatch.setattr(sys.stdout.buffer, "write", write)
    import time
    began = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        proc.run_tail([sys.executable, "-c", child])
    assert real_copy[0].returncode == 3  # finished on its own, not terminated
    assert time.monotonic() - began < 10


def test_rip_error_repeats_cyanrips_reason(tmp_path, monkeypatch):
    reason = "Offset is unset! To continue with an offset of 0, run with -s 0!"
    monkeypatch.setattr(rip.proc, "run_tail", lambda cmd, cwd=None: (1, ["Opening drive...", reason]))
    with pytest.raises(rip.RipError) as caught:
        rip.rip("cyanrip", default_cfg(), tmp_path)
    assert f"cyanrip: {reason}" in str(caught.value)


def test_failed_rip_offers_to_try_again(tmp_path, monkeypatch):
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    monkeypatch.setattr(app.rip, "preview", lambda *a, **k: rip.Preview(0, []))
    attempts = []

    def fake_rip(cyanrip, cfg, work_dir, **kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise rip.RipError("cyanrip failed (exit code 1):\n  cyanrip: drive not ready")
        folder = work_dir / "Album"
        folder.mkdir(parents=True)
        return folder, None
    monkeypatch.setattr(app.rip, "rip", fake_rip)
    feed_input(monkeypatch, ["r", "r", "r"])  # rip, back to the preview, rip again
    album = app.preview_and_rip(session, "/dev/sr0")
    assert album is not None and album.folder == session.work_dir / "Album"
    assert len(attempts) == 2 and not session.failed


# --- discs MusicBrainz does not know ------------------------------------------
# cyanrip 0.9.4-rc3 (b40c1f0), -I for a disc without a MusicBrainz entry.
UNKNOWN_DISC = [
    "Unable to find release info for this CD, and metadata hasn't been manually added!",
    "Please help improve the MusicBrainz DB by submitting the disc info via the following URL:",
    "https://musicbrainz.org/cdtoc/attach?toc=1+6+150000+150+20000+40000+60000+80000+100000&tracks=6&id=abc-",
    "\u2588\u2588\u2580\u2580 QR code",
    "To continue add metadata via -a or -t, or ignore via -N!",
]


def test_typed_tags_become_escaped_a_and_t_options():
    tags = rip.ManualTags("Killin' It: Vol=1", "P1Harmony", "2024", {1: "A:B", 2: ""})
    assert rip.tag_args(tags) == ["-a", "album=Killin\\' It\\: Vol\\=1:album_artist=P1Harmony:date=2024",
                                  "-t", "1=title=A\\:B"]
    assert rip.tag_args(rip.ManualTags(album="X")) == ["-a", "album=X"]
    args = rip.cyanrip_args(default_cfg(), tags=tags, info_only=True)
    assert args[args.index("-a") + 1].startswith("album=") and "-I" in args


def test_preview_finds_the_submission_link_and_track_numbers(monkeypatch):
    calls = []
    monkeypatch.setattr(rip.proc, "run_tail",
                        lambda cmd, cwd=None, lines=3, keep_bytes=8192: calls.append(cmd) or (1, UNKNOWN_DISC))
    shown = rip.preview("cyanrip", default_cfg())
    assert shown.needs_tags and shown.disc_unknown and shown.tracks == (1, 6)
    assert shown.submission_url == UNKNOWN_DISC[2]
    # A release picked by ID: tags are there, the disc ID still is not.
    forced = rip.parse_preview(0, ["The disc isn't on MusicBrainz yet, consider attaching it to the release "
                                   "via the following URL.", "MusicBrainz URL:", UNKNOWN_DISC[2]])
    assert forced.disc_unknown and not forced.needs_tags
    known = rip.parse_preview(0, ["MusicBrainz URL:", UNKNOWN_DISC[2], "Album: X"])
    assert not known.disc_unknown and not known.needs_tags


def test_parse_release_answer():
    mbid = "5c580fb1-7c31-4785-afde-68098dc5caa2"
    assert musicbrainz.parse_release("2") == "2"
    assert musicbrainz.parse_release(f"https://musicbrainz.org/release/{mbid.upper()}/discids") == mbid
    assert musicbrainz.parse_release(mbid) == mbid
    assert musicbrainz.parse_release("Killin It") == ""


def test_search_releases_labels_and_track_counts(monkeypatch):
    asked = []

    def http_get(url, timeout=20):
        asked.append(url)
        if "Deluxe" in url:
            return b'{"releases": []}'
        return json.dumps({"releases": [
            {"id": "r1", "title": "Album", "date": "2024-01-02", "country": "KR", "disambiguation": "CD ver.",
             "artist-credit": [{"name": "A", "joinphrase": " & "}, {"name": "B"}],
             "media": [{"format": "CD", "track-count": 6}, {"format": "CD", "track-count": 1}]}]}).encode()
    monkeypatch.setattr(cover, "http_get", http_get)
    found = musicbrainz.search_releases("Album (Deluxe)", "A")
    assert len(asked) == 2  # again without the edition note
    assert found[0].label == "Album - A & B (2024, KR, CD ver.) · CD 6 tracks + CD 1 track"
    assert found[0].track_counts == [6, 1] and found[0].page == "https://musicbrainz.org/release/r1"


def unknown_disc_session(tmp_path, monkeypatch):
    """A session whose disc MusicBrainz does not know until a release or tags are given."""
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    previews = []

    def preview(cyanrip, cfg, **kwargs):
        previews.append(kwargs)
        if kwargs["release"] or kwargs["tags"] or kwargs["no_musicbrainz"]:
            return rip.parse_preview(0, ["The disc isn't on MusicBrainz yet, consider attaching it.",
                                         UNKNOWN_DISC[2]])
        return rip.parse_preview(1, UNKNOWN_DISC)
    ripped = []

    def fake_rip(cyanrip, cfg, work_dir, **kwargs):
        ripped.append(kwargs)
        folder = work_dir / "Album"
        folder.mkdir(parents=True)
        return folder, None
    monkeypatch.setattr(app.rip, "preview", preview)
    monkeypatch.setattr(app.rip, "rip", fake_rip)
    # A disc found on AccurateRip is ripped fast and ejected after the check.
    monkeypatch.setattr(app.disc, "eject", lambda device: None)
    return session, previews, ripped


def test_unknown_disc_search_picks_the_release(tmp_path, monkeypatch, capsys):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    monkeypatch.setattr(musicbrainz, "search_releases", lambda album, artist: [
        musicbrainz.Release("r5", "Other - X · CD 10 tracks", [10]),
        musicbrainz.Release("r6", "Album - X · CD 6 tracks", [6])])
    # No "r" while cyanrip needs tags; Enter searches. Album, artist, the 2nd hit, then rip.
    answers = feed_input(monkeypatch, ["r", "", "Album", "X", "2", "r"])
    album = app.preview_and_rip(session, "/dev/sr0")
    assert answers == [] and album is not None
    assert ripped[0]["release"] == "r6" and ripped[0]["tags"] is None
    out = capsys.readouterr().out
    assert "Please type one of" in out  # "r" was not offered
    assert "same track count as the disc\n      https://musicbrainz.org/release/r6" in out
    assert UNKNOWN_DISC[2] in out and "attach the disc ID" in out


def test_unknown_disc_with_typed_tags(tmp_path, monkeypatch):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    # Tags: album, artist, no date, six titles (the third left empty); then rip.
    answers = feed_input(monkeypatch, ["t", "Album", "X", "", "One", "Two", "", "Four", "Five", "Six", "r"])
    assert app.preview_and_rip(session, "/dev/sr0") is not None and answers == []
    tags = ripped[0]["tags"]
    assert (tags.album, tags.artist, tags.date) == ("Album", "X", "")
    assert tags.titles == {1: "One", 2: "Two", 4: "Four", 5: "Five", 6: "Six"}
    assert previews[-1]["tags"] is tags



def test_unknown_disc_is_looked_up_again_after_adding_it(tmp_path, monkeypatch, capsys):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    known = rip.parse_preview(0, ["MusicBrainz URL:", UNKNOWN_DISC[2], "Album: Added", "AccurateRip: found"])
    plain = []

    def preview(cyanrip, cfg, **kwargs):
        previews.append(kwargs)
        if not (kwargs["release"] or kwargs["tags"] or kwargs["no_musicbrainz"]):
            plain.append(kwargs)
            # Unknown at first and at the first new look; added to MusicBrainz then.
            return known if len(plain) > 2 else rip.parse_preview(1, UNKNOWN_DISC)
        return rip.parse_preview(0, ["The disc isn't on MusicBrainz yet, consider attaching it.",
                                     UNKNOWN_DISC[2]])
    monkeypatch.setattr(app.rip, "preview", preview)
    # Tags typed in, look again (still unknown), look again (found), rip.
    answers = feed_input(monkeypatch, ["t", "Album", "X", "", "", "", "", "", "", "", "l", "l", "r"])
    assert app.preview_and_rip(session, "/dev/sr0") is not None and answers == []
    assert len(plain) == 3 and previews[-1] == plain[-1]
    assert ripped[0]["release"] == "" and ripped[0]["tags"] is None and not ripped[0]["no_musicbrainz"]
    out = capsys.readouterr().out
    assert "MusicBrainz knows this disc now" in out
    # Once known, the link and the l option are gone.
    last = out.rsplit("MusicBrainz knows this disc now", 1)[1]
    assert UNKNOWN_DISC[2] not in last and "look the disc up" not in last


def test_older_cyanrip_gets_no_release_for_an_unknown_disc(tmp_path, monkeypatch, capsys):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    session.cyanrip_version = "0.9.3.1"  # Debian 13's
    # "s" is not offered; Enter types the tags in.
    answers = feed_input(monkeypatch, ["s", "", "Album", "X", "", "One", "Two", "", "Four", "Five", "Six", "r"])
    assert app.preview_and_rip(session, "/dev/sr0") is not None and answers == []
    assert ripped[0]["release"] == "" and ripped[0]["tags"].album == "Album"
    out = capsys.readouterr().out
    assert "Please type one of" in out and "type the tags in instead" in out


def test_which_cyanrip_takes_a_release_for_an_unknown_disc():
    assert not install.takes_release_for_unknown_disc("0.9.2")  # Ubuntu 24.04
    assert not install.takes_release_for_unknown_disc("0.9.3.1-1+b1")
    assert not install.takes_release_for_unknown_disc("0.9.4-rc2")
    assert install.takes_release_for_unknown_disc("0.9.4-rc3")
    assert install.takes_release_for_unknown_disc("0.9.4")
    assert install.takes_release_for_unknown_disc(None)

def test_release_by_link_and_bad_answers(tmp_path, monkeypatch, capsys):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    link = "https://musicbrainz.org/release/5c580fb1-7c31-4785-afde-68098dc5caa2"
    feed_input(monkeypatch, ["m", "nonsense", "m", link, "r"])
    app.preview_and_rip(session, "/dev/sr0")
    assert ripped[0]["release"] == "5c580fb1-7c31-4785-afde-68098dc5caa2"
    assert "neither a list number" in capsys.readouterr().out


# cyanrip 0.9.4-rc3 (b40c1f0) -I when several releases have the disc ID
# (src/musicbrainz.c; last_lines strips the four-space indent).
SEVERAL_RELEASES = [
    "Multiple releases found in database for DiscID abc-:",
    "    1 (ID: 2CABF241-341b-4b40-ad84-c77c719af676): Killin' It (XW) (2024-01-08)",
    "    2 (ID: 5c580fb1-7c31-4785-afde-68098dc5caa2): \ub54c\uae54 (Killin\u2019 It) (\uc0c9\uae54 (Superb) ver.) (KR) (2 CDs) (2024-01-08)",
    "Please specify which release to use by adding the -R argument with an index or ID.",
]


def test_several_releases_are_offered_in_the_menu(tmp_path, monkeypatch, capsys):
    shown = rip.parse_preview(1, [line.strip() for line in SEVERAL_RELEASES])
    assert shown.releases == [("2cabf241-341b-4b40-ad84-c77c719af676", "Killin' It (XW) (2024-01-08)"),
                              ("5c580fb1-7c31-4785-afde-68098dc5caa2",
                               "\ub54c\uae54 (Killin\u2019 It) (\uc0c9\uae54 (Superb) ver.) (KR) (2 CDs) (2024-01-08)")]
    assert not shown.needs_tags
    assert rip.parse_preview(0, ["1 (ID: x): not a list"]).releases == []

    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    previews = []

    def preview(cyanrip, cfg, **kwargs):
        previews.append(kwargs["release"])
        return rip.Preview(0, []) if kwargs["release"] else shown
    ripped = []

    def fake_rip(cyanrip, cfg, work_dir, **kwargs):
        ripped.append(kwargs["release"])
        (work_dir / "Album").mkdir(parents=True)
        return work_dir / "Album", None
    monkeypatch.setattr(app.rip, "preview", preview)
    monkeypatch.setattr(app.rip, "rip", fake_rip)
    answers = feed_input(monkeypatch, ["r", "2", "r"])  # no "r" before a pick; the 2nd release; rip
    assert app.preview_and_rip(session, "/dev/sr0") is not None and answers == []
    assert previews == ["", "5c580fb1-7c31-4785-afde-68098dc5caa2"]
    assert ripped == ["5c580fb1-7c31-4785-afde-68098dc5caa2"]
    out = capsys.readouterr().out
    assert "Please type one of: 1, 2, s" in out
    assert "https://musicbrainz.org/release/5c580fb1-7c31-4785-afde-68098dc5caa2" in out


# --- MusicBrainz is down: rip now, find the release later -----------------------
DISC_ID = "I5l9cCSFccLKFEKS.7wqSZAorPU-"
DISC_LINK = f"https://musicbrainz.org/cdtoc/attach?toc=1+2+50000+150+20000&tracks=2&id={DISC_ID}"
# cyanrip master (648b1dd) with a busy server, and 0.9.3.1 without a connection.
DOWN = ["MusicBrainz query failed: Service Unavailable", "Retrying in 15 seconds (attempt 4 out of 4)...",
        "MusicBrainz query failed: Service Unavailable",
        "MusicBrainz lookup failed, try again later, or disable it via -N"]
DOWN_0931 = ["MusicBrainz query failed: Connection error", "Connection failed, try again? Or disable via -N"]


@pytest.mark.parametrize("code, lines, down", [
    (1, DOWN, True), (1, DOWN_0931, True), (1, ["Could not connect to MusicBrainz."], True),
    # An answer after a retry is an answer.
    (0, DOWN[:2] + ["Album: X"], False), (1, DOWN[:2] + UNKNOWN_DISC, False), (1, DOWN[:2] + SEVERAL_RELEASES, False),
    (1, DOWN[:2] + ["Release ID x not found on MusicBrainz!"], False), (1, ["Unable to open device"], False)])
def test_preview_tells_a_silent_musicbrainz_from_its_answers(code, lines, down):
    assert rip.parse_preview(code, lines).musicbrainz_down is down


def later_release(*titles, media=None, **more):
    """A release as MusicBrainz sends it for releasetags; one medium of *titles*."""
    media = media or [{"position": 1, "format": "CD", "title": "", "discs": [{"id": DISC_ID}], "tracks": [
        {"position": n, "title": title, "artist-credit": [{"name": "A", "joinphrase": " feat. "}, {"name": f"B{n}"}],
         "recording": {"id": f"0000000{n}-0000-0000-0000-000000000000"}} for n, title in enumerate(titles, 1)]}]
    return {"id": RELEASE_ID, "title": "Album: One", "date": "2024-01-08", "country": "KR", "barcode": "123",
            "disambiguation": "", "artist-credit": [{"name": "A", "joinphrase": ""}],
            "label-info": [{"catalog-number": "C-1", "label": {"name": "L"}}], "media": media, **more}


def later_musicbrainz(monkeypatch, release, disc=None):
    """MusicBrainz back again: *disc* answers the lookup (default: the release has the disc)."""
    asked = []

    def http_get(url, timeout=20, **waiting):
        asked.append(url)
        answer = ((disc or {"id": DISC_ID, "releases": [release]}) if "/discid/" in url else
                  {"releases": [release]} if "/release/?query=" in url else release)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer).encode()
    monkeypatch.setattr(cover, "http_get", http_get)
    return asked


def untagged_rip(work: Path, tracks=2, name="Unknown disc (I5L9)") -> state.AlbumState:
    """What cyanrip -N leaves, with the disc remembered."""
    folder = work / name
    folder.mkdir(parents=True)
    cue = ""
    for n in range(1, tracks + 1):
        file = make_flac(folder / f"{n:02d} - Unknown track.flac", title="Unknown track", album=name,
                         tracknumber=str(n))
        cue += f'FILE "{file.name}" WAVE\n'
    (folder / f"{name}.cue").write_text(cue)
    (folder / f"{name}.log").write_text("log")
    album = state.AlbumState(folder, disc=DISC_LINK)
    album.mark("rip")
    return album


def test_a_disc_is_ripped_while_musicbrainz_is_down_and_remembered(tmp_path, monkeypatch, capsys):
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    commands = []

    def run_tail(cmd, cwd=None, lines=3, keep_bytes=8192):
        commands.append(cmd)
        if "-N" not in cmd:
            return 1, DOWN
        if "-I" in cmd:
            return 0, ["MusicBrainz URL:", DISC_LINK, "AccurateRip:    error"]
        (cwd / "Unknown disc (I5L9)").mkdir()
        make_flac(cwd / "Unknown disc (I5L9)" / "01 - Unknown track.flac", tracknumber="1")
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", run_tail)
    answers = feed_input(monkeypatch, [""])  # Enter rips
    album = app.preview_and_rip(session, "/dev/sr0")
    assert answers == [] and ["-N" in c for c in commands] == [False, True, True]
    assert state.load(album.folder).disc == DISC_LINK
    assert [a.folder for a in state.unfinished_albums(session.work_dir)] == [album.folder]
    out = capsys.readouterr().out
    assert "MusicBrainz doesn't answer" in out and "AccurateRip doesn't answer" in out
    assert "search MusicBrainz for the release" not in out  # nothing that needs it is offered


def test_musicbrainz_back_before_the_rip_is_used(tmp_path, monkeypatch):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    replies = [rip.parse_preview(1, DOWN), rip.parse_preview(0, [DISC_LINK]), rip.parse_preview(0, ["Album: X"])]
    monkeypatch.setattr(app.rip, "preview", lambda *a, **k: previews.append(k) or replies.pop(0))
    answers = feed_input(monkeypatch, ["l", "r"])
    album = app.preview_and_rip(session, "/dev/sr0")
    assert answers == [] and [p["no_musicbrainz"] for p in previews] == [False, True, False]
    assert not ripped[0]["no_musicbrainz"] and album.disc is None


def test_a_disc_ripped_without_musicbrainz_on_purpose_is_not_asked_about(tmp_path, monkeypatch):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)
    feed_input(monkeypatch, ["n", "r"])
    assert app.preview_and_rip(session, "/dev/sr0").disc is None


def test_the_release_found_later_tags_and_names_the_album(tmp_path, monkeypatch):
    from mutagen.flac import FLAC
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    untagged_rip(session.work_dir)
    asked = later_musicbrainz(monkeypatch, later_release("One?", "Two", disambiguation="Superb ver."))
    album = state.unfinished_albums(session.work_dir)[0]
    answers = feed_input(monkeypatch, [""])  # the release with the disc
    app.release_step(session, album)
    assert answers == []
    assert asked[0] == (f"{cover.MB_URL}/discid/{DISC_ID}?inc=artist-credits&cdstubs=no&fmt=json"
                        "&toc=1+2+50000+150+20000")
    # Named as cyanrip would have (its look-alikes for ":" and "?").
    assert album.folder == session.work_dir / "Album\u2236 One (Superb ver.)"
    assert sorted(p.name for p in album.folder.iterdir()) == [
        STATE_FILE_NAME, "01 - One\uff1f.flac", "02 - Two.flac", "Album\u2236 One.cue", "Album\u2236 One.log"]
    assert 'FILE "01 - One\uff1f.flac" WAVE' in (album.folder / "Album\u2236 One.cue").read_text()
    tagged = FLAC(album.folder / "02 - Two.flac")
    for key, value in {"title": "Two", "artist": "A feat. B2", "album": "Album: One", "albumartist": "A",
                       "date": "2024-01-08", "discnumber": "1", "tracknumber": "2", "totaldiscs": "1",
                       "musicbrainz_albumid": RELEASE_ID, "label": "L", "catalognumber": "C-1", "barcode": "123",
                       "musicbrainz_trackid": "00000002-0000-0000-0000-000000000000"}.items():
        assert tagged[key] == [value], key
    assert state.load(album.folder).disc is None and asked[-1].endswith("inc=recordings+isrcs&fmt=json")


def test_the_release_comes_first_when_the_album_is_continued(tmp_path, monkeypatch, capsys):
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    album = untagged_rip(session.work_dir)
    later_musicbrainz(monkeypatch, cover.CoverError("busy"), disc=cover.CoverError("busy"))
    answers = feed_input(monkeypatch, [""])  # still down: Enter leaves it for later
    with pytest.raises(ui.Jump) as jump:
        app.continue_album(session, album)
    assert answers == [] and jump.value.target == "start"
    assert state.load(album.folder).disc == DISC_LINK and "still doesn't answer: busy" in capsys.readouterr().out
    # Without a release the cover comes next; once the tags are done, nobody asks again.
    steps = []
    monkeypatch.setattr(app, "offer_cover", lambda folder: steps.append("cover"))
    monkeypatch.setattr(app, "tags_step", lambda *a, **k: steps.append("tags") or False)
    feed_input(monkeypatch, ["c"])
    app.continue_album(session, album)
    assert steps == ["cover", "tags"]
    album.mark("tags")
    assert not app.release_wanted(album)


def test_an_unknown_disc_gets_suggestions_or_a_search(tmp_path, monkeypatch, capsys):
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    release = later_release("One", "Two")
    # No "id": MusicBrainz compared the table of contents only.
    later_musicbrainz(monkeypatch, release, disc={"releases": [release]})
    album = untagged_rip(session.work_dir)
    # Enter searches rather than taking a suggestion: album, artist, the first hit.
    answers = feed_input(monkeypatch, ["", "Album", "", ""])
    app.release_step(session, album)
    out = capsys.readouterr().out
    assert answers == [] and album.disc is None
    assert "tracks of about the same length" in out and DISC_LINK in out
    later_musicbrainz(monkeypatch, release, disc=cover.NotFound("404"))
    album = untagged_rip(session.work_dir)
    answers = feed_input(monkeypatch, ["m", "7", "m", f"https://musicbrainz.org/release/{RELEASE_ID}"])
    app.release_step(session, album)
    assert answers == [] and "is not a MusicBrainz release ID" in capsys.readouterr().out
    assert album.folder.name == "Album\u2236 One (2)"  # the first one is still in the rip folder


def test_a_release_that_does_not_fit_changes_nothing(tmp_path, monkeypatch, capsys):
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    album = untagged_rip(session.work_dir, tracks=3)
    before = {p.name: p.read_bytes() for p in album.folder.iterdir()}
    later_musicbrainz(monkeypatch, later_release("One", "Two"))
    feed_input(monkeypatch, ["1", "b"])
    with pytest.raises(ui.Jump):
        app.release_step(session, album)
    assert "fits the album with its 3 tracks" in capsys.readouterr().err
    assert {p.name: p.read_bytes() for p in album.folder.iterdir()} == before


def test_one_of_several_discs_is_named_with_its_number(tmp_path, monkeypatch):
    from mutagen.flac import FLAC
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"

    def medium(position, disc_id, *titles):
        return {**later_release(*titles)["media"][0], "position": position, "discs": [{"id": disc_id}]}
    release = later_release(media=[medium(1, "x", "A", "B"), medium(2, DISC_ID, "C", "D")])
    later_musicbrainz(monkeypatch, release)
    album = untagged_rip(session.work_dir)
    answers = feed_input(monkeypatch, [""])  # its disc ID tells which disc
    app.release_step(session, album)
    assert answers == []
    assert {p.name for p in album.folder.iterdir()} >= {
        "2.01 - C.flac", "2.02 - D.flac", "Album\u2236 One CD2.cue", "Album\u2236 One CD2.log"}
    tagged = FLAC(album.folder / "2.01 - C.flac")
    assert (tagged["discnumber"], tagged["totaldiscs"]) == (["2"], ["2"])
    # Without the ID both fit: cdport asks.
    release["media"][1]["discs"] = []
    later_musicbrainz(monkeypatch, release)
    album = untagged_rip(session.work_dir)
    answers = feed_input(monkeypatch, ["", "1"])
    app.release_step(session, album)
    assert answers == [] and (album.folder / "1.01 - A.flac").exists()


# --- fast and secure rips -----------------------------------------------------
def _track_section(number, verdict, ok=True):
    """One track's part of a cyanrip log (format of master b40c1f0)."""
    return (f"Track {number} ripped and encoded {'successfully!' if ok else 'with errors.'}\n"
            "Summary:\n\n  Properties:\n    Duration:    03:07.40\n\n"
            "  EAC CRC32:     85175512\n"
            "  Accurip:       disc found in database (max confidence: 1)\n"
            f"    Accurip v1:  B04C1ADE{verdict}\n"
            "    Accurip v2:  526CDDBE\n\n  Metadata:\n    title:   X\n\n")


ACCURATE = " (accurately ripped, confidence 1)"
NOT_FOUND = " (not found, either a new pressing, or bad rip)"


def fast_log(*tracks):
    """A rip log: tracks as (number, verdict, ok)."""
    return ("cyanrip 0.9.4-rc3 (b40c1f0)\nAccurateRip:    found\n\nTracks:\n"
            + "".join(_track_section(*t) for t in tracks)
            + "Tracks ripped accurately: 1/3\n\nRipping errors: 0\n")


def test_rip_mode_options_and_accuraterip_results():
    cfg = default_cfg()
    args = rip.cyanrip_args(cfg, paranoia="none", eject=False)
    assert args[args.index("-P") + 1] == "none" and "-Q" not in args
    args = rip.cyanrip_args(cfg, paranoia="max", tracks=[3, 5])
    assert args[args.index("-l") + 1] == "3,5" and "-Q" in args
    assert rip.parse_preview(0, ["AccurateRip ID: 1-2-3", "AccurateRip:    found"]).accuraterip == "found"
    assert rip.parse_preview(0, ["AccurateRip:    not found"]).accuraterip == "not found"
    assert rip.parse_preview(0, []).accuraterip == ""
    log = fast_log((1, ACCURATE, True), (2, NOT_FOUND, True), (3, ACCURATE, False))
    assert rip.accuraterip_results(log) == {1: True, 2: False, 3: False}
    assert config.validate(dict(cfg, cyanrip=dict(cfg["cyanrip"], mode="quick")))


def test_rerip_replaces_tracks_and_keeps_both_logs(tmp_path, monkeypatch):
    work = tmp_path / "work"
    album = work / "Album"
    album.mkdir(parents=True)
    for name, text in (("1 - A.flac", "fast1"), ("2 - B.flac", "fast2"), ("Album.cue", "full cue"),
                       ("Album.log", "first log")):
        (album / name).write_text(text)
    commands = []

    def cyanrip(cmd, cwd=None, lines=3, keep_bytes=8192):
        commands.append(cmd)
        out = Path(cwd) / "Album"
        out.mkdir()
        (out / "2 - B.flac").write_text("secure2")
        (out / "Album.cue").write_text("partial cue")
        (out / "Album.log").write_text(fast_log((2, ACCURATE, True)))
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", cyanrip)
    replaced, log, leftover = rip.rerip("cyanrip", default_cfg(), album, work, [2], eject=True)
    assert leftover is None
    assert replaced == [album / "2 - B.flac"] and (album / "2 - B.flac").read_text() == "secure2"
    assert (album / "1 - A.flac").read_text() == "fast1" and (album / "Album.cue").read_text() == "full cue"
    assert log == album / "Album (secure re-rip).log" and (album / "Album.log").read_text() == "first log"
    cmd = commands[0]
    assert cmd[cmd.index("-P") + 1] == "max" and cmd[cmd.index("-l") + 1] == "2" and "-Q" in cmd
    assert not list(work.glob(STAGING_PREFIX + "*"))  # nothing left behind
    rip.rerip("cyanrip", default_cfg(), album, work, [2])
    assert (album / "Album (secure re-rip) (2).log").exists()  # a second re-rip keeps the first log


def test_rerip_reports_what_does_not_belong(tmp_path, monkeypatch):
    work = tmp_path / "work"
    album = work / "Album"
    album.mkdir(parents=True)
    (album / "2 - B.flac").write_text("fast2")

    def cyanrip(cmd, cwd=None, lines=3, keep_bytes=8192):
        out = Path(cwd) / "Album"
        out.mkdir()
        (out / "2 - B.flac").write_text("secure2")
        (out / "2 - Other name.flac").write_text("?")  # not in the album: stays out of it
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", cyanrip)
    replaced, log, leftover = rip.rerip("cyanrip", default_cfg(), album, work, [2])
    assert replaced == [album / "2 - B.flac"] and (album / "2 - B.flac").read_text() == "secure2"
    assert leftover and (leftover / "Album" / "2 - Other name.flac").exists()
    assert not (album / "2 - Other name.flac").exists()


def fast_rip_session(tmp_path, monkeypatch, log_text, accuraterip="found", relog=None):
    """A session whose disc rips into work/Album with the given log; returns
    the session and what was called."""
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    calls = {"rip": [], "rerip": [], "eject": []}
    monkeypatch.setattr(app.rip, "preview", lambda *a, **k: rip.Preview(0, [], accuraterip=accuraterip))

    def fake_rip(cyanrip, cfg, work_dir, **kwargs):
        calls["rip"].append(kwargs)
        folder = work_dir / "Album"
        folder.mkdir(parents=True)
        (folder / "Album.log").write_text(log_text)
        return folder, None

    def fake_rerip(cyanrip, cfg, album, work_dir, tracks, **kwargs):
        calls["rerip"].append((tracks, kwargs))
        log = album / "Album (secure re-rip).log"
        log.write_text(relog or "")
        if kwargs.get("fail"):
            raise rip.RipError("cyanrip failed")
        return [album / f"{n}.flac" for n in tracks], log, None
    monkeypatch.setattr(app.rip, "rip", fake_rip)
    monkeypatch.setattr(app.rip, "rerip", fake_rerip)
    monkeypatch.setattr(app.disc, "eject", lambda device: calls["eject"].append(device))
    return session, calls


def test_fast_rip_confirmed_by_accuraterip_is_ejected(tmp_path, monkeypatch, capsys):
    session, calls = fast_rip_session(tmp_path, monkeypatch, fast_log((1, ACCURATE, True), (2, ACCURATE, True)))
    feed_input(monkeypatch, ["r"])
    assert app.preview_and_rip(session, "/dev/sr0") is not None
    assert calls["rip"][0]["paranoia"] == "none" and calls["rip"][0]["eject"] is False
    assert calls["rerip"] == [] and calls["eject"] == ["/dev/sr0"]
    assert "AccurateRip confirms all 2 tracks" in capsys.readouterr().out


def test_fast_rip_rereads_unconfirmed_tracks_securely(tmp_path, monkeypatch, capsys):
    log = fast_log((1, ACCURATE, True), (2, NOT_FOUND, True), (3, ACCURATE, False))
    session, calls = fast_rip_session(tmp_path, monkeypatch, log,
                                      relog=fast_log((2, ACCURATE, True), (3, NOT_FOUND, True)))
    feed_input(monkeypatch, ["r"])
    app.preview_and_rip(session, "/dev/sr0")
    tracks, kwargs = calls["rerip"][0]
    assert tracks == [2, 3] and kwargs["eject"] is True
    assert calls["eject"] == []  # the re-rip ejects with -Q
    out = capsys.readouterr().out
    assert "does not confirm tracks 2, 3; ripping them again securely" in out
    assert "track 3 after the secure rip either" in out


def test_failed_rerip_keeps_the_fast_tracks_and_ejects(tmp_path, monkeypatch, capsys):
    log = fast_log((1, NOT_FOUND, True))
    session, calls = fast_rip_session(tmp_path, monkeypatch, log)
    real_rerip = app.rip.rerip
    monkeypatch.setattr(app.rip, "rerip", lambda *a, **k: real_rerip(*a, fail=True, **k))
    feed_input(monkeypatch, ["r"])
    assert app.preview_and_rip(session, "/dev/sr0") is not None
    assert calls["eject"] == ["/dev/sr0"]
    assert "track 1 stays, unconfirmed" in capsys.readouterr().err


def test_secure_mode_and_discs_without_accuraterip(tmp_path, monkeypatch, capsys):
    session, calls = fast_rip_session(tmp_path, monkeypatch, "", accuraterip="not found")
    feed_input(monkeypatch, ["r"])
    app.preview_and_rip(session, "/dev/sr0")
    assert calls["rip"][0]["paranoia"] == "max" and calls["rip"][0]["eject"] is None
    assert "not in the AccurateRip database" in capsys.readouterr().out
    # p switches a disc in the database to secure, without a new preview.
    session, calls = fast_rip_session(tmp_path / "2", monkeypatch, "")
    previews = []
    monkeypatch.setattr(app.rip, "preview", lambda *a, **k: previews.append(1) or rip.Preview(0, [], accuraterip="found"))
    feed_input(monkeypatch, ["p", "r"])
    app.preview_and_rip(session, "/dev/sr0")
    assert calls["rip"][0]["paranoia"] == "max" and len(previews) == 1 and calls["rerip"] == []


# --- release / master --------------------------------------------------------
def test_master_is_always_a_source_build():
    ubuntu = {"ID": "ubuntu"}
    assert install.choose_route(ubuntu, platform="linux").kind == "package"
    assert install.choose_route(ubuntu, platform="linux", channel="master").kind == "source"
    assert "No cyanrip.exe of master" in install.choose_route({}, platform="win32", channel="master").description


def test_channel_is_validated(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"cyanrip": {"channel": "beta"}}', encoding="utf-8")
    with pytest.raises(config.ConfigError, match="channel"):
        config.load_config(path)


def test_version_order():
    keys = sorted(["0.9.4", "0.9.3.1", "0.9.4-rc3", "0.10.0", "0.9.3"], key=install.version_key)
    assert keys == ["0.9.3", "0.9.3.1", "0.9.4-rc3", "0.9.4", "0.10.0"]


def test_installed_version_parses_cyanrip_h(monkeypatch):
    asked = []

    def output(text):
        def capture(cmd, timeout=10):
            asked.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, text, "")
        return capture
    # Real first lines of -h: master on 2026-10-27, and Debian 13's package
    # 0.9.3.1 (it has no -v, and says 0.9.3: meson.build was not bumped).
    monkeypatch.setattr(install.proc, "capture",
                        output("cyanrip 0.9.4-rc3 (b40c1f0)\n    --help (-h):              Print this text\n"))
    assert install.installed_version("cyanrip") == install.Installed("0.9.4-rc3", "b40c1f0")
    monkeypatch.setattr(install.proc, "capture", output("cyanrip 0.9.3 (release) help:\n\n  Ripping options:\n"))
    assert asked[0] == ["cyanrip", "-h"]
    assert install.installed_version("cyanrip") == install.Installed("0.9.3", None)


def test_remote_info_is_parsed_and_cached(monkeypatch):
    calls = []

    def capture(cmd, timeout=10):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, LS_REMOTE, "")
    monkeypatch.setattr(install.proc, "capture", capture)
    remote = install.remote_info()
    assert remote.latest_tag == "v0.9.3.1"  # release candidates are not releases
    assert remote.master.startswith("b40c1f0")
    assert install.remote_info() == remote and len(calls) == 1  # second call from the cache
    install.remote_info(max_age=0)
    assert len(calls) == 2


def test_remote_info_failure_is_reported(monkeypatch):
    monkeypatch.setattr(install.proc, "capture",
                        lambda cmd, timeout=10: subprocess.CompletedProcess(cmd, 128, "", "fatal: unable to access"))
    with pytest.raises(install.UpdateCheckError, match="unable to access"):
        install.remote_info()


REMOTE = install.Remote("v0.9.3.1", "b40c1f006a000a8bbd2d7ccc438a17006b9b71a0")


@pytest.mark.parametrize("channel, installed, self_built, expected", [
    ("master", install.Installed("0.9.3.1", None), False, ("is a release", True, False)),
    ("master", install.Installed("0.9.4-rc3", "b40c1f0"), True, None),           # on master
    ("master", install.Installed("0.9.4-rc3", "a1b2c3d"), True, ("new commits", True, True)),
    ("release", install.Installed("0.9.0", None), False, ("0.9.3.1 is out", False, True)),  # Ubuntu 24.04
    ("release", install.Installed("0.9.3", None), False, None),  # Debian 13's 0.9.3.1 says 0.9.3
    ("release", install.Installed("0.9.3", "11fe094"), True, ("0.9.3.1 is out", True, True)),
    ("release", install.Installed("0.9.3.1", None), False, None),
    ("release", install.Installed("0.9.4-rc3", "b40c1f0"), True, None),          # master is newer
])
def test_update_offer(channel, installed, self_built, expected):
    offer = install.update_offer(channel, installed, REMOTE, self_built)
    if expected is None:
        assert offer is None
    else:
        text, can_build, daily = expected
        assert text in offer.message and offer.can_build == can_build and offer.daily == daily


def test_news_is_shown_once_a_day_but_mismatch_always():
    news = install.UpdateOffer("cyanrip 0.9.4 is out", can_build=True, daily=True)
    assert install.should_show(news) and not install.should_show(news)
    mismatch = install.UpdateOffer("is a release", can_build=True, daily=False)
    assert install.should_show(mismatch) and install.should_show(mismatch)


def test_master_prefers_the_local_build(tmp_path, monkeypatch):
    local = tmp_path / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "cyanrip").write_text("")
    monkeypatch.setattr(tools.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(tools.shutil, "which", lambda name: "/usr/bin/cyanrip")
    cfg = default_cfg()
    assert tools.find_cyanrip(cfg) == "/usr/bin/cyanrip"
    cfg["cyanrip"]["channel"] = "master"
    assert tools.find_cyanrip(cfg) == str(local / "cyanrip")


def test_failed_release_build_suggests_master(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(install, "install_dependencies", lambda os_release: True)
    monkeypatch.setattr(install, "remote_info", lambda max_age=0: REMOTE)
    monkeypatch.setattr(install.proc, "run", lambda cmd, cwd=None: 1 if cmd[:2] == ["meson", "compile"] else 0)
    monkeypatch.setattr(install.proc, "capture", lambda cmd, timeout=10: None)
    feed_input(monkeypatch, [str(tmp_path / "cyanrip"), str(tmp_path / "build"), ""])
    assert install.build_from_source(default_cfg(), tmp_path / "config.json", {"ID": "fedora"}) is None
    assert '"channel": "master"' in capsys.readouterr().out


def test_step_0_offers_master_over_installed_release(tmp_path, monkeypatch):
    cfg = default_cfg()
    cfg["cyanrip"]["channel"] = "master"
    session = app.new_session(cfg, app.Options(), tmp_path / "config.json")
    session.cyanrip = "/usr/bin/cyanrip"
    monkeypatch.setattr(install, "remote_info", lambda: REMOTE)
    built = []
    monkeypatch.setattr(install, "build_from_source", lambda cfg, path, rel: built.append(path) or "/x/cyanrip")
    feed_input(monkeypatch, [""])  # build now? yes
    app.offer_cyanrip_update(session, install.Installed("0.9.3.1", None))
    assert built == [tmp_path / "config.json"] and session.cyanrip == "/x/cyanrip"


# --- measured offset ---------------------------------------------------------
def test_parse_offset_reads_cyanrips_result():
    lines = ["Offset of +6 confirmed (confidence: 3) in track 4, trying to confirm with another track",
             "Drive offset of +6 found (confidence: 4)!"]
    assert app.parse_offset(lines) == (6, 4)
    assert app.parse_offset(["Drive offset of -1164 found (confidence: 9)!"]) == (-1164, 9)
    assert app.parse_offset(["No track had AccuRip entry, cannot find offset!"]) is None


def fake_measurement(monkeypatch, lines, code=0):
    monkeypatch.setattr(app.proc, "run_tail", lambda cmd, cwd=None, lines_=None, **k: (code, lines))


def test_confident_measurement_is_saved_without_asking(tmp_path, monkeypatch):
    fake_measurement(monkeypatch, ["Data loaded, searching for offsets...",
                                   "Drive offset of +6 found (confidence: 4)!"])
    session = offset_session(tmp_path)
    feed_input(monkeypatch, ["f"])  # only the menu choice, no offset prompt
    assert app.ensure_offset(session, "/dev/sr0")
    assert json.loads(session.config_path.read_text(encoding="utf-8")) == {"cyanrip": {"offset": 6}}


def test_low_confidence_measurement_asks_first(tmp_path, monkeypatch):
    fake_measurement(monkeypatch, ["Drive offset of +6 found (confidence: 2)!"])
    session = offset_session(tmp_path)
    feed_input(monkeypatch, ["f", "", "0"])  # measure; Enter = back (the default); then 0 for this rip
    assert app.ensure_offset(session, "")
    assert session.cfg["cyanrip"]["offset"] == 0 and not session.config_path.exists()

    session = offset_session(tmp_path)
    feed_input(monkeypatch, ["f", "u"])  # measure; use it anyway
    assert app.ensure_offset(session, "")
    assert json.loads(session.config_path.read_text(encoding="utf-8")) == {"cyanrip": {"offset": 6}}


# --- folders on first use ----------------------------------------------------
def record_ask_path(monkeypatch, answers=None):
    """Replace the prefilled prompt; returns the (prompt, prefill) pairs asked."""
    asked = []
    answers = list(answers or [])

    def ask_path(prompt, prefill=""):
        asked.append((prompt, prefill))
        return answers.pop(0) if answers else prefill  # default: Enter accepts the suggestion
    monkeypatch.setattr(app.ui, "ask_path", ask_path)
    return asked


def test_first_use_asks_for_the_library_and_the_first_rip_for_the_rip_folder(tmp_path, monkeypatch):
    dirs = tmp_path / "config-home" / "user-dirs.dirs"
    dirs.parent.mkdir(parents=True)
    dirs.write_text('XDG_DESKTOP_DIR="$HOME/Schreibtisch"\nXDG_MUSIC_DIR="$HOME/Musik"\n', encoding="utf-8")
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    assert session.work_dir is None and session.library_dir is None
    library_dir, unmounted = tmp_path / "lib", tmp_path / "nas" / "Music"
    library_dir.mkdir()
    # Empty is refused, and so is a library that does not exist: cdport never creates it.
    asked = record_ask_path(monkeypatch, ["", str(unmounted), str(library_dir)])
    app.ask_missing_folders(session)
    assert [prefill for _, prefill in asked] == ["~/Musik", "~/Musik", str(unmounted)]
    assert session.library_dir == library_dir and session.work_dir is None and not unmounted.exists()
    saved = json.loads(session.config_path.read_text(encoding="utf-8"))
    assert saved == {"library_dir": str(library_dir)}

    # The rip folder only before the first rip; it is created when needed.
    asked = record_ask_path(monkeypatch, [str(tmp_path / "rips")])
    app.ask_rip_folder(session)
    assert [prefill for _, prefill in asked] == ["~/Temp"]
    assert session.work_dir == tmp_path / "rips"
    saved = json.loads(session.config_path.read_text(encoding="utf-8"))
    assert saved == {"library_dir": str(library_dir), "work_dir": str(tmp_path / "rips")}


def test_folders_from_config_or_flags_are_not_asked(tmp_path, monkeypatch):
    cfg = default_cfg()
    cfg["work_dir"] = str(tmp_path / "w")  # e.g. from -w for this run
    session = app.new_session(cfg, app.Options(), tmp_path / "config.json")
    (tmp_path / "lib").mkdir()
    asked = record_ask_path(monkeypatch, [str(tmp_path / "lib")])
    app.ask_missing_folders(session)
    app.ask_rip_folder(session)
    assert [p for p, _ in asked] == ["Music library (your rips are moved here at the end)"]
    assert "work_dir" not in json.loads(session.config_path.read_text(encoding="utf-8"))

    cfg["library_dir"] = str(tmp_path / "lib")
    asked = record_ask_path(monkeypatch)
    app.ask_missing_folders(app.new_session(cfg, app.Options(), tmp_path / "other.json"))
    assert asked == []


def test_music_dir_suggestion_falls_back_to_music():
    # The fixture points XDG_CONFIG_HOME at an empty folder: no user-dirs.dirs.
    assert config.music_dir_suggestion() == "~/Music"


# --- a rip running in another cdport ---------------------------------------
@pytest.mark.skipif(sys.platform == "win32", reason="the lock uses flock")
def test_running_rip_is_locked_and_left_alone(tmp_path, monkeypatch, capsys):
    session = offset_session(tmp_path)
    session.work_dir = tmp_path
    with rip.staging_dir(tmp_path) as staging:
        (staging / "Album").mkdir()
        (staging / "Album" / "01.flac").write_text("x")
        assert rip.in_use(staging)
        feed_input(monkeypatch, [])  # must not even ask
        app.offer_staging_cleanup(session)
        assert "leaving it alone" in capsys.readouterr().out
    assert not rip.lock_path(staging).exists() and rip.in_use(staging) is False
    assert not rip.lock_path(staging).exists()            # checking did not create it again
    feed_input(monkeypatch, ["n"])  # now it is a leftover: asked, and kept
    app.offer_staging_cleanup(session)
    assert staging.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the lock uses flock")
def test_staging_folder_is_locked_before_it_exists(tmp_path, monkeypatch):
    seen = []
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if self.name.startswith(STAGING_PREFIX):
            seen.append(rip.in_use(self))                 # what another cdport would see
        return real_mkdir(self, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with rip.staging_dir(tmp_path) as first, rip.staging_dir(tmp_path) as second:
        assert first != second and first.is_dir() and second.is_dir()   # the same second: another name
    assert seen == [True, True]


@pytest.mark.skipif(sys.platform == "win32", reason="the lock uses flock")
def test_lock_of_a_crashed_run_counts_as_free(tmp_path):
    staging = tmp_path / f"{STAGING_PREFIX}x"
    staging.mkdir()
    rip.lock_path(staging).write_text("12345\n")  # left behind, nobody holds it
    assert rip.in_use(staging) is False


def test_rip_holds_the_lock_while_cyanrip_runs(tmp_path, monkeypatch):
    seen = []

    def run_tail(cmd, cwd=None, lines=3, keep_bytes=8192):
        seen.append(rip.in_use(Path(cwd)))
        return fake_cyanrip(["Album/01.flac"])(cmd, cwd)
    monkeypatch.setattr(rip.proc, "run_tail", run_tail)
    folder, _ = rip.rip("cyanrip", default_cfg(), tmp_path)
    assert seen == [True]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Album"]  # no lock file left


# --- tools that do not start -------------------------------------------------
def test_run_reports_a_tool_that_cannot_start(tmp_path, capsys):
    launcher = tmp_path / "lyrembed"
    launcher.write_text("#!/nonexistent/python3.14\n")  # like a pipx venv after a Python upgrade
    launcher.chmod(0o755)
    assert proc.run([str(launcher)]) == proc.CANNOT_START
    assert "cannot start" in capsys.readouterr().err
    assert tools.start_problem([str(launcher), "--version"])
    assert tools.start_problem([sys.executable, "-c", "pass"]) is None


def test_broken_lyrembed_stops_with_a_resumable_state(tmp_path, monkeypatch, album_dir):
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    session.lyrembed_problem = "bad interpreter - repair it with: pipx reinstall lyrembed"
    album = state.load(album_dir)
    album.mark("tags")
    feed_input(monkeypatch, [""])  # default: stop here
    with pytest.raises(app.Quit):
        app.lyrics_step(session, album)
    assert state.load(album_dir).next_step() == "lyrics"


# --- cover art ---------------------------------------------------------------
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64
RELEASE = "5c580fb1-7c31-4785-afde-68098dc5caa2"
GROUP = "1fa07f09-6dc6-42ab-b7b1-967b3f0e8ba5"


def fake_archive(monkeypatch, release_images, group_images):
    """Answers shaped like the real ones for 때깔 (Killin' It) on 2026-10-11."""
    fetched = []

    def http_get(url, timeout=20):
        fetched.append(url)
        if url == f"{cover.CAA_URL}/release/{RELEASE}":
            return json.dumps({"images": release_images}).encode()
        if url.startswith(f"{cover.MB_URL}/release/{RELEASE}"):
            return json.dumps({"release-group": {"id": GROUP}}).encode()
        if url == f"{cover.CAA_URL}/release-group/{GROUP}":
            return json.dumps({"images": group_images}).encode()
        if url.endswith(".jpg"):
            return JPEG
        raise cover.NotFound(url)
    monkeypatch.setattr(cover, "http_get", http_get)
    return fetched


UNTYPED = {"types": [], "front": False, "image": "https://coverartarchive.org/release/r/1.jpg",
           "thumbnails": {"1200": "https://coverartarchive.org/release/r/1-1200.jpg"}}
GROUP_FRONT = {"types": ["Front"], "front": True, "image": "http://coverartarchive.org/release/o/2.jpg",
               "thumbnails": {"1200": "http://coverartarchive.org/release/o/2-1200.jpg"}}


def test_candidates_offer_untyped_image_and_group_cover(monkeypatch):
    fake_archive(monkeypatch, [UNTYPED], [GROUP_FRONT])
    found = cover.candidates(RELEASE)
    assert [c.description for c in found] == ["this release's only image (not marked as a cover)",
                                              "front cover of another edition of the album"]
    assert found[0].url.endswith("1-1200.jpg")
    assert found[1].url.startswith("https://") and found[1].page.startswith("https://")


def test_offer_cover_embeds_the_choice_once(tmp_path, monkeypatch):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", musicbrainz_albumid=RELEASE)
    make_flac(folder / "02.flac", musicbrainz_albumid=RELEASE)
    fetched = fake_archive(monkeypatch, [UNTYPED], [GROUP_FRONT])
    feed_input(monkeypatch, ["2"])  # the other edition's front cover
    covertool.offer(folder)
    assert fetched[-1] == "https://coverartarchive.org/release/o/2-1200.jpg"
    from mutagen.flac import FLAC
    pictures = FLAC(folder / "01.flac").pictures
    assert len(pictures) == 1 and pictures[0].type == 3 and pictures[0].mime == "image/jpeg"
    assert (folder / "cover.jpg").read_bytes() == JPEG
    answers = feed_input(monkeypatch, [""])  # covered now: only keep-or-change, Enter keeps it
    covertool.offer(folder)
    assert answers == [] and len(FLAC(folder / "01.flac").pictures) == 1


def test_keep_or_change_links_the_embedded_cover(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac")
    cover.embed(tags.audio_files(folder), JPEG)
    seen = []
    monkeypatch.setattr(covertool.ui, "choose", lambda title, options, default, info=None: seen.append(
        list(config.runtime_dir().glob("cover-preview-*"))) or default)
    covertool.offer(folder)  # keep
    preview = config.runtime_dir() / f"cover-preview-{os.getpid()}.jpg"
    assert seen == [[preview]]  # there while the question is asked ...
    assert not preview.exists()  # ... and gone after the answer
    assert f"Current cover: {preview.as_uri()}" in capsys.readouterr().out
    assert oct(config.runtime_dir().stat().st_mode & 0o777) == "0o700"


def test_a_back_cover_alone_is_no_cover(tmp_path, monkeypatch):
    from mutagen.flac import FLAC, Picture
    folder = tmp_path / "Album"
    folder.mkdir()
    back_only = make_flac(folder / "01.flac")
    audio = FLAC(back_only)
    picture = Picture()
    picture.type, picture.mime, picture.data = 4, "image/jpeg", b"\xff\xd8\xff back"
    audio.add_picture(picture)
    audio.save()
    covered = make_flac(folder / "02.flac")
    cover.embed([covered], JPEG)
    assert cover.missing([back_only, covered]) == [back_only]
    assert cover.embed([back_only, covered], JPEG) == 1  # only the track without a front cover
    assert {p.type for p in FLAC(back_only).pictures} == {3, 4}


def test_cover_from_own_file_and_bad_files(tmp_path, monkeypatch):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac")  # no release ID and no album tag: nothing to look up
    monkeypatch.setattr(cover, "http_get", lambda url, timeout=20: pytest.fail("no lookup without an ID"))
    (tmp_path / "notes.txt").write_text("not a picture")
    (tmp_path / "front.jpg").write_bytes(JPEG)
    (folder / "cover.jpg").write_bytes(b"theirs")  # an existing cover file stays
    answers = [str(tmp_path / "notes.txt"), str(tmp_path / "front.jpg")]
    monkeypatch.setattr(covertool.ui, "ask_path", lambda prompt, prefill="": answers.pop(0))
    feed_input(monkeypatch, ["f", "f"])  # the text file is refused, then the JPEG
    covertool.offer(folder)
    from mutagen.flac import FLAC
    assert len(FLAC(folder / "01.flac").pictures) == 1
    assert (folder / "cover.jpg").read_bytes() == b"theirs"


def test_a_failed_cover_download_can_be_skipped(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", musicbrainz_albumid=RELEASE)
    fake_archive(monkeypatch, [UNTYPED], [GROUP_FRONT])
    answering = cover.http_get

    def http_get(url, timeout=20):
        if url.endswith(".jpg"):
            raise cover.CoverError(f"{url}: timed out")
        return answering(url)
    monkeypatch.setattr(cover, "http_get", http_get)
    answers = feed_input(monkeypatch, ["", ""])  # the first cover; Enter then goes on without one
    covertool.offer(folder)
    assert answers == [] and "Cover not embedded" in capsys.readouterr().err
    assert cover.missing([folder / "01.flac"]) == [folder / "01.flac"]


def test_covers_are_looked_up_again_after_no_answer(tmp_path, monkeypatch):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", musicbrainz_albumid=RELEASE)
    fake_archive(monkeypatch, [UNTYPED], [GROUP_FRONT])
    lookup, tries = cover.candidates, []

    def candidates(release_id):
        tries.append(release_id)
        if len(tries) == 1:
            raise cover.CoverError("timed out")
        return lookup(release_id)
    monkeypatch.setattr(cover, "candidates", candidates)
    answers = feed_input(monkeypatch, ["a", "1"])
    covertool.offer(folder)
    assert answers == [] and len(tries) == 2 and cover.missing([folder / "01.flac"]) == []


def test_a_download_cut_off_is_an_error_like_the_others(monkeypatch):
    import http.client

    def cut_off(request, timeout=None):
        raise http.client.IncompleteRead(b"half")
    monkeypatch.setattr(cover.urllib.request, "urlopen", cut_off)
    with pytest.raises(cover.CoverError, match="IncompleteRead"):
        cover.http_get("https://coverartarchive.org/release/r/1.jpg")


def test_a_rip_cyanrips_cover_download_stops_works_without_it(tmp_path, monkeypatch):
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    monkeypatch.setattr(app.rip, "preview", lambda *a, **k: rip.Preview(0, []))
    commands = []

    def run_tail(cmd, cwd=None):
        commands.append(cmd)
        if "-U" not in cmd:  # the archive sent an error page instead of a picture
            return 1, ["Downloading Front cover art...",
                       'Unable to open "(data)": Invalid data found when processing input!']
        (cwd / "Album").mkdir()
        make_flac(cwd / "Album" / "01.flac")
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", run_tail)
    answers = feed_input(monkeypatch, ["r", ""])  # rip; Enter: again without the cover
    album = app.preview_and_rip(session, "/dev/sr0")
    assert answers == [] and album.folder == session.work_dir / "Album"
    assert ["-U" in cmd for cmd in commands] == [False, True]


# --- cdport-cover ----------------------------------------------------------
def test_search_by_tags_when_there_is_no_release_id(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "Floral Shoppe"
    folder.mkdir()
    make_flac(folder / "01.flac", album='Floral "Shoppe"', albumartist="Macintosh Plus")
    asked = []

    def http_get(url, timeout=20):
        asked.append(url)
        if "/release-group/?query=" in url:
            return json.dumps({"release-groups": [
                {"id": "g1", "title": "Floral Shoppe", "first-release-date": "2011-12-09", "primary-type": "Album",
                 "artist-credit": [{"name": "Macintosh Plus", "joinphrase": ""}]}]}).encode()
        if url == f"{cover.CAA_URL}/release-group/g1":
            return json.dumps({"images": [GROUP_FRONT]}).encode()
        if url.endswith(".jpg"):
            return JPEG
        raise cover.NotFound(url)
    monkeypatch.setattr(cover, "http_get", http_get)
    feed_input(monkeypatch, ["", ""])  # which album: the first; cover: the first
    covertool.offer(folder)
    assert "https://musicbrainz.org/release-group/g1" in capsys.readouterr().out
    import urllib.parse
    query = urllib.parse.unquote(asked[0].split("query=")[1].split("&")[0])
    assert query == 'releasegroup:"Floral \\"Shoppe\\"" AND artist:"Macintosh Plus"'
    from mutagen.flac import FLAC
    assert len(FLAC(folder / "01.flac").pictures) == 1


def test_album_folders_and_command_line(tmp_path, monkeypatch, capsys):
    library = tmp_path / "lib"
    (library / "Artist" / "A").mkdir(parents=True)
    (library / "Artist" / "B").mkdir(parents=True)
    make_flac(library / "Artist" / "A" / "01.flac")
    make_flac(library / "Artist" / "B" / "01.flac")
    assert covertool.album_folders([library], recursive=False) == []
    assert covertool.album_folders([library], recursive=True) == [library / "Artist" / "A", library / "Artist" / "B"]

    assert covertool.main([str(library), "--color", "never"]) == 2
    assert "add -r" in capsys.readouterr().err
    offered = []
    monkeypatch.setattr(covertool, "offer", lambda folder, release: offered.append((folder.name, release)))
    assert covertool.main([str(library), "-r", "--color", "never"]) == 0
    assert offered == [("A", ""), ("B", "")]
    with pytest.raises(SystemExit):  # --release names one album
        covertool.main([str(library), "-r", "--release", "x"])
    offered.clear()
    assert covertool.main([str(library / "Artist" / "A"), "--release", "abc"]) == 0
    assert offered == [("A", "abc")]


def test_musicbrainz_requests_are_spaced(monkeypatch):
    sleeps = []
    clock = [100.0]
    monkeypatch.setattr(cover.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cover.time, "sleep", lambda s: sleeps.append(round(s, 2)))
    def no_network(request, timeout=20):
        raise OSError("tests never touch the network")
    monkeypatch.setattr(cover.urllib.request, "urlopen", no_network)
    monkeypatch.setattr(cover, "_last_mb_request", 99.5)
    with pytest.raises(cover.CoverError, match="never touch"):
        cover.http_get(f"{cover.MB_URL}/release/x")
    assert sleeps == [0.6]


def test_search_drops_an_edition_note_when_nothing_is_found(monkeypatch):
    queries = []

    def http_get(url, timeout=20):
        import urllib.parse
        query = urllib.parse.unquote(url.split("query=")[1].split("&")[0])
        queries.append(query)
        groups = [{"id": "g1", "title": "Floral Shoppe"}] if "(Remastered)" not in query else []
        return json.dumps({"release-groups": groups}).encode()
    monkeypatch.setattr(cover, "http_get", http_get)
    assert cover.search_albums("Floral Shoppe (Remastered)", "Macintosh Plus") == [("g1", "Floral Shoppe - ?")]
    assert queries == ['releasegroup:"Floral Shoppe (Remastered)" AND artist:"Macintosh Plus"',
                       'releasegroup:"Floral Shoppe" AND artist:"Macintosh Plus"']


def test_busy_musicbrainz_is_retried(monkeypatch):
    import io
    import urllib.error
    answers = [503, 503, 200]
    monkeypatch.setattr(cover.time, "sleep", lambda s: None)

    def urlopen(request, timeout=20):
        code = answers.pop(0)
        if code != 200:
            raise urllib.error.HTTPError(request.full_url, code, "busy", {}, None)
        return io.BytesIO(b"{}")
    monkeypatch.setattr(cover.urllib.request, "urlopen", urlopen)
    assert cover.http_get(f"{cover.MB_URL}/release/x") == b"{}"
    answers[:] = [503, 503, 503]
    with pytest.raises(cover.CoverError, match="busy"):
        cover.http_get(f"{cover.MB_URL}/release/x")


@pytest.mark.parametrize("done", [["rip"], ["rip", "tags"], ["rip", "tags", "lyrics"]])
def test_reopened_album_gets_the_cover_offer_at_any_step(tmp_path, monkeypatch, done):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", artist="IU", title="Blueming")
    album = state.AlbumState(folder, done=list(done))
    album.save()
    offered = []
    monkeypatch.setattr(app, "offer_cover", lambda f: offered.append(f))
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    monkeypatch.setattr(app, "tags_step", lambda s, a, direct=False: False)  # stop right after the offer
    monkeypatch.setattr(app, "lyrics_step", lambda s, a: False)
    monkeypatch.setattr(app, "finish_step", lambda s, a: False)
    app.continue_album(session, state.load(folder))
    assert offered == [folder]


def test_changing_a_cover_keeps_other_pictures(tmp_path, monkeypatch):
    from mutagen.flac import FLAC, Picture
    folder = tmp_path / "Album"
    folder.mkdir()
    track = make_flac(folder / "01.flac", musicbrainz_albumid=RELEASE)
    audio = FLAC(track)
    for kind, data in ((3, b"\xff\xd8\xff old front"), (4, b"\xff\xd8\xff back")):
        picture = Picture()
        picture.type, picture.mime, picture.data = kind, "image/jpeg", data
        audio.add_picture(picture)
    audio.save()
    (folder / "cover.jpg").write_bytes(b"old")
    (folder / "cover.png").write_bytes(b"older")
    fake_archive(monkeypatch, [UNTYPED], [GROUP_FRONT])
    feed_input(monkeypatch, ["c", "1"])  # change it; this release's image
    covertool.offer(folder)
    pictures = {p.type: p.data for p in FLAC(track).pictures}
    assert pictures == {3: JPEG, 4: b"\xff\xd8\xff back"}  # front swapped, back cover kept
    assert (folder / "cover.jpg").read_bytes() == JPEG and not (folder / "cover.png").exists()


def test_keeping_is_the_default_and_change_can_be_abandoned(tmp_path, monkeypatch):
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac")  # no ID, no album tag: only a file could be chosen
    covertool.cover.embed([folder / "01.flac"], JPEG)
    monkeypatch.setattr(cover, "http_get", lambda url, timeout=20: pytest.fail("nothing to look up"))
    feed_input(monkeypatch, ["c", ""])  # change; then Enter = keep the current cover
    covertool.offer(folder)
    from mutagen.flac import FLAC
    assert FLAC(folder / "01.flac").pictures[0].data == JPEG


# --- rip logs stay out of the library ----------------------------------------
def test_log_is_kept_in_the_working_folder_not_the_library(tmp_path, monkeypatch, album_dir, capsys):
    (album_dir / "Album.log").write_text("AccurateRip: accurately ripped")
    (album_dir / "Album.cue").write_text("FILE ...")
    (tmp_path / "work" / "logs").mkdir()
    (tmp_path / "work" / "logs" / "Album.log").write_text("an older rip")
    feed_input(monkeypatch, ["c", "", ""])  # tags: continue; finish: move; no other run
    assert run_cli(tmp_path, monkeypatch, [str(album_dir), "--lyrics", "skip"]) == 0
    moved = tmp_path / "lib" / "IU" / "Album"
    assert sorted(p.name for p in moved.iterdir()) == ["01.flac", "Album.cue"]
    logs = tmp_path / "work" / "logs"
    assert (logs / "Album.log").read_text() == "an older rip"  # never overwritten
    assert (logs / "Album (2).log").read_text() == "AccurateRip: accurately ripped"
    assert "Album (2).log" in capsys.readouterr().out  # the summary says where it went


# --- romanization in automatic mode ------------------------------------------
def test_romanize_flag_only_in_automatic_mode(tmp_path):
    cfg = default_cfg()
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "auto", True)[2:] == ["--auto", "--romanize"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "auto", False)[2:] == ["--auto", "--no-romanize"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "auto", None)[2:] == ["--auto"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "interactive", True)[2:] == []


def test_interactive_lyrics_say_how_to_get_back(tmp_path, monkeypatch, capsys, album_dir):
    session = app.new_session(default_cfg(), app.Options(lyrics="ask"), tmp_path / "config.json")
    session.lyrembed = "lyrembed"
    monkeypatch.setattr(app.lyrics, "run_lyrembed", lambda lyr, cfg, folder, mode, romanize=None, return_url='': lyrics.EXIT_OK)
    album = state.load(album_dir)
    album.mark("tags")
    feed_input(monkeypatch, ["i"])
    assert app.lyrics_step(session, album)
    out = capsys.readouterr().out
    assert "on lyrembed's page in the browser" in out
    assert "Quit it there, or close the tab, to continue here." in out


@pytest.mark.parametrize("answer, expected", [("", None), ("y", True), ("n", False)])
def test_automatic_lyrics_asks_about_romanization(tmp_path, monkeypatch, album_dir, answer, expected):
    session = app.new_session(default_cfg(), app.Options(lyrics="auto"), tmp_path / "config.json")
    session.lyrembed = "lyrembed"
    passed = []
    monkeypatch.setattr(app.lyrics, "run_lyrembed",
                        lambda lyr, cfg, folder, mode, romanize=None, return_url='': passed.append(romanize) or lyrics.EXIT_OK)
    album = state.load(album_dir)
    album.mark("tags")
    feed_input(monkeypatch, [answer, "c"])  # Enter = lyrembed's own setting; then continue without lyrics
    assert app.lyrics_step(session, album)
    assert passed == [expected]


@pytest.mark.parametrize("batch_code, found, answers, modes, says", [
    # Every track got lyrics: offer to check them.
    (lyrics.EXIT_OK, True, ["l"], ["auto", "interactive"], "Every track has lyrics (1)"),
    # lyrembed exits 0 although it found nothing: cdport sees it in the tags.
    (lyrics.EXIT_OK, False, [""], ["auto", "interactive"], "1 of 1 tracks has no lyrics"),
    # Exit 1 means files it could not write; continuing keeps what it embedded.
    (lyrics.EXIT_BATCH_FAILURES, False, ["c"], ["auto"], "could not read or write some files"),
])
def test_automatic_lyrics_are_checked_in_the_tags(tmp_path, monkeypatch, capsys, album_dir,
                                                   batch_code, found, answers, modes, says):
    session = app.new_session(default_cfg(), app.Options(lyrics="auto"), tmp_path / "config.json")
    session.lyrembed = "lyrembed"
    codes = [batch_code, lyrics.EXIT_OK]
    called = []

    def fake_run(lyr, cfg, folder, mode, romanize=None, return_url=''):
        called.append(mode)
        if mode == "auto" and found:
            make_flac(folder / "01.flac", artist="IU", title="Blueming", lyrics="[00:01.00]la la")
        return codes.pop(0)
    monkeypatch.setattr(app.lyrics, "run_lyrembed", fake_run)
    album = state.load(album_dir)
    album.mark("tags")
    left = feed_input(monkeypatch, [""] + answers)   # romanize: lyrembed's own setting
    assert app.lyrics_step(session, album)
    assert left == [] and called == modes
    assert "lyrics" in state.load(album_dir).done
    out = capsys.readouterr().out
    assert says in out and ("01.flac" in out) == (not found)


def test_lyrics_in_the_tags(tmp_path):
    with_lyrics = make_flac(tmp_path / "1.flac", lyrics="la la")
    synced = make_flac(tmp_path / "2.flac", syncedlyrics="[00:01.00]la")
    empty = make_flac(tmp_path / "3.flac", lyrics="  ")
    plain = make_flac(tmp_path / "4.flac", title="x")
    assert lyrics.without_lyrics([with_lyrics, synced, empty, plain]) == [empty, plain]
    (tmp_path / "5.flac").write_bytes(b"fLaC garbage")
    with pytest.raises(tags.TagReadError):
        lyrics.without_lyrics([tmp_path / "5.flac"])


def test_albums_lyrembed_cannot_tag_skip_the_lyrics(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "Album"
    folder.mkdir()
    (folder / "01.wav").write_bytes(b"RIFF")
    session = app.new_session(default_cfg(), app.Options(lyrics="auto"), tmp_path / "config.json")
    session.lyrembed = "lyrembed"
    monkeypatch.setattr(app.lyrics, "run_lyrembed", lambda *a, **k: pytest.fail("lyrembed would exit 2"))
    album = state.load(folder)
    assert app.lyrics_step(session, album)
    assert "lyrics" in state.load(folder).skipped
    assert "only handles FLAC, MP3, Ogg, Opus and M4A" in capsys.readouterr().out


# --- front ends other than the terminal ---------------------------------------
class RecordingFront(ui.Front):
    """Answers questions from a list and records everything it is handed."""

    def __init__(self, answers=(), pty=True):
        self.answers, self.pty = list(answers), pty
        self.messages, self.questions, self.output = [], [], b""

    def message(self, kind, text="", **details):
        self.messages.append((kind, text, details))

    def tool_output(self, data):
        self.output += data

    def wants_pty(self):
        return self.pty

    def _answer(self, kind, prompt, **details):
        self.questions.append((kind, prompt, details))
        if not self.answers:
            raise AssertionError(f"unexpected question: {prompt!r}")
        return self.answers.pop(0)

    def ask(self, prompt, default=""):
        return self._answer("ask", prompt, default=default)

    def confirm(self, prompt, default=True):
        return self._answer("confirm", prompt, default=default)

    def choose(self, prompt, options, default=None, info=None):
        return self._answer("choose", prompt, options=options, default=default, info=info)

    def ask_path(self, prompt, prefill="", folders=False):
        return self._answer("ask_path", prompt, prefill=prefill, folders=folders)

    def wait_for_enter(self, prompt):
        self._answer("wait", prompt)


@pytest.fixture
def front():
    """Install a RecordingFront; the terminal is back after the test."""
    def install(answers=(), pty=True):
        made = RecordingFront(answers, pty)
        ui.use(made)
        return made
    yield install
    ui.use(None)


def test_a_front_end_gets_the_questions_and_the_terminal_nothing(tmp_path, capsys, front):
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    session.cyanrip = "cyanrip"
    recorder = front(["0"])                       # "use 0 for this rip only"
    assert app.ensure_offset(session, "/dev/sr0")
    assert session.cfg["cyanrip"]["offset"] == 0 and session.one_time_offset
    kind, prompt, details = recorder.questions[0]
    assert kind == "choose" and prompt == "Offset" and details["default"] == "f"
    assert [key for key, _ in details["options"]] == ["f", "e", "0", "b"]
    assert any(kind == "warn" and "read offset" in text for kind, text, _ in recorder.messages)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("pty", [True, False])
def test_tool_output_goes_to_the_front_end(capsys, front, pty):
    recorder = front(pty=pty)
    code, tail = proc.run_tail([sys.executable, "-c", "print('reading track 1'); print('done')"])
    assert code == 0 and tail == ["reading track 1", "done"]
    assert b"reading track 1" in recorder.output and capsys.readouterr().out == ""


# --- the browser page ----------------------------------------------------------
import http.client  # noqa: E402
from urllib.parse import quote  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

from cdport import web  # noqa: E402


def _wait_for_question(front, timeout=5.0):
    deadline = time.monotonic() + timeout
    while front.question is None:
        assert time.monotonic() < deadline, "no question came"
        time.sleep(0.01)
    return front.question


def _in_thread(call):
    result = []
    thread = threading.Thread(target=lambda: result.append(call()), daemon=True)
    thread.start()
    return thread, result


def test_web_questions_wait_for_a_checked_answer():
    front = web.WebFront()
    thread, result = _in_thread(lambda: front.choose("Rip this disc", [("r", "rip"), ("q", "quit")], default="r"))
    question = _wait_for_question(front)
    assert question["options"] == [["r", "rip"], ["q", "quit"]] and question["default"] == "r"
    with pytest.raises(web.ApiError):
        front.answer(question["id"], "x")                 # not an option
    with pytest.raises(web.ApiError):
        front.answer(question["id"] + 1, "r")             # not the open question
    front.answer(question["id"], "q")
    thread.join(2)
    assert result == ["q"] and front.question is None
    assert front.events[-1]["kind"] == "answer" and front.events[-1]["text"] == "quit"

    thread, result = _in_thread(lambda: front.ask("Album", "Night Lines"))
    front.answer(_wait_for_question(front)["id"], "  ")   # empty: the default, as in the terminal
    thread.join(2)
    assert result == ["Night Lines"]


def test_web_stop_ends_the_open_question_and_every_later_one():
    front = web.WebFront()
    caught = []

    def flow():
        for _ in range(2):                                 # the flow's next question after a failed step
            try:
                front.confirm("Delete this folder?", default=False)
            except KeyboardInterrupt as exc:
                caught.append(exc)
    thread, _ = _in_thread(flow)
    _wait_for_question(front)
    assert front.stop()
    thread.join(2)
    assert len(caught) == 2 and all(isinstance(exc, web.Cancelled) for exc in caught)
    assert not front.stop()                               # nothing open any more


def test_waiting_for_a_disc_on_the_page_ends_on_stop(monkeypatch):
    monkeypatch.setattr(app.disc, "find_drives", lambda: [])
    front = web.WebFront()
    ui.use(front)
    try:
        thread, result = _in_thread(lambda: app.wait_for_disc(""))
        time.sleep(0.05)
        stopped = time.monotonic()
        front.stop()                                      # the page's "Stop cdport"
        thread.join(2)
        assert result == [None] and time.monotonic() - stopped < 1   # not after the next poll
    finally:
        ui.use(None)


def test_after_ctrl_c_on_the_page_the_tool_gets_no_second_one(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(web.proc, "interrupt_tool", lambda: sent.append("SIGINT") or True)
    run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"))
    run.stop(interrupt_tool=False)                        # the terminal's Ctrl+C reached it already
    assert sent == []
    with pytest.raises(web.Cancelled):
        run.front.confirm("Rip again?")                   # after the tool: the flow ends, nobody asks
    run.stop()
    assert sent == ["SIGINT"]


def test_terminal_interrupts_tools_only_in_the_foreground(monkeypatch):
    class Terminal:
        def fileno(self):
            return 0
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(proc.os, "tcgetpgrp", lambda fd: proc.os.getpgrp())
    assert proc.terminal_interrupts_tools()
    monkeypatch.setattr(proc.os, "tcgetpgrp", lambda fd: proc.os.getpgrp() + 1)   # in the background
    assert not proc.terminal_interrupts_tools()

    def no_terminal(fd):
        raise OSError(25, "Inappropriate ioctl for device")
    monkeypatch.setattr(proc.os, "tcgetpgrp", no_terminal)
    assert not proc.terminal_interrupts_tools()


def test_a_line_break_split_between_reads_keeps_the_line():
    front = web.WebFront()
    front.message("tool_start", "lyrembed DIR --no-browser", name="lyrembed", handoff=True)
    front.tool_output(b"lyrembed is running at http://127.0.0.1:43851/?token=abc\r")   # the pty's \r\n, cut
    front.tool_output(b"\nOpen that address\r\n")
    tool = front.events[0]
    assert tool["lines"] == ["lyrembed is running at http://127.0.0.1:43851/?token=abc", "Open that address"]
    assert [e["url"] for e in front.events if e["kind"] == "handoff"] == ["http://127.0.0.1:43851/?token=abc"]


def test_the_state_sent_is_a_copy():
    front = web.WebFront()
    front.message("tool_start", "ripping", name="cyanrip")
    front.tool_output(b"Track 1\n")
    sent = front.snapshot(0)
    front.tool_output(b"Track 2\nprogress 5%")                  # the flow goes on while it is sent
    assert sent["events"][0]["lines"] == ["Track 1"] and sent["events"][0]["partial"] == ""


def test_web_tool_output_keeps_lines_and_the_newest_progress():
    front = web.WebFront()
    front.message("tool_start", "ripping fast", name="cyanrip")
    front.tool_output(b"Track 1\nprogress 10%\rprogress 5")
    tool = front.events[-1]
    assert tool["lines"] == ["Track 1"] and tool["partial"] == "progress 5"
    front.tool_output(b"0%\r")                             # the line is redrawn
    assert tool["partial"] == "progress 50%"
    front.tool_output("\x1b[32mprogress 100%\x1b[0m\nVerz\xc3".encode("latin-1") + b"\xa4ichnis\n")
    assert tool["lines"] == ["Track 1", "progress 100%", "Verzäichnis"] and tool["partial"] == ""
    front.tool_output(b"almost done\r")
    front.message("tool_end", name="cyanrip", code=0)
    assert tool["lines"][-1] == "almost done" and not tool["running"] and tool["code"] == 0


def test_web_run_goes_through_the_flow_and_ends_with_its_code(monkeypatch, tmp_path):
    def flow(session):
        ui.step(1, "Disc")
        if ui.choose("Rip this disc", [("r", "rip"), ("q", "quit")], default="r") == "q":
            raise app.Quit(0)
        ui.success("Ripped.")
        return 0

    monkeypatch.setattr(app, "run", flow)
    run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"))
    try:
        run.start()
        run.front.answer(_wait_for_question(run.front)["id"], "r")
        run.thread.join(2)
        assert run.front.finished == 0
        kinds = [e["kind"] for e in run.front.events]
        assert kinds == ["step", "answer", "success"]
        run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"))
        run.start()
        _wait_for_question(run.front)
        run.stop()                                         # the page's "Stop cdport"
        run.thread.join(2)
        assert run.front.finished == 130 and run.front.events[-1]["text"] == "Stopped."
    finally:
        ui.use(None)


@pytest.fixture
def page(monkeypatch, tmp_path):
    """A running page whose flow asks one question."""
    def flow(session):
        return 0 if ui.confirm("Continue?") else 1

    monkeypatch.setattr(app, "run", flow)
    run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"))
    server = web._Server(run, "test-token")
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield server
    if run.started:
        run.stop()
        run.thread.join(2)
    ui.use(None)
    server.shutdown()
    server.server_close()


def _http(server, method, path, body=None, headers=None, cookie=True):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    sent = {"Host": f"127.0.0.1:{server.port}"}
    if cookie:
        sent["Cookie"] = f"{web.cookie_name(server.port)}=test-token"
    if body is not None:
        body = json.dumps(body).encode()
        sent.update({"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.port}"})
    sent.update(headers or {})
    conn.request(method, path, body=body, headers=sent)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response, json.loads(data) if data and response.getheader("Content-Type", "").startswith("application/json") else data


def test_web_cookie_reaches_the_page_from_another_site(page):
    # lyrembed's page on a server sends the tab back to cdport's: a
    # navigation from another site, which carries no SameSite=Strict cookie.
    cookie = _http(page, "GET", "/?token=test-token", cookie=False)[0].getheader("Set-Cookie")
    assert "SameSite=Lax" in cookie and "SameSite=Strict" not in cookie


def test_web_page_needs_its_token_host_and_origin(page):
    assert _http(page, "GET", "/", cookie=False)[0].status == 403
    response, _ = _http(page, "GET", "/?token=test-token", cookie=False)
    assert response.status == 303 and "HttpOnly" in response.getheader("Set-Cookie")
    response, body = _http(page, "GET", "/")
    assert response.status == 200 and b"/static/app.js" in body and "default-src 'self'" in response.getheader("Content-Security-Policy")
    assert _http(page, "GET", "/api/state", headers={"Host": f"evil.example:{page.port}"})[0].status == 400
    assert _http(page, "POST", "/api/quit", {}, headers={"Origin": "http://evil.example"})[0].status == 403
    assert _http(page, "POST", "/api/quit", {}, headers={"Content-Type": "text/plain"})[0].status == 415
    for path in ("/static/../web.py", "/static/%2e%2e/web.py"):
        assert _http(page, "GET", path)[0].status == 404


def test_web_page_answers_the_flow(page):
    assert not page.run.started                           # nothing runs before the page asks
    deadline = time.monotonic() + 5
    state = {}
    while not state.get("question"):
        assert time.monotonic() < deadline
        state = _http(page, "GET", "/api/state?since=0")[1]
    assert state["question"]["kind"] == "confirm" and state["question"]["prompt"] == "Continue?"
    assert _http(page, "POST", "/api/answer", {"id": state["question"]["id"], "value": "yes"})[0].status == 400
    assert _http(page, "POST", "/api/answer", {"id": state["question"]["id"], "value": False})[0].status == 200
    page.run.thread.join(2)
    assert page.run.front.finished == 1
    later = _http(page, "GET", f"/api/state?since={state['rev']}")[1]
    assert later["finished"] == 1 and later["question"] is None


def test_web_flags(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--no-browser"])
    assert cli.build_parser().parse_args(["--web", "--install-cyanrip"]).install_cyanrip  # the page builds too


# --- app-menu entry --------------------------------------------------------------
from cdport import desktop  # noqa: E402


def test_desktop_exec_arguments_are_quoted_and_escaped():
    assert desktop.exec_argument("/usr/bin/cdport") == "/usr/bin/cdport"
    assert desktop.exec_argument("/home/a b/run.py") == '"/home/a b/run.py"'
    assert desktop.exec_argument("/m/100%") == "/m/100%%"
    # A literal $ is escaped inside the quotes; the string escape then doubles the backslash.
    assert desktop.exec_argument("/x/$y") == '"/x/\\\\$y"'


def test_desktop_entry_starts_the_page_of_the_cdport_that_wrote_it(tmp_path, monkeypatch, capsys):
    import shutil

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    launcher = tmp_path / "check out" / "run.py"
    launcher.parent.mkdir()
    launcher.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(launcher)])
    monkeypatch.setattr(desktop, "_refresh", lambda folder: None)
    assert cli.main(["--install-desktop-entry"]) == 0
    entry, icon = desktop.entry_path(), desktop.icon_path()
    text = entry.read_text(encoding="utf-8")
    assert f'Exec={sys.executable} "{launcher}" --web %f' in text and f"Icon={icon}" in text
    assert "Terminal=false" in text and icon.read_bytes() == desktop.ICON_SOURCE.read_bytes()
    assert "--web" in capsys.readouterr().out
    if shutil.which("desktop-file-validate"):
        checked = subprocess.run(["desktop-file-validate", str(entry)], capture_output=True, text=True)
        assert checked.returncode == 0 and not checked.stdout.strip(), checked.stdout
    assert cli.main(["--remove-desktop-entry"]) == 0
    assert not entry.exists() and not icon.exists() and desktop.remove() == []


def test_desktop_entry_for_an_installed_launcher(tmp_path, monkeypatch):
    shim = tmp_path / "bin" / "cdport"
    shim.parent.mkdir()
    shim.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(shim)])
    assert desktop.launch_command() == [str(shim)]


def test_a_running_tool_can_be_stopped_like_ctrl_c(front):
    front()
    script = ("import signal, sys, time\n"
              "signal.signal(signal.SIGINT, lambda *a: (print('log finished'), sys.exit(3)))\n"
              "print('ripping', flush=True)\n"
              "time.sleep(10)\n")
    stopper = threading.Timer(0.5, proc.interrupt_tool)
    stopper.start()
    code, tail = proc.run_tail([sys.executable, "-c", script])
    assert code == 3 and tail[-1] == "log finished"
    assert not proc.interrupt_tool()                       # nothing runs any more


# --- the page's tag editor and pictures ------------------------------------------
from cdport import tageditor  # noqa: E402


def _ripped_album(tmp_path, titles=("Opening", "Paper Moon (feat. Guest)"), album="Night: Lines"):
    """Two tracks as cyanrip names them, with a cue sheet and a log."""
    import mutagen.flac

    folder = tmp_path / (tageditor.cyanrip_name(album) + " (Limited)")
    folder.mkdir()
    for n, title in enumerate(titles, 1):
        path = make_flac(folder / f"0{n} - {tageditor.cyanrip_name(title)}.flac", title=title, artist="Sample Artist",
                         albumartist="Sample Artist", album=album, tracknumber=str(n),
                         musicbrainz_trackid=f"id-{n}")
        audio = mutagen.flac.FLAC(path)
        audio["album artist"] = "Sample Artist"            # a second spelling some taggers add
        audio.save()
    cue = folder / f"{tageditor.cyanrip_name(album)}.cue"
    cue.write_text("".join(f'FILE "0{n} - {tageditor.cyanrip_name(t)}.flac" WAVE\n  TRACK 0{n} AUDIO\n'
                           for n, t in enumerate(titles, 1)), encoding="utf-8")
    (folder / f"{tageditor.cyanrip_name(album)}.log").write_text("log, checksum ABC\n", encoding="utf-8")
    return folder


def test_names_are_made_as_cyanrip_makes_them():
    assert tageditor.cyanrip_name('Say "Hi" / Bye? <3') == "Say “Hi” ∕ Bye？ ‹3"
    assert tageditor.credit_from(["A"]) == "A" and tageditor.credit_from(["A", "B", "C"]) == "A, B & C"


def test_tag_editor_saves_renames_and_follows_in_the_cue_sheet(tmp_path):
    import mutagen.flac

    folder = _ripped_album(tmp_path)
    album = tageditor.read_album(folder)
    assert album["album"] == "Night: Lines" and album["albumArtist"] == "Sample Artist" and album["differing"] == []
    assert [t["artists"] for t in album["tracks"]] == [[], []]
    album["album"] = "Night Lines"
    album["albumArtist"] = "Sample Artist & Friend"
    second = album["tracks"][1]
    second.update(title="Paper Moon", artist="Sample Artist feat. Guest", artists=["Sample Artist", "Guest"])
    plan = tageditor.plan(folder, album)
    assert plan["problem"] == "" and plan["folderName"] == "Night Lines (Limited)"
    assert [f["newFile"] for f in plan["files"]] == [None, "02 - Paper Moon.flac"]

    result = tageditor.save(folder, album)
    moved = tmp_path / "Night Lines (Limited)"
    assert result["folder"] == str(moved) and result["folderRenamed"] and not folder.exists()
    assert sorted(p.name for p in moved.iterdir()) == ["01 - Opening.flac", "02 - Paper Moon.flac",
                                                        "Night Lines.cue", "Night Lines.log"]
    assert 'FILE "02 - Paper Moon.flac" WAVE' in (moved / "Night Lines.cue").read_text(encoding="utf-8")
    assert (moved / "Night Lines.log").read_text(encoding="utf-8") == "log, checksum ABC\n"   # never changed
    audio = mutagen.flac.FLAC(moved / "02 - Paper Moon.flac")
    assert audio["artist"] == ["Sample Artist feat. Guest"] and audio["artists"] == ["Sample Artist", "Guest"]
    # A changed album artist leaves one spelling, not a stale second one.
    assert audio["album"] == ["Night Lines"] and "album artist" not in audio
    assert audio["albumartist"] == ["Sample Artist & Friend"]
    assert audio["musicbrainz_trackid"] == ["id-2"]                                            # untouched


def test_tag_editor_keeps_names_cyanrip_did_not_make_and_swaps_safely(tmp_path):
    folder = _ripped_album(tmp_path, titles=("A", "B"))
    (folder / "02 - B.flac").rename(folder / "track two.flac")         # renamed by hand earlier
    album = tageditor.read_album(folder)
    album["tracks"][1]["title"] = "B2"
    assert tageditor.save(folder, album)["kept"] == ["track two.flac"]
    assert (folder / "track two.flac").exists()

    other = tmp_path / "other"
    other.mkdir()
    folder = _ripped_album(other, titles=("A", "B"))
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"], album["tracks"][1]["title"] = "B", "A"
    tageditor.save(folder, album)                                       # 01 - A -> 01 - B, 02 - B -> 02 - A
    assert sorted(p.name for p in folder.glob("*.flac")) == ["01 - B.flac", "02 - A.flac"]


def test_tag_editor_refuses_before_writing_anything(tmp_path):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"] = "Changed"
    album["tracks"][1]["artist"] = ""
    assert "needs a title and an artist" in tageditor.plan(folder, album)["problem"]
    with pytest.raises(tageditor.TagEditError):
        tageditor.save(folder, album)
    assert mutagen.flac.FLAC(folder / "01 - A.flac")["title"] == ["A"]                         # nothing written
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"] = "B"                                   # 01 - B next to 02 - B is fine ...
    (folder / "01 - B.flac").mkdir()                                    # ... unless something of that name is there
    with pytest.raises(tageditor.TagEditError, match="already there"):
        tageditor.save(folder, album)


def test_the_page_serves_only_pictures_the_flow_named(tmp_path, monkeypatch):
    picture = tmp_path / "cover.jpg"
    picture.write_bytes(b"\xff\xd8\xff\xe0 jpeg")
    fetched = []
    monkeypatch.setattr(cover, "http_get", lambda url: fetched.append(url) or b"\x89PNG\r\n\x1a\n png")
    front = web.WebFront()
    thread, result = _in_thread(lambda: front.choose("Cover", [("1", "front cover"), ("k", "keep it")], default="k",
                                                     info={"images": {"1": {"url": "https://caa.example/1"},
                                                                      "k": {"file": picture}}}))
    question = _wait_for_question(front)
    urls = question["images"]
    assert set(urls) == {"1", "k"}
    assert front.image(urls["k"].rsplit("/", 1)[1]) == (picture.read_bytes(), "image/jpeg")
    first = urls["1"].rsplit("/", 1)[1]
    assert front.image(first)[1] == "image/png" and front.image(first)[1] == "image/png"
    assert fetched == ["https://caa.example/1"]                         # downloaded once
    with pytest.raises(web.ApiError) as unknown:
        front.image("made-up")
    assert unknown.value.status == 404
    front.answer(question["id"], "k")
    thread.join(2)


def test_the_tag_editor_question_follows_a_renamed_folder(tmp_path):
    front = web.WebFront()
    thread, result = _in_thread(lambda: front.edit_tags(tmp_path / "Old"))
    question = _wait_for_question(front)
    assert question["kind"] == "tag_editor" and front.tag_folder() == tmp_path / "Old"
    front.moved_tags(tmp_path / "New")
    front.answer(question["id"], None)
    thread.join(2)
    assert result == [(tmp_path / "New", "done")]


def test_on_the_page_the_tags_step_offers_its_own_editor_first(tmp_path, monkeypatch, front):
    class Page(RecordingFront):
        def supports(self, feature):
            return feature == "tag_editor"

        def edit_tags(self, folder, moved=None):
            self.edited = folder
            return folder.parent / "Renamed", "done"

    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", artist="IU", title="Blueming")
    renamed = tmp_path / "Renamed"
    page = Page(["w"])                                                  # the editor's Continue ends the step
    ui.use(page)
    album_after = state.AlbumState(folder)
    folder.rename(renamed)                                              # what the editor's save does
    session = app.new_session(default_cfg(), app.Options(editor="skip"), tmp_path / "config.json")
    monkeypatch.setattr(tools, "available_editors", lambda cfg: [])
    assert app.tags_step(session, album_after)
    first = page.questions[0][2]
    assert first["default"] == "w" and first["options"][0] == ("w", "edit the tags here")
    assert album_after.folder == renamed and page.edited == folder


# --- the lyrics step's handoff to lyrembed's page -----------------------------------
def test_lyrembed_is_told_where_its_page_leads_back(tmp_path, monkeypatch):
    cfg = default_cfg()
    cmd = lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "interactive", return_url="http://127.0.0.1:41877/")
    assert cmd[2:] == ["--no-browser", "--return-url", "http://127.0.0.1:41877/", "--return-name", "cdport"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "auto", None, "http://127.0.0.1:1/")[2:] == ["--auto"]
    assert lyrics.lyrembed_command("lyrembed", cfg, tmp_path, "interactive")[2:] == []   # in the terminal


def test_the_page_follows_lyrembeds_address_once(monkeypatch):
    front = web.WebFront()
    front.message("tool_start", "lyrembed DIR", name="cyanrip")
    front.tool_output(b"lyrembed is running at http://127.0.0.1:1234/?token=abc\n")   # not a handoff tool
    front.message("tool_end", name="cyanrip", code=0)
    assert not any(e["kind"] == "handoff" for e in front.events)

    front.message("tool_start", "lyrembed DIR --no-browser", name="lyrembed", handoff=True)
    front.tool_output(b"lyrembed is running at http://127.0.0.1:43851/?token=P88t-T_x\nOpen that address\n"
                      b"lyrembed is running at http://127.0.0.1:9/?token=again\n")
    handoffs = [e for e in front.events if e["kind"] == "handoff"]
    assert [e["url"] for e in handoffs] == ["http://127.0.0.1:43851/?token=P88t-T_x"]
    assert front.away                                  # the tab is on lyrembed's page
    front.message("tool_end", name="lyrembed", code=0)
    assert front.away                                  # ... and only just came back
    monkeypatch.setattr(web, "HANDOFF_GRACE", 0.0)
    assert not front.away


def test_on_the_page_lyrembeds_output_goes_to_the_page(tmp_path, monkeypatch, front):
    ran = []
    monkeypatch.setattr(lyrics.proc, "run", lambda cmd, cwd=None: ran.append(("run", cmd)) or 0)
    monkeypatch.setattr(lyrics.proc, "run_tail", lambda cmd, cwd=None: ran.append(("run_tail", cmd)) or (0, []))
    ui.use(None)
    lyrics.run_lyrembed("lyrembed", default_cfg(), tmp_path, "auto")
    front()
    lyrics.run_lyrembed("lyrembed", default_cfg(), tmp_path, "auto")
    assert [kind for kind, _ in ran] == ["run", "run_tail"]


def test_the_lyrics_step_hands_over_on_the_page(tmp_path, monkeypatch, capsys, album_dir):
    session = app.new_session(default_cfg(), app.Options(lyrics="interactive"), tmp_path / "config.json")
    session.lyrembed = "lyrembed"
    session.page_url = "http://127.0.0.1:41877/"
    passed = []
    monkeypatch.setattr(app.lyrics, "run_lyrembed",
                        lambda lyr, cfg, folder, mode, romanize=None, return_url='': passed.append(return_url) or 0)
    album = state.load(album_dir)
    album.mark("tags")
    assert app.lyrics_step(session, album) and passed == ["http://127.0.0.1:41877/"]
    assert "Done – back to cdport" in capsys.readouterr().out
    session.page_url = ""                              # in the terminal: nothing to come back to
    album.done.remove("lyrics")
    assert app.lyrics_step(session, album) and passed[-1] == ""


def test_the_page_leads_back_only_to_a_local_page(capsys):
    assert cli.local_page("http://127.0.0.1:41000/") and not cli.local_page("http://evil.example:80/")
    for argv in (["--return-url", "http://127.0.0.1:1/"], ["--web", "--return-url", "https://127.0.0.1:1/"],
                 ["--web", "--return-name", "lyrembed"]):
        with pytest.raises(SystemExit):
            cli.main(argv)


def test_the_page_knows_where_done_goes(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "run", lambda session: 0)
    run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"),
                  back=("http://127.0.0.1:41000/", "lyrembed"))
    server = web._Server(run, "test-token")
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        state = _http(server, "GET", "/api/state?since=0")[1]
        assert (state["returnUrl"], state["returnName"]) == ("http://127.0.0.1:41000/", "lyrembed")
    finally:
        run.thread.join(2)
        ui.use(None)
        server.shutdown()
        server.server_close()


# --- the tag editor: every tag, numbers, covers -------------------------------------
def _with_more_tags(folder):
    import mutagen.flac
    from mutagen.flac import Picture

    for n, path in enumerate(sorted(folder.glob("*.flac")), 1):
        audio = mutagen.flac.FLAC(path)
        audio["musicbrainz_albumid"] = "album-id"
        audio["label"] = "Sample Label"
        audio["isrc"] = f"ISRC{n}"
        audio["discnumber"] = "1"
        if n == 1:
            audio["lyrics"] = "[00:01.00]la"
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/jpeg", b"\xff\xd8\xff\xe0 cover"
        audio.add_picture(picture)
        audio.save()


def test_tag_editor_lists_every_tag_and_the_cover(tmp_path):
    folder = _ripped_album(tmp_path, titles=("A", "B"))
    _with_more_tags(folder)
    album = tageditor.read_album(folder)
    assert album["other"] == {"LABEL": ["Sample Label"], "MUSICBRAINZ_ALBUMID": ["album-id"]}   # the same everywhere
    assert [t["other"] for t in album["tracks"]] == [{"ISRC": ["ISRC1"], "MUSICBRAINZ_TRACKID": ["id-1"]},
                                                     {"ISRC": ["ISRC2"], "MUSICBRAINZ_TRACKID": ["id-2"]}]
    assert [t["hasLyrics"] for t in album["tracks"]] == [True, False]                          # lyrics: not listed
    assert album["cover"] and album["tracks"][0]["disc"] == "1"
    assert tageditor.cover(folder, "01 - A.flac") == (b"\xff\xd8\xff\xe0 cover", "image/jpeg")
    with pytest.raises(tageditor.TagEditError):
        tageditor.cover(folder, "../elsewhere.flac")


def test_tag_editor_writes_numbers_and_other_tags(tmp_path):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    _with_more_tags(folder)
    album = tageditor.read_album(folder)
    album["other"]["LABEL"] = ["Other Label"]                       # the album's: every track
    album["tracks"][1]["other"]["ISRC"] = ["ISRC9"]                 # a track's: that one
    album["tracks"][0]["other"]["ISRC"] = []                        # emptied: removed
    album["tracks"][1]["disc"] = "2"
    tageditor.save(folder, album)
    first, second = (mutagen.flac.FLAC(folder / name) for name in ("01 - A.flac", "02 - B.flac"))
    assert first["label"] == second["label"] == ["Other Label"]
    assert "isrc" not in first and second["isrc"] == ["ISRC9"] and second["discnumber"] == ["2"]
    assert first["lyrics"] == ["[00:01.00]la"] and len(first.pictures) == 1                  # untouched
    album = tageditor.read_album(folder)
    album["tracks"][0]["other"]["NEW_TAG"] = ["x"]
    with pytest.raises(tageditor.TagEditError, match="no tag NEW_TAG"):
        tageditor.save(folder, album)


def test_the_editor_can_go_back_to_the_cover_step(tmp_path, monkeypatch, front):
    class Page(RecordingFront):
        def supports(self, feature):
            return feature == "tag_editor"

        def edit_tags(self, folder, moved=None):
            self.opened = getattr(self, "opened", 0) + 1
            return folder, "cover" if self.opened == 1 else "done"

    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", artist="IU", title="Blueming")
    covers = []
    monkeypatch.setattr(app, "offer_cover", lambda f: covers.append(f))
    monkeypatch.setattr(tools, "available_editors", lambda cfg: [])
    page = Page(["w"])
    ui.use(page)
    session = app.new_session(default_cfg(), app.Options(editor="skip"), tmp_path / "config.json")
    assert app.tags_step(session, state.AlbumState(folder))
    assert covers == [folder] and page.opened == 2                  # cover step, then the editor again

    web_front = web.WebFront()
    thread, result = _in_thread(lambda: web_front.edit_tags(folder))
    web_front.answer(_wait_for_question(web_front)["id"], "cover")
    thread.join(2)
    assert result == [(folder, "cover")]


# --- cyanrip on the page, the tag editor's renames ------------------------------
def test_the_page_offers_to_install_and_update_cyanrip(tmp_path, monkeypatch, front):
    monkeypatch.setattr(install, "choose_route", lambda *a, **k: install.Route("source", "build"))
    installed, built = [], []
    monkeypatch.setattr(install, "install_cyanrip", lambda cfg, path: installed.append(path))
    monkeypatch.setattr(install, "build_from_source",
                        lambda cfg, path, rel: built.append(path) or "/home/u/.local/bin/cyanrip")
    monkeypatch.setattr(install, "remote_info", lambda: REMOTE)
    cfg = default_cfg()
    cfg["cyanrip"]["channel"] = "master"
    session = app.new_session(cfg, app.Options(), tmp_path / "config.json")
    recorder = front([True, True])
    app.offer_cyanrip_install(session)
    session.cyanrip = "/usr/bin/cyanrip"
    app.offer_cyanrip_update(session, install.Installed("0.9.3.1", None))
    assert [prompt for _, prompt, _ in recorder.questions] == ["Install cyanrip now?", "Build the new cyanrip now?"]
    assert installed == built == [tmp_path / "config.json"] and session.cyanrip == "/home/u/.local/bin/cyanrip"


def test_a_source_build_on_the_page_shows_its_output_there(tmp_path, monkeypatch, front):
    monkeypatch.setattr(install, "install_dependencies", lambda os_release: True)
    monkeypatch.setattr(install, "remote_info", lambda max_age=0: REMOTE)
    monkeypatch.setattr(install.proc, "capture", lambda cmd, timeout=10: None)
    monkeypatch.setattr(install.proc, "run", lambda *a, **k: pytest.fail("the build wrote to the terminal"))
    ran = []

    def run_tail(cmd, cwd=None):
        ran.append(cmd[:2])
        if cmd[:2] == ["git", "clone"]:
            Path(cmd[-1]).mkdir(parents=True)
        return 0, []
    monkeypatch.setattr(install.proc, "run_tail", run_tail)
    monkeypatch.setattr(install.tools, "find_cyanrip", lambda cfg: "/home/u/.local/bin/cyanrip")
    source = tmp_path / "cyanrip"
    recorder = front([str(source), str(source / "build"), True])     # folders, run them: yes
    found = install.build_from_source(default_cfg(), tmp_path / "config.json", {"ID": "fedora"})
    assert found == "/home/u/.local/bin/cyanrip"
    assert ran == [["git", "clone"], ["git", "-C"], ["meson", "setup"], ["meson", "compile"], ["meson", "install"]]
    assert sum(kind == "tool_start" for kind, _, _ in recorder.messages) == len(ran)


def test_the_page_leaves_the_package_manager_to_a_terminal(monkeypatch, front):
    state = {"installed": False}
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(install, "missing_tools", lambda which=None: [] if state["installed"] else ["meson"])
    monkeypatch.setattr(install, "missing_libs", lambda libs: [])
    for name in ("run", "run_tail"):
        monkeypatch.setattr(install.proc, name, lambda *a, **k: pytest.fail("the page ran a package manager"))
    recorder = front([True])                              # "Has it finished?": yes, but it has not
    assert not install.install_dependencies({"ID": "fedora"})
    assert [prompt for _, prompt, _ in recorder.questions] == ["Has it finished?"]
    assert any(text == "  sudo dnf install meson" for _, text, _ in recorder.messages)
    assert ("error", "Still missing: meson", {}) in recorder.messages
    recorder = front([True])
    recorder.confirm = lambda prompt, default=True: state.update(installed=True) or True   # run in a terminal
    assert install.install_dependencies({"ID": "fedora"})
    front([False])                                        # not run: nothing to look for
    route = install.Route("package", "Debian package", ["sudo", "apt", "install", "cyanrip"])
    monkeypatch.setattr(install.tools, "find_cyanrip", lambda cfg: pytest.fail("looked for cyanrip"))
    assert install.install_package(default_cfg(), route) is None


def test_the_page_offers_interactive_lyrics_on_lyrembeds_page(tmp_path, monkeypatch, album_dir, front):
    session = app.new_session(default_cfg(), app.Options(lyrics="ask"), tmp_path / "config.json")
    session.lyrembed, session.page_url = "lyrembed", "http://127.0.0.1:41877/"
    passed = []
    monkeypatch.setattr(app.lyrics, "run_lyrembed",
                        lambda lyr, cfg, folder, mode, romanize=None, return_url='': passed.append((mode, return_url)) or 0)
    album = state.load(album_dir)
    album.mark("tags")
    recorder = front(["i"])
    assert app.lyrics_step(session, album)
    assert [key for key, _ in recorder.questions[0][2]["options"]] == ["a", "i", "s"]
    assert passed == [("interactive", "http://127.0.0.1:41877/")]
    assert "lyrics" in state.load(album_dir).done


def test_tag_editor_puts_names_back_when_a_rename_fails(tmp_path, monkeypatch):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"], album["tracks"][1]["title"] = "A2", "B2"
    real_rename = Path.rename

    def rename(self, target):
        if Path(target).name == "02 - B2.flac":
            raise PermissionError(13, "Permission denied")
        return real_rename(self, target)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(tageditor.TagEditError, match="nothing was saved"):
        tageditor.save(folder, album)
    assert sorted(p.name for p in folder.glob("*.flac")) == ["01 - A.flac", "02 - B.flac"]
    assert not list(folder.glob(".cdport-rename-*"))
    assert mutagen.flac.FLAC(folder / "01 - A.flac")["title"] == ["A"]
    # So the same save can be tried again, and renames this time.
    monkeypatch.setattr(Path, "rename", real_rename)
    assert len(tageditor.save(folder, album)["renamed"]) == 2
    assert sorted(p.name for p in folder.glob("*.flac")) == ["01 - A2.flac", "02 - B2.flac"]
    assert mutagen.flac.FLAC(folder / "01 - A2.flac")["title"] == ["A2"]


def test_tag_editor_refuses_a_name_too_long_before_writing(tmp_path):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"] = "가" * 90               # 270 bytes in UTF-8
    assert "too long" in tageditor.plan(folder, album)["problem"]
    with pytest.raises(tageditor.TagEditError, match="too long"):
        tageditor.save(folder, album)
    assert mutagen.flac.FLAC(folder / "01 - A.flac")["title"] == ["A"]


def test_a_later_run_without_an_album_keeps_the_finished_one(tmp_path, monkeypatch, album_dir):
    album = state.load(album_dir)
    found = [album, None]   # the album, then quit at the start
    for name in ("ask_missing_folders", "check_tools", "offer_staging_cleanup"):
        monkeypatch.setattr(app, name, lambda session: None)
    monkeypatch.setattr(app, "start", lambda session, returning=False: found.pop(0))

    def finish(session, album, first=None):
        while (step := album.next_step()) is not None:
            album.mark(step)

    monkeypatch.setattr(app, "continue_album", finish)
    monkeypatch.setattr(app, "summary", lambda session, album: None)
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    assert app.run(session) == 0
    assert session.album is None and session.last_album is album   # what serve's finished line names


# --- more cases: merges, pictures, the tag editor, the config ------------------
def test_without_musicbrainz_the_disc_keeps_its_tracks_and_link(tmp_path, monkeypatch, capsys):
    session, previews, ripped = unknown_disc_session(tmp_path, monkeypatch)

    def preview(cyanrip, cfg, **kwargs):
        previews.append(kwargs)
        if kwargs["no_musicbrainz"]:                      # -N: no link, so no track range either
            return rip.parse_preview(0, ["Disc tracks: 6"])
        return rip.parse_preview(1, UNKNOWN_DISC)
    monkeypatch.setattr(app.rip, "preview", preview)
    # No MusicBrainz, then type the tags: six titles without "Number of tracks"; rip.
    answers = feed_input(monkeypatch, ["n", "t", "Album", "X", "", "1", "2", "3", "4", "5", "6", "r"])
    assert app.preview_and_rip(session, "/dev/sr0") is not None and answers == []
    assert ripped[0]["no_musicbrainz"] and len(ripped[0]["tags"].titles) == 6
    assert f"To add this disc to MusicBrainz later: {UNKNOWN_DISC[2]}" in capsys.readouterr().out


def test_a_merge_with_something_left_in_the_working_folder_still_counts(tmp_path, monkeypatch, capsys):
    library_folder = disc_folder(tmp_path / "lib" / "BTS" / "Young Forever", 1, 2)
    second = disc_folder(tmp_path / "work" / "Young Forever", 2, 2)
    (second / "Young Forever CD2.log").write_text("log 2")
    state.AlbumState(second, done=["rip", "tags", "lyrics"]).save()
    real_merge = library.merge_disc

    def merge_disc(plan, target):
        real_merge(plan, target)
        (second / ".directory").write_text("[Dolphin]")  # a file manager looked meanwhile
    monkeypatch.setattr(app.library, "merge_disc", merge_disc)
    session = app.new_session(dict(default_cfg(), library_dir=str(tmp_path / "lib")), app.Options(),
                              tmp_path / "config.json")
    session.work_dir, session.library_dir = tmp_path / "work", tmp_path / "lib"
    album = state.load(second)
    feed_input(monkeypatch, [""])                          # add the disc; nothing asked again
    assert app.finish_step(session, album) and album.folder == library_folder
    assert (library_folder / "2.01 - T1.flac").exists()
    assert (tmp_path / "work" / "logs" / "Young Forever CD2.log").exists()   # the log still left the library
    captured = capsys.readouterr()
    assert "stayed" in captured.out + captured.err and "Move failed" not in captured.out + captured.err


def test_disc_zero_and_names_ending_in_dots_and_spaces():
    assert library._disc({"discnumber": "0"}) == "0" and library._disc({"discnumber": "01/2"}) == "1"
    assert library._disc({}) == ""
    assert library.safe_component("Vol. 1 .") == "Vol. 1" and library.safe_component(" . ") == "_"


def test_the_page_stops_when_closed_before_the_flow_started(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "run", lambda session: pytest.fail("the flow started"))
    run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"))
    assert run.prevent_start() and not run.started
    run.start()                                            # the page's first request, too late
    assert not run.thread.is_alive() and not run.prevent_start()
    started = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"))
    started._started.acquire()                             # as start() does
    assert not started.prevent_start() and started.started


def test_a_picture_file_is_read_when_its_question_comes(tmp_path):
    front = web.WebFront()
    preview = tmp_path / "cover-preview.png"
    preview.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
    first = front._register_image({"file": preview})
    preview.write_bytes(b"\x89PNG\r\n\x1a\nsecond")       # a changed cover under the same name
    second = front._register_image({"file": preview})
    preview.unlink()                                        # deleted after the question
    assert first != second
    assert front.image(first) == (b"\x89PNG\r\n\x1a\nfirst", "image/png")
    assert front.image(second)[0].endswith(b"second")
    with pytest.raises(web.ApiError) as missing:
        front.image(front._register_image({"file": tmp_path / "gone.png"}))
    assert missing.value.status == 502


def test_the_page_shows_no_file_link_for_the_cover(tmp_path, monkeypatch, front):
    shown = tmp_path / "cover-preview.jpg"
    monkeypatch.setattr(covertool.cover, "preview", lambda flac: shown)
    recorder = front()
    assert covertool._show_preview([]) == shown
    assert not any("file://" in text for _, text, _ in recorder.messages)
    ui.use(None)
    assert covertool._show_preview([]) == shown            # the terminal links it


def test_the_flow_follows_a_folder_the_tag_editor_renamed(tmp_path):
    front = web.WebFront()
    followed = []
    def edit():
        try:
            front.edit_tags(tmp_path / "Old", moved=followed.append)
        except web.Cancelled:
            pass                                           # the stop below, as on Ctrl+C
    thread, _ = _in_thread(edit)
    _wait_for_question(front)
    front.moved_tags(tmp_path / "New")                     # a save renamed it; the editor is still open
    assert followed == [tmp_path / "New"]
    front.stop()                                           # stopped before Continue
    thread.join(2)
    front.moved_tags(tmp_path / "Newer")                   # no editor open: nobody to tell
    assert followed == [tmp_path / "New"]


def test_tag_editor_checks_the_cue_and_log_names_too(tmp_path):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    long_album = "x" * 238                                 # folder 248 bytes: fits
    (folder / "Night∶ Lines (secure re-rip).log").write_text("re-rip log")   # 238 + 20 bytes: does not
    album = tageditor.read_album(folder)
    album["album"] = long_album
    with pytest.raises(tageditor.TagEditError, match="too long"):
        tageditor.save(folder, album)
    assert mutagen.flac.FLAC(folder / "01 - A.flac")["album"] == ["Night: Lines"]   # nothing written


def test_tag_editor_allows_a_change_of_case_on_a_case_insensitive_disk(tmp_path, monkeypatch):
    folder = _ripped_album(tmp_path, titles=("opening", "B"), album="night lines")
    real_exists = Path.exists

    def exists(self):                                      # as exFAT or SMB answer
        if real_exists(self):
            return True
        parent = self.parent
        return real_exists(parent) and any(p.name.lower() == self.name.lower() for p in parent.iterdir())
    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(tageditor, "_same", lambda a, b: a.parent == b.parent and a.name.lower() == b.name.lower())
    album = tageditor.read_album(folder)
    album["album"] = "Night Lines"
    album["tracks"][0]["title"] = "Opening"
    result = tageditor.save(folder, album)
    moved = tmp_path / "Night Lines (Limited)"
    assert result["folder"] == str(moved)
    assert sorted(p.name for p in moved.iterdir()) == ["01 - Opening.flac", "02 - B.flac",
                                                        "Night Lines.cue", "Night Lines.log"]


def test_version_suffixes_only_rank_pre_releases_lower():
    key = install.version_key
    assert key("0.9.3.1") < key("0.9.4-rc1") < key("0.9.4-rc3") < key("0.9.4")
    assert key("0.9.4-beta2") < key("0.9.4-rc1") and key("0.9.4-dev") < key("0.9.4-alpha")
    assert not key("0.9.3.1-1") < key("0.9.3.1") and not key("0.9.3.1+dfsg") < key("0.9.3.1")


def test_own_editors_are_checked_like_the_built_in_ones(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"editors": {
        "puddletag": {"name": "Puddletag", "commands": [["puddletag", "{dir}"]], "cmd": "typo"},
        "broken": "puddletag {dir}",
        "eartag": "not an object"}}), encoding="utf-8")
    with pytest.raises(config.ConfigError) as problems:
        config.load_config(path)
    text = str(problems.value)
    assert "unknown setting 'editors.puddletag.cmd'" in text
    assert "'editors.broken' must be an object" in text and "'editors.eartag' must be dict" in text


def test_config_warnings_are_repeated_on_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "run", lambda session: 0)
    run = web.Run(app.new_session(default_cfg(), app.Options(), tmp_path / "config.json"),
                  warnings=["Warning: 'lyrics_mode' must be one of ask, auto, interactive, skip"])
    try:
        run.start()
        run.thread.join(2)
        assert [(e["kind"], e["text"]) for e in run.front.events][0] == (
            "warn", "Warning: 'lyrics_mode' must be one of ask, auto, interactive, skip")
    finally:
        ui.use(None)


def test_musicbrainz_requests_keep_their_distance_across_threads(monkeypatch):
    clock = [100.0]
    slept = []
    monkeypatch.setattr(cover.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cover.time, "sleep", lambda s: slept.append(s) or clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(cover, "_last_mb_request", 0.0)
    threads = [threading.Thread(target=cover._wait_for_musicbrainz) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(2)
    assert slept == pytest.approx([cover.MB_INTERVAL_SECONDS] * 2)   # one after another


# --- more cases: stopped runs, the tag editor, merges, gain tags ----------------
def test_a_stopped_album_is_not_reported_as_finished(tmp_path, monkeypatch, album_dir):
    album = state.load(album_dir)
    found = [album, None]   # the album, then quit at the start
    for name in ("ask_missing_folders", "check_tools", "offer_staging_cleanup"):
        monkeypatch.setattr(app, name, lambda session: None)
    monkeypatch.setattr(app, "start", lambda session, returning=False: found.pop(0))
    monkeypatch.setattr(app, "continue_album", lambda session, album, first=None: None)   # stopped at a step
    monkeypatch.setattr(app, "summary", lambda session, album: None)
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    app.run(session)
    assert album.next_step() is not None and session.last_album is None


def test_tag_editor_puts_names_back_when_a_write_fails(tmp_path, monkeypatch):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    (folder / "Album.cue").write_text('FILE "01 - A.flac" WAVE\n', encoding="utf-8")
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"] = "A2"

    def refuse(self, *args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(mutagen.flac.FLAC, "save", refuse)
    with pytest.raises(tageditor.TagEditError, match="Could not write 01 - A.flac"):
        tageditor.save(folder, album)
    assert sorted(p.name for p in folder.glob("*.flac")) == ["01 - A.flac", "02 - B.flac"]
    assert '"01 - A.flac"' in (folder / "Album.cue").read_text(encoding="utf-8")


def test_tag_editor_refuses_a_file_it_cannot_write_before_renaming(tmp_path, monkeypatch):
    folder = _ripped_album(tmp_path, titles=("A", "B"))
    album = tageditor.read_album(folder)
    album["tracks"][0]["title"] = "A2"
    monkeypatch.setattr(tageditor.os, "access", lambda path, mode: False)
    with pytest.raises(tageditor.TagEditError, match="cannot be written"):
        tageditor.save(folder, album)
    assert (folder / "01 - A.flac").exists()


def test_a_folder_rename_that_fails_can_be_tried_again(tmp_path, monkeypatch):
    import mutagen.flac

    folder = _ripped_album(tmp_path, titles=("A", "B"))
    album = tageditor.read_album(folder)
    album["album"] = album["album"] + " II"
    real_rename = Path.rename

    def rename(self, target):
        if self == folder:
            raise PermissionError(13, "Permission denied")
        return real_rename(self, target)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(tageditor.TagEditError, match="nothing was saved"):
        tageditor.save(folder, album)
    assert mutagen.flac.FLAC(folder / "01 - A.flac")["album"] != [album["album"]]
    monkeypatch.setattr(Path, "rename", real_rename)
    assert tageditor.save(folder, album)["folderRenamed"]


def test_tags_of_a_wav_file_read_like_all_others(tmp_path):
    import wave

    from mutagen.id3 import TALB, TIT2, TPE1
    from mutagen.wave import WAVE

    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 80)
    audio = WAVE(path)
    audio.add_tags()
    audio.tags.add(TIT2(encoding=3, text="Song"))
    audio.tags.add(TPE1(encoding=3, text="Band"))
    audio.tags.add(TALB(encoding=3, text="LP"))
    audio.save()
    read = tags.read_tags(path)
    assert (read["title"], read["artist"], read["album"]) == ("Song", "Band", "LP")


def test_one_track_has_no_album_wide_tags(tmp_path):
    folder = tmp_path / "Single"
    folder.mkdir()
    make_flac(folder / "01 - A.flac", title="A", artist="B", album="C", musicbrainz_trackid="abc")
    album = tageditor.read_album(folder)
    assert album["other"] == {} and "MUSICBRAINZ_TRACKID" in album["tracks"][0]["other"]


def test_the_temporary_name_of_a_rename_fits_beside_a_long_name(tmp_path):
    folder = tmp_path / ("x" * 250)
    folder.mkdir()
    tageditor._rename(folder, folder, [])                                        # same file: a change of case
    assert folder.is_dir()


def test_empty_goes_back_although_an_album_was_typed_before(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    assert app.search_release(rip.ManualTags(album="Typed"), None) == ""
    assert app.ask_tags(rip.ManualTags(album="Typed"), None) is None


def test_discs_tagged_by_hand_join_with_cue_sheets_of_their_own(tmp_path):
    first, second = tmp_path / "lib" / "LP", tmp_path / "work" / "LP"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    make_flac(first / "01 - A.flac", title="A", artist="B", album="LP", albumartist="B", discnumber="1")
    make_flac(second / "01 - X.flac", title="X", artist="B", album="LP", albumartist="B", discnumber="2")
    for folder, text in ((first, "disc one"), (second, "disc two")):
        (folder / "LP.cue").write_text(text)
        (folder / "LP.log").write_text(text)
    merge = library.plan_disc_merge(second, first)
    library.merge_disc(merge, first)
    assert (first / "LP.cue").read_text() == "disc one" and (first / "LP CD2.cue").read_text() == "disc two"
    assert (first / "LP.log").read_text() == "disc one" and (first / "LP CD2.log").read_text() == "disc two"
    assert (first / "01 - X.flac").exists()


def test_a_track_of_that_name_still_refuses_a_merge(tmp_path):
    first, second = tmp_path / "lib" / "LP", tmp_path / "work" / "LP"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    make_flac(first / "01 - A.flac", title="A", artist="B", album="LP", albumartist="B", discnumber="1")
    make_flac(second / "01 - A.flac", title="A", artist="C", album="LP", albumartist="B", discnumber="2")
    with pytest.raises(library.MoveError):
        library.plan_disc_merge(second, first)


def test_a_look_at_a_free_drive_leaves_its_lock_file_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    with disc.hold("/dev/sr0"):
        pass
    lock = disc.lock_path("/dev/sr0")
    lock.write_text("123\n", encoding="utf-8")
    assert disc.busy("/dev/sr0") is None
    assert lock.read_text(encoding="utf-8") == "123\n"


def test_a_closed_pipe_does_not_fail_a_finished_run(tmp_path):
    # lyrembed started cdport and has ended: nobody reads the last line.
    read_end, write_end = os.pipe()
    os.close(read_end)
    root = Path(__file__).resolve().parent.parent
    code = f"import sys; sys.path.insert(0, {str(root)!r})\nfrom cdport import web\nweb._say('cdport finished: /album')"
    done = subprocess.run([sys.executable, "-c", code], stdout=write_end, stderr=subprocess.PIPE, text=True, timeout=20)
    os.close(write_end)
    assert done.returncode == 0 and done.stderr == ""


def test_a_secure_rerip_keeps_the_album_loudness_of_the_whole_disc(tmp_path, monkeypatch):
    import mutagen.flac

    work = tmp_path / "work"
    album = work / "Album"
    album.mkdir(parents=True)
    whole = {"replaygain_album_gain": "-8.00 dB", "replaygain_album_peak": "0.900000"}
    make_flac(album / "1 - A.flac", title="A", replaygain_track_gain="-7.00 dB", **whole)
    make_flac(album / "2 - B.flac", title="B", replaygain_track_gain="-9.00 dB", **whole)

    def cyanrip(cmd, cwd=None, lines=3, keep_bytes=8192):
        out = Path(cwd) / "Album"
        out.mkdir()
        make_flac(out / "2 - B.flac", title="B", replaygain_track_gain="-9.50 dB",
                  replaygain_album_gain="-9.50 dB", replaygain_album_peak="0.700000", r128_album_gain="-2000")
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", cyanrip)
    rip.rerip("cyanrip", default_cfg(), album, work, [2])
    track = mutagen.flac.FLAC(album / "2 - B.flac")
    assert track["replaygain_album_gain"] == ["-8.00 dB"] and track["replaygain_album_peak"] == ["0.900000"]
    assert "r128_album_gain" not in track                                       # the fast rip had none
    assert track["replaygain_track_gain"] == ["-9.50 dB"]                       # the secure rip's own


def cyanrip_gain(track_gain="-11.79 dB", album_gain="-10.00 dB"):
    """Gain tags as cyanrip 0.9.4-rc3 writes them: R128 = ReplayGain + 5 dB
    (Q7.8), where R128's reference makes it ReplayGain - 5 dB."""
    def r128(gain):
        return str(round((float(gain.split()[0]) + 5) * 256))
    return {"replaygain_track_gain": track_gain, "replaygain_album_gain": album_gain,
            "r128_track_gain": r128(track_gain), "r128_album_gain": r128(album_gain)}


def test_a_rip_loses_cyanrips_r128_gain_tags_that_are_10_db_off(tmp_path, monkeypatch):
    import mutagen.flac

    def cyanrip(cmd, cwd=None, lines=3, keep_bytes=8192):
        out = Path(cwd) / "Album"
        out.mkdir()
        make_flac(out / "1 - A.flac", title="A", **cyanrip_gain())
        make_flac(out / "2 - B.flac", title="B", r128_track_gain="-1739")  # no ReplayGain: all it has
        (out / "Album.cue").write_text("cue")
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", cyanrip)
    folder, _ = rip.rip("cyanrip", default_cfg(), tmp_path)
    track = mutagen.flac.FLAC(folder / "1 - A.flac")
    assert "r128_track_gain" not in track and "r128_album_gain" not in track
    assert track["replaygain_track_gain"] == ["-11.79 dB"] and track["replaygain_album_gain"] == ["-10.00 dB"]
    assert track["title"] == ["A"]
    assert mutagen.flac.FLAC(folder / "2 - B.flac")["r128_track_gain"] == ["-1739"]


def test_a_secure_rerip_loses_cyanrips_r128_gain_tags_too(tmp_path, monkeypatch):
    import mutagen.flac

    work = tmp_path / "work"
    album = work / "Album"
    album.mkdir(parents=True)
    make_flac(album / "1 - A.flac", title="A", **cyanrip_gain())  # ripped before the fix

    def cyanrip(cmd, cwd=None, lines=3, keep_bytes=8192):
        out = Path(cwd) / "Album"
        out.mkdir()
        make_flac(out / "1 - A.flac", title="A", **cyanrip_gain("-12.00 dB", "-12.00 dB"))
        return 0, []
    monkeypatch.setattr(rip.proc, "run_tail", cyanrip)
    rip.rerip("cyanrip", default_cfg(), album, work, [1])
    track = mutagen.flac.FLAC(album / "1 - A.flac")
    assert "r128_track_gain" not in track and "r128_album_gain" not in track
    assert track["replaygain_track_gain"] == ["-12.00 dB"]
    assert track["replaygain_album_gain"] == ["-10.00 dB"]  # the whole disc's, as before


def test_dropping_r128_gain_reports_a_file_it_cannot_read(tmp_path, capsys):
    broken = tmp_path / "1 - A.flac"
    broken.write_text("not a flac file")
    assert rip.drop_r128_gain([broken, tmp_path / "Album.cue"]) == []
    assert "1 - A.flac keeps cyanrip's R128 gain tags" in capsys.readouterr().out


def test_restart_finds_the_launcher_as_windows_starts_it(monkeypatch):
    # The launcher's sys.argv[0] has lost its .exe, so only which() finds the file.
    from pathlib import PureWindowsPath

    monkeypatch.setattr(sys, "argv", [r"C:\pipx\venvs\cdport\Scripts\cdport", "--flag"])
    monkeypatch.setattr(selfupdate.shutil, "which", lambda name: name + ".exe")
    monkeypatch.setattr(selfupdate, "Path", PureWindowsPath)
    assert selfupdate.restart_argv() == [r"C:\pipx\venvs\cdport\Scripts\cdport.exe", "--flag"]


def test_on_the_page_an_empty_prefilled_answer_stays_empty():
    front = web.WebFront()
    answers = []
    asking = threading.Thread(target=lambda: answers.append(front.ask_edit("Album", "Typed")), daemon=True)
    asking.start()
    deadline = time.monotonic() + 5
    while front.question is None:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert front.question["prefill"] == "Typed" and front.question["plain"]
    front.answer(front.question["id"], "")
    asking.join(5)
    assert answers == [""]


# --- updating on the page ---------------------------------------------------------
def test_the_page_installs_an_update_at_step_0_and_starts_again(tmp_path, monkeypatch, front):
    session = update_session(tmp_path, monkeypatch, "now")
    monkeypatch.setattr(sys, "argv", ["/home/u/.local/bin/cdport", "--web", "--update"])
    monkeypatch.setattr(selfupdate.shutil, "which", lambda name: name)
    shown = []
    monkeypatch.setattr(app.proc, "run_tail", lambda cmd, cwd=None: shown.append(cmd) or (0, []))
    recorder = front([True])
    monkeypatch.setattr(recorder, "supports", lambda feature: feature == "self_update")
    with pytest.raises(app.Restart) as restart:
        app.offer_self_update(session)
    assert recorder.questions[0][1] == "Update cdport to 9.0.0 now?"
    assert shown == [["/usr/bin/pipx", "upgrade", "cdport"]]               # its output goes to the page
    assert restart.value.argv == ["/home/u/.local/bin/cdport", "--web"]    # without --update


def test_no_on_the_page_goes_on_without_updating(tmp_path, monkeypatch, front):
    session = update_session(tmp_path, monkeypatch, "now")
    monkeypatch.setattr(app.proc, "run_tail", lambda cmd, cwd=None: pytest.fail("updated after a no"))
    recorder = front([False])
    monkeypatch.setattr(recorder, "supports", lambda feature: feature == "self_update")
    app.offer_self_update(session)
    assert recorder.questions


def test_an_update_found_late_is_offered_at_the_end_without_a_restart(tmp_path, monkeypatch, capsys):
    session = update_session(tmp_path, monkeypatch, "start")
    session.update_check = app.UpdateCheck()
    assert session.update_check.answered(5)
    ran = []
    monkeypatch.setattr(app.proc, "run", lambda cmd, cwd=None: ran.append(cmd) or 0)
    feed_input(monkeypatch, [""])                                               # update now? yes
    app.late_self_update(session)                                               # raises no Restart
    assert ran == [["/usr/bin/pipx", "upgrade", "cdport"]]
    assert "the next start uses it" in capsys.readouterr().out


def _serving(monkeypatch, flow):
    """web.serve with *flow* as the run; what it printed and its server."""
    from cdport import cli

    monkeypatch.setattr(cli, "run_session", flow)
    said, made = [], []

    class Recorded(web.Run):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(web, "Run", Recorded)
    monkeypatch.setattr(web, "_say", said.append)

    def visit():
        deadline = time.monotonic() + 5
        while not said and time.monotonic() < deadline:
            time.sleep(0.01)
        made[0].start()

    threading.Thread(target=visit, daemon=True).start()
    return said, made


def _restarting_flow(session):
    raise app.Restart(["cdport", "--web"])


def test_an_update_on_the_page_hands_its_address_to_the_new_process(tmp_path, monkeypatch):
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    said, made = _serving(monkeypatch, _restarting_flow)
    with pytest.raises(app.Restart) as restart:
        web.serve(session, open_browser=False)
    ui.use(None)
    url = said[0].split()[-1]
    port, token = url.removeprefix("http://127.0.0.1:").split("/?token=")
    assert restart.value.argv == ["cdport", "--web"] and restart.value.address == f"{port}:{token}"
    assert made[0].front.restarting and made[0].front.finished is None
    assert made[0].front.snapshot(0)["restarting"]


def test_no_restart_for_a_tab_that_was_closed_meanwhile(tmp_path, monkeypatch):
    # Nobody would reach the new process, and nothing would ever end it.
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    said, made = _serving(monkeypatch, _restarting_flow)
    monkeypatch.setattr(web._Server, "page_gone", lambda self: bool(made) and made[0].restart is not None)
    web.serve(session, open_browser=False)
    ui.use(None)


def test_the_new_process_takes_over_the_address_and_opens_no_second_tab(tmp_path, monkeypatch):
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    opened = []
    monkeypatch.setattr(web.container, "open_url", opened.append)
    monkeypatch.setattr(web, "_say", lambda message: None)
    servers = []

    class Stopped(web._Server):
        def __init__(self, *args):
            super().__init__(*args)
            servers.append(self)
            self.stop.set()

    monkeypatch.setattr(web, "_Server", Stopped)
    web.serve(session, port=port, token="kept")
    assert servers[0].port == port and servers[0].token == "kept" and not opened
    # The port taken meanwhile: a new address, and so a tab of its own.
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", port))
        taken.listen()
        web.serve(session, port=port, token="kept")
    assert servers[-1].port != port and servers[-1].token != "kept" and len(opened) == 1


def test_the_page_can_tell_a_new_process_from_the_one_it_knew(tmp_path):
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    assert web.Run(session).instance != web.Run(session).instance


def test_the_restart_address_stays_away_from_tools(monkeypatch):
    monkeypatch.setenv(cli.RESTART_ENV, "8123:abc")
    assert cli._take_restart() == (8123, "abc")
    assert cli.RESTART_ENV not in os.environ
    assert cli._take_restart() == (0, "")


def test_a_restart_passes_the_address_on(monkeypatch):
    started = []
    monkeypatch.setattr(cli.os, "execvp", lambda file, argv: started.append((argv, os.environ[cli.RESTART_ENV])))
    cli._restart(app.Restart(["/home/u/.local/bin/cdport", "--web"], "8123:abc"))
    assert started == [(["/home/u/.local/bin/cdport", "--web"], "8123:abc")]
    monkeypatch.delenv(cli.RESTART_ENV)


def test_a_new_cdport_that_cannot_start_is_reported(monkeypatch, capsys):
    def refuse(file, argv):
        raise OSError(2, "No such file")
    monkeypatch.setattr(cli.os, "execvp", refuse)
    assert cli._restart(app.Restart(["/gone/cdport"], "8123:abc")) == 1
    assert "start it again yourself" in "".join(capsys.readouterr())
    assert cli.RESTART_ENV not in os.environ


# --- the old name, cdimport -----------------------------------------------------
def test_cdimports_settings_move_to_cdport_and_the_old_place_links_there(tmp_path, monkeypatch):
    home = tmp_path / "config-home"
    old = home / "cdimport"
    old.mkdir(parents=True)
    (old / "config.json").write_text('{"cyanrip": {"offset": 6}}', encoding="utf-8")
    assert config.default_config_path() == old / "config.json"   # read where they are until moved
    worked, message = config.move_old_config()
    assert worked and "cdport" in message
    assert config.default_config_path() == home / "cdport" / "config.json"
    assert old.is_symlink() and json.loads((old / "config.json").read_text())["cyanrip"]["offset"] == 6
    assert config.load_config()[0]["cyanrip"]["offset"] == 6
    assert config.move_old_config() is None                        # once only


def test_nothing_moves_without_cdimports_settings_or_with_cdports_already_there(tmp_path):
    home = tmp_path / "config-home"
    assert config.move_old_config() is None and not home.exists()
    (home / "cdimport").mkdir(parents=True)
    (home / "cdport").mkdir()
    assert config.move_old_config() is None
    assert not (home / "cdimport").is_symlink() and config.config_dir() == home / "cdport"


def test_a_failed_move_keeps_using_the_settings_where_they_are(tmp_path, monkeypatch):
    old = tmp_path / "config-home" / "cdimport"
    old.mkdir(parents=True)

    def refuse(self, target):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(Path, "rename", refuse)
    worked, message = config.move_old_config()
    assert not worked and "Permission denied" in message
    assert config.config_dir() == old


def test_the_move_is_reported_at_start(tmp_path, monkeypatch, capsys):
    (tmp_path / "config-home" / "cdimport").mkdir(parents=True)
    monkeypatch.setattr(app, "new_session", lambda *a: (_ for _ in ()).throw(SystemExit(0)))
    with pytest.raises(SystemExit):
        cli.main([])
    assert "cdimport is now cdport" in capsys.readouterr().out


def test_started_as_cdimport_the_lines_other_programs_read_keep_the_old_name(tmp_path, monkeypatch):
    # Other programs may start `cdimport` and look for "cdimport is running at"
    # and "cdimport finished:".
    monkeypatch.setattr(sys, "argv", ["/home/u/.local/bin/cdimport", "--web"])
    assert config.program_name() == "cdimport"
    assert web.FINISHED_LINE.format(name=config.program_name(), folder="/a") == "cdimport finished: /a"
    said = []
    monkeypatch.setattr(web, "_say", said.append)

    class Stopped(web._Server):
        def __init__(self, *args):
            super().__init__(*args)
            self.stop.set()

    monkeypatch.setattr(web, "_Server", Stopped)
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    web.serve(session, open_browser=False)
    assert said[0].startswith("cdimport is running at http://127.0.0.1:")
    monkeypatch.setattr(sys, "argv", ["/home/u/.local/bin/cdport", "--web"])
    said.clear()
    web.serve(session, open_browser=False)
    assert config.program_name() == "cdport" and said[0].startswith("cdport is running at ")


def test_the_restart_address_of_a_cdimport_that_updated_itself_is_taken(monkeypatch):
    monkeypatch.setenv(cli.OLD_RESTART_ENV, "8123:abc")
    assert cli._take_restart() == (8123, "abc")
    assert cli.OLD_RESTART_ENV not in os.environ


def test_restart_through_the_cdimport_alias(monkeypatch, tmp_path):
    script = tmp_path / "cdimport"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(script), "--web"])
    assert selfupdate.restart_argv() == [str(script), "--web"]


def test_the_new_menu_entry_replaces_cdimports(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(desktop, "_refresh", lambda folder: None)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "cdport")])
    old_entry = tmp_path / "data" / "applications" / "cdimport.desktop"
    old_icon = desktop.icon_path("cdimport.svg")
    for path, text in ((old_entry, "[Desktop Entry]\nName=cdimport\n"), (old_icon, "<svg/>")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    desktop.install()
    assert desktop.entry_path().exists() and not old_entry.exists() and not old_icon.exists()
    # One by that name that cdimport did not write stays.
    old_entry.write_text("[Desktop Entry]\nName=Something else\n", encoding="utf-8")
    desktop.remove()
    assert old_entry.exists() and not desktop.entry_path().exists()


def test_the_old_commands_stay_as_aliases():
    # Read as text: tomllib needs Python 3.11, cdport runs on 3.10.
    lines = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8").splitlines()
    for line in ('cdport = "cdport.cli:main"', 'cdimport = "cdport.cli:main"',
                 'cdport-cover = "cdport.covertool:main"', 'cdimport-cover = "cdport.covertool:main"'):
        assert line in lines


def test_the_page_repeats_the_move_for_a_start_without_a_terminal(tmp_path, monkeypatch):
    (tmp_path / "config-home" / "cdimport").mkdir(parents=True)
    passed = {}
    monkeypatch.setattr(web, "serve", lambda session, **kwargs: passed.update(kwargs) or 0)
    assert cli.main(["--web", "--no-browser"]) == 0
    assert passed["notes"] and "cdimport is now cdport" in passed["notes"][0] and passed["warnings"] == []


# --- the D-Bus interface ------------------------------------------------------------
import signal  # noqa: E402

from cdport import dbus_service  # noqa: E402


class FakePageRun:
    """A page run's process: prints *lines*, then runs until released (or
    stopped, as with Ctrl+C: 130)."""

    def __init__(self, lines=(), code=0, hold=True):
        self.lines, self.code, self.signals = list(lines), code, []
        self.release = threading.Event()
        if not hold:
            self.release.set()
        self.stdout = self._out()

    def _out(self):
        yield from (line + "\n" for line in self.lines)
        self.release.wait(10)

    def wait(self):
        return self.code

    def send_signal(self, sig):
        self.signals.append(sig)
        self.code = 130
        self.release.set()



PAGE_LINE = "cdport is running at http://127.0.0.1:43210/?token=abc_DEF-1"


def bus_service(tmp_path, *processes, clock=None):
    started = []

    def spawn(command):
        started.append(command)
        return processes[len(started) - 1]
    service = dbus_service.Service(spawn=spawn, **({"clock": clock} if clock else {}))
    return service, started


def drain(service, count=1, timeout=5.0):
    """What the service sends, once *count* items came (or the time is up)."""
    out, deadline = [], time.monotonic() + timeout
    while len(out) < count and time.monotonic() < deadline:
        out += service.outgoing()
        time.sleep(0.01)
    return out




def write_user_config(tmp_path, **settings):
    path = tmp_path / "config-home" / "cdport" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")


def unfinished_album(work, name="Album"):
    folder = work / name
    folder.mkdir(parents=True)
    state.AlbumState(folder, done=["rip"]).save()
    return folder


def test_dbus_info_says_what_jewelcase_read_from_the_config(tmp_path):
    write_user_config(tmp_path, work_dir=str(tmp_path / "work"), library_dir="~/Musik", editor="kid3")
    service, _ = bus_service(tmp_path)
    signature, (info,) = service.call("GetInfo", "", (), None)
    assert signature == "a{sv}" and info["Version"] == ("s", config.__version__)
    assert info["InterfaceVersion"] == ("u", 1) and info["Editor"] == ("s", "kid3")
    assert info["WorkDir"] == ("s", str(tmp_path / "work"))
    assert info["LibraryDir"] == ("s", str(Path.home() / "Musik"))


def test_dbus_lists_unfinished_albums_without_a_working_folder_too(tmp_path):
    service, _ = bus_service(tmp_path)
    assert service.call("UnfinishedAlbums", "", (), None) == ("as", ([],))
    write_user_config(tmp_path, work_dir=str(tmp_path / "work"))
    folder = unfinished_album(tmp_path / "work")
    assert service.call("UnfinishedAlbums", "", (), None) == ("as", ([str(folder)],))


def test_dbus_import_answers_with_the_page_and_signals_the_end(tmp_path):
    process = FakePageRun([PAGE_LINE, "Open that address in your browser."])
    service, started = bus_service(tmp_path, process)
    library = tmp_path / "Musik"
    library.mkdir()
    assert service.call("Import", "a{sv}", ({"Library": ("s", str(library))},), "the call") is None
    assert started[0][-6:] == ["--web", "--no-browser", "--unvisited-timeout", "600", "-l", str(library)]
    assert drain(service) == [("return", "the call", "ss", ("1", "http://127.0.0.1:43210/?token=abc_DEF-1"))]
    assert service.call("Runs", "", (), None) == ("a(ss)", ([("1", "http://127.0.0.1:43210/?token=abc_DEF-1")],))
    process.lines.append("cdport finished: /m/Artist/Album")
    service.events.put(("album", "1", "/m/Artist/Album"))   # as _read does for that line
    process.release.set()
    assert drain(service) == [("signal", "Finished", "sis", ("1", 0, "/m/Artist/Album"))]
    assert service.runs == {}


def test_dbus_stop_is_ctrl_c_for_the_run(tmp_path):
    process = FakePageRun(["cdimport is running at http://127.0.0.1:1/?token=x"])   # the old name too
    service, _ = bus_service(tmp_path, process)
    service.call("Import", "a{sv}", ({},), "call")
    drain(service)
    assert service.call("Stop", "s", ("1",), None) == ("", ())
    # A second Stop (a second click) must not be a second Ctrl+C, which would
    # cut off web.serve's own stopping, and a rip with it.
    assert service.call("Stop", "s", ("1",), None) == ("", ())
    assert process.signals == [signal.SIGINT]
    assert drain(service) == [("signal", "Finished", "sis", ("1", 130, ""))]
    with pytest.raises(dbus_service.ServiceError) as gone:
        service.call("Stop", "s", ("1",), None)
    assert gone.value.name.endswith("UnknownRun")


def test_dbus_continues_only_albums_cdport_lists(tmp_path):
    write_user_config(tmp_path, work_dir=str(tmp_path / "work"))
    folder = unfinished_album(tmp_path / "work")
    service, started = bus_service(tmp_path, FakePageRun([PAGE_LINE]))
    for elsewhere in (str(tmp_path), "/etc", str(folder / "..")):
        with pytest.raises(dbus_service.ServiceError) as refused:
            service.call("Import", "a{sv}", ({"Folder": ("s", elsewhere)},), "call")
        assert refused.value.name.endswith("NotUnfinished")
    service.call("Import", "a{sv}", ({"Folder": ("s", str(folder))},), "call")
    assert str(folder) in started[0] and started[0].index(str(folder)) < started[0].index("--web")
    with pytest.raises(dbus_service.ServiceError) as busy:
        service.call("Import", "a{sv}", ({"Folder": ("s", str(folder))},), "call")
    assert busy.value.name.endswith("Busy") and len(started) == 1


def test_dbus_import_refuses_what_it_does_not_know(tmp_path):
    service, started = bus_service(tmp_path)
    for options, error in (({"Command": ("s", "rm")}, "InvalidArgs"), ({"Library": ("u", 1)}, "InvalidArgs"),
                           ({"Library": ("s", "relative")}, "InvalidArgs")):
        with pytest.raises(dbus_service.ServiceError) as refused:
            service.call("Import", "a{sv}", (options,), "call")
        assert refused.value.name.endswith(error)
    with pytest.raises(dbus_service.ServiceError) as wrong:
        service.call("Stop", "", (), None)
    assert wrong.value.name.endswith("InvalidArgs")
    with pytest.raises(dbus_service.ServiceError) as unknown:
        service.call("Run", "s", ("ls",), None)
    assert unknown.value.name.endswith("UnknownMethod") and started == []


def test_dbus_import_reports_a_run_that_ends_before_its_page(tmp_path):
    service, _ = bus_service(tmp_path, FakePageRun(["cdport: cannot start ..."], code=2, hold=False))
    service.call("Import", "a{sv}", ({},), "call")
    [(kind, caller, name, message)] = drain(service)
    assert (kind, caller) == ("error", "call") and name.endswith("Failed") and "exit code 2" in message


def test_dbus_import_gives_up_on_a_page_that_does_not_come(tmp_path):
    now = [0.0]
    process = FakePageRun()
    service, _ = bus_service(tmp_path, process, clock=lambda: now[0])
    service.call("Import", "a{sv}", ({},), "call")
    assert service.outgoing() == []
    now[0] = dbus_service.URL_TIMEOUT + 1
    [(kind, caller, name, message)] = service.outgoing()
    assert kind == "error" and "not up" in message and process.signals == [signal.SIGINT]
    assert drain(service) == [("signal", "Finished", "sis", ("1", 130, ""))]


def test_dbus_service_file_starts_this_cdport(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(dbus_service, "_reload_bus", lambda: None)
    shim = tmp_path / "my bin" / "cdport"
    shim.parent.mkdir()
    shim.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(shim)])
    assert cli.main(["--install-dbus-service"]) == 0
    path = tmp_path / "data" / "dbus-1" / "services" / "io.github.sobakah.cdport.service"
    assert path.read_text(encoding="utf-8") == (
        f"[D-BUS Service]\nName=io.github.sobakah.cdport\nExec='{shim}' --dbus\n")
    assert cli.main(["--remove-dbus-service"]) == 0 and not path.exists()
    assert "There was no" not in capsys.readouterr().out
    assert cli.main(["--remove-dbus-service"]) == 0 and "There was no" in capsys.readouterr().out


@pytest.fixture
def installing(tmp_path, monkeypatch):
    """--install and --uninstall in the test's own data folder, without a bus or a menu to refresh."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(dbus_service, "_reload_bus", lambda: None)
    monkeypatch.setattr(desktop, "_refresh", lambda folder: None)
    shim = tmp_path / "bin" / "cdport"
    shim.parent.mkdir()
    shim.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(shim)])
    return desktop.entry_path(), desktop.icon_path(), dbus_service.service_file_path()


def test_install_and_uninstall_do_the_app_menu_entry_and_the_dbus_service(installing, capsys):
    entry, icon, service = installing
    assert cli.main(["--install"]) == 0
    assert entry.is_file() and icon.is_file() and service.is_file()
    assert cli.main(["--uninstall"]) == 0
    assert not entry.exists() and not icon.exists() and not service.exists()
    capsys.readouterr()
    assert cli.main(["--uninstall"]) == 0
    out = capsys.readouterr().out
    assert "There was no app-menu entry." in out and "There was no D-Bus service file." in out


def test_uninstall_removes_the_service_also_when_the_entry_cannot_go(installing, capsys):
    entry, _, service = installing
    assert cli.main(["--install-dbus-service"]) == 0
    entry.mkdir(parents=True)                        # can't be unlinked
    assert cli.main(["--uninstall"]) == 2
    assert not service.exists() and "Could not remove" in "".join(capsys.readouterr())


def test_install_and_uninstall_go_alone():
    with pytest.raises(SystemExit):
        cli.main(["--install", "--uninstall"])


def test_dbus_page_command_continues_an_album_in_a_checkout(monkeypatch, tmp_path):
    launcher = tmp_path / "run.py"
    launcher.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(launcher), "--dbus"])
    assert dbus_service.page_command("/w/Album", "/m") == [
        sys.executable, str(launcher), "/w/Album", "--web", "--no-browser", "--unvisited-timeout", "600", "-l", "/m"]


def test_dbus_on_a_real_bus_started_by_the_bus(tmp_path, monkeypatch):
    """A private dbus-daemon with cdport's service file: the bus starts
    cdport --dbus at the first call, as the session bus does for Jewelcase."""
    import shutil

    pytest.importorskip("jeepney")
    daemon = shutil.which("dbus-daemon")
    if daemon is None:
        pytest.skip("no dbus-daemon")
    from jeepney import DBusAddress, MatchRule, MessageType, new_method_call
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection

    services = tmp_path / "services"
    services.mkdir()
    run_py = Path(__file__).resolve().parent.parent / "run.py"
    (services / f"{dbus_service.BUS_NAME}.service").write_text(
        dbus_service.service_file_text([sys.executable, str(run_py)]), encoding="utf-8")
    (tmp_path / "bus.conf").write_text(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <servicedir>{services}</servicedir>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/>
  </policy>
</busconfig>
""", encoding="utf-8")
    write_user_config(tmp_path, work_dir=str(tmp_path / "work"), library_dir=str(tmp_path / "Musik"),
                      check_for_updates=False)
    # The processes the bus starts are outside no_real_tools' reach: without
    # a PATH or a home with ~/.local/bin, they could not find a real tool.
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "no-tools"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = unfinished_album(tmp_path / "work")
    bus = subprocess.Popen([daemon, f"--config-file={tmp_path / 'bus.conf'}", "--nofork", "--print-address"],
                           stdout=subprocess.PIPE, text=True)
    try:
        address = bus.stdout.readline().strip()
        cdport_obj = DBusAddress(dbus_service.OBJECT_PATH, dbus_service.BUS_NAME, dbus_service.INTERFACE)
        with open_dbus_connection(bus=address) as conn:
            def call(method, signature=None, body=()):
                reply = conn.send_and_get_reply(new_method_call(cdport_obj, method, signature, body), timeout=30)
                assert reply.header.message_type == MessageType.method_return, reply.body
                return reply.body

            info = call("GetInfo")[0]
            assert info["Version"] == ("s", config.__version__)
            assert info["WorkDir"] == ("s", str(tmp_path / "work"))
            assert call("UnfinishedAlbums") == ([str(folder)],)
            finished = MatchRule(type="signal", interface=dbus_service.INTERFACE, member="Finished")
            conn.send_and_get_reply(message_bus.AddMatch(finished), timeout=10)
            with conn.filter(finished) as signals:
                run, url = call("Import", "a{sv}", ({"Folder": ("s", str(folder))},))
                assert url.startswith("http://127.0.0.1:") and "/?token=" in url
                assert call("Runs") == ([(run, url)],)
                call("Stop", "s", (run,))
                ended = conn.recv_until_filtered(signals, timeout=30)
            assert ended.body == (run, 130, "")   # stopped before the page's first visit
            album = tmp_path / "Musik" / "IU" / "Palette"
            album.mkdir(parents=True)
            make_flac(album / "01.flac", title="A")
            with conn.filter(finished) as signals:
                run, url = call("EditTags", "sa{sv}", (str(album), {}))
                assert url.startswith("http://127.0.0.1:") and "/?token=" in url
                call("Stop", "s", (run,))
                ended = conn.recv_until_filtered(signals, timeout=30)
            assert ended.body == (run, 130, "")
            assert not (album / STATE_FILE_NAME).exists()
            intro = conn.send_and_get_reply(new_method_call(
                DBusAddress(dbus_service.OBJECT_PATH, dbus_service.BUS_NAME, "org.freedesktop.DBus.Introspectable"),
                "Introspect"), timeout=10)
            assert 'name="Import"' in intro.body[0] and 'name="EditTags"' in intro.body[0]
    finally:
        bus.terminate()
        bus.wait(10)


# --- the old name and the D-Bus service: edge cases ------------------------
def test_a_symlinked_cdimport_config_folder_is_used_where_it_is(tmp_path):
    # A dotfile manager's link: not moved, and not dropped either.
    dotfiles = tmp_path / "dotfiles" / "cdimport"
    dotfiles.mkdir(parents=True)
    (dotfiles / "config.json").write_text('{"cyanrip": {"offset": 6}}', encoding="utf-8")
    home = tmp_path / "config-home"
    home.mkdir()
    (home / "cdimport").symlink_to(dotfiles)
    assert config.move_old_config() is None
    assert config.load_config()[0]["cyanrip"]["offset"] == 6


def test_the_drive_locks_stay_where_cdimport_looks_for_them():
    # An install under the old name still ripping and cdport must see each other's lock.
    assert config.runtime_dir().name == "cdimport"


def test_a_menu_entry_is_added_even_when_cdimports_cannot_be_removed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(desktop, "_refresh", lambda folder: None)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "cdport")])
    applications = tmp_path / "data" / "applications"
    applications.mkdir(parents=True)
    (applications / "cdimport.desktop").write_text("[Desktop Entry]\nName=cdimport\n", encoding="utf-8")
    real_unlink = Path.unlink

    def refuse(self, missing_ok=False):
        if self.name == "cdimport.desktop":
            raise PermissionError(13, "Permission denied")
        return real_unlink(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", refuse)
    assert cli.main(["--install-desktop-entry"]) == 0
    out = "".join(capsys.readouterr())
    assert desktop.entry_path().exists() and "old entry is still there" in out and "Permission denied" in out


def test_a_page_nobody_opens_ends_when_asked_to(tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(web, "_say", said.append)
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    started = time.monotonic()
    assert web.serve(session, open_browser=False, unvisited=0.2) == 130
    assert time.monotonic() - started < 5 and any("Nobody opened the page" in line for line in said)
    with pytest.raises(SystemExit):
        cli.main(["--unvisited-timeout", "5"])   # only with --web


def test_the_service_reads_exactly_the_lines_the_page_prints():
    for name in ("cdport", "cdimport"):
        line = web.RUNNING_LINE.format(name=name, url="http://127.0.0.1:8123/?token=a_B-9")
        assert dbus_service._PAGE.match(line).group(1) == "http://127.0.0.1:8123/?token=a_B-9"
        line = web.FINISHED_LINE.format(name=name, folder="/m/A B/Album: Live")
        assert dbus_service._FINISHED.match(line).group(1) == "/m/A B/Album: Live"
    assert not dbus_service._PAGE.match("lyrembed is running at http://127.0.0.1:1/?token=x")
    assert not dbus_service._PAGE.match("cdport is running at https://evil.example/?token=x")


def test_import_answers_before_d_bus_clients_give_up():
    assert dbus_service.URL_TIMEOUT < 25   # GDBus' and libdbus' default reply timeout


class FakeBus:
    """Just enough of a jeepney connection for dbus_service._answer: the bus
    answers RequestName and ReleaseName; *before_reply* comes before
    RequestName's answer, *after* before ReleaseName's; then *end*."""

    def __init__(self, before_reply=(), after=(), end=OSError("the bus went away")):
        self.outgoing_serial = itertools.count(1)
        self.sent, self.before_reply, self.after, self.end = [], list(before_reply), list(after), end
        self.answered = 0

    def send(self, message, serial=None):
        message.header.serial = serial or next(self.outgoing_serial)
        self.sent.append(message)

    def _bus_call(self):
        from jeepney import HeaderFields

        calls = [m for m in self.sent if m.header.fields.get(HeaderFields.destination) == "org.freedesktop.DBus"]
        return calls[self.answered] if self.answered < len(calls) else None

    def receive(self, timeout=None):
        from jeepney import new_method_return

        if self.before_reply:
            return self.before_reply.pop(0)
        if self.answered == 0 and self._bus_call() is not None:   # RequestName: "now the owner"
            self.answered += 1
            return new_method_return(self._bus_call() or self.sent[0], "u", (1,))
        if self.after:
            return self.after.pop(0)
        if (release := self._bus_call()) is not None:              # ReleaseName, or RequestName again
            self.answered += 1
            return new_method_return(release, "u", (1,))
        raise self.end


import itertools  # noqa: E402


def test_the_service_survives_a_failing_call_and_keeps_the_one_that_started_it(tmp_path, capsys):
    pytest.importorskip("jeepney")
    from jeepney import DBusAddress, MessageType, new_method_call

    target = DBusAddress(dbus_service.OBJECT_PATH, dbus_service.BUS_NAME, dbus_service.INTERFACE)
    first = new_method_call(target, "Runs")              # arrives before RequestName's reply
    first.header.serial = 7
    failing = new_method_call(target, "UnfinishedAlbums")
    failing.header.serial = 8
    then = new_method_call(target, "Runs")
    then.header.serial = 9
    bus = FakeBus(before_reply=[first], after=[failing, then])
    service = dbus_service.Service()
    service.unfinished = lambda: (_ for _ in ()).throw(PermissionError(13, "Permission denied"))
    assert dbus_service._answer(bus, service, idle_exit=60) == 0   # ended by the bus going away
    replies = bus.sent[1:]
    assert [m.header.message_type for m in replies] == [MessageType.method_return, MessageType.error,
                                                        MessageType.method_return]
    assert "PermissionError" in replies[1].body[0] and "Traceback" in capsys.readouterr().err


def _call(method, signature=None, body=(), serial=7):
    from jeepney import DBusAddress, new_method_call

    msg = new_method_call(DBusAddress(dbus_service.OBJECT_PATH, dbus_service.BUS_NAME, dbus_service.INTERFACE),
                          method, signature, body)
    msg.header.serial = serial
    return msg


def test_the_service_answers_what_came_while_it_let_go_of_its_name():
    # Idle, the service releases its name before it ends: a call the bus
    # routed to it just before is still answered, the next one starts a new one.
    pytest.importorskip("jeepney")
    from jeepney import HeaderFields, MessageType

    bus = FakeBus(after=[_call("Runs")], end=TimeoutError())
    assert dbus_service._answer(bus, dbus_service.Service(), idle_exit=-1) == 0
    assert [m.header.fields.get(HeaderFields.member) for m in bus.sent[:2]] == ["RequestName", "ReleaseName"]
    assert bus.sent[2].header.message_type == MessageType.method_return
    assert bus.sent[2].header.fields[HeaderFields.reply_serial] == 7


def test_a_run_started_while_letting_go_of_the_name_takes_it_back(tmp_path):
    """Or Stop and Runs would reach a new cdport that doesn't know the run."""
    pytest.importorskip("jeepney")
    from jeepney import HeaderFields, MessageType

    process = FakePageRun([PAGE_LINE])
    service, _ = bus_service(tmp_path, process)
    bus = FakeBus(after=[_call("Import", "a{sv}", ({},))], end=TimeoutError())
    threading.Timer(1.0, process.release.set).start()
    assert dbus_service._answer(bus, service, idle_exit=-1) == 0
    members = [m.header.fields.get(HeaderFields.member) for m in bus.sent
               if m.header.message_type == MessageType.method_call]
    assert members == ["RequestName", "ReleaseName", "RequestName", "ReleaseName"]
    reply = next(m for m in bus.sent if m.header.fields.get(HeaderFields.reply_serial) == 7)
    assert reply.body[0] == "1"


def test_the_service_lets_go_of_its_name_before_waiting_for_its_runs(tmp_path, monkeypatch):
    pytest.importorskip("jeepney")
    import contextlib
    import jeepney.io.blocking
    from jeepney import HeaderFields

    class Conn(contextlib.nullcontext):
        sent = []

        def send(self, message, serial=None):
            self.sent.append(message)
    process = FakePageRun([PAGE_LINE])
    service, _ = bus_service(tmp_path, process)
    service.call("Import", "a{sv}", ({},), "call")
    drain(service)
    monkeypatch.setattr(jeepney.io.blocking, "open_dbus_connection", lambda bus: Conn())
    monkeypatch.setattr(dbus_service, "_answer", lambda conn, service, idle_exit: 0)   # the bus went away
    threading.Timer(0.3, process.release.set).start()
    assert dbus_service.serve(service) == 0
    assert [m.header.fields.get(HeaderFields.member) for m in Conn.sent] == ["ReleaseName"]
    assert service.runs == {}


def test_the_service_waits_for_its_runs_before_it_ends(tmp_path):
    process = FakePageRun([PAGE_LINE])
    service, _ = bus_service(tmp_path, process)
    service.call("Import", "a{sv}", ({},), "call")
    drain(service)
    threading.Timer(0.3, process.release.set).start()
    started = time.monotonic()
    dbus_service._outlive_runs(service)
    assert service.runs == {} and time.monotonic() - started >= 0.25


# --- a start to come back to, jumps, the tag editor over D-Bus -----------------
def test_the_start_offers_a_disc_unfinished_albums_and_folders(tmp_path, monkeypatch, front):
    work = tmp_path / "work"
    folder = unfinished_album(work)
    make_flac(folder / "01.flac", title="A")
    session = app.new_session({**default_cfg(), "work_dir": str(work)}, app.Options(), tmp_path / "config.json")
    session.cyanrip = "cyanrip"
    drive = disc.Drive("/dev/sr0", "ASUS", "audio")
    monkeypatch.setattr(app, "ready_drive", lambda session: drive)
    recorder = front(["1"])
    assert app.start(session).folder == folder
    kind, prompt, details = recorder.questions[0]
    assert [key for key, _ in details["options"]] == ["d", "1", "o", "t", "q"]
    assert details["default"] == "d" and "/dev/sr0" in details["options"][0][1]
    assert details["info"]["images"] == {"1": {"album": str(folder)}}   # its cover on the page

    # Without a disc: the unfinished album first; after an album, quitting.
    monkeypatch.setattr(app, "ready_drive", lambda session: None)
    recorder = front(["q", "q"])
    assert app.start(session) is None and app.start(session, returning=True) is None
    assert [q[2]["default"] for q in recorder.questions] == ["1", "q"]


def test_the_start_goes_straight_to_the_tags_of_any_folder(tmp_path, monkeypatch, front, album_dir):
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    edited = []
    monkeypatch.setattr(app, "tags_step", lambda s, album, direct=False: edited.append((album, direct)) or True)
    recorder = front(["t", str(tmp_path / "nowhere"), str(album_dir), "q"])
    assert app.start(session) is None
    [(album, direct)] = edited
    assert album.folder == album_dir and album.transient and direct
    assert not (album_dir / STATE_FILE_NAME).exists()          # only looked at: no state file
    assert ("error", f"Not a folder: {tmp_path / 'nowhere'}", {}) in recorder.messages


def test_edit_tags_only_runs_the_editor_and_leaves_no_trace(tmp_path, monkeypatch, album_dir, capsys):
    editor = tools.Editor("eartag", "Ear Tag", ["eartag", "{files}"])
    monkeypatch.setattr(app.tags.proc, "launch",
                        lambda cmd, settle_seconds=2.0: SimpleNamespace(failure=lambda: None, close=lambda: None))
    answers = feed_input(monkeypatch, ["", "", "c"])  # open Ear Tag, Enter when done, done
    assert run_cli(tmp_path, monkeypatch, [str(album_dir), "--edit-tags"], editor=editor) == 0
    out = capsys.readouterr().out
    assert answers == [] and "0. Tools" not in out and "Start" not in out and "q  stop" not in out
    assert not (album_dir / STATE_FILE_NAME).exists()


def test_step_option_begins_with_that_step(tmp_path, monkeypatch, album_dir, capsys):
    # Finish right away: keep it in the working folder; the start: quit.
    answers = feed_input(monkeypatch, ["k", "q"])
    assert run_cli(tmp_path, monkeypatch, [str(album_dir), "--step", "finish"]) == 0
    out = capsys.readouterr().out
    assert answers == [] and "3. Tags" not in out and "Not done: Tags and Lyrics" in out
    assert "– Tags      skipped" in out and "– Lyrics    skipped" in out


@pytest.mark.parametrize("argv", [["--step", "tags"], ["--edit-tags"], ["x", "--step", "tags", "--edit-tags"]])
def test_step_options_need_one_folder(tmp_path, monkeypatch, argv):
    with pytest.raises(SystemExit) as stop:
        run_cli(tmp_path, monkeypatch, argv)
    assert stop.value.code == 2


def jump_session(tmp_path, monkeypatch, album_dir, script):
    """continue_album with steps that only record themselves; *script* maps
    a step's visit (name, nth) to a jump it makes instead of finishing."""
    visits = []

    def step(name):
        def handler(session, album, direct=False):
            visits.append((name, direct))
            jump = script.get((name, sum(1 for v in visits if v[0] == name)))
            if jump:
                raise ui.Jump(jump)
            album.mark(name)
            return True
        return handler
    for name in ("tags", "lyrics", "finish"):
        monkeypatch.setattr(app, f"{name}_step", step(name))
    monkeypatch.setattr(app, "offer_cover", lambda folder: visits.append(("cover", False)))
    session = app.new_session(default_cfg(), app.Options(), tmp_path / "config.json")
    album = state.load(album_dir)
    album.save()
    return session, album, visits


def test_a_jump_runs_that_step_and_the_order_goes_on_after_it(tmp_path, monkeypatch, album_dir, front):
    # At tags, the page goes to lyrics; finish follows, tags stays open
    # (finish_step itself counts it as skipped), and the cover returns to
    # the step it interrupted.
    session, album, visits = jump_session(tmp_path, monkeypatch, album_dir,
                                          {("tags", 1): "lyrics", ("finish", 1): "cover"})
    recorder = front()
    app.continue_album(session, album)
    assert [v[0] for v in visits] == ["cover", "tags", "lyrics", "finish", "cover", "finish"]
    assert album.done == ["rip", "lyrics", "finish"] and album.is_open("tags")
    navigation = [m for m in recorder.messages if m[0] == "navigation"]
    assert navigation == []   # RecordingFront has no navigation of its own: the default does nothing


def test_a_jump_to_the_start_leaves_the_album_to_the_caller(tmp_path, monkeypatch, album_dir):
    session, album, visits = jump_session(tmp_path, monkeypatch, album_dir, {("tags", 1): "start"})
    with pytest.raises(ui.Jump):
        app.continue_album(session, album)
    assert album.next_step() == "tags" and state.load(album_dir).next_step() == "tags"


def test_a_done_step_can_be_run_again(tmp_path, monkeypatch, album_dir):
    session, album, visits = jump_session(tmp_path, monkeypatch, album_dir, {("finish", 1): "tags"})
    app.continue_album(session, album)
    assert [v[0] for v in visits] == ["cover", "tags", "lyrics", "finish", "tags", "finish"]


def test_finishing_skips_the_steps_jumped_past(tmp_path, monkeypatch, album_dir):
    session = app.new_session({**default_cfg(), "library_dir": str(tmp_path / "lib")}, app.Options(),
                              tmp_path / "config.json")
    album = state.load(album_dir)
    feed_input(monkeypatch, ["k"])
    assert app.finish_step(session, album)
    assert album.skipped == ["tags", "lyrics"] and album.next_step() is None


def test_web_front_jumps_only_where_the_flow_lets_it(tmp_path):
    front = web.WebFront()
    asked = []

    def flow():
        ui.use(front)
        ui.navigation(tmp_path, {"rip": "done", "tags": "open"}, now="tags", targets=("start", "tags"))
        try:
            ui.confirm("Continue?")
        except ui.Jump as jump:
            asked.append(jump.target)
        ui.navigation()
        try:
            ui.pause(5)
        except ui.Jump as jump:
            asked.append(jump.target)

    thread = threading.Thread(target=flow, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while front.question is None and time.monotonic() < deadline:
        time.sleep(0.01)
    snapshot = front.snapshot(0)
    assert snapshot["album"]["name"] == tmp_path.name and snapshot["album"]["steps"]["rip"] == "done"
    assert snapshot["targets"] == ["start", "tags"]
    with pytest.raises(web.ApiError) as refused:
        front.jump("lyrics")
    assert refused.value.status == 409
    front.jump("tags")
    while not front._pausing and time.monotonic() < deadline:
        time.sleep(0.01)
    with pytest.raises(web.ApiError):
        front.jump("start")   # no targets any more
    with front._cond:
        front.targets = ("start",)
    front.jump("start")       # the wait for a disc ends too
    thread.join(5)
    assert asked == ["tags", "start"]
    assert any(e["kind"] == "answer" and e["text"] == "Went to Tags" for e in front.events)
    ui.use(None)


def test_web_front_does_not_jump_while_a_tool_runs():
    front = web.WebFront()
    front.navigation(None, ("start",))
    front.message("tool_start", "cyanrip", name="cyanrip")
    with pytest.raises(web.ApiError, match="tool is running"):
        front.jump("start")


def test_web_front_album_bar_follows_a_renamed_folder(tmp_path):
    front = web.WebFront()
    front.navigation({"folder": str(tmp_path / "A"), "name": "A", "path": "A", "steps": {}, "now": "tags"}, ())
    front.question = {"id": 1, "kind": "tag_editor", "folder": str(tmp_path / "A")}
    front.moved_tags(tmp_path / "B")
    assert front.album["folder"] == str(tmp_path / "B") and front.album["name"] == "B"


def _flac_with_cover(folder, data=b"\xff\xd8\xff a cover"):
    from mutagen.flac import FLAC, Picture
    folder.mkdir(parents=True, exist_ok=True)
    track = make_flac(folder / "01.flac", title="A")
    audio = FLAC(track)
    picture = Picture()
    picture.type, picture.mime, picture.data = 3, "image/jpeg", data
    audio.add_picture(picture)
    audio.save()
    return folder


def test_album_cover_is_the_embedded_one_else_a_cover_file(tmp_path):
    assert tageditor.album_cover(_flac_with_cover(tmp_path / "A")) == (b"\xff\xd8\xff a cover", "image/jpeg")
    plain = tmp_path / "B"
    plain.mkdir()
    make_flac(plain / "01.flac", title="A")
    with pytest.raises(tageditor.TagEditError):
        tageditor.album_cover(plain)
    (plain / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n a png")
    assert tageditor.album_cover(plain)[1] == "image/png"


@pytest.fixture
def folder_page(monkeypatch, tmp_path):
    """A running page whose flow asks for a folder, with an album open."""
    album = _flac_with_cover(tmp_path / "work" / "Album")

    def flow(session):
        ui.navigation(album, {"rip": "done"}, now="tags", targets=("start",))
        try:
            return 0 if ui.ask_path("Album folder", folders=True) else 1
        except ui.Jump as jump:
            return 5 if jump.target == "start" else 6

    monkeypatch.setattr(app, "run", flow)
    session = app.new_session({**default_cfg(), "work_dir": str(tmp_path / "work"),
                               "library_dir": str(tmp_path / "lib")}, app.Options(), tmp_path / "config.json")
    run = web.Run(session)
    server = web._Server(run, "test-token")
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield server, album
    if run.started:
        run.stop()
        run.thread.join(2)
    ui.use(None)
    server.shutdown()
    server.server_close()


def test_web_folder_picker_and_album_cover(folder_page, tmp_path):
    server, album = folder_page
    response, body = _http(server, "GET", "/api/folders")
    assert response.status == 409                      # nothing asks for a folder before the flow runs
    deadline = time.monotonic() + 5
    state = {}
    while not state.get("question") and time.monotonic() < deadline:
        state = _http(server, "GET", "/api/state?since=0")[1]
    assert state["question"]["folders"] and state["album"]["name"] == "Album"
    response, listing = _http(server, "GET", "/api/folders")
    assert response.status == 200 and listing["path"] == str((tmp_path / "work").resolve())
    assert listing["dirs"] == [{"name": "Album", "path": str((tmp_path / "work" / "Album").resolve())}]
    assert [p["name"] for p in listing["places"]] == ["Rip folder", "Library", "Home"]
    inside = _http(server, "GET", "/api/folders?path=" + quote(listing["dirs"][0]["path"]))[1]
    assert inside["audioFiles"] == 1 and inside["dirs"] == []
    response, data = _http(server, "GET", "/api/album-cover?v=1")
    assert response.status == 200 and data == b"\xff\xd8\xff a cover"
    assert _http(server, "POST", "/api/goto", {"target": "lyrics"})[0].status == 409
    assert _http(server, "POST", "/api/goto", {"target": "start"})[0].status == 200
    while state.get("finished") is None and time.monotonic() < deadline:
        state = _http(server, "GET", "/api/state?since=0")[1]
    assert state["finished"] == 5   # the flow went to the start


def test_dbus_edits_tags_only_where_cdport_and_the_caller_keep_music(tmp_path, monkeypatch):
    music = tmp_path / "home" / "Musik"
    monkeypatch.setattr(config, "music_dir_suggestion", lambda: str(music))
    write_user_config(tmp_path, work_dir=str(tmp_path / "work"), library_dir=str(tmp_path / "lib"))
    in_library = _flac_with_cover(tmp_path / "lib" / "IU" / "Palette")
    in_music = _flac_with_cover(music / "Other")
    service, started = bus_service(tmp_path, FakePageRun([PAGE_LINE]), FakePageRun([PAGE_LINE]))
    assert service.call("EditTags", "sa{sv}", (str(in_library), {}), "call") is None
    assert started[0][-6:] == [str(in_library.resolve()), "--edit-tags", "--web", "--no-browser",
                               "--unvisited-timeout", "600"]
    assert drain(service) == [("return", "call", "ss", ("1", "http://127.0.0.1:43210/?token=abc_DEF-1"))]
    service.call("EditTags", "sa{sv}", (str(in_music), {}), "call")

    empty = tmp_path / "lib" / "Empty"
    empty.mkdir()
    (tmp_path / "elsewhere").mkdir()
    _flac_with_cover(tmp_path / "elsewhere" / "Album")
    for folder, options, error in ((str(in_library), {}, "Busy"),
                                   ("relative/Album", {}, "InvalidArgs"),
                                   (str(tmp_path / "elsewhere" / "Album"), {}, "NotAllowed"),
                                   (str(tmp_path / "lib" / ".." / "elsewhere" / "Album"), {}, "NotAllowed"),
                                   ("/etc", {}, "NotAllowed"),
                                   (str(tmp_path / "lib" / "Gone"), {}, "NoFolder"),
                                   (str(empty), {}, "NoAlbum"),
                                   (str(in_music), {"Command": ("s", "rm")}, "InvalidArgs")):
        with pytest.raises(dbus_service.ServiceError) as refused:
            service.call("EditTags", "sa{sv}", (folder, options), "call")
        assert refused.value.name.endswith(error), (folder, refused.value)
    assert len(started) == 2


def test_dbus_never_edits_the_whole_home_folder(tmp_path, monkeypatch):
    # No XDG_MUSIC_DIR and no ~/Music: the suggestion would be the home folder.
    monkeypatch.setattr(config, "music_dir_suggestion", lambda: str(Path.home()))
    service, _ = bus_service(tmp_path)
    assert Path.home().resolve() not in service.editable_places()


def test_dbus_edit_tags_page_command():
    command = dbus_service.page_command("/m/Album", edit_tags=True)
    assert command[-6:] == ["/m/Album", "--edit-tags", "--web", "--no-browser", "--unvisited-timeout", "600"]
    assert "EditTags" in dbus_service.INTROSPECTION


# --- the tag editor and the cover step for MP3, Ogg Vorbis, Opus and M4A ----
# Tiny files of silence (made once with FFmpeg; tests never run it).
TEST_DATA = Path(__file__).resolve().parent / "data"
OTHER_FORMATS = ("mp3", "ogg", "opus", "m4a")


def _album_in(folder: Path, ext: str, titles=("One", "Two"), album="Album", **more) -> Path:
    """A cyanrip-named album of *ext* files, tagged through audiotags."""
    from cdport import audiotags

    folder.mkdir(parents=True, exist_ok=True)
    for n, title in enumerate(titles, 1):
        path = folder / f"{n:02d} - {title}.{ext}"
        path.write_bytes((TEST_DATA / f"silence.{ext}").read_bytes())
        tagged = audiotags.open_file(path)
        for key, value in {"title": title, "artist": "IU", "album": album, "albumartist": "IU",
                           "tracknumber": str(n), "date": "2017", **more}.items():
            tagged.set(key, [value])
        tagged.save()
    return folder


@pytest.mark.parametrize("ext", OTHER_FORMATS)
def test_tag_editor_edits_other_formats_like_flac(tmp_path, ext):
    from cdport import audiotags

    folder = _album_in(tmp_path / "Album", ext)
    album = tageditor.read_album(folder)
    assert (album["album"], album["albumArtist"], album["date"], album["others"]) == ("Album", "IU", "2017", 0)
    assert [t["title"] for t in album["tracks"]] == ["One", "Two"] and album["formats"] == [audiotags.open_file(
        next(folder.iterdir())).kind]
    album["album"], album["albumArtists"], album["genre"] = "Album (Deluxe)", ["IU", "Suga"], "K-Pop"
    album["tracks"][0].update(title="Uno", artist="IU feat. Suga", artists=["IU", "Suga"])
    album["tracks"][1]["disc"] = "1/2"
    result = tageditor.save(folder, album)
    assert result["renamed"] == [[f"01 - One.{ext}", f"01 - Uno.{ext}"]] and result["folderRenamed"]
    again = tageditor.read_album(Path(result["folder"]))
    assert (again["album"], again["albumArtists"], again["genre"]) == ("Album (Deluxe)", ["IU", "Suga"], "K-Pop")
    first, second = again["tracks"]
    assert (first["file"], first["title"], first["artist"], first["artists"]) == \
        (f"01 - Uno.{ext}", "Uno", "IU feat. Suga", ["IU", "Suga"])
    assert (second["title"], second["disc"], second["track"]) == ("Two", "1/2", "2")


@pytest.mark.parametrize("ext", OTHER_FORMATS)
def test_cover_step_embeds_and_changes_covers_in_other_formats(tmp_path, ext):
    from cdport import audiotags

    folder = _album_in(tmp_path / "A", ext)
    files = tags.audio_files(folder)
    assert cover.missing(files) == files and tageditor.read_album(folder)["cover"] == ""
    assert cover.embed(files, JPEG) == 2 and cover.missing(files) == []
    assert tageditor.album_cover(folder) == (JPEG, "image/jpeg")
    png = b"\x89PNG\r\n\x1a\n a png"
    assert cover.embed(files, png, replace=True) == 2
    pictures = audiotags.open_file(files[0]).pictures()
    assert [(p.type, p.mime, p.data) for p in pictures] == [(3, "image/png", png)]
    assert tageditor.cover(folder, files[0].name) == (png, "image/png")


def test_mp3_tags_keep_their_id3_version_and_readable_names(tmp_path):
    from mutagen.id3 import COMM, TCOM, TXXX
    from mutagen.mp3 import MP3

    folder = _album_in(tmp_path / "A", "mp3", titles=("One",))
    path = next(folder.iterdir())
    audio = MP3(path)
    audio.tags.add(TCOM(encoding=3, text=["Lee Jong-hoon"]))
    audio.tags.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text=["album-id"]))
    audio.tags.add(COMM(encoding=3, lang="eng", desc="", text=["a note"]))
    audio.save(v2_version=3)
    album = tageditor.read_album(folder)
    assert album["tracks"][0]["other"] == {"COMMENT": ["a note"], "COMPOSER": ["Lee Jong-hoon"],
                                           "MusicBrainz Album Id": ["album-id"]}
    album["tracks"][0]["other"].update(COMPOSER=["Lee Jong-hoon", "IU"], COMMENT=[])
    tageditor.save(folder, album)
    audio = MP3(path)
    assert audio.tags.version[:2] == (2, 3)                       # not raised to 2.4
    assert audio.tags["TCOM"].text == ["Lee Jong-hoon/IU"]        # 2.3 joins several values
    assert not audio.tags.getall("COMM") and audio.tags["TXXX:MusicBrainz Album Id"].text == ["album-id"]


def test_m4a_free_form_tags_are_listed_and_numbers_checked(tmp_path):
    from mutagen.mp4 import MP4, MP4FreeForm

    folder = _album_in(tmp_path / "A", "m4a", titles=("One",))
    path = next(folder.iterdir())
    audio = MP4(path)
    audio["----:com.apple.iTunes:MusicBrainz Album Id"] = [MP4FreeForm(b"album-id")]
    audio["\xa9wrt"] = ["Lee Jong-hoon"]
    audio["cpil"] = True                                          # a flag: not text, not listed
    audio.save()
    album = tageditor.read_album(folder)
    assert album["tracks"][0]["other"] == {"COMPOSER": ["Lee Jong-hoon"], "MusicBrainz Album Id": ["album-id"]}
    album["tracks"][0]["track"] = "A1"
    assert "only numbers" in tageditor.plan(folder, album)["problem"]
    with pytest.raises(tageditor.TagEditError, match="only numbers"):
        tageditor.save(folder, album)
    album["tracks"][0].update(track="3/12", other={"COMPOSER": ["IU"], "MusicBrainz Album Id": ["other-id"]})
    tageditor.save(folder, album)
    audio = MP4(path)
    assert audio["trkn"] == [(3, 12)] and audio["\xa9wrt"] == ["IU"] and audio["cpil"]
    assert bytes(audio["----:com.apple.iTunes:MusicBrainz Album Id"][0]) == b"other-id"


def test_mp3_dates_are_checked_before_anything_is_written(tmp_path):

    folder = _album_in(tmp_path / "A", "mp3", titles=("One",))
    album = tageditor.read_album(folder)
    album["date"], album["tracks"][0]["title"] = "spring 2017", "Uno"
    assert "2024-05-17" in tageditor.plan(folder, album)["problem"]
    with pytest.raises(tageditor.TagEditError, match="2024-05-17"):
        tageditor.save(folder, album)
    assert [p.name for p in folder.iterdir()] == ["01 - One.mp3"]  # not renamed either
    album["date"] = "2017-04-21"
    tageditor.save(folder, album)
    assert tageditor.read_album(folder.parent / "A")["date"] == "2017-04-21"


def test_an_id3_back_cover_without_a_description_stays(tmp_path):
    from mutagen.id3 import APIC
    from mutagen.mp3 import MP3
    from cdport import audiotags

    folder = _album_in(tmp_path / "A", "mp3", titles=("One",))
    path = next(folder.iterdir())
    audio = MP3(path)
    audio.tags.add(APIC(encoding=3, mime="image/jpeg", type=4, desc="", data=b"back"))
    audio.save()
    assert cover.missing([path]) == [path]                       # a back cover is no front cover
    cover.embed([path], JPEG)
    assert sorted((p.type, p.data) for p in audiotags.open_file(path).pictures()) == [(3, JPEG), (4, b"back")]


def test_tag_editor_takes_an_album_of_mixed_formats_and_skips_wav(tmp_path):

    folder = _album_in(tmp_path / "Album", "opus", titles=("One",))
    _album_in(folder, "mp3", titles=("Skip", "Two"))
    (folder / "01 - Skip.mp3").unlink()
    (folder / "03 - Bonus.wav").write_bytes(b"RIFF")
    album = tageditor.read_album(folder)
    assert [t["file"] for t in album["tracks"]] == ["01 - One.opus", "02 - Two.mp3"]
    assert album["formats"] == ["MP3", "Opus"] and album["others"] == 1
    album["album"] = "B"
    assert tageditor.save(folder, album)["changed"] == 2
    assert tageditor.read_album(tmp_path / "B")["differing"] == []


def test_dbus_edits_tags_of_mp3_albums_and_says_which_formats(tmp_path, monkeypatch):
    write_user_config(tmp_path, work_dir=str(tmp_path / "work"), library_dir=str(tmp_path / "lib"))
    mp3 = _album_in(tmp_path / "lib" / "IU" / "Palette", "mp3")
    wav = tmp_path / "lib" / "Wav"
    wav.mkdir()
    (wav / "01.wav").write_bytes(b"RIFF")
    service, started = bus_service(tmp_path, FakePageRun([PAGE_LINE]))
    _, (info,) = service.call("GetInfo", "", (), None)
    assert info["TagFormats"] == ("as", [".flac", ".mp3", ".ogg", ".opus", ".m4a"])
    assert service.call("EditTags", "sa{sv}", (str(mp3), {}), "call") is None and len(started) == 1
    with pytest.raises(dbus_service.ServiceError) as refused:
        service.call("EditTags", "sa{sv}", (str(wav), {}), "call")
    assert refused.value.name.endswith("NoAlbum")


# --- toolbox and distrobox (Fedora Silverblue, Bluefin) ------------------------
def test_in_a_toolbox_the_menu_entry_and_the_service_enter_it(toolbox, tmp_path, monkeypatch):
    """The desktop and the session bus (Jewelcase's way in) read these files
    on the host, where the container's Python and cyanrip aren't."""
    from cdport import dbus_service, desktop
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(desktop, "_refresh", lambda folder: None)
    monkeypatch.setattr(dbus_service, "_reload_bus", lambda: None)
    shim = tmp_path / "bin" / "cdport"
    shim.parent.mkdir()
    shim.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(shim)])
    entry, _, command, _ = desktop.install()
    assert command == ["/usr/bin/toolbox", "run", "--container", "my box", str(shim)]
    assert f'Exec=/usr/bin/toolbox run --container "my box" {shim} --web %f\n' in entry.read_text()
    path, _, _ = dbus_service.install_service_file()
    assert f"Exec=/usr/bin/toolbox run --container 'my box' {shim} --dbus\n" in path.read_text()


def test_in_a_toolbox_flatpak_editors_run_on_the_host(toolbox, tmp_path, monkeypatch):
    """Flatpak isn't in the container: Ear Tag is checked for and started on the host."""
    asked, started = [], []
    monkeypatch.setattr(tools.proc, "capture", lambda cmd, timeout=10: asked.append(cmd) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(tools.shutil, "which", lambda name: None)
    assert tools.command_available(["flatpak", "run", "app.drey.EarTag", "{files}"])
    assert asked == [["flatpak-spawn", "--host", "flatpak", "info", "app.drey.EarTag"]]
    make_flac(tmp_path / "01.flac")
    monkeypatch.setattr(tags.proc, "launch", lambda cmd: started.append(cmd))
    tags.open_editor(tools.Editor("eartag", "Ear Tag", ["flatpak", "run", "app.drey.EarTag", "{files}"]), tmp_path)
    assert started == [["flatpak-spawn", "--host", "flatpak", "run", "app.drey.EarTag", str(tmp_path / "01.flac")]]


def test_in_a_toolbox_the_page_opens_in_the_hosts_browser(toolbox, monkeypatch):
    """A toolbox has no xdg-open: Python's webbrowser asks gio there, which
    finds no browser and still reports success."""
    started = []
    monkeypatch.setattr(toolbox.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    monkeypatch.setattr(toolbox.webbrowser, "open", lambda url: pytest.fail("webbrowser in a container"))
    assert toolbox.open_url("http://127.0.0.1:1/") is True
    assert started == [["flatpak-spawn", "--host", "xdg-open", "http://127.0.0.1:1/"]]


def test_in_a_toolbox_a_tool_from_the_host_is_named_as_such(toolbox, tmp_path):
    """The home folder is shared, so a lyrembed installed on the host is on
    PATH in the container, but its Python may not be there. There is only one
    pipx install of it, so the hint must not say to install it again."""
    launcher = tmp_path / "lyrembed"
    launcher.write_text("#!/nonexistent/python3\n")
    launcher.chmod(0o755)
    problem = tools.start_problem([str(launcher)])
    assert "installed with a Python this container doesn't have" in problem
    assert "inside it too" not in problem  # a second install would replace the host's


def test_in_a_container_pipx_install_gets_a_temporary_folder_in_the_home_folder(toolbox, tmp_path, monkeypatch):
    """The host's /tmp belongs to nobody in a toolbox, and pipx refuses to
    build an environment there: "Cannot write the shared pip path"."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(selfupdate.shutil, "which", lambda name: f"/usr/bin/{name}")
    url = "git+https://github.com/sobakah/cdport.git"
    venv = pipx_venv(tmp_path, f"{url}@1.0.0")
    assert selfupdate.how_installed("1.1.0", venv).argv == [
        "env", f"TMPDIR={tmp_path}", "/usr/bin/pipx", "install", "--force", f"{url}@1.1.0"]
    (tmp_path / ".cache").mkdir()
    how = selfupdate.how_installed("1.1.0", venv)
    assert how.command == f"env TMPDIR={tmp_path}/.cache pipx install --force {url}@1.1.0"
    assert tools.lyrembed_install_hint().startswith(f"env TMPDIR={tmp_path}/.cache pipx install git+")


def test_on_an_image_based_system_cyanrip_is_not_installed_with_dnf(tmp_path, monkeypatch):
    """Silverblue's dnf can't install: cdport says to use a toolbox instead."""
    from cdport import container
    (tmp_path / "ostree-booted").touch()
    monkeypatch.setattr(container, "OSTREE_BOOTED", tmp_path / "ostree-booted")
    route = install.choose_route({"ID": "fedora", "VARIANT_ID": "silverblue"}, "linux")
    assert route.kind == "elsewhere" and "toolbox" in route.description and route.command is None
    assert install.choose_route({"ID": "fedora"}, "linux", channel="master").kind == "elsewhere"


def test_in_a_distrobox_the_entry_enters_it(monkeypatch):
    from cdport import container
    monkeypatch.setenv("CONTAINER_ID", "arch")
    assert container.on_host(["/x/cdport"]) == ["distrobox-enter", "-n", "arch", "--", "/x/cdport"]
    assert container.flatpak_on_host(["kid3", "x"]) == ["kid3", "x"]


# --- ISRCs from MusicBrainz after a rip -----------------------------------------
RELEASE_ID = "11111111-2222-3333-4444-555555555555"


def mb_release(*media, printed_goes_on=False):
    """A MusicBrainz release with recordings and ISRCs: one list of
    (recording ID, [ISRCs]) or (recording ID, [ISRCs], title) per medium.
    *printed_goes_on*: the printed numbers go on across discs (disc 2 of
    two five-track discs prints 6-10), the positions start again."""
    before = [sum(len(m) for m in media[:i]) if printed_goes_on else 0 for i in range(len(media))]
    return {"id": RELEASE_ID, "media": [
        {"position": disc, "tracks": [{"position": n, "number": str(before[disc - 1] + n),
                                       "title": (rest or [""])[0],
                                       "recording": {"id": rec, "isrcs": isrcs}}
                                      for n, (rec, isrcs, *rest) in enumerate(tracks, 1)]}
        for disc, tracks in enumerate(media, 1)]}


def fake_musicbrainz(monkeypatch, release):
    """cover.http_get answering with *release*; returns the URLs asked for."""
    asked = []

    def http_get(url, timeout=20, **waiting):
        asked.append(url)
        if isinstance(release, Exception):
            raise release
        return json.dumps(release).encode()
    monkeypatch.setattr(cover, "http_get", http_get)
    return asked


def flac_isrcs(path: Path) -> list[str]:
    import mutagen.flac
    return mutagen.flac.FLAC(path).get("isrc", [])


def isrc_rip_session(tmp_path, monkeypatch, tracks):
    """A secure rip that leaves work/Album with FLACs tagged as cyanrip tags
    them; *tracks* holds each file's extra tags."""
    session = offset_session(tmp_path, offset=6)
    session.work_dir = tmp_path / "work"
    monkeypatch.setattr(app.rip, "preview", lambda *a, **k: rip.Preview(0, []))

    def fake_rip(cyanrip, cfg, work_dir, **kwargs):
        folder = work_dir / "Album"
        folder.mkdir(parents=True)
        for n, extra in enumerate(tracks, 1):
            make_flac(folder / f"{n:02d}.flac", tracknumber=str(n), discnumber="1",
                      musicbrainz_albumid=RELEASE_ID, **extra)
        return folder, None
    monkeypatch.setattr(app.rip, "rip", fake_rip)
    monkeypatch.setattr(app.disc, "eject", lambda device: None)
    return session


def test_isrcs_of_a_recording_are_all_its_valid_ones():
    """A recording often has several (a reissue, another label); Jewelcase
    matches a Spotify copy by any of them."""
    from cdport import isrc
    data = mb_release([("REC-A", ["bad", " usrc17607839 ", "GBAYE0000351", "USRC17607839"]), ("rec-b", []),
                       ("rec-c", ["TOOSHORT"])])
    found = isrc.parse_release(data)
    assert [(t.disc, t.number, t.recording, t.isrcs) for t in found] == [
        (1, 1, "rec-a", ["USRC17607839", "GBAYE0000351"]), (1, 2, "rec-b", []), (1, 3, "rec-c", [])]
    assert isrc.parse_release({}) == [] and isrc.parse_release({"media": [{"position": None}]}) == []


def test_a_rip_gets_isrcs_from_musicbrainz_and_keeps_the_discs_own(tmp_path, monkeypatch, capsys):
    session = isrc_rip_session(tmp_path, monkeypatch, [
        {"isrc": "KRA401700001", "musicbrainz_trackid": "rec-1"},  # read from the disc: stays
        {"musicbrainz_trackid": "rec-2"},
        {"musicbrainz_trackid": "rec-merged-since"},               # by its position instead
        {"musicbrainz_trackid": "rec-4"},                          # MusicBrainz has none
        {"musicbrainz_trackid": "rec-gone", "title": "Not This"},  # its position has another song
    ])
    asked = fake_musicbrainz(monkeypatch, mb_release(
        [("rec-1", ["USRC17607839"]), ("rec-2", ["GBAYE0000351"]), ("rec-3", ["NLA507900001"]), ("rec-4", []),
         ("rec-5", ["USRC17607840"], "Song Five")]))
    feed_input(monkeypatch, ["r"])
    album = app.preview_and_rip(session, "/dev/sr0")
    folder = album.folder
    assert asked == [f"{cover.MB_URL}/release/{RELEASE_ID}?inc=recordings+isrcs&fmt=json"]
    assert [flac_isrcs(folder / f"0{n}.flac") for n in range(1, 6)] == [
        ["KRA401700001"], ["GBAYE0000351"], ["NLA507900001"], [], []]
    out = capsys.readouterr().out
    assert "Added ISRCs from MusicBrainz to 2 tracks." in out
    assert "MusicBrainz has no ISRC for 1 track." in out
    assert "No ISRC for 05.flac: no track of the MusicBrainz release" in out


def test_a_tracks_recording_decides_over_its_position(tmp_path):
    """MusicBrainz numbering a track differently must not give it the ISRC
    of another song: without the recording, the title has to fit too; a
    file without a disc number of a two-disc release gets one only through
    its recording."""
    from cdport import isrc
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", tracknumber="1", discnumber="2/2", musicbrainz_albumid=RELEASE_ID,
              musicbrainz_trackid="rec-b")
    make_flac(folder / "02.flac", tracknumber="2", musicbrainz_albumid=RELEASE_ID)
    make_flac(folder / "03.flac", tracknumber="1", musicbrainz_albumid=RELEASE_ID, musicbrainz_trackid="rec-a")
    make_flac(folder / "04.flac", tracknumber="1", musicbrainz_albumid="another-release")
    make_flac(folder / "05.flac", tracknumber="1", discnumber="2", musicbrainz_albumid=RELEASE_ID,
              title="Another Song")
    make_flac(folder / "06.flac", tracknumber="1", discnumber="2", musicbrainz_albumid=RELEASE_ID,
              title="  the  song")
    release = isrc.parse_release(mb_release([("rec-a", ["USRC17607839"])],
                                            [("rec-x", ["GBAYE0000351"], "The Song"),
                                             ("rec-b", ["NLA507900001"])]))
    tracks, problems = isrc.read(sorted(folder.iterdir()))
    plan = isrc.match(tracks, RELEASE_ID.upper(), release)
    assert problems == []
    assert {p.name: v for p, v in plan.write.items()} == {
        "01.flac": ["NLA507900001"], "03.flac": ["USRC17607839"], "06.flac": ["GBAYE0000351"]}
    assert [p.name for p in plan.unmatched] == ["02.flac", "05.flac"]  # 04 is another release's
    assert plan.without == []


def test_no_isrc_lookup_without_a_release_or_a_track_lacking_one(tmp_path, monkeypatch):
    fake_musicbrainz(monkeypatch, AssertionError("nothing to look up"))
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", tracknumber="1", musicbrainz_albumid=RELEASE_ID, isrc="KRA401700001")
    make_flac(folder / "02.flac", tracknumber="2")  # typed-in tags or -N: no release
    (folder / "Album.log").write_text("log")
    app.add_isrcs(folder)
    assert flac_isrcs(folder / "02.flac") == []


def test_a_failed_isrc_lookup_only_costs_the_isrcs(tmp_path, monkeypatch, capsys):
    session = isrc_rip_session(tmp_path, monkeypatch, [{}, {}])
    fake_musicbrainz(monkeypatch, cover.CoverError("musicbrainz.org: timed out"))
    feed_input(monkeypatch, ["r"])
    album = app.preview_and_rip(session, "/dev/sr0")
    assert album is not None and album.done == ["rip"]
    assert flac_isrcs(album.folder / "01.flac") == []
    assert "Cannot look up ISRCs on MusicBrainz, so the tracks get none: musicbrainz.org: timed out" in \
        capsys.readouterr().out


@pytest.mark.parametrize("ext", ["mp3", "ogg", "opus", "m4a"])
def test_release_ids_in_other_formats_are_found_again(tmp_path, ext):
    """By the cover step (read_tags) and the ISRC lookup."""
    import shutil
    from cdport import audiotags, isrc
    path = tmp_path / f"01.{ext}"
    shutil.copy(next((Path(__file__).parent / "data").glob(f"*.{ext}")), path)
    for _ in range(2):  # setting it again leaves one
        file = audiotags.open_file(path)
        file.add("MUSICBRAINZ_ALBUMID", RELEASE_ID)
        file.add("MUSICBRAINZ_TRACKID", GROUP)
        file.add("LABEL", "L")
        file.save()
    assert tags.read_tags(path)["musicbrainz_albumid"] == RELEASE_ID
    track = isrc.read([path])[0][0]
    assert (track.release, track.recording) == (RELEASE_ID, GROUP)
    assert audiotags.open_file(path).other()["LABEL"] == ["L"]


def test_isrc_written_meanwhile_is_not_replaced(tmp_path):
    from cdport import isrc
    track = make_flac(tmp_path / "01.flac", tracknumber="1")
    plan = isrc.Plan(write={track: ["USRC17607839"]})
    make_flac(track, tracknumber="1", isrc="KRA401700001")
    assert isrc.write(plan) == ([], []) and flac_isrcs(track) == ["KRA401700001"]


@pytest.mark.parametrize("ext", OTHER_FORMATS)
def test_isrcs_in_other_formats_under_picards_names(tmp_path, ext):
    import mutagen
    from cdport import audiotags, isrc

    folder = _album_in(tmp_path / "Album", ext, titles=("One",))
    path = next(folder.iterdir())
    tags = audiotags.open_file(path)
    assert tags.isrcs() == []
    assert tags.add_isrcs(["USRC17607839", "GBAYE0000351"]) == ["USRC17607839", "GBAYE0000351"]
    tags.save()
    assert audiotags.open_file(path).isrcs() == ["USRC17607839", "GBAYE0000351"]
    raw = mutagen.File(path).tags
    key = {"mp3": "TSRC", "m4a": "----:com.apple.iTunes:ISRC"}.get(ext, "isrc")
    assert key in raw
    assert audiotags.open_file(path).other()["ISRC"][0] == "USRC17607839"  # as the tag editor lists it
    tracks, _ = isrc.read([path])
    assert tracks[0].isrcs == ["USRC17607839", "GBAYE0000351"] and tracks[0].number == 1


def test_an_itunes_isrc_counts_as_the_files_own(tmp_path):
    import mutagen
    from cdport import audiotags

    folder = _album_in(tmp_path / "Album", "m4a", titles=("One",))
    path = next(folder.iterdir())
    audio = mutagen.File(path)
    audio.tags["xid "] = ["Some Label:isrc:USRC17607839"]
    audio.save()
    assert audiotags.open_file(path).isrcs() == ["USRC17607839"]


def test_an_mp3_with_an_id3v23_tag_gets_the_first_isrc_only(tmp_path):
    """ID3v2.3 has no lists in text frames: mutagen would write "A/B"."""
    import mutagen.id3
    from cdport import audiotags

    folder = _album_in(tmp_path / "Album", "mp3", titles=("One",))
    path = next(folder.iterdir())
    tags = mutagen.id3.ID3(path)
    tags.save(path, v2_version=3)
    file = audiotags.open_file(path)
    assert file.add_isrcs(["USRC17607839", "GBAYE0000351"]) == ["USRC17607839"]
    file.save()
    assert mutagen.id3.ID3(path).version[1] == 3
    assert audiotags.open_file(path).isrcs() == ["USRC17607839"]


def test_a_release_id_with_its_key_in_the_value_is_read(tmp_path):
    """A rip was found with "MUSICBRAINZ_ALBUMID=<id>" as the value: its
    tracks got no ISRCs, since that is no release MusicBrainz has."""
    from cdport import isrc
    path = make_flac(tmp_path / "01.flac", tracknumber="1",
                     musicbrainz_albumid=f"MUSICBRAINZ_ALBUMID={RELEASE_ID.upper()}",
                     musicbrainz_trackid=" rec-a ")
    tracks, _ = isrc.read([path])
    assert (tracks[0].release, tracks[0].recording) == (RELEASE_ID, "rec-a")
    assert isrc.releases_to_look_up(tracks) == [RELEASE_ID]


def test_track_numbers_that_go_on_across_discs_are_matched(tmp_path):
    """NEVER SAY NEVER: two CDs of five tracks, MusicBrainz prints 6-10 on
    the second and cyanrip numbers the files so; Picard numbers 1-5. Either
    counts, and where both fit a track each, the title decides."""
    from cdport import isrc
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "06.flac", tracknumber="6", discnumber="2", musicbrainz_albumid=RELEASE_ID,
              title="Six")
    make_flac(folder / "07.flac", tracknumber="2", discnumber="2", musicbrainz_albumid=RELEASE_ID,
              title="Seven")
    make_flac(folder / "08.flac", tracknumber="8", discnumber="2", musicbrainz_albumid=RELEASE_ID,
              title="Not Eight")
    release = isrc.parse_release(mb_release(
        [("r1", ["USRC17600001"]), ("r2", []), ("r3", []), ("r4", []), ("r5", [])],
        [("r6", ["USRC17600006"], "Six"), ("r7", ["USRC17600007"], "Seven"), ("r8", ["USRC17600008"], "Eight"),
         ("r9", []), ("r10", [])], printed_goes_on=True))
    tracks, _ = isrc.read(sorted(folder.iterdir()))
    plan = isrc.match(tracks, RELEASE_ID, release)
    assert {p.name: v for p, v in plan.write.items()} == {"06.flac": ["USRC17600006"], "07.flac": ["USRC17600007"]}
    assert [p.name for p in plan.unmatched] == ["08.flac"]

    # A disc where position 6 and printed 6 are different tracks.
    overlap = [isrc.ReleaseTrack(2, n, f"r{n}", [f"USRC1760000{n}"], f"Song {n}", printed=n + 5)
               for n in range(1, 8)]
    song = isrc.Track(tmp_path / "x.flac", release=RELEASE_ID, title="Song 1", disc=2, number=6)
    assert isrc.match([song], RELEASE_ID, overlap).write == {song.path: ["USRC17600001"]}
    song.title = "Song 6"
    assert isrc.match([song], RELEASE_ID, overlap).write == {song.path: ["USRC17600006"]}


def test_the_isrc_lookup_waits_longer_for_a_refusing_musicbrainz(tmp_path, monkeypatch, capsys):
    """Picard working at the same time is enough for MusicBrainz to refuse
    (503): the ISRC lookup waits 10 s, 30 s, 60 s, 2 min (or Retry-After)
    and says so, where cover lookups keep their short retries."""
    import io
    import urllib.error
    sleeps = []
    monkeypatch.setattr(cover.time, "sleep", lambda s: sleeps.append(s))
    answers = [(503, {"Retry-After": "45"}), (503, {}), (200, None)]

    def urlopen(request, timeout=20):
        code, headers = answers.pop(0)
        if code != 200:
            raise urllib.error.HTTPError(request.full_url, code, "busy", headers, None)
        return io.BytesIO(json.dumps(mb_release([("rec-1", ["USRC17607839"])])).encode())
    monkeypatch.setattr(cover.urllib.request, "urlopen", urlopen)
    folder = tmp_path / "Album"
    folder.mkdir()
    make_flac(folder / "01.flac", tracknumber="1", discnumber="1", musicbrainz_albumid=RELEASE_ID,
              musicbrainz_trackid="rec-1")
    app.add_isrcs(folder)
    assert [s for s in sleeps if s >= 10] == [45.0, 30.0]
    assert flac_isrcs(folder / "01.flac") == ["USRC17607839"]
    out = capsys.readouterr().out
    assert "MusicBrainz is limiting requests" in out and "asking again in 45 s" in out

    answers[:] = [(503, {})] * 5
    sleeps.clear()
    with pytest.raises(cover.CoverError, match="busy"):
        from cdport import isrc
        isrc.fetch(RELEASE_ID)
    assert [s for s in sleeps if s >= 10] == [10.0, 30.0, 60.0, 120.0]


# --- lyrembed on a server (its network API) ------------------------------------
import urllib.error  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

from cdport import lyrembed_server  # noqa: E402

SERVER = "https://nas.example:8443"
SERVER_KEY = "cdport-key-0123456789"


class FakeLyrembedServer:
    """lyrembed's network API v1 in memory, as lyrembed_server.Server's send."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[tuple[str, str, object]] = []
        self.runs: dict[str, dict] = {}
        self.pages: dict[str, dict] = {}
        self.on_run = None          # called with the run's folder (embed lyrics, say)
        self.exit_code = 0
        self.down = False
        self.page_polls = 2         # GETs a page answers before its Done ends it

    def send(self, request, timeout):
        if self.down:
            raise urllib.error.URLError("Connection refused")
        method, path = request.get_method(), urlsplit(request.full_url).path
        body = json.loads(request.data) if request.data else None
        self.calls.append((method, path, body))
        if request.get_header("Authorization") != f"Bearer {SERVER_KEY}":
            return 401, b'{"error": "A program key is needed."}'

        def ok(data):
            return 200, json.dumps(data).encode()
        if path == "/api/v1/info":
            return ok({"version": "1.2.0", "apiVersion": 1, "musicFolder": str(self.root)})
        if method == "POST" and path == "/api/v1/runs":
            folder = self._folder(body["folder"])
            if folder is None:
                return 403, b'{"error": "outside the root"}'
            run_id = f"r{len(self.runs) + 1}"
            self.runs[run_id] = {"polls": 0, "stopped": False}
            if self.on_run:
                self.on_run(folder)
            return ok({"run": run_id, "running": True})
        if path.startswith("/api/v1/runs/"):
            run_id = path.split("/")[4]
            run = self.runs[run_id]
            if path.endswith("/stop"):
                run["stopped"] = True
                return ok({"run": run_id, "running": True})
            run["polls"] += 1
            if run["polls"] == 1:
                return ok({"run": run_id, "running": True, "count": 1, "rows": [
                    {"kind": "outcome", "prefix": "[1/1] Blueming", "message": "embedded synced lyrics"}]})
            return ok({"run": run_id, "running": False, "exitCode": 130 if run["stopped"] else self.exit_code,
                       "count": 1, "rows": []})
        if method == "POST" and path == "/api/v1/pages":
            page_id = f"p{len(self.pages) + 1}"
            self.pages[page_id] = {"polls": 0, **body}
            return ok({"page": page_id, "url": f"{SERVER}/p/{page_id}/"})
        if path.startswith("/api/v1/pages/"):
            page = self.pages[path.split("/")[4]]
            page["polls"] += 1
            if page["polls"] > self.page_polls:
                return 404, b'{"error": "There is no such page (any more)."}'
            return ok({"page": path.split("/")[4]})
        return 404, b'{"error": "Not found."}'

    def _folder(self, raw: str) -> Path | None:
        folder = Path(raw) if Path(raw).is_absolute() else self.root / raw
        folder = folder.resolve()
        return folder if folder == self.root.resolve() or self.root.resolve() in folder.parents else None


@pytest.fixture
def nas(tmp_path, monkeypatch):
    """A library on a "NAS" whose lyrembed sees it at the same path, a
    session with that server, and an album in the working folder."""
    library_dir = tmp_path / "lib"
    library_dir.mkdir()
    fake = FakeLyrembedServer(library_dir)
    cfg = {**default_cfg(), "work_dir": str(tmp_path / "work"), "library_dir": str(library_dir)}
    cfg["lyrembed"] = {**cfg["lyrembed"], "server": SERVER, "server_key": SERVER_KEY}
    session = app.new_session(cfg, app.Options(lyrics="auto"), tmp_path / "config.json")
    session.lyrembed_server = lyrembed_server.Server(SERVER, SERVER_KEY, send=fake.send)
    album = tmp_path / "work" / "IU - Album"
    album.mkdir(parents=True)
    make_flac(album / "01.flac", artist="IU", title="Blueming", albumartist="IU")
    monkeypatch.setattr(app, "offer_cover", lambda folder: None)
    monkeypatch.setattr(ui, "pause", lambda seconds: None)
    return SimpleNamespace(fake=fake, session=session, album=album, library=library_dir)


def _embed_lyrics(folder: Path) -> None:
    for track in folder.glob("*.flac"):
        make_flac(track, artist="IU", title="Blueming", albumartist="IU", lyrics="[00:01.00]la la")


def test_server_client_reports_what_went_wrong(tmp_path):
    fake = FakeLyrembedServer(tmp_path)
    server = lyrembed_server.Server(SERVER + "/", SERVER_KEY, send=fake.send)
    assert server.info()["musicFolder"] == str(tmp_path) and server.address == SERVER
    server.info()
    assert len(fake.calls) == 1                     # asked once
    wrong = lyrembed_server.Server(SERVER, "wrong-key", send=fake.send)
    with pytest.raises(lyrembed_server.ServerError, match="server_key"):
        wrong.info()
    fake.down = True
    with pytest.raises(lyrembed_server.ServerError, match="does not answer: Connection refused"):
        lyrembed_server.Server(SERVER, SERVER_KEY, send=fake.send).info()


def test_server_client_names_folders_as_the_server_sees_them(tmp_path):
    root = tmp_path / "nas" / "Music"
    (root / "IU" / "Album").mkdir(parents=True)
    server = lyrembed_server.Server(SERVER, SERVER_KEY, send=FakeLyrembedServer(root).send)
    # The share mounted at the same path here and in the container: the album's own path.
    assert server.folder_for(root / "IU" / "Album", root) == str((root / "IU" / "Album").resolve())
    # Mounted elsewhere here: relative to the library, the server's root.
    here = tmp_path / "mnt" / "Musik"
    (here / "IU" / "Album").mkdir(parents=True)
    assert server.folder_for(here / "IU" / "Album", here) == "IU/Album"
    with pytest.raises(lyrembed_server.ServerError, match="not in the music library"):
        server.folder_for(tmp_path / "work" / "Album", here)


def test_server_setting_needs_a_key_and_an_address(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "default_config_path", lambda: path)
    path.write_text(json.dumps({"lyrembed": {"server": SERVER}}), encoding="utf-8")
    cfg, warnings = config.load_config()
    assert cfg["lyrembed"]["server"] == "" and "server_key" in warnings[0]   # the lyrembed here instead
    path.write_text(json.dumps({"lyrembed": {"server": "nas.local", "server_key": SERVER_KEY}}), encoding="utf-8")
    cfg, warnings = config.load_config()
    assert cfg["lyrembed"]["server"] == "" and "must be an address" in warnings[0]
    path.write_text(json.dumps({"lyrembed": {"server": SERVER, "server_key": SERVER_KEY}}), encoding="utf-8")
    cfg, warnings = config.load_config()
    assert warnings == [] and cfg["lyrembed"]["server"] == SERVER


def test_albums_waiting_for_server_lyrics_are_unfinished(tmp_path):
    work, waiting = tmp_path / "work", tmp_path / "lib" / "IU" / "Album"
    work.mkdir()
    waiting.mkdir(parents=True)
    make_flac(waiting / "01.flac", artist="IU", title="Blueming")
    album = state.AlbumState(waiting, done=["rip", "tags", "finish"])
    album.save()
    state.remember_waiting(work, waiting)
    assert [a.folder for a in state.unfinished_albums(work)] == [waiting]
    assert state.unfinished_albums(work)[0].next_step() == "lyrics"
    album.remove()                                   # done elsewhere: the entry goes
    assert state.waiting_for_lyrics(work) == [] and state.unfinished_albums(work) == []
    album.save()
    state.forget_waiting(work, waiting)
    assert not (work / state.WAITING_FILE_NAME).exists()


def test_server_lyrics_come_after_the_move_into_the_library(nas, monkeypatch, capsys):
    nas.fake.on_run = _embed_lyrics
    album = state.load(nas.album)
    album.mark("tags")
    # Finish: move (default); lyrics: romanize as lyrembed is set; then don't check them.
    left = feed_input(monkeypatch, ["", "", ""])
    app.continue_album(nas.session, album)
    target = nas.library / "IU" / "IU - Album"
    out = capsys.readouterr().out
    assert left == [] and album.folder == target
    assert "which sees only the music library" in out and "embedded synced lyrics" in out
    assert "Every track has lyrics (1)" in out
    run_calls = [c for c in nas.fake.calls if c[:2] == ("POST", "/api/v1/runs")]
    assert run_calls == [("POST", "/api/v1/runs", {"folder": str(target.resolve())})]
    assert album.next_step() is None and "lyrics" in album.done
    assert not (target / STATE_FILE_NAME).exists() and not (nas.album.parent / state.WAITING_FILE_NAME).exists()


def test_an_album_waits_in_the_library_when_its_server_lyrics_stop(nas, monkeypatch):
    def interrupted(seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(ui, "pause", interrupted)
    album = state.load(nas.album)
    album.mark("tags")
    feed_input(monkeypatch, ["", ""])
    with pytest.raises(KeyboardInterrupt):
        app.continue_album(nas.session, album)
    target = nas.library / "IU" / "IU - Album"
    assert nas.fake.runs["r1"]["stopped"]             # as Ctrl+C on the server's run
    assert (target / STATE_FILE_NAME).exists()
    waiting = state.unfinished_albums(nas.album.parent)
    assert [a.folder for a in waiting] == [target] and waiting[0].next_step() == "lyrics"


def test_server_failure_offers_to_try_again_or_skip(nas, monkeypatch, capsys):
    album = state.load(nas.album)
    album.mark("tags")
    nas.fake.down = True
    feed_input(monkeypatch, ["", "", "s"])            # move; romanize; skip after the failure
    app.continue_album(nas.session, album)
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert "does not answer" in out and "the server did not do it" in out
    assert "lyrics" in album.skipped and album.next_step() is None
    assert not (album.folder / STATE_FILE_NAME).exists()


def test_a_kept_album_gets_lyrics_from_the_lyrembed_here(nas, monkeypatch, capsys):
    nas.session.lyrembed = "lyrembed"
    modes = []

    def fake_run(lyr, cfg, folder, mode, romanize=None, return_url=''):
        modes.append(mode)
        _embed_lyrics(folder)
        return lyrics.EXIT_OK
    monkeypatch.setattr(app.lyrics, "run_lyrembed", fake_run)
    album = state.load(nas.album)
    album.mark("tags")
    feed_input(monkeypatch, ["k", "", ""])           # keep it here; romanize; don't check
    app.continue_album(nas.session, album)
    assert modes == ["auto"] and "lyrics" in album.done and album.folder == nas.album
    assert "can't see the rip folder" in capsys.readouterr().out
    assert not any(c[1].startswith("/api/v1/runs") for c in nas.fake.calls)


def test_an_album_outside_the_library_and_not_a_rip_gets_lyrics_from_here(nas, monkeypatch, capsys):
    # The server never sees it: Finish does not move what cdport did not rip.
    nas.session.lyrembed = "lyrembed"
    folder = nas.album.parent.parent / "Downloads" / "Album"
    folder.mkdir(parents=True)
    make_flac(folder / "01.flac", artist="IU", title="Blueming", albumartist="IU")
    modes = []

    def fake_run(lyr, cfg, folder, mode, romanize=None, return_url=''):
        modes.append(mode)
        _embed_lyrics(folder)
        return lyrics.EXIT_OK
    monkeypatch.setattr(app.lyrics, "run_lyrembed", fake_run)
    album = state.load(folder)
    album.mark("tags")
    feed_input(monkeypatch, ["", ""])  # romanize; don't check
    app.continue_album(nas.session, album)
    assert modes == ["auto"] and "lyrics" in album.done and album.folder == folder
    assert not album.path.exists() and not nas.fake.calls
    out = capsys.readouterr().out
    assert "lyrembed on this computer does its lyrics" in out and "stays where it is" in out


def test_server_page_hands_cdports_tab_over_and_waits_for_done(nas, monkeypatch):
    nas.session.page_url = "http://127.0.0.1:8000/"
    handed = []
    monkeypatch.setattr(ui, "tool_handoff", lambda url: handed.append(url) or True)
    target = nas.library / "IU" / "Album"
    target.mkdir(parents=True)
    make_flac(target / "01.flac", artist="IU", title="Blueming")
    album = state.load(target)
    code = app.server_lyrics(nas.session, album, nas.session.lyrembed_server, "interactive", None)
    assert code == lyrics.EXIT_OK and handed == [f"{SERVER}/p/p1/"]
    assert nas.fake.pages["p1"]["returnUrl"] == "http://127.0.0.1:8000/"
    assert nas.fake.pages["p1"]["returnName"] == "cdport" and nas.fake.pages["p1"]["polls"] == 3


def test_server_page_in_the_terminal_opens_the_browser(nas, monkeypatch):
    opened = []
    monkeypatch.setattr(app.container, "open_url", lambda url: opened.append(url) or True)
    target = nas.library / "IU" / "Album"
    target.mkdir(parents=True)
    make_flac(target / "01.flac", artist="IU", title="Blueming")
    feed_input(monkeypatch, [""])                     # Enter: done there
    code = app.server_lyrics(nas.session, state.load(target), nas.session.lyrembed_server, "interactive", None)
    assert code == lyrics.EXIT_OK and opened == [f"{SERVER}/p/p1/"]
    assert "returnUrl" not in nas.fake.pages["p1"]


def test_web_front_hands_the_tab_to_an_address_cdport_knows():
    front = web.WebFront()
    assert not front.handoff(f"{SERVER}/p/p1/")       # no tool running
    front.message("tool_start", "x", name="lyrembed", handoff=True)
    assert front.handoff(f"{SERVER}/p/p1/") and not front.handoff(f"{SERVER}/p/p2/")
    events = front.snapshot(0)["events"]
    assert [e["url"] for e in events if e["kind"] == "handoff"] == [f"{SERVER}/p/p1/"]
    assert front.away


def test_the_tools_step_asks_the_server(nas, monkeypatch, capsys):
    monkeypatch.setattr(lyrembed_server, "_urlopen", nas.fake.send)
    app.check_lyrembed_server(nas.session)
    assert f"on {SERVER} (1.2.0)" in capsys.readouterr().out
    nas.fake.down = True
    app.check_lyrembed_server(nas.session)
    assert "does not answer" in capsys.readouterr().out


def test_tool_output_keeps_its_place_behind_a_pipe(monkeypatch):
    # Behind a pipe print() buffers, and the tool's bytes came out first.
    import io
    raw = io.BytesIO()
    piped = io.TextIOWrapper(raw, encoding="utf-8", write_through=False)
    monkeypatch.setattr(sys, "stdout", piped)
    ui.use(None)
    ui.info("before the tool")
    ui.tool_output(b"the tool says\n")
    piped.flush()
    text = raw.getvalue().decode()
    assert text.index("before the tool") < text.index("the tool says")


# --- languages -----------------------------------------------------------------
def _translations_tool():
    """tools/translations.py as a module (lyrembed's, pointed at cdport)."""
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "tools" / "translations.py"
    spec = importlib.util.spec_from_file_location("translations_tool", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module        # where dataclass looks it up
    spec.loader.exec_module(module)
    return module


def test_every_text_is_translated():
    # A new text needs its German in the same commit: python tools/translations.py.
    assert _translations_tool().problems() == []


def test_the_language_follows_the_system_unless_the_setting_says_otherwise(tmp_path, monkeypatch):
    from cdport import i18n
    config_file = tmp_path / "config.json"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    config.choose_language(config_file)
    assert i18n.language() == "de"
    config_file.write_text('{"language": "en"}', encoding="utf-8")
    config.choose_language(config_file)
    assert i18n.language() == "en"
    config_file.write_text('{"language": "fr"}', encoding="utf-8")   # none such: reported, the system's
    config.choose_language(config_file)
    assert i18n.language() == "de"
    with pytest.raises(config.ConfigError, match="„language“ muss einer dieser Werte sein: system, en, de"):
        config.load_config(config_file)


def test_in_german_the_terminal_asks_in_german_and_takes_j_for_yes(monkeypatch, capsys):
    from cdport import i18n
    i18n.set_default("de")
    feed_input(monkeypatch, ["x", "j"])
    assert ui.confirm(i18n.tr("Delete this folder?")) is True
    assert "Bitte antworten Sie mit j oder n." in capsys.readouterr().out
    feed_input(monkeypatch, ["y"])
    assert ui.confirm("?") is True    # the English key still works


def test_reasons_and_covers_inside_a_german_message_are_german(tmp_path, monkeypatch):
    """Short texts put into another message, or offered as a choice, were once left out of tr()."""
    from cdport import i18n
    i18n.set_default("de")
    front_image = {**UNTYPED, "types": ["Front"], "front": True}
    fake_archive(monkeypatch, [front_image], [GROUP_FRONT])
    assert [c.description for c in cover.candidates(RELEASE)] == ["Frontcover dieses Releases",
                                                                  "Frontcover einer anderen Ausgabe des Albums"]
    assert cover.group_candidates(GROUP)[0].description == "Frontcover des Albums"
    fake_archive(monkeypatch, [UNTYPED], [])
    assert cover.candidates(RELEASE)[0].description == "einziges Bild dieses Releases (nicht als Cover markiert)"

    folder = _ripped_album(tmp_path, titles=("A",))
    (folder / "01 - A.flac").rename(folder / "one.flac")
    album = tageditor.read_album(folder)
    edit = tageditor.read_album(folder)
    edit["tracks"][0]["title"] = "B"
    assert tageditor._renames(folder, album, edit)[0][0]["kept"] == "Name stammt nicht von cyanrip"

    config_file = tmp_path / "config.json"
    config_file.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="kein JSON-Objekt"):
        config.remember(config_file, {"language": "de"})
    assert "kein Build-Ordner von Meson" in install.check_build_dir(folder, tmp_path / "src")
    server = lyrembed_server.Server("http://nas.local", "k", send=lambda request, timeout: (401, b"{}"))
    with pytest.raises(lyrembed_server.ServerError, match="Schlüssel ungültig"):
        server.info()
    assert tools.start_problem([sys.executable, "-c", "raise SystemExit(3)"]) == "Exit-Code 3"
    fake_ls_remote(monkeypatch, code=128)
    with pytest.raises(selfupdate.UpdateError, match="git endete mit Exit-Code 128"):
        REAL_LATEST()


def test_a_doubtful_offset_is_offered_in_german(tmp_path, monkeypatch, front):
    from cdport import i18n
    i18n.set_default("de")
    monkeypatch.setattr(app.proc, "run_tail",
                        lambda cmd, **kwargs: (0, ["Drive offset of +6 found (confidence: 1)!"]))
    page_front = front(["u"])
    assert app.measure_offset(offset_session(tmp_path), "/dev/sr0") == 6
    assert page_front.questions[0][2]["options"][0] == ("u", "+6 verwenden und speichern")


def test_a_long_list_of_pictures_scrolls_inside_the_question():
    """The question sticks to the window's end: without a height of its own, the top of many releases
    was out of reach. Only the style can be checked here; the look needs a browser."""
    style = (Path(web.__file__).parent / "static" / "style.css").read_text(encoding="utf-8")

    def rule(selector):
        return re.search(rf"^{re.escape(selector)} {{(.*?)}}", style, re.M | re.S).group(1)
    assert "position: sticky" in rule(".question") and "max-height: calc(100vh" in rule(".question")
    assert "overflow: auto" in rule(".cards") and "grid-auto-rows: max-content" in rule(".cards")
    assert "max-height: none" in rule(".question.wide")      # the tag editor scrolls with the page


def test_what_programs_read_stays_english(tmp_path, monkeypatch, capsys):
    """lyrembed, Jewelcase and the D-Bus service read these lines; --help and
    the D-Bus service are for programs too."""
    from cdport import dbus_service, i18n
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    seen = []
    monkeypatch.setattr(dbus_service, "serve", lambda: seen.append(i18n.language()) or 0)
    assert cli.main(["--dbus"]) == 0 and seen == ["en"]
    i18n.set_default("de")
    assert web.RUNNING_LINE.format(name="cdport", url="u") == "cdport is running at u"
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "continue with an album ripped earlier" in capsys.readouterr().out


def test_the_page_comes_with_its_catalogue_and_places_by_key(page, monkeypatch):
    from cdport import i18n
    i18n.set_default("de")
    response, body = _http(page, "GET", "/")
    text = body.decode()
    assert response.status == 200 and '<html lang="de">' in text
    assert "cdport braucht JavaScript." in text and '"Liedtexte"' in text
    places = web.folder_listing("", page.run.session)["places"]
    assert places[-1]["key"] == "home" and places[-1]["name"] == "Persönlicher Ordner"


def test_the_app_menu_entry_has_the_german_texts_too(tmp_path):
    text = desktop.entry_text(["/x/cdport"], tmp_path / "icon.svg")
    assert "GenericName=CD ripper\n" in text and "GenericName[de]=CD-Ripper\n" in text
    assert "Comment[de]=Audio-CDs als FLAC-Alben mit Tags und Liedtexten rippen\n" in text


def test_a_label_as_long_as_the_column_keeps_a_space(capsys):
    """German "Bibliothek" fills the ten characters of the label column."""
    ui.field("Bibliothek", "~/Musik")
    ui.check("Bibliothek", "~/Musik", True)
    out = capsys.readouterr().out
    assert "Bibliothek ~/Musik" in out and "Bibliothek~" not in out


def test_a_release_names_every_file_also_with_the_title_right_already(tmp_path):
    folder = _ripped_album(tmp_path, titles=("Intro", "Songg"), album="Album")
    folder = folder.rename(tmp_path / "Album")
    album = tageditor.read_album(folder)
    album["tracks"][1]["title"] = "Song"
    release = tageditor.ReleaseNames(disc="1", comment="Special")
    named = Path(tageditor.save(folder, album, release)["folder"])
    expected = ["1.01 - Intro.flac", "1.02 - Song.flac", "Album CD1.cue", "Album CD1.log"]
    assert named.name == "Album (Special)" and sorted(p.name for p in named.iterdir()) == expected
    cue = (named / "Album CD1.cue").read_text(encoding="utf-8")
    assert '"1.01 - Intro.flac"' in cue and '"1.02 - Song.flac"' in cue
    # Once more: nothing is put in front twice.
    assert tageditor.save(named, tageditor.read_album(named), release)["folder"] == str(named)
    assert sorted(p.name for p in named.iterdir()) == expected


def test_a_release_names_the_cue_sheet_also_in_an_unchanged_folder(tmp_path):
    folder = _ripped_album(tmp_path, titles=("Intro",), album="Album")
    result = tageditor.save(folder, tageditor.read_album(folder), tageditor.ReleaseNames(disc="2"))
    assert result["folder"] == str(folder)
    assert sorted(p.name for p in folder.iterdir()) == ["2.01 - Intro.flac", "Album CD2.cue", "Album CD2.log"]


def test_an_id3v23_file_keeps_its_year_and_sort_names(tmp_path):
    import shutil

    from cdport import audiotags
    from mutagen.id3 import ID3, TDAT, TIT2, TSOP, TYER
    path = tmp_path / "a.mp3"
    shutil.copy(Path(__file__).parent / "data" / "silence.mp3", path)
    tags_there = ID3()
    for frame in (TIT2(encoding=1, text="A"), TYER(encoding=1, text="2001"), TDAT(encoding=1, text="0203"),
                  TSOP(encoding=1, text="Artist, Some")):
        tags_there.add(frame)
    tags_there.save(path, v2_version=3)
    for title in ("B", "C"):                         # also a second save
        audio = audiotags.open_file(path)
        audio.set("title", [title])
        audio.save()
        assert audio.get("date") == ["2001-03-02"]   # as before the save
    raw = ID3(path, translate=False)
    assert raw.version[:2] == (2, 3) and "TDRC" not in raw
    assert raw["TYER"].text == ["2001"] and raw["TDAT"].text == ["0203"] and raw["TSOP"].text == ["Artist, Some"]


def test_a_double_click_takes_the_folder_of_its_first_click():
    """The first click opens the folder, so dblclick would name what is listed by then. Only the
    script's text can be checked here; the clicks need a browser."""
    script = (Path(web.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert "onDblClick" not in script
    assert "pick.current(was.path)" in script and "addEventListener('click', second, true)" in script


def test_an_album_moves_into_a_library_named_through_a_link(tmp_path):
    real, rip_folder = tmp_path / "var" / "Music", tmp_path / "rips" / "Album"
    real.mkdir(parents=True)
    rip_folder.mkdir(parents=True)
    (tmp_path / "home").symlink_to(tmp_path / "var")
    library.move_album(rip_folder, tmp_path / "home" / "Music" / "X" / "Album", real)
    assert (real / "X" / "Album").is_dir()
    rip_folder.mkdir()
    with pytest.raises(library.MoveError, match="is not inside"):
        library.move_album(rip_folder, real / ".." / "Album", real)


def test_lyrics_on_a_server_stop_from_the_page(page, monkeypatch):
    stopped = []

    class Server:
        address = SERVER

        def start_run(self, folder, romanize):
            return {"run": "r1"}

        def run(self, run_id, since):
            return {"running": True, "rows": [], "count": 0}

        def stop(self, run_id):
            stopped.append(run_id)

    ended = []

    def flow(session):
        try:
            app._server_run(Server(), "Album", None)
        except KeyboardInterrupt as exc:
            ended.append(type(exc))
        return 0 if ui.confirm("Still here?") else 1
    monkeypatch.setattr(app, "run", flow)
    monkeypatch.setattr(app, "SERVER_POLL_S", 30)
    _http(page, "GET", "/")
    _http(page, "GET", "/api/state?since=0")
    front = page.run.front
    assert _until(lambda: front.tool_running)
    _, answer = _http(page, "POST", "/api/stop-tool", {})
    assert answer == {"stopped": True} and _until(lambda: front.question is not None)
    assert stopped == ["r1"] and ended == [KeyboardInterrupt]   # not Cancelled, which ends the whole run
    assert not front.tool_running
    _, answer = _http(page, "POST", "/api/stop-tool", {})       # nothing runs: nothing is left waiting to stop
    assert answer == {"stopped": False}


def _until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_an_album_waiting_for_lyrics_stays_listed_when_its_folder_is_renamed(nas, front, monkeypatch):
    work, folder = nas.album.parent, nas.library / "Old"
    folder.mkdir()
    make_flac(folder / "01.flac", artist="IU", title="Blueming")
    state.AlbumState(folder, done=["rip", "tags", "finish"]).save()
    state.remember_waiting(work, folder)
    renamed = nas.library / "New"

    class Renaming(type(front())):
        def supports(self, feature):
            return feature == "tag_editor"

        def edit_tags(self, there, moved=None):
            moved(there.rename(renamed))
            raise KeyboardInterrupt            # stopped before the editor returns
    ui.use(Renaming())
    with pytest.raises(KeyboardInterrupt):
        app.edit_tags_only(nas.session, folder)
    assert state.waiting_for_lyrics(work) == [renamed]


def test_a_rip_moved_outside_the_library_gets_its_lyrics_here(nas, tmp_path, monkeypatch, capsys):
    session, elsewhere = nas.session, tmp_path / "usb"
    elsewhere.mkdir()
    session.lyrembed = "lyrembed"
    ran = []
    monkeypatch.setattr(app, "run_lyrics", lambda session, album, mode, romanize, server:
                        ran.append((album.folder, server)) or _embed_lyrics(album.folder) or 0)
    album = state.load(nas.album)
    album.mark("tags")
    feed_input(monkeypatch, ["e", str(elsewhere / "Album"), "", "", ""])
    assert app.finish_step(session, album)
    assert ran == [(nas.album, None)]     # the one on this computer, still in the rip folder
    assert "lyrics" in album.done and album.folder == elsewhere / "Album" and nas.fake.calls == []
    assert "is outside the music library" in capsys.readouterr().out


def test_a_server_answer_cut_off_halfway_is_a_server_error():
    import http.client

    def send(request, timeout):
        raise http.client.IncompleteRead(b"{")
    with pytest.raises(lyrembed_server.ServerError, match="does not answer"):
        lyrembed_server.Server(SERVER, SERVER_KEY, send=send).info()
