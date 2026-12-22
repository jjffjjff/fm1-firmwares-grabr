# fm1-firmwares-grabr

Keeps the latest `.fwsc` firmware files for the M-VAVE FM-1 in a local folder, ready for [M-Flasher](https://github.com/jvitkauskas/m-flasher) or other flashing tools.

Tick what you want, press **Sync ticked**, and a later run fetches only what changed:
- search the whole catalogue by name, author, kind or id
- read each row's status at a glance: `not synced`, `up to date`, or `update: old → new`
- keep the two newest versions of each firmware, named `<id>-<version>.fwsc`
- trust the files: every download is checked against the catalogue sha256 and a mismatch is discarded
- lay them out **flat** or one subfolder per firmware, anywhere you want, default `firmwares_ffgrabr/` beside the script
- find your ticks, layout and output folder still set next time, in `selected-firmwares.json`

Windows, [Python 3](https://www.python.org/downloads/windows/) whose standard installer ships Tkinter. No dependencies, standard library only. The firmware list, its versions and its sha256 come from [The Firmware Hub](https://thefirmwarehub.com/)'s catalogue, the files themselves from each project's own GitHub release, so an unauthenticated run is capped at 60 GitHub API requests an hour.

The same file runs headless:

```
py fm1-firmwares-grabr.pyw list
py fm1-firmwares-grabr.pyw select ID [ID...]
py fm1-firmwares-grabr.pyw set --output PATH|default --layout flat|folders
py fm1-firmwares-grabr.pyw sync
```

`sync` exits 1 when a firmware failed, 2 when the settings file is unreadable.
