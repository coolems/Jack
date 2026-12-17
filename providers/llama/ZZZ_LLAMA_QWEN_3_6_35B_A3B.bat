@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - Qwen3.6-35B-A3B-UD-Q4_K_XL - 64K ctx - port 8081

rem ===========================================================================
rem  ZZZ_LLAMA_QWEN_3_6_35B_A3B.bat
rem
rem  Starts ONE llama-server: Qwen3.6-35B-A3B, Unsloth dynamic quant UD-Q4_K_XL
rem  (Apache-2.0), 64K context, q8_0 KV cache, flash-attn, port 8081.
rem
rem  Engine:  llama-server.exe + DLLs in THIS folder (kept current by update.bat).
rem  Weights: D:\AI\ZZ_models\Romanian_language_teacher\Qwen3.6-35B-A3B\
rem           Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf (22.85 GB, single file).
rem
rem  PORT 8081 is SHARED with ZZZ_LLAMA_EUROLLM_9B.bat,
rem  ZZZ_LLAMA_GEMMA_4_12B.bat and ZZZ_LLAMA_GEMMA_4_E2B.bat - they are
rem  alternatives, not neighbours: start one of them. The port preflight below
rem  refuses to start when 8081 is already taken, so they can never fight over
rem  the slot. Jack reaches whatever runs there through
rem  config/strata_servers.json (127.0.0.1:8081), so swapping the model needs no
rem  config change.
rem
rem  WHY THIS MODEL - it is the only file on this box that is both big and fast.
rem  It is a sparse mixture-of-experts: 35B parameters in total, but only 8 of
rem  the 256 experts fire per token (qwen35moe.expert_used_count = 8,
rem  expert_feed_forward_length = 512), so roughly 3B parameters are read per
rem  step. Generation cost follows the WEIGHTS READ PER TOKEN, not the parameter
rem  count, which is why a 22.85 GB file streams at 166-186 tok/s while the
rem  dense 12B Q6_K (9.79 GB) does 78-92 tok/s. Measured on this box, same
rem  prompt, all layers in VRAM:
rem      Qwen3.6-35B-A3B Q4_K_XL  ctx 16384   182-196 tok/s   load 77 s cold
rem      Qwen3.6-35B-A3B Q4_K_XL  ctx 65536   166-186 tok/s   load 18.8 s
rem      Gemma-4-12B Q6_K         ctx 16384    90-92  tok/s
rem      Gemma-4-12B Q6_K         ctx 131072   78.1   tok/s
rem  Romanian quality of this file matched the 12B sibling on the three tests
rem  used to pick it: a story, a grammar correction, a plain-language
rem  explanation. It is NOT a 4B-class toy: the 3.36 GB E2B was retired for
rem  visibly worse Romanian prose.
rem
rem  structure - 41 blocks, and NOT every block is a full-attention layer:
rem  qwen35moe.full_attention_interval = 4 means blocks 4, 8, 12, ... 40 (0-based
rem  3, 7, 11, ... 39, i.e. 10 blocks) carry real KV attention, the other 31 are
rem  SSM / linear-attention blocks with a constant-size state
rem  (ssm.conv_kernel 4, ssm.state_size 128, ssm.group_count 16,
rem  ssm.inner_size 4096). That is the second reason it is cheap at long context:
rem  only 10 of 41 blocks grow with the token count.
rem
rem  ctx - trained for 262,144 tokens (qwen35moe.context_length), so the 64K
rem  below is a quarter of the native window and needs NO rope scaling: no
rem  --rope-scale, no YaRN, no frequency override, no "capping" warning. This is
rem  the difference from EuroLLM (native 4K, needs YaRN x8 for its 32K). The
rem  window is one edit away: set "CTX=131072" or "CTX=262144" below.
rem  KV size at 64K, computed from the header and matching the measured 25.2 GB:
rem      10 full-attn blocks x 65536 tok x 2 kv heads x (256 key + 256 val) el
rem      = 671 M elements, q8_0 (1.0625 B per element) -> ~0.66 GiB of cache
rem      + 31 SSM blocks of constant state (a few MB, independent of ctx)
rem      22.85 GB weights + ~0.66 GiB cache + compute buffers -> ~25.2 GB total
rem  With the desktop already holding ~3 GB of the 32 GB card, CTX=65536 sits
rem  comfortably, CTX=131072 adds ~1.3 GB and still fits, CTX=262144 adds
rem  ~2.7 GB and gets tight - watch the load log for the first OOM.
rem
rem  gpu - -ngl 99 = every layer on the card. -fa on is required for the q8_0
rem  KV cache.
rem  cpu - 22 physical cores (Xeon E5-2699 v4): -t 22 for generation, which is
rem  memory-bound and gains nothing from SMT, -tb 44 for prompt ingestion.
rem
rem  template - the GGUF carries its own Qwen chat template (8,057 chars,
rem  tokenizer.ggml.pre = qwen35). Turns are ChatML: <|im_start|>role ... <|im_end|>,
rem  and <|im_end|> is also the eos token (eos_token_id = 248046); bos is
rem  248044 and add_bos_token is false, so no BOS is prepended. --jinja makes
rem  llama-server use that template, which keeps the stop token exact and
rem  unlocks native tool calling: the template renders <tools>...</tools> into
rem  the system turn and replies with <tool_call><function=NAME> blocks, so tool
rem  schemas travel as a tool block instead of prompt text.
rem  This build has the jinja engine enabled by default; the flag stays explicit
rem  so the behaviour cannot change silently. JINJA=0 switches it off.
rem
rem  reasoning - Qwen3.6 thinks by default: the template opens the answer with
rem  <think> and the trace is delivered as message.reasoning_content. While the
rem  trace is open, message.content stays EMPTY - an OpenAI client that only
rem  reads content sees a blank reply. REASONING=off (-rea off) makes the
rem  template emit an empty think block and put the answer in content directly,
rem  which is the default here because it also saves hundreds of tokens per
rem  turn at 64K. REASONING=on for hard tasks, REASONING=auto to let the
rem  template decide. If you ever see an empty reply, this line is the reason.
rem
rem  sampling - the values stored in the GGUF itself (general.sampling.*):
rem  temperature 1.0, top_k 20, top_p 0.95. Note top_k 20, not the llama.cpp
rem  default 40 and not the 64 the Gemma files use - each model ships its own
rem  numbers. min-p is spelled out because the engine default is 0.05 while this
rem  model ships none; repeat-penalty 1.0 = off, and that is the value to keep:
rem  anything above 1.0 suppresses the grammatical backbone inside the penalty
rem  window and the model fills the gap with invented words.
rem
rem  load mode - left at the default (mmap). The old --no-mmap switch does not
rem  exist in this build (it became -lm / --load-mode auto|none|mmap|mlock|
rem  mmap+mlock|dio), and for a 22.85 GB file mmap is what you want: the pages
rem  are read from disk on demand instead of being copied into 22.85 GB of RAM
rem  first. Set LOADARGS=-lm none only if you have the RAM and want the file read
rem  straight in.
rem
rem  speed - generation is memory-bandwidth bound, so the levers that actually
rem  move tok/s, strongest first: quant (Q4_K_XL is already the fast end of this
rem  model), ctx (the 10 full-attention blocks re-read their KV at every token;
rem  16K measures ~10% faster than 64K), kv type (f16 skips a dequant per step
rem  but doubles the cache), and keeping -ngl at 99 so nothing spills to PCIe.
rem  -t/-tb sit idle while every layer is in VRAM, -b/-ub only size the prompt
rem  chunk (they speed up long prompts, not tg), sampling flags cost
rem  microseconds. If tg falls to ~20 tok/s, it is not tuning: check the load
rem  log for "offloaded" layers, that -fa is on, and that no layer landed on CPU.
rem
rem  Usage:
rem    ZZZ_LLAMA_QWEN_3_6_35B_A3B.bat            start the server, foreground
rem    ZZZ_LLAMA_QWEN_3_6_35B_A3B.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_QWEN_3_6_35B_A3B.bat --temp 0.7
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on D:) --------------------------
set "GGUFDIR=D:\AI\ZZ_models\Romanian_language_teacher\Qwen3.6-35B-A3B"
set "MODEL=%GGUFDIR%\Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf"
rem Exact file size on disk after the move from
rem D:\AI\z_version_2\llama_server\models\_old\. A short file means a broken or
rem still-running copy; a leftover .part means a download is unfinished.
set "MODEL_BYTES=22853663008"

rem ---- serving knobs -------------------------------------------------------
set "PORT=8081"
set "HOST=0.0.0.0"
set "CTX=65536"
set "KVK=q8_0"
set "KVV=q8_0"
set "TEMP=1.0"
set "REPEAT=1.0"
set "TOPK=20"
set "TOPP=0.95"
set "MINP=0.0"
set "PRES=0.0"
set "REASONING=off"
set "JINJA=1"
set "THREADS=22"
set "THREADSB=44"
set "NGL=99"
set "PARALLEL=1"
rem Batch sizes - these size the PROMPT ingestion chunk. They do not raise
rem tokens/sec: generation is one token per step, batch = 1 either way.
set "BATCH=2048"
set "UBATCH=512"
rem Load mode: empty = engine default (mmap). See the "load mode" note above -
rem 22.85 GB is not something to copy into RAM unless you ask for it.
set "LOADARGS="
set "ALIAS=qwen3-6-35b-a3b-ud-q4-k-xl"

set "EXE=%ROOT%llama-server.exe"
set "BUILD=?"
if exist "%ROOT%.llama_build" for /f "usebackq delims=" %%v in ("%ROOT%.llama_build") do set "BUILD=%%v"

rem ---- preflight ------------------------------------------------------------
if not exist "%EXE%" (
    echo  [x] Engine missing: %EXE%
    echo      Get it first:  update.bat
    pause
    exit /b 2
)
if not exist "%MODEL%" (
    echo  [x] Model missing: %MODEL%
    if exist "%MODEL%.part" (
        echo      The download is still running - .part file present:
        for %%f in ("%MODEL%.part") do echo        %%~zf bytes so far of %MODEL_BYTES%
        echo      Wait for the Downloads panel to report done, then start this again.
    ) else (
        echo      Nothing at that path - check GGUFDIR above.
    )
    pause
    exit /b 2
)
set "GOT1=0"
for %%f in ("%MODEL%") do set "GOT1=%%~zf"
if not "%GOT1%"=="%MODEL_BYTES%" (
    echo  [x] %MODEL%
    echo      is !GOT1! bytes, the expected file is %MODEL_BYTES%.
    echo      Partial copy - wait for it to finish, or the quant tag changed.
    pause
    exit /b 2
)

rem ---- is the port free? ----------------------------------------------------
rem 8081 is shared with EuroLLM, Gemma-4-12B and Gemma-4-E2B: one model at a time.
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
    echo  [x] Port %PORT% is already taken by PID %%a - EuroLLM, Gemma or another llama-server.
    echo      Stop it first, then start this one:
    echo        taskkill /PID %%a /F
    pause
    exit /b 5
)

set "LANIP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do if not defined LANIP set "LANIP=%%a"
if defined LANIP set "LANIP=!LANIP: =!"

rem ---- optional groups ------------------------------------------------------
set "JINJAARGS="
if "%JINJA%"=="1" set "JINJAARGS=--jinja"

set "REAARGS="
if defined REASONING set "REAARGS=-rea %REASONING%"

set /a CTXK=%CTX%/1024

set "ARGS=-m "%MODEL%" --alias "%ALIAS%" --host %HOST% --port %PORT% %JINJAARGS% -c %CTX% -ctk %KVK% -ctv %KVV% -fa on -ngl %NGL% -t %THREADS% -tb %THREADSB% -b %BATCH% -ub %UBATCH% %LOADARGS% %REAARGS% --temp %TEMP% --top-k %TOPK% --top-p %TOPP% --min-p %MINP% --presence-penalty %PRES% --repeat-penalty %REPEAT% -np %PARALLEL%"

echo.
echo  ============================================================
echo   llama-server   %ALIAS%
echo   engine     build %BUILD%   %EXE%
echo   model      %MODEL%
echo              ^(22.85 GB, UD-Q4_K_XL dynamic, Apache-2.0, Unsloth, qwen35moe, 35B total / 8^/256 experts^)
echo   context    %CTX% tokens ^(%CTXK%K^)   KV %KVK%/%KVV%   flash-attn on   native 256K, no rope scaling
echo   batch      -b %BATCH% / -ub %UBATCH%   ^(prompt ingestion only, not tokens/sec^)
echo   sampling   temp %TEMP%   top-k %TOPK%   top-p %TOPP%   min-p %MINP%
echo              presence-penalty %PRES%   repeat-penalty %REPEAT%
echo   reasoning  %REASONING%   ^(thinking channel; off = answer in message.content^)
if "%JINJA%"=="1" echo   template   --jinja ^(GGUF qwen35 template, tools + im_end stop token^)
if not "%JINJA%"=="1" echo   template   builtin fallback, no --jinja
echo   cpu        -t %THREADS% generation / -tb %THREADSB% prompt
echo   gpu        -ngl %NGL% ^(every layer in VRAM^)
echo   slots      %PARALLEL%
echo   speed      ~166-186 tok/s at 64K, ~182-196 at 16K ^(measured on this box^)
echo   vram       ~25.2 GB at 64K including the cache ^(measured^)
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1/models
echo   web ui     http://%LANIP%:%PORT%/
echo   note      port 8081 is shared with EuroLLM and both Gemma files - run one model
echo  ============================================================
echo.

if /i "%MODE%"=="check" (
    echo  [check] command:
    echo    "%EXE%" %ARGS% %2 %3 %4 %5
    echo  [check] done - nothing started.
    exit /b 0
)

rem ---- start (foreground; Ctrl+C stops it) ----------------------------------
cd /d "%ROOT%"
"%EXE%" %ARGS% %2 %3 %4 %5

echo.
echo  llama-server exited (code %ERRORLEVEL%).
pause
endlocal
