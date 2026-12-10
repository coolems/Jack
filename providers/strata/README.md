# Strata provider

The Strata engine and its terminal control, inside this folder, with an updater and a version
verifier that read Strata's own signed feed. Same behaviour as `providers\basalt` (updater +
notifier next to the engine), but nothing is a copy of it: basalt ships one tree of binaries and
a release zip, Strata ships two independently versioned components and its own component store,
so the two folders are maintained in the way each project actually works.

## What is in here

```
control\        the Strata terminal distribution 0.1.78 (windows-x86_64, 208 MB)
                strata.py, serve\, strata_cli\, tools\, and its own Python 3.12.15 in python\
components\     Strata's own component store, 767 MB
                engine\0.1.73-windows-x86_64-cuda-cuda13\  (strata.exe, strata-vision.exe, cublas 13)
                .updates\state.json                          which engine is active, what was kept
models\         weights - empty on purpose, see models\README.md
data\           run configs, presets, tuning evidence (created on first use)
```

Nothing here writes to `%LOCALAPPDATA%\Strata` or `%LOCALAPPDATA%\Programs\Strata`: the desktop
app on this machine is a separate install and is not touched. `strata.cmd` points
`STRATA_COMPONENTS_DIR` and `STRATA_DATA_DIR` at this folder so the CLI cannot wander off.

## Files

| File | What it does |
|---|---|
| `strata.cmd` | the entry point: sets the paths, forwards everything to `control\bin\strata.cmd` |
| `update.bat` / `update.ps1` | updater: engine + control, from the signed feed |
| `version_update_notifier.bat` / `.ps1` | version verifier: installed vs published, and the `c`/`a` keys to act on it |
| `ZZZ_STRATA_GGUF.bat` | starter launcher for a GGUF / `.strata` you point it at |
| `STRATA_GET_GGUF.bat` | downloads one model file into `models\` |
| `_strata_common.ps1` | paths, installed versions, feed, log - shared by the two PowerShell scripts |

## Using it

```
strata.cmd --help                          the whole CLI
strata.cmd components engines              what is installed here, which one is in use
strata.cmd components engine               the exact strata.exe this folder would start
strata.cmd launch --model-path models --plan
ZZZ_STRATA_GGUF.bat check                  plan for the model in models\, start nothing
ZZZ_STRATA_GGUF.bat                        start it, foreground
```

The port `ZZZ_STRATA_GGUF.bat` opens is **8081**, which is `STRATA_SERVER_PORT` in
`config\config.py`, so Jack's `strata` / `dynamic` backend attaches to it as soon as it is up
(attach-only: Jack never starts or stops Strata).

## Updating

```
update.bat                 check, then offer to update
update.bat check           report only, change nothing
update.bat yes             no question asked
update.bat control         control only
update.bat engine          engine only
```

The two halves are updated differently because Strata treats them differently:

- **engine** - handed to `strata update --no-control`, i.e. Strata's own installer: signed
  package, every file's signature checked, a test start before the switch, and the previous
  engine kept so `strata.cmd components use <version>` can go back.
- **control** - downloaded here, byte size **and** sha256 checked against the feed, unpacked
  beside the old tree and swapped only after both checks pass. The previous `control\` is moved
  to `_backup\<stamp>\control\`, so a bad swap is one folder move away from being undone.

`update.ps1` refuses to run while `strata.exe`, `strata-desktop.exe` or `strata-vision.exe` is up,
because Windows keeps those files locked.

## Version verifier

```
version_update_notifier.bat            watch, 60 s between checks
version_update_notifier.bat 30         every 30 s
version_update_notifier.bat -Once      one check, one line, exit 0/1
```

While watching: `c` updates control, `a` updates everything, `r` re-checks, `q` quits. It does not
scrape a release page - it runs `strata update --check --output json`, so the verdict is the same
one the engine would act on: `control 0.1.78 / engine 0.1.73` vs whatever the feed publishes for
this platform and GPU.

## Exit codes

| Code | update.bat | version_update_notifier.bat |
|---|---|---|
| 0 | current, nothing to do | current |
| 1 | updated | a newer control or engine is published |
| 2 | not a Strata provider folder | not a Strata provider folder |
| 3 | download, size or sha256 failed | feed unreachable |
| 4 | nothing was done | — |
| 5 | strata is running - stop it first | — |
| 6 | control install failed, backup restored | — |
| 7 | engine install failed, previous engine still in use | — |

Both write to `.temp\strata.log`.

## How this relates to `app\providers\strata`

`app\providers\strata\provider.py` is Jack's own client for a Strata endpoint: it speaks
OpenAI-compatible HTTP to whatever `config\strata_servers.json` points at. This folder is the
other side - the server. They meet on `STRATA_SERVER_PORT` (8081) and nothing else, which is why
the launcher here uses that port by default.

## Licence

The code in `control\` and `components\` is Strata's (MIT); its licence files ship with it -
`control\` and `components\engine\<version>\licenses\`. This folder only adds the wrapper scripts.
