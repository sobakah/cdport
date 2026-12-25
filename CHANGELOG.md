# Changelog

All notable changes to cdport are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [1.6.0] — 2026-12-25

### Added

- **Ripping while MusicBrainz is down.** cdport says so and rips the disc without it. The album stays
  in the rip folder, and cdport remembers the disc: when you continue the album, it is looked up as
  if it were in the drive, and the release you choose gives the files their tags and names.
- For such an album whose disc MusicBrainz doesn't know, cdport suggests releases with tracks of
  about the same length.

### Changed

- The German texts are shorter and read more naturally, on the page and in the terminal.

### Fixed

- **A cover that can't be downloaded no longer holds you up.** After a failed download, Enter goes
  on without a cover; if the archive didn't answer at all, you can look again. A connection cut off
  halfway no longer ends cdport.
- With many releases or covers to choose from, the top of the list was cut off on the page, and
  scrolling moved only the log behind it. The list now fits the window and scrolls by itself.
- **MP3s with ID3v2.3 tags keep their year.** Saving one wrote the year in a way that players
  reading only ID3v2.3 don't know. Saving such a file again repairs it.
- Double-clicking a folder in the page's folder list takes that folder, not one inside it.
- A rip can be moved to a library folder typed by another path, such as `/home/…` where the library
  is in `/var/home/…`.
- With lyrembed on a server:
  - lyrics can be stopped on the page.
  - an album whose folder is renamed in the tag editor stays listed until it has its lyrics.
  - a rip moved to a folder outside the library gets its lyrics from the lyrembed on this computer.
  - an answer cut off halfway no longer ends cdport; you can try again.
- Some choices and error reasons stayed English in German: the covers cdport offers, saving a
  measured drive offset, and why a file keeps its name or a tool doesn't start.
- If cyanrip stops because the Cover Art Archive sent it something that isn't a picture, cdport
  offers to rip without cyanrip's cover. The cover step still looks for one after the rip.

## [1.5.0] — 2026-12-13

### Added

- **cdport speaks German**: the page, the messages and questions in the terminal, `cdport-cover`
  and the app-menu entry (run `cdport --install` again to update the entry). It follows the
  system's language; the new setting `language` chooses English or German instead.

### Changed

- A few messages count properly ("1 track", "2 tracks") instead of "track(s)".

### Fixed

- **Fedora Silverblue, Bluefin and other image-based systems:** the README's commands for a
  toolbox or distrobox ended in pipx's error "Cannot write the shared pip path". They now give
  pipx a temporary folder it accepts, as do cdport's own update of an install pinned to a release
  and the command it shows for installing lyrembed. The steps also say how to get a cyanrip that
  builds there.
- In a toolbox, a lyrembed that doesn't start no longer gets the advice to install it inside the
  toolbox too: the toolbox shares the host's lyrembed, and a second install would replace it. The
  message now says to use a toolbox with your system's Fedora release.

## [1.4.0] — 2026-12-11

### Changed

- **Only rips are moved into the library.** An album you open from anywhere else (your library
  on a NAS, a download) is finished where it is; Finish no longer offers to move it. With
  lyrembed on a server, such an album outside the library gets its lyrics from the lyrembed on
  this computer.
- **The working folder is now the rip folder**, and cdport asks for it before the first rip
  rather than on first use: opening albums and editing tags never need it. The setting is
  still `work_dir`, and `-w` still sets it for one run.

### Fixed

- **cdport never creates the music library itself.** A library on a NAS that was not mounted,
  or a mistyped path, used to become a new local folder that took the album; now Finish says
  the library is not there and keeps the rip in the rip folder. The first-use question accepts
  only a library that exists.

## [1.3.1] — 2026-12-10

### Fixed

- **Back from lyrembed on a server:** "Done – back to cdport" on the server's page now returns
  to cdport's page instead of a page saying to open cdport through the address it printed.

## [1.3.0] — 2026-12-02

### Added

- **lyrembed on a server:** with `lyrembed.server` and `lyrembed.server_key`, the lyrics come
  from a lyrembed running on a NAS that holds your music library. Its lyrics step follows the
  move into the library, which the server can see; automatic mode shows the server's progress,
  and interactive mode opens the album on the server's page, which leads back to cdport. An
  album whose lyrics were interrupted stays among the unfinished albums.

### Fixed

- In a pipe, a tool's output no longer comes out above the lines cdport wrote before it.

## [1.2.0] — 2026-11-22

### Added

- **ISRCs from MusicBrainz for new rips**: after a rip, every track without an ISRC gets the ISRCs
  MusicBrainz has for its recording, so players that match streaming playlists to your files
  (Jewelcase) find them. An ISRC read from the disc stays. When MusicBrainz is limiting requests,
  cdport waits and asks again.

## [1.1.1] — 2026-11-21

### Changed

- On the page, answering a question makes the page follow what comes next again, also when you
  had scrolled up a little before (for example past the top of a list of releases).

## [1.1.0] — 2026-11-21

### Added

- For a disc MusicBrainz does not know, **`l` looks it up again** once you have added it there,
  without going back to disc detection.

### Fixed

- On the page, a tool's output (cyanrip's) sometimes stopped following new lines although you
  had not scrolled up, more often while the tab was in the background.

## [1.0.2] — 2026-11-20

### Added

- **`--install`** writes the app menu entry and the D-Bus service in one go, **`--uninstall`**
  removes both again (before `pipx uninstall cdport`).

### Fixed

- A call to the D-Bus service just as it ended after a minute without calls could fail, and
  while it waited for its imports at the end, calls waited for their timeout; they are answered
  now, or start a new service.

## [1.0.1] — 2026-11-14

### Added

- **Fedora Silverblue, Bluefin and other image-based systems:** cdport runs in a toolbox or
  distrobox, where it builds cyanrip. Its app menu entry and D-Bus service start it in the
  container, so Jewelcase on the host reaches it; the page opens in the host's browser, and
  Ear Tag and the other Flatpak editors are the host's. On the host itself, the cyanrip step
  says to use a toolbox instead of offering dnf. The README has a section for these systems.
- In a container, a lyrembed installed only on the host is reported as such, not as a broken
  pipx install.

## [1.0.0] — 2026-11-11

The first release. cdport rips an audio CD into a tagged, lyrics-embedded FLAC
album by driving cyanrip, a tag editor and lyrembed in order, in the terminal
or on a page in the browser. It starts at a Start screen that offers the disc
in the drive, unfinished albums or any album folder, and comes back there
after each album.

### Features

- **Install with pipx:** `pipx install git+https://github.com/sobakah/cdport.git`;
  `--install-desktop-entry` adds its page to the app menu, and cdport looks
  for its own updates at every start and installs them on request.
- **cyanrip found or installed:** from the distribution's package manager, or
  built from source into `~/.local` with the build dependencies installed
  through `dnf`, `apt`, `pacman` or `zypper`; `cyanrip.channel` picks the
  latest release or `master`, and cdport offers updates.
- **Disc preview and MusicBrainz:** the match is shown before ripping; several
  releases for one disc are offered with links, and for discs MusicBrainz
  does not know cdport searches for the release, takes a release link, or
  lets you type the tags in, and shows the link for adding the disc ID.
- **Fast rips checked against AccurateRip:** cyanrip reads without paranoia,
  and tracks AccurateRip does not confirm are ripped again securely;
  `secure` mode uses paranoia for every track. The drive offset is measured
  and saved, and a drive in use is locked against a second cdport.
- **Correct loudness tags:** cyanrip's R128 gain tags, 10 dB off, are deleted
  after each rip; its ReplayGain tags stay.
- **Covers:** offered whenever an album is opened, from the Cover Art Archive
  (also another edition) or a file, embedded in FLAC, MP3, Ogg, Opus and M4A
  tracks and saved as `cover.jpg`; also as the separate `cdport-cover`
  command.
- **A tag editor on the page** for FLAC, MP3, Ogg Vorbis, Opus and M4A: album
  and track fields, every other text tag under Picard's names, several
  artists as Picard writes them, the embedded cover, and file and folder
  names that follow the tags. Ear Tag, Kid3, Picard or your own editor in
  the terminal.
- **Lyrics with lyrembed:** automatic (with an optional romanization) or
  interactive on lyrembed's page, which the tab hands over to and comes back
  from; tracks left without lyrics are listed and offered interactively.
- **Go to any step:** on the page Tags, Lyrics, Finish and Cover can be chosen
  for the open album in any order; `--step` and `--edit-tags` do the same
  from the command line. Stopped runs are resumed where they ended.
- **Into the library:** the album is offered a place in the music library,
  never overwriting anything; the second disc of an album joins the first
  one's folder, and rip logs stay in the working folder.
- **A D-Bus interface** (`io.github.sobakah.cdport`) for Jewelcase and other
  programs, also from inside a Flatpak: import a CD or edit an album's tags
  on a page of its own, list unfinished albums, stop a run, hear when it
  ended.
- **Works with lyrembed's Import a CD**, which starts cdport and gets the
  imported album back.
- **Settings** in `~/.config/cdport/config.json`, every one explained in
  `config.example.json`; a wrong value falls back to its default and is
  reported.

[Unreleased]: https://github.com/sobakah/cdport/compare/1.3.0...HEAD
[1.3.0]: https://github.com/sobakah/cdport/compare/1.2.0...1.3.0
[1.2.0]: https://github.com/sobakah/cdport/compare/1.1.1...1.2.0
[1.1.1]: https://github.com/sobakah/cdport/compare/1.1.0...1.1.1
[1.1.0]: https://github.com/sobakah/cdport/compare/1.0.2...1.1.0
[1.0.2]: https://github.com/sobakah/cdport/compare/1.0.1...1.0.2
[1.0.1]: https://github.com/sobakah/cdport/compare/1.0.0...1.0.1
[1.0.0]: https://github.com/sobakah/cdport/releases/tag/1.0.0
