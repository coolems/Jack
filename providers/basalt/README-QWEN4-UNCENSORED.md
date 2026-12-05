# providers\basalt - the Basalt runtime (second provider next to llama\)

This folder is a full Basalt install (a `basalt-vX.Y.Z-windows-x64.zip` tree) plus the
start / download / update batch files for the Qwen4 packs. The older install at
`C:\Transfer\Basalt` stays as **legacy** until it is removed; nothing here reads it.

## What is here

| Path | What it is |
| --- | --- |
| `bin\basalt.exe`, `basalt-probe.exe`, `basalt-vision.exe`, `basalt-bench.exe` | the engine (release archive, see `.basalt_version`) |
| `serve\`, `tools\`, `data\`, `docs\` | the Python server and the engine's data/docs - replaced by `update.bat` |
| `.venv\` | this install's own Python 3.12 venv, built from `requirements.txt` (never copied from legacy) |
| `cli\` | run configs. Written fresh by each start bat on every start |
| `pack_downloader.py`, `pack_manager.py` | resumable pack downloader (detached worker, 8 ranges, joins the parts at the end) |
| `pack_queue.py` | starts the next pack's download by itself once the previous pack is complete |
| `ZZZ_BASALT_CLI_QWEN4_UNCENSORED.bat` | **start bat**: Qwen4-35B-A3B Uncensored NVFP4, port 8086 |
| `ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat` | **start bat**: Qwen4-35B-A3B Unsloth UD-Q8_K_XL, port 8087 |
| `BASALT_DL_QWEN4_UNCENSORED.bat` | download / resume / status / stop / clean for pack 1 |
| `BASALT_DL_QWEN4_Q8_K_XL.bat` | download / resume / status / stop / clean for pack 2 |
| `update.bat` | engine update from the GitHub release archives (same file and approach as legacy) |

Models are **not** stored here - the big packs stay on `D:` and the bats name them absolutely.

## The two packs

| | Qwen4-35B-A3B Uncensored | Qwen4-35B-A3B UD-Q8_K_XL |
| --- | --- | --- |
| HF repo | `Shockem/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt` | `samurai-hps/Qwen4-35B-A3B-UD-Q8_K_XL-Basalt` |
| File | `Qwen4-35B-A3B-Uncensored-NVFP4.basalt` | `Qwen4-35B-A3B-UD-Q8_K_XL.basalt` |
| Size | 45,358,982,945 B (42.24 GiB) | 60,766,868,660 B (56.60 GiB) |
| Path | `D:\AI\ZZ_models\qwen4-35b-a3b-uncensored\` | `D:\AI\ZZ_models\qwen4-35b-a3b-q8-k-xl\` |
| Weights | experts NVFP4, dense Q6_K, n-gram Q8_0 | experts and projections Q8_0, router/hc BF16, n-gram Q8_0 |
| Vision | tower included, `vision dynamic` | **no tower**, `vision off` |
| Base | Kitani's Heretic ablation | Unsloth UD-Q8_K_XL GGUF + Qwen's own MTP head |
| One 32 GB card | every expert fits in VRAM | 31.9 GiB of experts do **not** fit: the coldest go to system RAM |
| Port | 8086 | 8087 |

## Bat files

```
BASALT_DL_QWEN4_UNCENSORED.bat            download or resume pack 1, then watch
BASALT_DL_QWEN4_UNCENSORED.bat status     one status line
BASALT_DL_QWEN4_UNCENSORED.bat stop       stop the worker (resume later)
BASALT_DL_QWEN4_UNCENSORED.bat clean      delete the .parts folder
BASALT_DL_QWEN4_Q8_K_XL.bat               the same four actions for pack 2

ZZZ_BASALT_CLI_QWEN4_UNCENSORED.bat check write + validate the config, print the GPU plan, exit
ZZZ_BASALT_CLI_QWEN4_UNCENSORED.bat       start it (foreground, Ctrl+C stops it)
ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat check    the same for the Q8 pack
ZZZ_BASALT_CLI_QWEN4_Q8_K_XL.bat          start it

update.bat                                check releases, show the changes, offer to update
update.bat check                          show the changes only
update.bat yes                            update without asking
```

`pack_queue.py` is what makes "download this one after that one" automatic (the queue that was
started for pack 1 -> pack 2 logs to `.temp\queue.log`):

```
.venv\Scripts\python.exe pack_queue.py URL1 DEST1 NAME1 URL2 DEST2 NAME2 [LOG]
```

## Ports on this machine

| Port | Server |
| ---: | --- |
| 8081 | Strata (llama.cpp GGUF) |
| 8082 | Basalt CLI - Qwen3.8-27B-QUASAR (legacy folder) |
| 8083 | llama looped node |
| 8084 | Basalt - Flash-Next UD-IQ4_XS (legacy folder) |
| 8085 | Basalt - EDUPEX teacher (legacy folder) |
| 8086 | Basalt - Qwen4-35B-A3B Uncensored NVFP4 (this folder) |
| 8087 | Basalt - Qwen4-35B-A3B UD-Q8_K_XL (this folder) |

## Engine version and Qwen4-35B-A3B

This install sits at the version `.basalt_version` reports (0.6.1 when the folder was built; the newest
release at that time was 0.6.2). `update.bat check` tells you what is newer and `update.bat yes` installs it.

The Qwen4-35B-A3B shape (`qwen4exp`, 40 layers x 256 experts) is documented upstream on `main` only:

- the 0.6.x release archives ship `data\profiles\qwen4exp-48x512.prof` (Flash-Next) but **no
  `qwen4exp-40x256.prof`**, and no `data\draft-vocab\qwen4-mtp.txt`
- `docs\models\qwen4-35b-a3b.md` and the `Qwen4-35B-A3B` row of `docs\models\models.json` are on `main`,
  not in the 0.6.x archives

The Q8 pack's own README states it needs PR #1263 + PR #1258 on top of `main` `16f92be4`, plus a local
patch (which fixes issue #1279: CPU expert rows indexed with Flash-Next's stride - exactly the path used
here, because the Q8 experts do not fit one card).

So: the bats and configs are complete and validated, and both packs sit where the bats point. If the
engine refuses a pack ("no expert profile for qwen4exp-40x256" and then a VRAM/placement refusal), the fix is
an engine release that carries that Qwen4 work - run `update.bat check`.

## Jack side

`config\strata_servers.json` registers `basalt` on `127.0.0.1:8086` and `127.0.0.1:8087`
(concurrency 1 each). Endpoints read as DOWN while nothing listens on them; start the server with the
matching bat first.
