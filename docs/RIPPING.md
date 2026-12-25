# Ripping

For people who want to know how cdport rips, or whose disc or drive needs more than the usual steps.

## Installing cyanrip

If cyanrip is missing, cdport offers to install it. It shows every command and asks first.

- Where the distribution has a package, the package manager installs it.
- Elsewhere, as on Fedora, cdport builds it from source into `~/.local`. It offers to install what the build needs (with `dnf`, `apt`, `pacman` or `zypper`) and asks where to keep the source.
- A page can't pass on your password. It shows the package manager's command instead, for you to run in a terminal.

**Choosing the version**: cyanrip's release 0.9.3.1 can't be built with FFmpeg 9, which Fedora 45 and Arch have. Set the channel to `master` in `~/.config/cdport/config.json` before you install it:

```json
{ "cyanrip": { "channel": "master" } }
```

`master` is always built from source, also where a package exists.

**Updates**: cdport looks for a newer cyanrip at most once a day and offers to rebuild one in `~/.local`. A package is left to the package manager. `cdport --install-cyanrip` updates at once.

## The read offset

Every drive reads a few samples too early or too late, and cyanrip doesn't rip before it knows by how much. Before the first rip, cdport offers to:

- measure it, with a disc that is in the AccurateRip database. If at least 4 tracks confirm the result, it is saved without asking.
- enter it, from [AccurateRip's list of drives](https://www.accuraterip.com/driveoffsets.htm). A drive marked *[Purged]* there has to be measured.
- use 0 for one rip. You can't hear the difference, but AccurateRip can't check the tracks.

## Fast and secure

| | Fast (the default) | Secure |
|---|---|---|
| How | Reads each track once and checks it against AccurateRip. Tracks that aren't confirmed are ripped again securely | Reads every block in overlapping pieces and compares them |
| Time | | About twice as long |

A disc that isn't in the AccurateRip database can't be checked, so it is always ripped securely.

For one disc, choose `p` in the disc menu. For one run, add `--rip-mode secure`. To always do it, set `cyanrip.mode`.

## Several releases for one disc

If MusicBrainz lists several releases for the disc, such as a reissue, cdport shows them with their covers and links. Choose one to see its tags, then rip.

## Discs MusicBrainz doesn't know

cyanrip doesn't rip a disc without tags unless you say so. The disc menu offers:

| Key | What it does |
|---|---|
| `s` | Searches MusicBrainz by album and artist. Releases show their number of tracks next to the disc's |
| `m` | Takes a MusicBrainz release ID or link |
| `t` | Lets you type in the album, artist, year and titles |
| `n` | Rips without MusicBrainz |
| `l` | Looks the disc up again, after you added it |

`s` and `m` need cyanrip 0.9.4-rc3 or newer for such a disc. With an older one they aren't offered.

**Adding the disc to MusicBrainz** helps you and everyone else. You need an account there.

1. Open the link cdport shows.
2. Search for the release and choose the edition with the same number of tracks. If it's missing, add it.
3. Enter an edit note and submit. The edit may wait up to 7 days for votes.

## When MusicBrainz is down

You can rip the disc all the same. The album stays in the rip folder as *Unknown disc*, and cdport remembers the disc's ID and track lengths.

1. In the disc menu, choose `r` to rip now. `l` asks MusicBrainz again first.
2. Later, continue the album from the start. The disc doesn't have to be in the drive.
3. cdport looks the disc up as if it were inserted. Choose its release, and the files and the folder get its tags and names.

- If MusicBrainz doesn't know the disc, cdport suggests releases with tracks of about the same length. You can also search, or enter a release ID or link.
- `b` leaves the album for another time, `c` goes on without a release. cdport asks again until the album's tags are done.
- The titles inside the cue sheet stay as they were ripped; only its file names follow.

## What cdport changes after a rip

- **ISRCs**: tracks without one get all the ISRCs MusicBrainz lists for the recording. One read from the disc is never replaced. This needs a MusicBrainz release.
- If MusicBrainz refuses because it's busy (Picard running at the same time is enough), cdport waits and asks again for about 4 minutes. After that the album goes on without ISRCs.
- **R128 tags** are removed. cyanrip writes them 10 dB too high, and some players would play the album too loud. The ReplayGain tags say the same and stay.

## Into the library

- An album goes to `Album artist/Album` in the library. cdport creates these folders, but never the library itself: if your NAS isn't mounted, the rip stays in the rip folder.
- **Several discs**: if the folder already holds another disc of the same release, cdport offers to add this one. The tracks' names hold the disc number. If another file has the same name but different content, nothing is added.
- The rip log moves to `logs/` in the rip folder. The cue sheet stays with the album.
