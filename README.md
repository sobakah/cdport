<p align="center"><img src="cdport/static/icon.svg" width="112" alt=""></p>

# cdport

Turns an audio CD into a FLAC album with tags, cover and lyrics, and moves it into your music library.

cdport leads you through the steps, in the terminal or on a page in your browser that only your own computer can open, in English or German. The work is done by programs made for it: [cyanrip](https://github.com/cyanreg/cyanrip) rips, [lyrembed](https://github.com/sobakah/lyrembed) finds the lyrics.

## Features

**Ripping**

- Every track is checked against the AccurateRip database. Tracks it doesn't confirm are ripped again with more care.
- Tags come from MusicBrainz. If it doesn't know the disc, you can search for the release or type the tags in.
- If MusicBrainz is down, you can rip all the same and look the release up later, without the disc.
- Missing ISRCs are added, so players can match your files to a streaming service's songs.

**Your albums**

- Edit tags on the page, or in Ear Tag, Kid3, Picard or another editor.
- Add or change the cover, from the Cover Art Archive or a picture of your own.
- Embed lyrics, automatically or song by song.
- Albums you already have can go through the same steps: FLAC, MP3, Ogg Vorbis, Opus and M4A.

**Being careful**

- Finished steps are saved, so you can stop at any time and go on later.
- An album in your library is never overwritten. The second disc of an album can join the first.
- Nothing is installed without showing you the command and asking.

## Install

You need Linux, Python 3.10 or newer, git and [pipx](https://pipx.pypa.io/). On Fedora Silverblue, Bluefin and the like, follow [the steps below](#fedora-silverblue-bluefin-and-other-image-based-systems) instead.

```bash
pipx install git+https://github.com/sobakah/cdport.git
pipx install "lyrembed[all] @ git+https://github.com/sobakah/lyrembed.git"      # optional: lyrics
cdport --install      # app menu entry, and D-Bus service for other programs
```

- **cyanrip**: cdport offers to install it at the first start, as a package or built from source. On Fedora 45, [choose its newest version first](docs/RIPPING.md#installing-cyanrip).
- The page has a tag editor. In the terminal you need [Ear Tag](https://flathub.org/apps/app.drey.EarTag), Kid3 or Picard.
- If your terminal doesn't find `cdport`, run `pipx ensurepath` once and open a new one.
- cdport tells you about new versions at the start and installs them when you choose to.
- To remove it: `cdport --uninstall`, then `pipx uninstall cdport`.

To run it from a checkout instead, use `pip install -e .` in a virtual environment, or start `./run.py`.

### Fedora Silverblue, Bluefin and other image-based systems

cdport runs in a toolbox there, because cyanrip has to be built and the image has no compiler.

1. Create a toolbox with your system's Fedora release, and enter it:

   ```bash
   toolbox create --distro fedora --release "$(rpm -E %fedora)" cdport
   toolbox enter cdport
   ```

2. Install cdport and lyrembed inside it:

   ```bash
   sudo dnf install pipx systemd-udev
   mkdir -p ~/.cache
   TMPDIR=~/.cache pipx install git+https://github.com/sobakah/cdport.git
   TMPDIR=~/.cache pipx install "lyrembed[all] @ git+https://github.com/sobakah/lyrembed.git"
   cdport --install
   ```

3. On Fedora 45, choose cyanrip's newest version: put this into `~/.config/cdport/config.json`.

   ```json
   { "cyanrip": { "channel": "master" } }
   ```

4. Run `cdport` and let it install cyanrip.

From then on, start cdport from the app menu. It runs in the toolbox, and its page opens in your normal browser.

- **"Cannot write the shared pip path"** is what pipx says without `TMPDIR=~/.cache`. A toolbox uses the system's `/tmp`, and pipx doesn't trust that folder there.
- **lyrembed is already installed on the host?** Leave its line out: the toolbox shares your home folder, and with it that lyrembed. A second install would replace it. If `lyrembed --version` fails in the toolbox, the toolbox has another Fedora release than your system.
- **In a terminal outside the toolbox**, `cdport` starts too, but cyanrip doesn't, so it can't rip.
- For *Import a CD* on lyrembed's page, run `lyrembed --install` in the toolbox too.
- After an upgrade to a newer Fedora, repeat the steps in a new toolbox, with `pipx reinstall cdport` and `pipx reinstall lyrembed` instead of the two `pipx install` lines. Then run `cdport --install-cyanrip`.
- A distrobox works as well, if it has your system's Fedora release.

## Rip a CD

```bash
cdport --web      # on the page; without --web, in the terminal
```

1. At the first start, name your music library. It has to exist.
2. Insert the disc and choose to rip it. cdport shows what MusicBrainz knows about it.
3. Before the first rip, name a rip folder, where albums stay until they are finished. cdport also needs your drive's read offset and offers to measure it.
4. After the rip, go through the cover, the tags and the lyrics.
5. At the end, let cdport move the album into your library, to `Album artist/Album`.

Discs with several releases, discs MusicBrainz doesn't know, ripping while it's down and the drive's offset are explained in [docs/RIPPING.md](docs/RIPPING.md).

**Stopping**: press Ctrl+C in the terminal, or **Stop cdport** on the page. The next start offers the unfinished rip again. Closing the tab stops cdport at its next question, never during a rip.

**On the page**

- **Tags**, **Lyrics** and **Finish** at the top go straight to that step, and **Cover…** to the cover. **Start** leaves the album for later.
- The tag editor renames files and the folder to match changed titles, if they still have the names cyanrip gave them.
- For the lyrics, the tab goes to lyrembed. **Done – back to cdport** brings it back.

## Albums you already have

```bash
cdport ~/Music/Artist/Album                   # go through its open steps
cdport ~/Music/Artist/Album --step lyrics     # begin with the cover, tags, lyrics or finish
cdport ~/Music/Artist/Album --edit-tags       # only edit the tags
```

The start offers the same. Only rips are moved into the library, other albums stay where they are.

For covers alone there is a command of its own:

```bash
cdport-cover ~/Music/Artist/Album
cdport-cover -r ~/Music           # every album below this folder
```

It embeds a cover in tracks without one and saves it as `cover.jpg`. If every track has a cover, you can keep or change it.

## Lyrics

- **Automatic** embeds only what lyrembed is sure about. cdport then lists the tracks without lyrics, and you can go through them yourself.
- **Interactive** opens the album on lyrembed's page.
- cdport asks whether to romanize the lyrics. Enter keeps lyrembed's own setting.

### lyrembed on a server

If your library is on a NAS where lyrembed runs in server mode, cdport can use that one. The lyrics then come after the move into the library. [docs/CONFIGURATION.md](docs/CONFIGURATION.md#lyrembed-on-a-server) explains how to set it up.

## Settings

cdport reads `~/.config/cdport/config.json`. [config.example.json](config.example.json) explains every setting. The ones you may want first:

| Setting | What it does |
|---|---|
| `library_dir`, `work_dir` | Your music library and the rip folder |
| `library_layout` | The folders inside the library |
| `lyrics_mode` | `ask`, `auto`, `interactive` or `skip` |
| `editor` | The tag editor to offer first in the terminal |
| `cyanrip.mode` | `fast` (checked, the default) or `secure` (slower) |
| `cyanrip.channel` | `release`, or `master` for cyanrip's newest version |
| `language` | `system` (the system's language), `en` or `de` |

Options such as `--lyrics auto` change a setting for one run. `cdport --help` lists them all. Your own editors, folder names and cdport's files are explained in [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## With other programs

- [lyrembed](https://github.com/sobakah/lyrembed) embeds the lyrics. **Import a CD** on its page opens cdport and leads back with the new album.
- [Jewelcase](https://github.com/sobakah/jewelcase), a music player for GNOME, imports CDs and edits tags with cdport.

How a program of your own can use cdport is described in [docs/INTERFACES.md](docs/INTERFACES.md).

## Limits

- Linux only.
- cdport's tag editor, covers and lyrics don't work for WAV, AIFF, WavPack and TTA files.
- Distributions' cyanrip packages (0.9.3.1 and older) can't use a release's tags for a disc MusicBrainz doesn't know. Type the tags in, or set `cyanrip.channel` to `master`.

## License

MIT, see [LICENSE](LICENSE).
