# Jack — Private AI Agent.

<p align="center">
  <img src="./utils/ScreenShot.png" width="99%" alt="Jack in action"/>
</p>

## **Jack** is a local-first autonomous AI agent built on the **COOLEMS framework**. 
>In short what Jack does:

-  **Works on an entire repository with all its files — till the desired outcome.** Point it at a folder and give it a task
-  **Gives those models hands** — file operations, Python execution, browser automation, OCR and image generation
-  **Per-workspace working folder** — each workspace is set with its own directory
-  **Many people at the same time** — every workspace runs as an independent background session in parallel
-  **Scales across your LAN** — the SERVER manages one or more `llama-server` instances behind a fair request queue
-  **Private by default** — no data leaves your local network


---

## Features

- 🤖 **Persistent agentic loop** — Jack plans (plan files), acts with tools, reads results, self-corrects and only stops when the task is verified done
- 💬 **Parallel chats** — every conversation is an independent background session: multiple chats generate at once, switching between them never interrupts another chat; per-chat status dots plus a "N gen · M queued" pill show what is happening in every chat at a glance
- 🖥️ **Multi-server scaling** — one JSON file lists the `llama-server` instances (local or on other LAN machines); each gets its own worker, so N GPUs serve up to N chats simultaneously and the rest wait fairly in FIFO order
- 🔐 **Role-based access control** — per-profile models, tools, rate limits and connection caps, enforced server-side (`config/profiles.json`)
- 📁 **File tools** — read / write / move / rename / delete inside a locked working root
- 🌐 **Browser automation** — drives a real Chrome via CDP: navigation, screenshots, precise mouse targeting, OCR of what's on screen
- 🐍 **Python execution** — sandboxed code runs for calculation and data work
- 🔎 **Web search & fetch** — live internet access with SSRF protection
- 🖼️ **Image generation & vision** — GPU-tiered Qwen-Image / Z-Image-Turbo / SANA-Sprint pipelines + OCR transcription (`transcribe_image`) — the OCR model runs **locally on the CLIENT**, its files are pushed by the SERVER over the same secure link (see [Client-local OCR](#client-local-ocr-transcribe_image))
- ⏰ **Time tools** — local/UTC/city time, timezone differences
- 🔁 **Model auto-switching with drain policy** — running requests finish on their backend; new ones are held back until every instance has reloaded
- 🩹 **LLM self-heal** — a 90 s stream stall kills and restarts the llama-server automatically
- ⚡ **MTP speculative decoding** — auto-detected (filename or GGUF header scan) for >2x speedup on MTP builds
- 🔒 **Security by default** — TLS relay, API-key auth, loopback-only client bind (refused without keys), gitignored secrets

## Parallel Chats & Multi-Server Scaling

Two independent mechanisms make Jack usable as a shared team service:

**1. Every chat is its own background session.** The CLIENT's `ChatBus` keeps one channel per conversation — each with its own generation task, stop event and frame buffer. The browser holds one WebSocket per open chat (LRU-capped), so switching to another chat never closes the first one: it keeps generating in the background. While you view chat B, frames arriving for chat A are not rendered but update A's sidebar status dot (`idle` / `queued` / `generating`). The header pill aggregates everything ("2 gen · 1 queued"), and re-attaching to a chat replays its buffered tail so nothing is lost when you switch back.

**2. One queue per model, one worker per slot.** Every request lands in the bounded FIFO queue of the model it names (`QUEUE_MAX_PENDING = 32` per model group by default). Each `llama-server` exposes N inference slots (`--parallel N`, discovered from `/props`) and the `WorkerPool` runs exactly one worker per slot. Whichever slot frees first takes the next request **of its own model group** — Qwen traffic never delays Gemma and vice versa. A full group gets a 5-second grace to free a slot; if none frees, the client gets a retryable *"Resend request in a min as server is full"* (no penalty — the rate-limit token is refunded). Per-user caps (`max_parallel_slots` in `profiles.json`) count **across the whole fleet**.

**`config/llama_servers.json` is the single source of truth for the fleet.** Every entry's slot count is **discovered from `/props.total_slots`** — `"concurrency"` is optional on ALL entries (local and remote) and, when present, only acts as an upper bound. Local entries (`127.0.0.1`) are spawned by the SERVER; if you omit `concurrency`, it launches with a default slot count, asks `/props` what the server actually reports, and relaunches once to match (so routing capacity always equals real slots). Remote LAN entries are attach-only — the registry probes `/health` + `/props` every 30 s, learns each node's **model, slot count and per-slot context**, and routes by model. Adding a GPU box is one `{name, host, port}` entry; its slot count is discovered, never duplicated. Models are identified by GGUF filename, so keep filenames unique across the fleet.

## Architecture

```
CLIENT #1 ─┐
CLIENT #2 ─┼── WebSocket (TLS, API-key auth) ──▶ SERVER ── per-model FIFO queues (bounded)
CLIENT #n ─┘                                     │        ├── slot 1 ──▶ llama-server "local"  (spawned by SERVER)
                                                 ▼        ├── slot 2 ──▶ llama-server "h200-a" (LAN, attach-only, Qwen)
                                   auth + RBAC            ├── slot 3 ──▶ llama-server "h200-b" (LAN, attach-only, Qwen)
                            (profiles.json: models,        └── slot 4 ──▶ llama-server "h200-c" (LAN, attach-only, Gemma)
                             tools, rate, slots)

Each CLIENT is self-contained: web UI, agentic loop and all tool execution live on the client.
The SERVER never runs tools — it authenticates, applies profiles and relays LLM traffic only.
(One nuance: for transcribe_image the CLIENT runs its own loopback llama-server, and the
SERVER serves that client the OCR files over the same secure link - see below.)
```

- **SERVER** (`code.py`) — headless relay + control plane. Accepts authenticated WebSocket clients, enforces role profiles (which models/tools each user may use), manages the backend registry, request queue and worker pool, and streams model responses back to the right chat. Two provider modes:
  - `coolems_server` → headless relay only (no UI)
  - `llama` → just relay + launches the CLIENT as a subprocess for local UI use
  Which **LLM engine** sits behind `coolems_server` is `config.SERVER_BACKEND`:
  - `"llama"` (llama.cpp) → `config/llama_servers.json`, llama-server on `LLAMA_SERVER_PORT` (5000). The SERVER spawns LOCAL instances and attaches to LAN ones.
  - `"strata"` (2026-11) → `config/strata_servers.json`, Strata's own OpenAI-compatible endpoint on `STRATA_SERVER_PORT` (**must be the port of the entry in `strata_servers.json`** — 8081 for the CLI endpoint started by `ZZZ_STRATA_CLI.bat`, 18500 for the Strata app). The SERVER **never spawns or kills** Strata — it attaches to whatever Strata already runs and authenticates with `STRATA_API_KEY`. Vision is refused on this backend (Strata reports `images:false`); OCR is unaffected — `transcribe_image` runs client-local and needs no SERVER-side OCR instance.
  - `"deepseek"` (2026-11) → `config/deepseek_servers.json`, DeepSeek's hosted OpenAI-compatible API (`DEEPSEEK_BASE_URL`). Attach-only like Strata: no process, no model loading, every request carries a Bearer key. `GET /models` is the health probe AND the model list, so the picker shows exactly what the account serves (`deepseek-flash`, `deepseek-v4-pro`) and switching = picking another id. The request body is transformed to DeepSeek's shape (`thinking{type}` + `reasoning_effort` instead of `chat_template_kwargs`; no `top_k`/`min_p`/`presence_penalty`) and the SSE response back to ours (`delta.reasoning_content` → thinking frames, `usage` → token stats). Vision works only on models whose `/models` entry lists an image input modality; OCR is unaffected — `transcribe_image` runs client-local and needs no SERVER-side OCR instance.
  - `"openai"` (2026-11) → `config/openai_servers.json`, OpenAI's hosted API (`OPENAI_BASE_URL`). Attach-only like DeepSeek: no process, no model loading, every request carries a Bearer key. `GET /models` is the health probe AND the model list, so the picker shows exactly what the account serves (`gpt-4o`, `gpt-5`, `o3`, ...) and switching = picking another id. Per-model context/vision/effort come from a static per-family table (`app/providers/openai/models.py`) since OpenAI's `/models` reports ids only. Reasoning is sent as `reasoning_effort` (o-series top-level, gpt-5 under `text.format`); o-series models reject `temperature`/`top_p`, so the payload drops them there. The SSE response maps back to our frames exactly like DeepSeek (`delta.reasoning_content` → thinking frames, `usage` → token stats). OCR is unaffected — `transcribe_image` runs client-local.
  - `"dynamic"` (2026-11) → all four fleet files merged into ONE registry (`llama_servers.json` + `strata_servers.json` + `deepseek_servers.json` + `openai_servers.json`). The picker lists every model any configured endpoint serves in a single dropdown, and a model whose nodes are all down is shown **grayed/disabled** ("— no node") instead of disappearing — the last-known models are remembered in `config/.backend_models_cache.json` so they survive a restart. Chat routing stays per-backend; the local llama engine remains the disk-scan primary (and the source folder for client-local OCR files).
  `python code.py provider=strata` / `provider=deepseek` / `provider=openai` is shorthand for `SERVER_BACKEND="strata"` / `"deepseek"` / `"openai"` (the CLI arg wins over the config value).
- **CLIENT** (`CLIENT/code_client.py`) — where all intelligence lives. Can be relocated on another machine and configured to connect to server. It hosts the web UI, the ChatBus background sessions, the agentic loop and every tool execution (files, browser via CDP/Playwright, Python exec, OCR, image generation). All LLM requests are routed through the SERVER; direct LLM access from the client is blocked by design. The one exception is **client-local OCR**: `transcribe_image` runs its own llama-server on the client's loopback (see [Client-local OCR](#client-local-ocr-transcribe_image)) — the SERVER only *serves the files*, it never runs the OCR inference.

This split keeps secrets and heavy state on one side, makes the relay trivially auditable, lets any laptop on your LAN drive a machine that owns the GPUs, and scales horizontally by editing one JSON file.

## Client-local OCR (`transcribe_image`)

OCR transcription does **not** run on the SERVER. Every `transcribe_image` call runs a dedicated llama-server (GLM-OCR + mmproj) **on the CLIENT's own machine**, bound to `127.0.0.1:5010` (loopback only, nothing exposed), and shuts it down again after the call. The SERVER's only job is to *provide the files* — over the **same authenticated wss:// link and port** the client already uses for chat, so no new port is ever opened and nothing has to pass a firewall.

**How a `transcribe_image` call works:**

1. **Provisioning (first use only, or after files change).** The client sends one bare `ocr_provision_request` over a fresh authenticated WebSocket. The SERVER — which first checks the client's role has the OCR right (see below) — answers with `ocr_provision_manifest`: the full list of files it holds in its `providers/llama/` folder (`llama-server.exe`, the flat DLLs, the GLM-OCR `.gguf`, the mmproj), each with size + SHA-256.
2. **The client decides per file.** It compares the manifest with its own `CLIENT/providers/llama/` folder (relative path — works on any PC): files the SERVER no longer lists are **deleted**; files already held and hash-verified get an `ocr_file_skip`; missing or different files get an `ocr_file_ready`.
3. **The SERVER pushes, one file at a time.** Only the "ready" files are streamed (`ocr_file_chunk` frames, 2 MiB raw each, base64 in JSON, until `ocr_file_done`). The client writes each to a `.part` file, checks size + SHA-256, then atomically renames it into place.
4. **Per-file ack.** After every file the client replies `ocr_file_ack {ok: true|false}` — on failure the SERVER re-sends that file (max 3 resends), otherwise it moves to the next. The session ends with `ocr_provision_done`.
5. **Local run.** The client launches `CLIENT/providers/llama/llama-server.exe` with the model + mmproj on `127.0.0.1:5010`, waits for `/health` (window sized to the model size at ~4 MiB/s + buffer), POSTs the image to `/v1/chat/completions` (prompt `Text Recognition:`, temperature 0), then terminates the server in a `finally` — never left warm.

The files **stay on the client** in `CLIENT/providers/llama/` (gitignored, machine-local) and are reused forever; a file is only re-verified when its size or mtime changes, so repeat transcriptions start almost immediately. In relay mode the whole session rides the shared brain↔relay socket, tagged with a per-session `session_id` so the client's own chat frames (and other clients') are parked and replayed, never swallowed; authorization is resolved against the relayed client's own key, fail-closed.

**Enabling it** — per role in `config/profiles.json`: a non-empty `ocr_model` (absolute path to the OCR model folder on the SERVER, e.g. `C:\...\providers\llama\models\glm_ocr`) grants that role `transcribe_image`; empty/`null` = refused, fail-closed, on both direct and relay transports. The SERVER serves the files from that folder to the client; the client runs them locally.

## Security Model

| Layer | What it does |
|---|---|
| TLS always on | Relay port 8080 is TLS-only; a self-signed certificate with your LAN IPs as SANs is auto-generated in `config/` on first start if none exists |
| Optional cert pinning | Clients can pin the SERVER's exact SHA-256 certificate fingerprint — trust by fingerprint, no CA infrastructure needed |
| API-key auth | Every WebSocket connection presents its key in the first frame; unknown/inactive keys are rejected with a log entry on the SERVER |
| Role-based access control | `config/profiles.json` decides per user: allowed model folders, allowed tools, Python import restrictions, messages-per-second rate limit, max simultaneous connections — enforced server-side, hot-reloaded |
| Client version hash | The SERVER hashes its own `CLIENT/` folder on every start (one final hash in `CLIENT/client_version.txt`); a connecting CLIENT presents its stamp, and a different one gets `client_update_required` — the UI then offers a one-click update from the SERVER |
| Loopback-only client bind | The CLIENT UI binds to `127.0.0.1` by default; binding `0.0.0.0` is refused at startup unless API keys are configured first |
| Working-root lock | All file tools resolve paths inside one locked folder per machine (per-chat overridable); nothing escapes it |
| Gitignored secrets | Real keys, profiles and server lists live in gitignored files bootstrapped from `.example` templates — a fresh checkout always has the shapes to edit, never real values |
| CORS lockdown | Explicit localhost-only origin list on the CLIENT UI; no wildcards, credentials off |
| SSRF protection | Web search/fetch tools refuse private/internal addresses |
| Builtin tool sandbox | All tool code lives on the CLIENT (`CLIENT/tools/builtin`). Before a tool (or any same-folder dep) is compiled the AST guard checks it against a per-tool policy table; blocked imports/calls are refused before anything runs |
| Rate limiting & connection caps | Per-profile messages-per-second limit and per-key max connections, enforced at the relay |

By default, no data leaves your local network: the relay only talks to the llama servers you list in `config/llama_servers.json`, and those are yours — on this machine or elsewhere on your LAN. (`web_server_relay/index.php` is an optional single-file pure-PHP web relay for internet clients — see its header docs; it is not part of the standard LAN deployment.)

## Who Is This For?

- **Companies that can't send prompts to cloud APIs** — legal, medical, financial and R&D teams whose data must stay on their own infrastructure
- **Teams with existing GPU hardware** — put idle or under-used GPU machines to work as a shared internal AI service; each box you add increases how many people can generate at once
- **Dev teams that want code-writing agents on their own stack** — the agent loop, file tools and Python execution run against your models, not a third-party API
- **Organizations needing per-employee access control** — every connection is authenticated, every user gets exactly the models and tools their role allows, with rate limits and connection caps enforced server-side

The reference hardware for Jack is the **base line: 64 GB RAM with an NVIDIA GeForce RTX 5090 (32 GB VRAM)** GPU. The installer's default model recommendations and context-window sizing are tuned to this machine; weaker GPUs still work — `ZZZ_initial_init.bat` detects your card and picks a Qwen3.8-27B quant that fits its actual VRAM, and any laptop can run the CLIENT (even without GPU). Choosing to not load vision module will give enough space to work with up to 200K context window on 32GB VRAM.

## Repository layout

```
├── code.py                 # SERVER entry point (auth + queue + relay)
├── ZZZ_SERVER.bat          # Windows launcher: auto-creates venv, installs deps, starts SERVER
├── requirements.txt        # All Python dependencies (server + client)
├── config/                 # SERVER configuration (+ .example templates, bootstrapped at startup)
│   ├── .api_keys.json      #    ← your API keys  (gitignored; seeded from .api_keys.example.json)
│   ├── profiles.json       #    ← role profiles  (gitignored; seeded from profiles.example.json)
│   ├── llama_servers.json  #    ← llama backends: local + LAN instances (gitignored; seeded from .example)
│   ├── strata_servers.json #    ← Strata endpoints, used when SERVER_BACKEND="strata" (gitignored; seeded from .example)
│   ├── deepseek_servers.json #  ← DeepSeek endpoints + Bearer key, used when SERVER_BACKEND="deepseek" (gitignored; seeded from .example)
│   └── openai_servers.json   #  ← OpenAI endpoints + Bearer key, used when SERVER_BACKEND="openai" (gitignored; seeded from .example)
├── app/                    # Shared server-side modules
│   ├── providers/          #     llama backend registry, queue integration, auth gateway plumbing
│   │   ├── llama/          #     llama.cpp backend (spawn local + attach LAN)
│   │   ├── strata/         #     Strata backend (2026-11): attach-only, OpenAI-compatible endpoint
│   │   ├── deepseek/       #     DeepSeek backend (2026-11): hosted API, request/response transform
│   │   └── openai/         #     OpenAI backend (2026-11): hosted API, request/response transform
│   ├── server_queue/       #     per-model queues + WorkerPool (one worker per slot)
│   └── auth_gateway/       #     key/profile validation and enforcement
├── CLIENT/
│   ├── code_client.py      # CLIENT entry point (UI + agent + tools)
│   ├── index.html          # Web UI
│   ├── app/chat_bus/       # Per-chat background sessions (parallel generation)
│   ├── providers/llama/    # ← CLIENT-local OCR runtime (gitignored; machine-local) - pushed by the
│   │                       #   SERVER on first transcribe_image use: llama-server.exe, DLLs, GLM-OCR
│   │                       #   model + mmproj; runs on 127.0.0.1:5010, started/stopped per call
│   └── config/             # Per-machine client settings (gitignored; seeded from .example files)
│       ├── .api_client_keys.json  # ← bookkeeping ONLY (email + date) - the real key is never stored here
│       └── settings.json          # ← which SERVER address(es) to connect to
├── utils/                  # Helper scripts (zzz_init.py, gen_ui_certs.py) + ScreenShot.png
    ├── providers/              # One folder per local inference runtime (not in git)
    │   └── llama/              #   llama.cpp binaries + models/ (spawned by the SERVER)
├── web_server_relay/       # Optional single-file pure-PHP internet relay (index.php; not part of the standard LAN deployment)
└── tests/                  # THE test suite (pytest): run_tests() / python -m pytest tests
    └── tool_tests/         #   CLIENT tree suite (app / logic / tools), CLIENT import root
```

---

## Installation & Setup Guide

Follow the steps **in order**. After step 6 you have a fully working UI ↔ CLIENT ↔ SERVER ↔ local LLM chain.

> ### TL;DR — quick start (Windows, ~5 minutes)
>
> The whole guide below is detail. For a fresh clone on Windows you only need:
>
> 1. **Download the repo** and double-click **`ZZZ_initial_init.bat`** at the root — it sets everything up in one go (checks Python, picks & downloads a model that fits your GPU, installs llama.cpp, generates the API key into both configs). At the end it prints your **EMAIL + API KEY** right inside its "Next steps" list — keep this window open until you have pasted them into the UI (step 5 below).
> 2. Double-click **`ZZZ_SERVER.bat`** at the root — **leave it running**.
> 3. In the `CLIENT/` folder, double-click **`ZZZ_CLIENT.bat`** — leave it running too.
> 4. Open a browser and go to **https://127.0.0.1:8000/** (the "Not secure" warning is expected — self-signed local certificate).
> 5. In the UI: **gear icon → Settings → Authentication** → paste the EMAIL + API KEY printed at the end of the `ZZZ_initial_init.bat` output and click **Connect**. The page refreshes itself — when the model list appears, start chatting.
> 6. *(Optional)* Point Jack at any repo you like: in the header there is a **Working Folder** — click it and type/paste any directory path to change the working root for all file operations. It starts out as the folder where the code was launched; you can change it at any time from the UI. All tools are restricred to operate only inside working root.

### Fastest path: `ZZZ_initial_init.bat` (recommended for a fresh clone)

On Windows, just **double-click `ZZZ_initial_init.bat`** at the repo root. It checks that you have
Python 3.12+ (and tells you where to get it if not), then runs `utils/zzz_init.py`, which in one go:

- detects your NVIDIA GPU and recommends a Qwen3.8-27B quant that fits its VRAM (you can override);
- downloads the model from HuggingFace (resumable, size-verified) into `providers/llama/models/<quant>/`;
- the model files ship with the **MTP** head baked in, so MTP speculative decoding (>2x speedup)
  auto-enables at server start (detected from the GGUF header - no extra file or rename needed);
- optionally downloads the GLM-OCR model (the SERVER's source folder for client-local `transcribe_image` — see [Client-local OCR](#client-local-ocr-transcribe_image));
- installs the pinned llama.cpp build **b10441** (or waits while you drop a newer one in by hand);
- generates an API key and writes it into **both** the SERVER and CLIENT config files, rewires all
  profile model/OCR paths to this machine, pre-seeds the startup model, and sets the context window
  to a value your GPU can hold;
- seeds `CLIENT/client_config/settings.json` with `localhost:8080` plus **this machine's LAN IP** — so the
  whole `CLIENT/` folder is portable: copy it to any other PC on the network, run
  `ZZZ_CLIENT.bat` there and it finds this SERVER automatically (no address editing).

Then run `ZZZ_SERVER.bat` (and `CLIENT\ZZZ_CLIENT.bat`) - first runs self-create their venvs. The
manual steps below describe what that script does, for reference / non-Windows machines.


### Step 1 — Install prerequisites & get the model binaries

1. Clone the repo and install Python 3.12+ (the launchers create their venv from `py -3.12`).
2. Get the `providers/llama` binaries — follow **`providers/llama/download llama_server files.md`** (~1.3 GB of llama.cpp Windows CUDA release; not shipped in git).
3. Put your model weights into **one folder per model** under `providers/llama/models/`, e.g.:

   ```
   providers/llama/models/qwen38-27b-q6_k/Dirk-Qwen3.8-27B-UD-Q6_K.gguf
   ```

   The *folder* is the model identity — profiles in step 3 reference these folders by absolute path. (Optional: a separate OCR model folder, e.g. `providers/llama/models/glm_ocr/`, is what the SERVER pushes to clients that have the `ocr_model` right — see [Client-local OCR](#client-local-ocr-transcribe_image).)

   **Any GGUF works.** Drop any `.gguf` file under `providers/llama/models/` (flat or one subfolder deep), add its filename to a profile's `allowed_models`, and start a node with it (the brain's local node or a `ZZZ_LLAMA_NODE.bat` machine). **No model switching**: the model is chosen when the node starts, and requests are routed to the node that serves it.

### Step 2 — Create your API keys (SERVER side)

Open **`config/.api_keys.json`** in the repo root. On first start it is created automatically from the shipped `.api_keys.example.json` template, so a fresh checkout always has the file to edit. It contains one placeholder entry:

```json
[
  {
    "key": "PASTE_YOUR_API_KEY_HERE",
    "email": "your-email@example.com",
    "role": "admin",
    "date_acquired": null,
    "is_active": true,
    "max_connections": 10,
    "last_used": null
  }
]
```

Replace the placeholder with your real entry:

| Field | What to put |
|---|---|
| `key` | Any unique string. Generate one with: `python -c "import secrets; print(secrets.token_hex(32))"` (64 hex chars) |
| `email` | The e-mail you'll use in the HTML UI (step 6) — it is recorded with your key and returned by the SERVER at handshake, so keep both identical |
| `role` | The profile name this user gets — must exist in `config/profiles.json` (step 3). No matching profile = connection rejected |
| `is_active` | `true` to allow login; set `false` to disable a key without deleting it |

Add more entries to the array for more users. The file is **gitignored** — never commit real keys.

### Step 3 — Make profiles (SERVER side)

Profiles live in **`config/profiles.json`**: one JSON object per role name. The `role` field of every key in `.api_keys.json` picks its profile; the SERVER enforces everything from it (models, tools, rate limits). A fresh checkout is seeded with two examples — `admin` and `user`:

```json
{
  "coder": {
    "description": "Coding specialist - code tools and file operations only",
    "allowed_models": [
      "Dirk-Qwen3.8-27B-UD-Q6_K.gguf",
      "gemma-3-27b-Q6_K.gguf"
    ],
    "max_parallel_slots": 2,
    "ocr_model": "C:\\models\\glm_ocr",
    "allowed_tools": [
      "read_file", "write_file", "list_files", "delete_file", "rename_file",
      "move_file", "python_exec", "git_clone", "web_search", "fetch_url"
    ],
    "python_exec_blocked_libs": "blocked_libs_set01.json",
    "max_rate_limit": 90,
    "max_connections": 2
  }
}
```


| Field | Meaning |
|---|---|
| `description` | Free text — shown to humans only |
| `allowed_models` | List of **GGUF filenames** this role may use, or `null` = all models. Names must match what llama reports (`/props.model_path` basename) and what a node actually serves. There are no folders any more — one list, exact case-insensitive filename matching |
| `max_parallel_slots` | **REQUIRED** int ≥ 1. How many generations this user may run **at once across the whole fleet**. Missing/invalid = authentication for that role is denied (no fallback); hot reload picks up a fix |
| `ocr_model` | Absolute path to an OCR model folder **on the SERVER** — enables `transcribe_image` for this role: the SERVER serves that folder's files to the client, which runs the OCR locally (see [Client-local OCR](#client-local-ocr-transcribe_image)). `null`/empty = refused, fail-closed |
| `allowed_tools` | **REQUIRED** explicit list of tool names (e.g. `["read_file", ...]`; `[]` = no tools). Only the listed tools exist for that profile; a profile without a valid list is denied authentication |
| `python_exec_blocked_libs` | Name of a blocked-libs set file inside `config/`: `blocked_libs_admin.json` (empty = no restrictions) or `blocked_libs_set01.json` (restricted imports). The SERVER ships the right set to each CLIENT automatically |
| `max_rate_limit` | Messages per second for this profile |
| `max_connections` | Simultaneous WebSocket connections allowed per key of this role |

**To create a new profile:** add a new object with its own name (e.g. `"coder"` above), then give people access by adding `.api_keys.json` entries with `"role": "coder"`.

> ⏱️ **No restart needed.** The SERVER re-reads both `config/.api_keys.json` and `config/profiles.json` automatically — changes apply within ~60 seconds (or immediately after the file's modification time changes). Only a *new* model folder may need a fresh UI page load to appear in the model selector.

### Step 4 — Start the SERVER (relay only)


**Windows:** double-click **`ZZZ_SERVER.bat`** from the repo root (or run it from a terminal):

```bat
ZZZ_SERVER.bat                         # headless relay → listens for clients on port 8080 (TLS)
```

The launcher auto-creates `venv/`, installs `requirements.txt` and starts `code.py`. The SERVER then:

1. Bootstraps any missing config files from their `.example` templates (step 2/3 files, if you deleted them).
2. Starts or attaches every llama backend in `config/llama_servers.json` — local instances (`127.0.0.1`) are spawned with their configured `--parallel` slots on port **5000** by default; remote LAN entries are attach-only and probed via `/health` + `/props` (model, slots, per-slot context). A **fleet table** logs every node's model, slots, context, build and state. (The SERVER no longer runs an OCR instance — `transcribe_image` runs client-local, see [Client-local OCR](#client-local-ocr-transcribe_image).)
3. Listens for clients on the WebSocket relay port — default **8080**, TLS always on; a self-signed certificate is auto-generated in `config/` on first start if none exists.

| Port | What | Notes |
|---|---|---|
| 8080 | WebSocket relay, TLS on | the address clients connect to (`IP:8080`) |
| 5000 | llama-server (local, SERVER machine) | internal, auto-managed by the SERVER; remote backends use whatever ports you configured for them |
| 5010 | OCR llama-server (**CLIENT machine**, loopback only) | internal, auto-managed by the CLIENT per `transcribe_image` call — started on demand, stopped after use |

**Manual (any OS):**

```bash
python -m venv venv && source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python code.py                                         # headless relay (default provider=coolems_server)
```

> The SERVER keeps running until you stop it (Ctrl+C or close the console). Leave that window open — step 5 runs in its own terminal.

### Step 5 — Start the CLIENT and open the browser UI

The CLIENT is where all intelligence lives: web UI, ChatBus background sessions, agentic loop and tools. It serves an HTML page on **https://127.0.0.1:8000/** (TLS, loopback-only — plain HTTP only if no certificates are present at all) and connects to the SERVER from step 4 over WebSocket (UI → CLIENT → SERVER → LLM).

**Windows:** open a *second* console at the repo root and run **`CLIENT\ZZZ_CLIENT.bat`** (or just double-click that file in Explorer):

```bat
cd CLIENT
ZZZ_CLIENT.bat                         # auto-creates CLIENT/venv, installs deps + Chromium, frees port 8000, starts code_client.py
```

**Manual (any OS):**

```bash
cd CLIENT
python -m venv venv && source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium                            # for browser tools
python code_client.py --port 8000                      # serves the HTML UI on https://127.0.0.1:8000/ when certs exist, else HTTP (loopback-only)
```

Then **open a browser** and go to **https://127.0.0.1:8000/** — this connects your browser to the CLIENT's HTML server on port 8000; from that page every request flows through the SERVER relay you started in step 4.

> 🔒 **Browser says "Not secure"? That is expected and safe.** The UI speaks HTTPS with a self-signed certificate, so browsers flag it as untrusted — nothing to worry about: the address is `127.0.0.1` only (loopback) and no data ever leaves your machine. To get the proper padlock instead of the warning, install the local CA once: run `python utils/gen_ui_certs.py CLIENT/certs` (creates `ca.crt`, `server.crt`, `server.key`) and import `CLIENT/certs/ca.crt` into your browser or OS trust store — step-by-step instructions in [`certs/_readme_how_to_install_cerificates.txt`](./certs/_readme_how_to_install_cerificates.txt). (`ZZZ_initial_init.bat` does all of this automatically on a fresh clone.)

| Port | What | Notes |
|---|---|---|
| 8000 | CLIENT web UI (HTTP/HTTPS) | loopback-only unless `COOLEMS_CLIENT_HOST=0.0.0.0` **and** keys are configured — otherwise startup refuses |

> 💡 **One-command shortcut:** on the same machine, `ZZZ_SERVER.bat provider=llama` (or `python code.py provider=llama`) starts the relay *and* auto-launches this CLIENT subprocess for you — handy for quick local use. The separate flow above is what you do when running a client on another machine or managing it yourself.

### Step 6 — Set the e-mail and API key in the HTML UI

This is what makes the UI actually work with your CLIENT process and SERVER. Do it **once per browser**.

1. Open **https://127.0.0.1:8000/** (plain `http://` only in the certificate-less standalone mode — see the note in step 5).
2. Click the **gear icon** (top right) → **Settings** → **Authentication** tab.
3. On a fresh machine you're in **SETUP MODE**: everything is hidden except the *API Key* field and the **Set API Key** button — by design, nothing else works until a key exists. The CLIENT starts its UI **immediately** (no waiting for the SERVER) and Settings shows live boot status: *Waiting for your API key...* while you're still in setup mode, then "Connecting to SERVER... (attempt N, ~Xs budget left)" once the key is set — no restart needed.
4. Paste the API key you created in step 2 into **API Key** and click **Set API Key**. This:
   - stores the key in your browser (localStorage) — it is NEVER written to disk on this machine, and
   - records `{email, date_acquired}` in `CLIENT/client_config/.api_client_keys.json` via `POST /api/auth/set-key` (bookkeeping only).

   The real key exists in three places: your browser UI (localStorage), the CLIENT config file `CLIENT/client_config/.api_client_keys.json` (plaintext single row — written by this dialog and by the init script; no registry writes, works on Windows/macOS/Linux) and the SERVER's `config/.api_keys.json`. Headless CLIENT startup (before any browser is open) authenticates with the key from that config file. An optional `COOLEMS_CLIENT_API_KEY` environment variable acts as a fallback for headless/CI use — the config file takes precedence over it.

   The rest of the Settings UI unlocks immediately — no restart needed.
5. In **Email Address**, enter the e-mail from step 2 — use the same one you recorded next to your key in `config/.api_keys.json`, since that's how the SERVER identifies you (it returns the registered e-mail on a successful handshake). The e-mail is mandatory for every request; without it nothing works. (What actually gates access is the API key — but keep both consistent so logs and status match.)
6. Click **Connect**. A green **"Connected successfully."** means the full chain validated: UI → CLIENT → SERVER WebSocket auth → profile applied. The connection status dot in the header switches from *Disconnected* to connected, and the model selector now lists exactly the models your profile allows.

> 🔁 Where things are stored: the real key lives in your browser localStorage (`coolems_api_key`), in `CLIENT/client_config/.api_client_keys.json` (exactly **ONE** row `{email, date_acquired, key}` at a time — every re-set replaces all previous rows, single-key contract; plaintext by design since 2026-10-08, no registry writes) and on the SERVER (`config/.api_keys.json`). The optional `COOLEMS_CLIENT_API_KEY` env var is only a fallback (the config file wins). A second machine or a second browser repeats step 6 with its own copy of the key. **Clear Key** in Settings removes the local key and drops you back into setup mode.

### Step 7 — Connect a remote CLIENT (optional): server on a powerful workstation, client on any laptop

**The entire `CLIENT/` folder is self-contained — no installation step.** You can copy it to any other machine on your LAN and run it there as-is. The typical setup: SERVER + providers/llama on a **powerful GPU workstation**, CLIENT on **any laptop**. The laptop needs no GPU, no VRAM and no model files — every LLM request flows through the relay to the workstation's local model; the laptop only runs the UI, the agent loop and the tools.

1. On the **workstation** (SERVER side): start headless with `ZZZ_SERVER.bat` and allow **TCP port 8080** in its firewall.
2. On the **laptop**: copy the entire `CLIENT/` folder from the repo (USB stick, network share, or just clone the whole repo — either works). Before copying you may delete `venv/`, `logs/` and optionally `chat_history.db` — the launcher recreates a fresh local venv on first run and re-creates everything else it needs. Then run **`CLIENT\ZZZ_CLIENT.bat`**: it auto-creates `CLIENT/venv`, installs deps + Chromium, frees port 8000 and starts `code_client.py`.
3. **No address setup needed.** `ZZZ_initial_init.bat` already seeded `CLIENT/client_config/settings.json` with `localhost:8080` plus the workstation's LAN IP — on this PC the client connects to localhost, on any other LAN PC it fails over to that IP automatically (both PCs just need to be on the same network). If you ever change servers manually, edit `server_addresses` in `CLIENT/client_config/settings.json` (ordered failover list, index 0 tried first) or use **Settings → Server Address** in the UI — a changed address needs a CLIENT restart.
4. Point the working root at a local folder: every workspace (chat) has its OWN working folder, stored per-workspace in `CLIENT/chat_history.db` (`conversations.working_root`) — set it via the **folder chip in the UI header** while that workspace is open. A workspace created from another one (sidebar → **Create workspace**) inherits the parent's folder, so a branch starts in the same tree; you can still re-point any workspace at any time. A workspace without its own folder yet falls back to the project root (all file tools are locked into the active workspace's folder).
5. Set API key + e-mail as in step 6 → **Connect**. The laptop now drives Jack on the workstation: models listed are exactly what your profile allows, and all heavy lifting happens where the GPU is.

### Step 8 — Scale out: add GPU nodes (optional, admin path)

The SERVER routes each request to a node that serves the requested model. A node is any machine running `llama-server`; the SERVER never starts/stops remote nodes. The node launcher lives in **`utils/start_llama_node/`** (`ZZZ_LLAMA_NODE.bat` + `llama_node.py`) — it is the admin path for configuring and starting ANY node you like. Regular users don't touch it: init writes default local-node settings to `config/llama_node.json`, and `ZZZ_SERVER.bat` auto-starts that node when nothing is running on its port (see below).

2. Double-click **`utils\start_llama_node\ZZZ_LLAMA_NODE.bat`** → **2) Configure this machine**. The wizard asks for node name, port, **concurrency (`--parallel` slots)**, context per slot and model (plus whether the SERVER may auto-start it), then writes `config/llama_node.json`:
   - `default` — 1 slot, full context (same as the brain's local node)
   - `h200` — 2 slots, full context per slot
   - `5090` — 1 slot, 64k context
3. **1) Start** (or run `utils\start_llama_node\ZZZ_LLAMA_NODE.bat start`). The launcher spawns `llama-server` detached, waits for the model, verifies `/props`, prints the exact entry to add, and exits. llama keeps running. `start` is idempotent, so schedule it every 5 minutes at logon as a free watchdog (`utils\start_llama_node\ZZZ_LLAMA_NODE.bat start`).
4. **On the SERVER**, add the printed entry to **`config/llama_servers.json`**:

   ```json
   [
     { "name": "local",   "host": "127.0.0.1",    "port": 5000 },
     { "name": "h200-a",  "host": "192.168.1.60", "port": 5000 },
     { "name": "h200-b",  "host": "192.168.1.61", "port": 5000 }
   ]
   ```

   No entry needs `concurrency` — the SERVER reads each node's slot count, model and per-slot context from `/props` every 30 s (local instances are relaunched once at boot to match what they report). Set `"concurrency": N` only to CAP a node below its reported slots. Restart the SERVER.
5. **Firewall:** allow the node's port (5000) inbound from the SERVER.

Notes:
- **Models are routed by GGUF filename.** Three Qwen nodes and two Gemma nodes simply appear as two groups; requests go to the group they name. Keep filenames unique across the fleet.
- Nodes must run a llama.cpp build that exposes **`/props`** (the repo ships b10441; `/props` is how the brain learns the model, slot count and per-slot context). A node without `/props` is never routed to.
- A node's concurrency is a **launch flag** (`--parallel`). Change it in the node wizard and restart that node (model reload); the SERVER picks the new count up within 30 s. Context per slot is also per node.
- **No model switching.** Nodes keep the model they started with; the CLIENT's model picker routes to a serving node or reports *"No llama node is serving X"*. The SERVER never reloads a node during serving.
- **Local auto-start (regular users).** Init writes default settings for this machine's local node into `config/llama_node.json` (`127.0.0.1:<LLAMA_SERVER_PORT>`, the model init downloaded, slots by GPU tier — 2 on ≥28 GB VRAM else 1 — and ctx/slot = your tier's context). At boot, for every LOCAL entry in `config/llama_servers.json` whose port matches that file: a healthy matching node is **attached**, otherwise the SERVER **spawns** it detached with those settings. Set `"auto_start": false` in `llama_node.json` to make the SERVER probe-only (you start the node by hand). No `llama_node.json` at all → the legacy default spawn, exactly as before.
- A full model group waits up to 5 s for a slot; then the client gets a retryable *"Resend request in a min as server is full"* (the rate-limit token is refunded).
- **Firewall:** restrict the node's port to the SERVER's IP. `llama-server` itself has **no authentication** — the SERVER's API keys protect clients, not the raw node port.
- If the brain's own model lives outside `providers/llama/models`, the scanner also includes the folder recorded in `.last_model_loaded.json`; otherwise add the folder to `LLAMA_MODEL_DIRS` in `config/config.py`.
- Invalid entries in `llama_servers.json` (missing host, bad port, duplicate `host:port`) are skipped/deduped with a logged warning.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Banner *"No API key set yet - open Settings and set your API key"* | You're in setup mode — the UI starts immediately anyway; Settings shows live boot status. Do step 6 first; nothing else is reachable until then (by design) |
| SERVER log shows *sent empty API key -- rejecting* on every client retry | The CLIENT has no key yet (fresh machine, no key in `CLIENT/client_config/.api_client_keys.json`): open the CLIENT UI → Settings and set the key. The next bootstrap attempt authenticates automatically; the SERVER rejection is correct behavior |
| Connect says *Your data can't be validated* / 401 | The key isn't found or inactive on the SERVER: check `config/.api_keys.json` for an exact match and `"is_active": true`; check `logs/coolems.log` on the SERVER for the rejection reason |
| *"Authentication failed or no valid profile"* | The key's `role` has no matching entry in `config/profiles.json` — add the profile (step 3) or fix the role name; both files hot-reload, just retry Connect |
| Model selector empty / model missing | Non-admin profiles must list the model **filename** in `allowed_models` (and the SERVER must see the file under `providers/llama/models/`, `LLAMA_MODEL_DIRS`, or the persisted model folder). A model served only by a remote node appears once that node is healthy. |
| CLIENT can't reach SERVER at all | Wrong address or firewall: verify the Server Address field (shows *Active* vs *Saved*), confirm port 8080 is open, and remember a changed address needs a CLIENT restart. `CLIENT/client_config/settings.json` is authoritative |
| A remote backend shows DOWN in the fleet table | The llama-server on that machine isn't running or its firewall blocks the probe: run `utils\start_llama_node\ZZZ_LLAMA_NODE.bat status` there. The SERVER only attaches, never starts remote nodes (it auto-starts ONLY local nodes matching `config/llama_node.json`) |
| Chat sits at *queued* for a long time | All slots of **that model group** are busy. It starts when one frees (FIFO); add a node for that model or raise its `concurrency` (step 8) |
| *"Resend request in a min as server is full"* | That model group's backlog (32) is full. Wait a minute and resend — nothing is penalized |
| *"No llama node is serving X"* | No configured node runs that model (or all its nodes are offline). Check the fleet table / `profiles.json` `allowed_models`, start the node, or pick another model |
| *"Refusing to bind 0.0.0.0 with no API keys configured"* | You set `COOLEMS_CLIENT_HOST=0.0.0.0` before any key exists — do step 6 first, or unset the variable (loopback default) |
| First start is slow / UI says *Loading models...* | The SERVER waits for llama-server to load the model into VRAM; the CLIENT keeps retrying for up to 30 min by default (`BOOTSTRAP_MAX_WAIT_SEC`). Watch `logs/coolems.log` |

---

## Configuration (summary)

- **SERVER** config lives in `config/` — real values (API keys, profiles, backend list, per-machine state) are **gitignored**; only `.example` templates are tracked and used to bootstrap first runs. See steps 2–3 above for the exact file shapes.
  - **`SERVER_BACKEND`** (in `config/config.py`) — `"llama"` | `"strata"` | `"deepseek"` | `"openai"` | `"dynamic"`: the inference engine behind `coolems_server`. `"dynamic"` merges all four fleet files into one picker; a model with no healthy node is grayed out. Default `"deepseek"`.
  - **`llama_servers.json`** — the llama fleet: one entry per llama-server instance: `name`, `host`, `port`, plus OPTIONAL `concurrency` (upper bound only). LOCAL (`127.0.0.1`) entries are spawned by the SERVER; remote hosts are attach-only, probed every 30 s via `/health` + `/props`. Slot counts for ALL entries are discovered from `/props.total_slots`, never configured.
  - **`strata_servers.json`** — the Strata fleet (used only when `SERVER_BACKEND="strata"`): one entry per endpoint: `name`, `host`, `port`, optional `api_key`, optional `concurrency` (upper bound on parallel sessions — real capacity comes from `/props.total_slots`), optional `ctx_per_slot` (fallback only; the `/props` n_ctx wins). ALWAYS attach-only — Jack never starts, restarts or kills Strata; it reads `/health` + `/props` for the model, slot count and per-slot context. A Strata endpoint answers for its model under alias ids (`/props.model_alias`, `/v1/models`); every one of those ids routes to the same slot group. Missing file is seeded from `strata_servers.example.json` at startup. To run 2+ chats at once: give Strata itself 2 request slots (Expert settings → "Concurrent requests", or `strata serve --parallel 2`) and set the role's `max_parallel_slots` / `max_connections` to ≥ 2 in `profiles.json`. Both caps must cover the real workload: `max_parallel_slots` is how many generations that role may run at once **across the whole fleet** (10 workspaces with cap 4 = exactly 4 generate and the rest wait, which looks identical to a 4-slot server), and `max_connections` is **sockets** - one per open workspace plus the client's constant control channel (32 workspaces = 33 sockets, so keep the connection cap above your workspace count). Raise both before a many-session run, and keep `--parallel` equal to `max_parallel_slots`: the shipped Gemma fleet is 16 slots at `-c 524288` (32768 per slot, 4x the 8192 agentic floor), otherwise per-slot context drops under that floor and tool requests are refused.
  - **`deepseek_servers.json`** — the DeepSeek fleet (used only when `SERVER_BACKEND="deepseek"`): one entry per endpoint: `name`, `base_url` (default `https://api.deepseek.com`), `api_key` (the Bearer key — this file is gitignored, never commit it), optional `concurrency` (fan-out cap per model, default 1), optional `ctx_per_slot` (fallback only; the model's `context_window` from `/models` wins), optional `thinking` block to pin effort levels. ALWAYS attach-only — Jack never loads a DeepSeek model; `GET /models` answers health AND the model list, and each served model id becomes its own queue group with its own workers, so switching models is picking another id in the UI. Thinking: `none` → `thinking:{type:"disabled"}`, `low`/`medium`/`high` → `reasoning_effort` `low`/`high`/`max` (DeepSeek's own levels). Missing file is seeded from `deepseek_servers.example.json` at startup.
  - **`openai_servers.json`** — the OpenAI fleet (used only when `SERVER_BACKEND="openai"`): one entry per endpoint: `name`, `base_url` (default `https://api.openai.com/v1`), `api_key` (the Bearer key — this file is gitignored, never commit it), optional `concurrency` (fan-out cap per model, default 1), optional `ctx_per_slot` (fallback only; the static per-family metadata wins), optional `thinking` block to pin effort levels. ALWAYS attach-only — Jack never loads an OpenAI model; `GET /models` answers health AND the model list, and each served model id becomes its own queue group with its own workers, so switching models is picking another id in the UI. Thinking: `low`/`medium`/`high` → `reasoning_effort` (o-series top-level, gpt-5 under `text.format`); non-reasoning models (gpt-4o, gpt-4.1) get no reasoning key. Missing file is seeded from `openai_servers.example.json` at startup.
  - **`llama_node.json`** — per GPU machine. Init writes the local-node defaults (auto-start); the admin wizard (`utils\start_llama_node`) overwrites it: `name`, `model`, `bind`, `port`, `concurrency` (`--parallel`), `ctx_per_slot`, `threads`, `gpu_layers`, `extra_args`. The node launcher uses it; the SERVER never reads it.
  - **`profiles.json`** — per role: `allowed_models` (GGUF **filenames**; with `SERVER_BACKEND="deepseek"`/`"openai"` the hosted ids from `GET /models`, e.g. `deepseek-flash`, `gpt-4o`, `o3`; `null` = all), **required** `max_parallel_slots` (parallel generations across the whole fleet; missing/invalid = authentication denied), `max_connections`, `max_rate_limit`, tools.
  - **`config.py`** — queue limits: `QUEUE_MAX_PENDING` (32 **per model group**), `QUEUE_FULL_GRACE_SEC` (5 s), `QUEUE_FULL_RETRY_AFTER_SEC` (60 s), `QUEUE_MODEL_WAIT_SEC` (120 s, model configured but all nodes down), `LLAMA_MAX_CONCURRENCY` (32 - a sanity ceiling only; the endpoint's own `/props` slot count is what routes).
  - **A context window longer than the model was trained on** is served by llama.cpp, but only with rope scaling, or the model answers from positions it never saw. `LLAMA_SERVER_ROPE_TRAINED_CTX` (262144 for the shipped Gemma-4-12B GGUF) is that limit; past it `rope_args()` in `app/providers/llama/command_builder.py` adds `--rope-scaling yarn --rope-scale ctx/trained --yarn-orig-ctx trained` to every launch command it builds, and the Gemma bat derives the same factor itself from its own `CTX`/`TRAINED` pair (so `CTX=1048576` → factor 4). VRAM is the second wall and it is cheap here: only 8 of the 48 layers keep a full cache (the other 40 hold a 1024-token sliding window), so the cache costs ~11.5 KiB per extra token — 1M is ~11.5 GiB of KV beside the 9.8 GB of weights, ~24.3 GiB of the 32 GiB card (~7.5 GiB spare), and 32768 tokens per slot at 32 slots. What a bigger window does NOT buy is reasoning: those 40 local layers never see past 1024 tokens, so only the 8 global ones can connect distant text — expect retrieval depth, not 1M of thinking, and expect per-token speed to fall at a filled window (every generated token re-reads the whole global-layer cache).
- **CLIENT** config lives in `CLIENT/client_config/` — same pattern: gitignored data files bootstrapped from `.example` templates (`.api_client_keys.json`, `settings.json`). Working roots are per-workspace values in the CLIENT database (`conversations.working_root`) — each workspace is locked into its own folder, with the project root as fallback; change one live via the folder chip in the UI header.
- Bind the CLIENT UI beyond loopback only with `COOLEMS_CLIENT_HOST=0.0.0.0` **and** API keys configured — otherwise startup refuses.

## License

This project is **source-available, not open source**.

| Use | Terms |
|---|---|
| Individual / personal use (download, run, modify, private personal projects) | **Free**, no fee, see [LICENSE](./LICENSE) |
| Company / commercial use (any legal entity, products, services for third parties) | **Requires a written license from Coolems KG** |

Full text: [`LICENSE`](./LICENSE). For company licenses, contact **Coolems KG**.
