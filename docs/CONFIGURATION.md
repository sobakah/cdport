# Configuration and files

## The config file

cdport reads `~/.config/cdport/config.json`. Create it with only the keys you want to change. Missing keys use the defaults, and wrong values are reported at the start. `--config FILE` uses another file.

[config.example.json](../config.example.json) explains every setting with its default. cdport saves some answers itself: the two folders, the drive's offset, and where cyanrip was built.

## Tag editors

`editor` names the editor to offer first: `eartag`, `kid3`, `picard`, `skip`, or one of your own from `editors`:

```json
{
  "editor": "puddletag",
  "editors": { "puddletag": { "name": "puddletag", "commands": [["puddletag", "{dir}"]] } }
}
```

- `commands` lists alternatives. The first one that is installed is used.
- `{files}` as an argument of its own becomes the tracks, `{dir}` the album folder.
- A Flatpak may not see your rip folder. Pass the files as the built-in entries in the example do, with `--file-forwarding` and `@@`.

Editors keep running after cdport started them, so cdport asks you to press Enter when you have saved.

On the page, cdport's own editor is always offered first.

## Folder names

- `library_layout` decides the folders inside the library. `{albumartist}` comes from the tags, `{folder}` is the album folder's name.
- `cyanrip.dir_scheme` decides the album folder's name, in [cyanrip's](https://github.com/cyanreg/cyanrip) own notation. If it names several folders, only the one with the tracks is kept.

## lyrembed on a server

If your music library is on a NAS where lyrembed runs in [server mode](https://github.com/sobakah/lyrembed/blob/main/docs/SERVER.md), cdport can use it instead of one on this computer.

1. On the server, give cdport a key, as lyrembed's [network API](https://github.com/sobakah/lyrembed/blob/main/docs/INTERFACES.md#the-network-api) describes.
2. Put the address and the key into cdport's config:

   ```json
   { "lyrembed": { "server": "https://nas.local:8443", "server_key": "KEY" } }
   ```

3. This computer has to trust the server's HTTPS certificate. If Caddy made it with its own authority, install Caddy's root certificate in the system.

What's different then:

- The server sees only the library, so the lyrics come after **Finish** has moved the album there.
- An album outside the library gets its lyrics from the lyrembed on this computer, if there is one. That includes a rip you keep in the rip folder.
- If the lyrics are interrupted, the album is in the library but still listed at the start. Continue it there.
- If the server mounts the library under another path, its music folder has to be the top of your library.

## Where files are kept

| File | What it is |
|---|---|
| `~/.config/cdport/config.json` | Your settings |
| `.cdimport.json` in an album folder | The finished steps. Deleted when the album is finished |
| `logs/` in the rip folder | Rip logs of albums that were moved |
| `.cdport-lyrics-on-server.json` in the rip folder | Albums whose lyrics the server still has to do |
| `~/.cache/cdport/` | What the last looks for updates found |
