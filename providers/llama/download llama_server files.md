# Download llama_server files — where to go, what to grab, where everything lives

This folder (`providers/llama/`) is **excluded from git** (see `.gitignore`).
Everything in here is downloaded automatically by `ZZZ_initial_init.bat` (repo root) or
manually on each machine. This file is the only thing committed — it tells you exactly how
to rebuild the folder.

## Folder layout (minimal since the cleanup)

```
providers/llama/
├── code/                          <- ALL llama.cpp binaries live HERE (flat), ~1.3 GB
│   ├── .llama_build               <- pinned build marker (e.g. b10441)
│   ├── llama-server.exe           <- server.py / node_launcher expect EXACTLY this path/name
│   ├── ggml*.dll, cublas*_12.dll, cudart64_12.dll, libomp.dll ...
│   └── llama-cli.exe, llama-bench.exe, ...
├── models/                        <- model .gguf files (default scan dir for init downloads)
├── ZZZ_LLAMA_UPDATE.bat           <- re-download the PINNED build into code\ (stdlib Python)
├── update.bat                     <- optional: track the NEWEST upstream llama.cpp build
└── download llama_server files.md <- this file (the only git-tracked one)
```

There are deliberately NO starter/example launchers here any more: the COOLEMS server
(`ZZZ_SERVER.bat`, repo root) auto-starts its own local llama node from
`config\llama_node.json`, so a separate "start" bat was dead weight. Models are picked
automatically per GPU tier at init — no hardcoded example launcher either.

The COOLEMS server auto-starts `code\llama-server.exe` (`app/providers/llama/server.py`,
resolved via `path_utils._get_server_exe()`) and looks for models in `models/` by default.
Legacy note: if an old install still has the binaries FLAT in `providers/llama/`,
`_get_code_dir()` falls back to that layout so nothing breaks; re-running
`ZZZ_initial_init.bat` migrates to `code/` automatically.

---

## 1. Where to go (source)

**Official pre-built binaries:** llama.cpp GitHub Releases page

- https://github.com/ggml-org/llama.cpp/releases
- Pinned build used by this codebase: **b10441** (supports `--spec-type draft-mtp`
  for MTP models and the `--fit` / `--load-mode` flags) → release page:
  https://github.com/ggml-org/llama.cpp/releases/tag/b10441

If b10441 is ever removed, any **recent** Windows CUDA x64 build works — but check that it
still supports the flags in `config/config.py`.

## 2. What to download (Windows + NVIDIA GPU)

| Asset | Notes |
|---|---|
| `llama-b10441-bin-win-cuda-x64.zip` | Main package: `llama-server.exe` + all `ggml-*.dll`, CUDA kernels, bench/cli tools. **Required.** |
| `cudart-llama-bin-win-cuda*-x64.zip` (CUDA 12.x) | Only if the machine has no CUDA runtime yet — provides `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`. |
| CPU-only fallback: `llama-b10441-bin-win-cpu-x64.zip` | Machines without an NVIDIA GPU (slower, no flash-attn). |

> This deployment runs on **CUDA 12** — that's why `code/` contains `cublas*_12.dll` /
> `cudart64_12.dll`.

## 3. How files get into code/ (fully automatic)

- `ZZZ_initial_init.bat` (repo root): detects the GPU, downloads the pinned release and
  extracts it FLAT into `providers\llama\code\`. No prompts.
- `ZZZ_LLAMA_UPDATE.bat` (this folder): same thing on demand — always back to the PINNED
  build (`utils/init_setup/constants.py -> LLAMA_BUILD`). Models are never touched.
- `update.bat` (this folder, optional PowerShell/curl tool): tracks the NEWEST upstream
  build instead of the pinned one. Use only when you knowingly want a newer engine.
- Manual fallback: download the zip yourself and extract its contents DIRECTLY into
  `providers\llama\code\` so `llama-server.exe` sits there with all DLLs next to it
  (flat layout — do NOT create nested subfolders).

## 4. Models (.gguf) — where to get them, where they go

Default config (`config/config.py`): `MODEL_NAME = "huihui_ai/Qwen3.6-abliterated:27b"`,
`LLAMA_URL = http://localhost:5000`.

- **Where:** Hugging Face → https://huggingface.co/huihui_ai. Download a GGUF quant that
  fits your VRAM; init picks the quant automatically from detected VRAM.
- **Where:** `providers/llama/models/<file>.gguf` (default dir, scanned by
  `path_utils.py` / `model_discovery.py`). Role profiles can point elsewhere via
  `allowed_models_folders` in `profiles.json`.
- MTP variants ("MTP" in the filename): `server.py` auto-enables speculative decoding
  (`--spec-type draft-mtp`) — needs b10441+.
- Vision models: drop the matching `mmproj-*.gguf` next to the model file.

## 5. Verify the setup

```bat
cd providers\llama\code
.\llama-server.exe --version
```

Then start things up:
- `ZZZ_SERVER.bat` (repo root) — the full COOLEMS server; it auto-starts the local llama
  node from `config\llama_node.json` (init writes sane defaults there). This is the ONLY
  entry point needed for llama.cpp.

## 6. Expected file list after a correct install (b10441 win-cuda-x64 + CUDA 12 DLLs)

Inside `code/`: `llama-server.exe`, `llama-common.dll`, `ggml.dll`, `ggml-base.dll`,
`ggml-cpu-*.dll` (alderlake, cannonlake, cascadelake, cooperlake, haswell, icelake,
ivybridge, piledriver, sandybridge, sapphirerapids, skylakex, sse42, x64, zen4),
`ggml-cuda.dll`, `libomp.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`,
`cudart64_12.dll`, plus the bench/cli tools (`llama-cli.exe`, `llama-bench.exe`, …).

Total size ≈ **1.3 GB** — that's why it lives outside git.
