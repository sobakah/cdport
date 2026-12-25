# cdport – notes for Claude Code

cdport turns an audio CD into a tagged FLAC album with cover and lyrics by driving existing tools:
cyanrip rips, a tag editor (cdport's own on the page, Ear Tag and co. in the terminal) revises the
tags, lyrembed embeds lyrics. It is glue: it doesn't rip or fetch lyrics itself. One flow in `app.py`
runs in the terminal or on a page in the browser (`--web`, stdlib HTTP server, Preact and htm, copied
in). In English and German. Python 3.10+, mutagen, jeepney (D-Bus). User docs: `README.md` and `docs/`; there is no design
document, so this file holds the design.

## The program family

<!-- This section is the same in all seven repositories. Change it in all of them or none. -->

Seven programs by the same owner, each in its own private repository `sobakah/<name>` with its own
CLAUDE.md. Other sessions work in the other repositories: change one only when the owner asks.

| Program | What it does | Works with |
|---|---|---|
| picktag | Tags and searches pictures, videos and documents (GTK 4, libadwaita) | reads keepbest's and media-optimizer's file journals; starts keepbest for *Find Duplicates* |
| keepbest | Finds duplicate pictures and videos and keeps the best copy (page in the browser) | hands its tab to media-optimizer; writes a file journal; D-Bus service for picktag |
| media-optimizer | Converts pictures, GIFs and videos to smaller formats (page in the browser) | started from keepbest; writes a file journal |
| cdport | Rips CDs, tags them and adds covers and lyrics (page in the browser) | starts lyrembed; D-Bus service for Jewelcase |
| lyrembed | Finds lyrics, embeds them in music files, romanizes them (page in the browser) | started from cdport; D-Bus service for Jewelcase |
| Jewelcase | A GNOME music player for an album library, with Spotify (GTK 4, libadwaita) | uses cdport and lyrembed; changes music files only when permitted (its pull from a NAS) |
| Jewelcase Mobile | Jewelcase's idea on Android: Spotify playlists played from your own files, synced lyrics (Compose, Material 3) | code copied from Jewelcase; changes music files only when permitted (its pull from a NAS) |

The file journal format is specified in picktag's `docs/JOURNAL_SPEC.md`. The programs with a page
share its look (libadwaita's design language): `static/base.css` and `static/icons.js` are
lyrembed's, copied unchanged into cdport, keepbest and media-optimizer; change them in lyrembed and
copy them back. Setup details of the owner's machine are in `CLAUDE.local.md` (not in git).

On image-based systems (Fedora Silverblue, Bluefin) the programs run on the host where the image
has what they need (pipx from its zipapp, or layered with `rpm-ostree`); cdport runs in a toolbox,
where cyanrip can be built, and Jewelcase comes as a Flatpak bundle on its releases. In a toolbox
or distrobox, what the host starts (app-menu entry, D-Bus service) enters the container, and what
a program opens in other apps (browser, Flatpaks, file manager) leaves it: `container.py`,
lyrembed's, copied unchanged into cdport, keepbest and media-optimizer; picktag's
`core/desktop.py`. The suites of the four make no container unless a test asks (an autouse
fixture), so they run alike in a toolbox. Each desktop program's README has a section *Fedora
Silverblue, Bluefin and other image-based systems* under its installation.

### Working rules

- **Commits**: commit finished work once its tests pass, locally, on the default branch;
  experiments stay uncommitted. **Push, tags and releases only when the owner says so**; a request
  to release includes commit, tag and push. Pushed history is never rewritten; a mistake in a
  release is fixed with a new version.
- **Commit messages**: English; a subject of at most 72 characters saying what changed; a body
  wrapped at 72 saying why and what was verified. Written directly, no draft files.
  How commits are cut, and how long a body is: [docs/COMMITS.md](docs/COMMITS.md); read it before
  committing.
- **Before pushing**, check the diff for personal data: the owner's name, home paths, file and
  folder names or contents from the owner's libraries, details of the owner's machine. Those
  belong in `CLAUDE.local.md`.
- **Verify, don't assert.** Run the code before saying something works; say what was tested and
  what wasn't. Outside reviews have been wrong before: check each claim.
- **Every bug fix comes with a test that fails without it.**
- **Tests never touch the owner's data** (libraries, music, settings, journals, the trash), the
  network or real hardware; they use temporary folders and generated media.
- **Ask first** before installing system packages, deleting or overwriting the owner's files, or
  changing a default the owner chose.
- Stop processes by PID, never with `pkill -f`. Commands for the owner to paste are written for
  fish; examples in the docs use bash.

### Versions and releases

- Versions have three parts and tags no `v` (`1.2.0`). New features raise the minor version. A
  release of a few changes that fix bugs is a patch, also when a fix changes behaviour. The
  version lives in one place (see Releasing below).
- Every user-visible change goes under `## [Unreleased]` at the top of `CHANGELOG.md` when it is
  committed. Don't propose a release after every change: say what is waiting and suggest one when
  a feature or a few fixes have gathered.
- A release: the version raised, `## [Unreleased]` becomes `## [X.Y.Z] — YYYY-MM-DD`, the full test
  suite passes, one commit `<program> X.Y.Z: <what it brings>`, an annotated tag
  `git tag -a X.Y.Z -m "<program> X.Y.Z"`, push of the branch and the tag, then a GitHub release
  titled `<program> X.Y.Z` whose notes are that version's CHANGELOG section.
- Installed copies look for newer releases by their tags, so a tag above the current version must
  never exist. Pre-releases below 1.0.0 on GitHub are an archive; they are not mentioned in the
  repository.

### Documentation

- `README.md` is for people using the program: what it does, installing, using it, settings,
  working with the other programs, limits. Current state only.
- `CHANGELOG.md` follows Keep a Changelog, newest first: `### Added`, `### Changed`, `### Fixed`,
  bullets in the user's terms (a bold lead-in for the important ones), no internal reasons, no
  commit hashes.
- `CLAUDE.md` is for Claude sessions: the same section order in every repository. Keep a reason
  only where it stops a session from undoing a decision.
- Update README and CHANGELOG in the commit that changes the behaviour.
- Before changing or reworking a document, read [docs/DOCUMENTATION.md](docs/DOCUMENTATION.md):
  what belongs where, length, how to check each claim against the program.

### Wording

British spelling (colour, behaviour, analyse); names of code, GTK, GNOME and Android stay as they
are. Program names are written as above (lower case, except Jewelcase and Jewelcase Mobile).
Terms used in all seven:

| Use | Not |
|---|---|
| folder | directory (except in code and option names) |
| the page (the program's page in the browser) | web UI, frontend, site |
| settings | options, preferences (except GNOME's *Preferences* window in the GTK apps) |
| dry run (`--dry-run`) | simulation, test run |
| the trash; *move to the trash* | recycle bin, wastebin |
| the owner (in CLAUDE.md) | the user, the maintainer, a name |
| you (in README) | the user |
| Enter, Esc, Ctrl+C | ENTER, Return, ^C |

## Layout

```
run.py, cover.py      Launchers for a checkout (a cdport.py would shadow the package)
cdport/
  app.py              The flow: 0 Tools, Start, 1 Disc, 2 Rip, Cover, 3 Tags, 4 Lyrics, 5 Finish
  cli.py              Arguments, the flow's ending, the restart after an update
  disc, rip, tags, lyrics, library    One module per step
  state.py            The state file in each album
  tools.py, proc.py   Finding programs; subprocesses, pseudo-terminal, interrupts
  config.py, ui.py    Settings; every message and question
  install.py          cyanrip: packages, source build, update check
  selfupdate.py       cdport's own updates
  covertool.py        The cover step and cdport-cover
  cover, musicbrainz, releasetags, isrc, lyrembed_server, audiotags, tageditor    No UI: Cover Art
                      Archive, release search, a release's tags for a rip without any, ISRCs after a rip, lyrembed's network API, tags of all
                      formats under one set of names, the page's editor
  web.py, static/     The page (base.css, icons.js and vendor/ are lyrembed's)
  dbus_service.py, desktop.py    The D-Bus interface, the app-menu entry
  container.py        Toolbox and distrobox (see the family block)
  i18n.py             Languages: tr() and trn(), reads translations/*.po (lyrembed's, unchanged;
                      static/i18n.js is the page's)
  translations/de.po  The German texts (package data)
tools/translations.py Keeps translations/*.po in step with the source and checks them (lyrembed's,
                      pointed at cdport)
docs/                 RIPPING, CONFIGURATION, INTERFACES (for users), DOCUMENTATION (how to write),
                       COMMITS (how to write commits)
tests/                test_cdport.py; data/: 50 ms of silence in four formats
config.example.json   Generated from config.py (see Conventions)
```

`icon.svg` is unreadable below about 64 px: the header and the browser tab use `logo.svg`.

## Commands

```bash
pip install -e ".[dev]"          # development install (pytest, pyflakes)
./run.py                         # run from the checkout; ./cover.py for cdport-cover
python3 -m pytest -q             # the whole suite, about 15 s
pyflakes cdport tests
python3 tools/translations.py    # new and changed texts into translations/*.po, to translate there
python -c 'from pathlib import Path; from cdport import config; config.write_example(Path("config.example.json"))'
```

Without a development venv, put the pipx venv's packages on the path:
`PYTHONPATH=~/.local/share/pipx/venvs/cdport/lib/python3.*/site-packages python3 -m pytest -q`.

## Rules that must not break

**Tools and installing**

- **Separate programs that hand off to each other**: cdport starts cyanrip, the editor and lyrembed
  as subprocesses and never imports lyrembed.
- **Never install silently**: show the exact command, ask, use `sudo` only for system package
  managers. A missing optional tool disables its own step and says so there.
- **Linux first**, but nothing that rules Windows out: no shell-specific code, no `/dev` paths
  outside the Linux backend.
- **cdport updates itself only in step 0 and at the end of a run**: pipx replaces files a running rip
  still imports from. Never with `--return-url`: lyrembed runs the show then.

**Albums and folders**

- **Rip folder and library have no defaults.** cdport asks for the library on first use and for the rip
  folder only before the first rip (`ask_rip_folder`): most runs only open albums or edit tags. The
  rip folder's key, `-w` and D-Bus `WorkDir` keep the old name, working folder.
- **Only rips are moved** (`app.is_rip`: inside the rip folder). Any other album is finished where it is.
- **cdport never creates the library.** `library.move_album` refuses when its root doesn't exist. An
  unmounted NAS leaves an empty mount point, and a mistyped path once took an album.
- **An album in the library is never overwritten.** The exception adds a disc: cyanrip's `-D` has no
  disc number, so disc 2 finds disc 1's folder. `library.plan_disc_merge` needs the same release
  (`musicbrainz_albumid`, else album and album artist) and other disc numbers. Identical files are
  dropped, a different file of the same name stops it, and a merge that fails halfway moves the files
  back.
- **Rip logs stay out of the library** (`library.keep_logs_out`). The `.cue` stays with the album.
- **A running rip is locked** (`<staging>.lock`), so another cdport never offers to delete it. The lock
  is taken before the folder exists; `rip.in_use` opens it read-only, so checking never creates one.
- **A drive in use is locked** (`disc.hold`), from the preview to the end of the rip. Another cdport
  skips it. Looking at a free drive takes no lock.

**Lines and names others depend on**

- **`web.RUNNING_LINE` and `web.FINISHED_LINE` keep their wording**: lyrembed, Jewelcase and
  `dbus_service` read them. The finished line names the newest album that got through its steps
  (`last_album`); a stopped one isn't finished.
- **The old name, cdimport, stays** until the owner says otherwise:
  - the commands `cdimport` and `cdimport-cover`. Started so, the two lines say cdimport
    (`config.program_name()`).
  - `config.move_old_config` moves `~/.config/cdimport` and leaves a symlink, as Jewelcase may read it
    there. If the move fails, the old folder stays in use.
  - the state file `.cdimport.json` (Jewelcase looks for it), staging folders `.cdimport-rip-`, and the
    runtime folder `cdimport`, so old and new installs see each other's drive locks.
  - `desktop.old_entry` and `cli.OLD_RESTART_ENV`, for what an old install leaves behind.

**The page's security** is lyrembed's: 127.0.0.1 only, a token in an HttpOnly cookie, `Host` and
`Origin` checks, writes only as JSON POSTs, a CSP.

- The cookie's name carries the port, or two pages overwrite each other's.
- The cookie is SameSite Lax, not lyrembed's Strict: coming back from lyrembed on a server would arrive
  without it. This is safe because every GET only reads.
- `/api/image/<id>` serves only sources the flow registered, so the page can't make cdport fetch
  addresses. `--return-url` takes local addresses only.

**The tag editor writes safely**

- Everything is checked before anything is written. Renames go through temporary names (two tracks may
  swap titles) and come first, tags last; names are put back on failure.
- It adds no new kinds of tags. Lyrics are lyrembed's and only noted. The rip log's content is never
  changed, because of its checksum.

**MusicBrainz**: at most one request a second across threads. The User-Agent is `cdport/<version>`;
never add contact details without asking the owner.

## Conventions

- **Every message and question goes through `ui`**, never `print()` or `input()`. Options and defaults
  are data, not text: that lets the page run the same flow.
- **Errors are reported, never swallowed.** Optional packages stay optional: a missing one disables one
  feature and says so where it's used.
- Type hints and docstrings on public functions; docstrings say *why*. Code and comments are in English.
- **Code shared in the family is copied, not imported** (`selfupdate.py` comes from picktag).
- **Settings**: a new key goes into `DEFAULT_CONFIG` and `SETTING_HELP`, then regenerate
  `config.example.json` (a test checks it). A wrong value falls back to its default and is reported.
- **Several artists follow Picard**: `ARTIST` is the credit, `ARTISTS` the names; the same for
  `ALBUMARTIST`. cyanrip writes the credit only.

### Languages

- **Every text a person reads stands in English in `tr()` or `trn()`**, in Python and on the page: a
  whole sentence with `{names}`, whose values may be a piece of `html` on the page. Constants read
  before a language is chosen are wrapped in `mark()` and go through `tr()` where they are used.
- **A commit that adds or changes a text also has its German.** `tools/translations.py` puts the texts
  into the catalogue and names what is missing; `test_every_text_is_translated` fails meanwhile.
- **What programs read stays English**: `--help` and the option errors, D-Bus (`--dbus` is dispatched
  before `config.choose_language`), `web.RUNNING_LINE` and `web.FINISHED_LINE`.
- **Code never compares translated words**: a heading has its `key` (`ui.step`), a new cover its `topic`
  (`ui.success`), a place in the folder list its `key`.
- The setting `language`, else the system's, for the whole process (`i18n.set_default`): one user, so
  no language per request as in lyrembed's server mode.
- German is worded like lyrembed's; the head of `de.po` lists the words used. German is longer: look at
  a changed layout in German too.

### Front ends and the page

- `ui.use(front)` hands every `ui` call to a `ui.Front`; without one it's the terminal. Live progress
  needs the pseudo-terminal (`Front.wants_pty`): in a pipe, cyanrip buffers it.
- `web.Run` runs `cli.run_session` in a thread with `WebFront`, from the page's first visit. Messages are
  events with revision numbers; the page long-polls `/api/state`. A question blocks the flow until
  `/api/answer`.
- **Stopping is final**: the open question and every later one raise `Cancelled` (a
  `KeyboardInterrupt`). A running tool gets SIGINT once, so cyanrip finishes its log; a second one cuts
  it off. Ctrl+C in the terminal has reached the tool already (`proc.terminal_interrupts_tools`). A page
  that is gone doesn't stop a running tool.
- **Package managers** ask for a password, which a page can't pass on: `install.run_package_manager`
  shows the command and asks "Has it finished?". The caller then checks what is installed.
- **Jumps** (`ui.navigation`, `ui.Jump`, `/api/goto`) go only to targets the flow offers, and not while a
  tool runs. Step 0, the folder questions and the staging cleanup offer none, so a jump never lands where
  nobody catches it. The terminal has `--step` instead.
- **Editing only** (`--edit-tags`, the start's `t`): `AlbumState.transient` never writes a state file. No
  tools step, no update check.
- Pictures are data next to a question (`info["images"]`). A picture file is read when registered, under
  a new id each time, as the cover preview is rewritten under the same name.
- The page follows new content only while the view is at the end. Its own `scrollTo` is flagged
  (`ownScroll`), or it would count as the reader scrolling away.

### Tags

- `audiotags.TagFile` maps the Vorbis names to ID3 frames and MP4 atoms as Picard does. Other text tags
  appear under Picard's name, else their own. Binary ones aren't listed and stay. MP3s keep their ID3
  version.
- The front cover is type 3, else the first picture; an M4A has no types. ID3 tells pictures apart by
  description, so a new cover takes one no other picture has.
- File and folder names follow the tags only where cyanrip built them (`tageditor.cyanrip_name` copies its
  replacements). A changed track number renames nothing. The `.cue`'s FILE lines follow.
- A save that renames the folder calls `edit_tags`'s `moved` at once, so the flow knows the folder even if
  it's stopped before Continue.

### A disc ripped while MusicBrainz was down

- `rip.parse_preview` recognises it (`musicbrainz_down`); a second preview with `-N` names the disc ID and TOC,
  which the failed one doesn't. `AlbumState.disc` keeps that link until a release is applied.
- `app.release_step` runs before the cover, while the tags are open. It isn't one of `state.STEPS`, as
  Jewelcase reads those. A disc ripped without MusicBrainz on purpose (`n`) isn't remembered.
- The lookup sends the TOC along: for a disc ID MusicBrainz lacks, it answers with releases of similar
  lengths and without an `id`. Those are suggestions, so never the default.
- `releasetags` gives the names and tags cyanrip would have given, through `tageditor.save`, whose
  `release` is the one way it adds new kinds of tags.

### Lyrics and lyrembed

- Automatic is `lyrembed DIR --auto`, interactive its page. Without `--romanize` or `--no-romanize`,
  lyrembed's own setting decides.
- **On the page the tab is handed over**: cdport starts lyrembed with `--no-browser` and `--return-url`,
  reads "lyrembed is running at …" (`_HANDOFF`), and the page follows it once. Meanwhile it doesn't count
  as gone (`WebFront.away`, `HANDOFF_GRACE`).
- **With `lyrembed.server` the lyrics come after Finish**, as the server sees only the library. The state
  file moves along, and `state.remember_waiting` lists the album in the rip folder until the lyrics are
  done or skipped. An album outside the library gets the local lyrembed.
- `run_lyrics` is the one place that runs lyrembed, here or there. The server is used over HTTP only. Its
  page is polled until it answers 404: **Done** ended it.
- Started by lyrembed's *Import a CD*, cdport may outlive it: `_say` survives the closed pipe, and lyrembed
  must not end cdport, which would cut off a rip.

### ISRCs

- `app.add_isrcs` runs after every rip, without a question: it only adds a missing tag. One request per
  release, none if every track has an ISRC. Older albums are lyrembed's job.
- A track gets **all** of its recording's ISRCs (the owner's decision), as lyrembed writes them. ID3v2.3
  gets the first only; mutagen would join them with "/".
- **A wrong ISRC is worse than a missing one.** The recording ID decides. Without it, disc and track number
  count only if the title fits. A track number may be the position on the disc or the number printed on the
  release (`ReleaseTrack.printed`).
- An ISRC the file has is never replaced, also an M4A's iTunes `xid `. IDs are taken out of the tag's
  value (`isrc._mbid`), as a rip had `MUSICBRAINZ_ALBUMID=<id>` in it.
- A busy MusicBrainz is waited out longer (`BUSY_WAITS`) than for covers, where someone waits at the page.

### D-Bus

The calls are in `docs/INTERFACES.md` and `dbus_service`'s docstring. Jewelcase uses them from a Flatpak.

- **No way out of a sandbox**: no call runs a command or works on a folder the caller names freely.
  `Folder` is one of `UnfinishedAlbums`, `EditTags` stays inside `editable_places`. Unknown options are
  refused.
- `INTERFACE_VERSION` stays 1. A change that breaks callers gets a `cdport2` next to `cdport1`.
- `Import` and `EditTags` answer once the page prints its address; `URL_TIMEOUT` stays below the 25 s D-Bus
  clients wait.
- `Stop` sends SIGINT once per run (`PageRun.stopping`): a second one cuts the rip off.
- **The service never ends while runs are going** (`_outlive_runs`): under dbus-broker its end kills the
  whole cgroup, cyanrip included. Idle, it releases the name and ends only if nothing came meanwhile. A
  failing call never ends it.
- The service file and the app-menu entry start the cdport that wrote them.

## Testing

- **Tests never touch the network, the drive or the real tools.** Autouse fixtures fail a test that
  starts one of `REAL_TOOLS` (`no_real_tools`), ejects a real drive (`no_real_drive`), goes online
  (`no_network`) or asks for updates (`no_update_check`).
- Test doubles are started by path. Fake `proc.run_tail` for cyanrip, not `proc.run`: that once let the
  real one open the drive. For MusicBrainz, fake `cover.http_get`.
- `make_flac` writes a FLAC without audio that mutagen can tag; the other formats come from `tests/data/`.
- `feed_input` answers prompts in order and fails on an unexpected one; `front` records and answers a
  front end's questions. `FakeLyrembedServer` is lyrembed's server in memory. `toolbox` makes a container.
- `test_dbus_on_a_real_bus_started_by_the_bus` runs a private dbus-daemon. Its config needs
  `<allow eavesdrop="true"/>`, or the client hangs. It skips without jeepney or dbus-daemon.
- Tests run in English (`in_english`); one about German sets `LANG` or calls `i18n.set_default`.
- The suite has no browser test: check changes to the page in headless Chrome, driven over its DevTools
  protocol (the system Python has `websockets`). `--screenshot` fires before the long poll answers,
  and `--virtual-time-budget` never ends with it.

## Releasing

Follow "Versions and releases" in the family block. The version is `__version__` in `cdport/config.py`
(pyproject reads it). Installed copies see a release as soon as its tag is pushed.

## Gotchas

**cyanrip** (github.com/cyanreg/cyanrip; check again before relying on these)

- **Without `-s` a rip exits 1**, though `-h` says "default: 0". `-f` measures the offset and needs a disc
  in the AccurateRip database; cdport saves the result from `MIN_OFFSET_CONFIDENCE` on.
- **A disc MusicBrainz doesn't know**: `-I` exits 1. `-R <release ID>` helps only from
  `install.RELEASE_FOR_UNKNOWN_DISC` on; older ones pick among the disc's own releases, so `s` and `m` are
  hidden. `-a` and `-t` understand only backslash escapes (`rip._escape`).
- **Several releases**: `-I` and a rip exit 1 and list them; `rip.parse_preview` reads the list.
- **Version**: releases up to 0.9.3.1 have no `-v`, so cdport reads `-h`'s first line. 0.9.3.1 calls itself
  0.9.3, so updates compare the first three numbers.
- **0.9.3.1 doesn't compile against FFmpeg 9**, master does: hence `channel: "master"`. The repository's
  `nightly` tag is years old.
- **Fast mode** is `-P none`, then `rip.rerip` with `-P max -l` for tracks AccurateRip doesn't confirm. It
  runs without `-Q`. `disc.eject` retries, as the drive can be busy right after cyanrip closes it.
- A partial rip (`-l`) takes its own tracks for the album, so re-ripped ones keep the fast rip's album gain
  (`rip._keep_album_gain`).
- **R128 gain tags are 10 dB too high** (`+ 5` instead of `- 5` in `src/cyanrip_main.c`).
  `rip.drop_r128_gain` deletes them where ReplayGain tags exist. Deleting, not rewriting, stays right once
  cyanrip is fixed. Opus files from `extra_args` keep wrong values.
- **Deemphasis** is on by default and changes the audio of flagged discs. `-W` keeps it exact, but players
  ignore the flag and such rips sound too bright.
- **A cover it can't read stops the rip** before the first track (`rip._COVER_FAILED`); cdport then offers `-U`.
- It embeds only an image the Cover Art Archive marks as *front*. Hence the cover step, which also looks at
  other editions and never replaces a picture unasked.
- Fedora has no package. FFmpeg's headers must match the installed one: `ffmpeg-devel` with RPM Fusion's,
  else `pkgconfig(...)` (`install.fedora_packages`). Check other distributions with Repology.

**Updates**

- `git ls-remote --tags` never prompts for a password. Every start asks in a thread; step 0 offers what an
  earlier check found, and always prints a line about cdport, or it reads as if nothing was checked.
- After the update in step 0, `app.Restart` reaches `cli.main`, which `exec`s the same command. On the page
  the new process takes over address and token from `cli.RESTART_ENV`. At the end of a run nothing
  restarts: the same arguments would begin a run nobody asked for.

**pipx in a toolbox or distrobox**

- `pipx install` (also `--force`) builds in the temporary folder and refuses one that others may change.
  The container has the host's `/tmp`, owned by the host's root, who is nobody there: "Cannot write the
  shared pip path". Still so in pipx 1.21.2.
- `selfupdate.pipx_install` therefore sets `TMPDIR` to `~/.cache`, as the README does. A `TMPDIR` that
  doesn't exist is ignored. `pipx upgrade` and `reinstall` work without it.
- pipx's folders are shared with the host, so the container needs the host's Python version. To try the
  steps without the real home folder, start toolbox's image with `podman create` and toolbox's own
  arguments, another folder mounted as the home and `/:/run/host`.

**lyrembed**

- **`--auto` exits 0 also when it embedded nothing**, so cdport reads the tracks afterwards
  (`lyrics.without_lyrics`).
- A pipx venv whose Python was removed by a system upgrade still has its launcher. Step 0 therefore starts
  each tool once and names the repair (`tools.start_problem`).

**Ear Tag** (Flatpak)

- Its sandbox sees only the download and music folders, so files go through `--file-forwarding` and `@@`.
- With a window open, its launch returns at once. cdport asks for Enter instead of waiting for the process,
  then warns about tracks without artist or title, which lyrembed's search needs.

**D-Bus**

- jeepney's `send_and_get_reply` drops every message that isn't its reply, so `serve` uses only `receive`
  and `send`, even for `RequestName`: the call that started cdport can arrive before that reply.
- dbus-broker reads the services folder only on `ReloadConfig`; an activated service answers on
  `DBUS_STARTER_ADDRESS`.

## Open items

- Report cyanrip's R128 bug upstream or send the fix: only with the owner's go-ahead.
- Not checked: activation by dbus-broker itself; whether Ear Tag accepts a folder or saves through the
  document portal.
- `cdport1` returns the page's address with its token, which opens the whole API. lyrembed's service opens
  the browser itself; worth doing in a `cdport2`.
- A third lyrics mode, if lyrembed gets "automatic, then ask about the rest".
- Windows: nothing is built for it. Drives would come from `GetDriveTypeW`, cyanrip as the release's exe.
