# Interfaces for other programs

Two ways for a program to use cdport:

| Way | For |
|---|---|
| [The command line](#the-command-line) | starting cdport on its page and learning what it finished |
| [D-Bus](#d-bus) | the same, also from inside a Flatpak |

## The command line

```bash
cdport --web --no-browser --return-url http://127.0.0.1:41877/ --return-name lyrembed
```

- cdport prints the line `cdport is running at URL`. Open that address in the browser. It holds a secret that opens everything the page can do, so don't store it or pass it on.
- At the end it prints `cdport finished: FOLDER`, with the last album that went through all its steps. Without one, the line is missing.
- With `--return-url`, the last button is **Done – back to NAME** and sends the tab back. The address must be on the same computer. cdport doesn't update itself during such a run.
- `cdport FOLDER --edit-tags --web --no-browser` opens only the tag editor. The line at the end names the folder afterwards, as it may have been renamed.
- Don't end cdport when your program ends: that would cut off a rip.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Done, or quit |
| 1 | lyrembed failed and you stopped there, or the folder for `--edit-tags` can't be used |
| 2 | An unusable config or option |
| 130 | Stopped with Ctrl+C or on the page |

## D-Bus

```bash
cdport --install-dbus-service      # or --install, with the app menu entry
```

The session bus then starts cdport when a program calls it. Run the command again when cdport is installed somewhere else. `--remove-dbus-service` undoes it. A Flatpak needs `--talk-name=io.github.sobakah.cdport`.

Bus name `io.github.sobakah.cdport`, object `/io/github/sobakah/cdport`, interface `io.github.sobakah.cdport1`:

| Call | What it does |
|---|---|
| `GetInfo() → a{sv}` | `Version`, `InterfaceVersion` (1), `LibraryDir`, `WorkDir` (the rip folder) and `Editor` from the settings, `TagFormats` (the file extensions `EditTags` edits) |
| `UnfinishedAlbums() → as` | Albums with steps still open: in the rip folder, or in the library waiting for lyrics from a server |
| `Import(a{sv} options) → (s run, s url)` | Starts cdport on its page. Open `url` in the browser. Options `Library` (`s`, another library for this run) and `Folder` (`s`, one of `UnfinishedAlbums`, to continue it) |
| `EditTags(s folder, a{sv} options) → (s run, s url)` | Opens the tag editor on one album. No options yet |
| `Runs() → a(ss)` | What is running: run and address |
| `Stop(s run)` | As Ctrl+C: a running rip finishes its log first |
| signal `Finished(s run, i exit_code, s album)` | A run ended. `album` is the folder it finished, or empty |

```bash
gdbus call --session -d io.github.sobakah.cdport -o /io/github/sobakah/cdport \
  -m io.github.sobakah.cdport1.EditTags "$HOME/Music/Artist/Album" "{}"
```

- `EditTags` takes only folders inside the library, the rip folder or the desktop's music folder. The editor writes only what you save on its page.
- No call runs a command, so a sandboxed program gets no way out.
- A second run on the same album is refused.
- A page nobody opens ends after ten minutes. The service ends after a minute without calls or runs, and the bus starts it again.
