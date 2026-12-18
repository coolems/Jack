@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - Gemma-4-12B-It Q6_K - 256K ctx - AUDIO - port 8081

rem ===========================================================================
rem  ZZZ_LLAMA_GEMMA_4_12B.bat
rem
rem  AUDIO edition of ZZZ_LLAMA_GEMMA_4_12B.bat: same model, same port 8081,
rem  plus the multimodal projector (--mmproj mmproj-F16.gguf) so the server
rem  accepts audio in /v1/chat/completions (modalities.audio = true).
rem  Run THIS one or the original, never both - they share port 8081.
rem
rem  Starts ONE llama-server: Gemma-4-12B-It Q6_K (Google, Apache-2.0, quant by
rem  Unsloth), 256K context, q8_0 KV cache, flash-attn, port 8081.
rem
rem  Engine:  llama-server.exe + DLLs in THIS folder (kept current by update.bat).
rem  Weights: D:\AI\ZZ_models\Romanian_language_teacher\Gemma-4-12b\
rem           gemma-4-12b-it-Q6_K.gguf (9.79 GB, single file).
rem
rem  PORT 8081 is SHARED with ZZZ_LLAMA_EUROLLM_9B.bat - the two are alternatives,
rem  not neighbours: start one or the other. The port preflight below refuses to
rem  start when 8081 is already taken, so they can never fight over the slot.
rem  Jack reaches whatever runs there through config/strata_servers.json
rem  (127.0.0.1:8081), so swapping the model needs no config change.
rem
rem  template - the GGUF carries its own gemma4 Jinja template: turns open with
rem  <|turn>user / <|turn>model and close with <turn|>, which is also the eos
rem  token (tokenizer.ggml.eos_token_id = 106 = <turn|>); bos is <bos>.
rem  --jinja makes llama-server use that template, so turns and the stop token
rem  land where the model was trained. It also unlocks tools: /props reports
rem  chat_template_caps supports_tools = true, so tool schemas travel in the
rem  native <|tool> ... <tool|> block and results come back in <|tool_response>.
rem  Without --jinja the built-in template table does not know gemma4. JINJA=0
rem  switches it off (not recommended).
rem
rem  reasoning - Gemma 4 thinks by default: the template injects <|think|> at the
rem  top of the first system turn and the trace is delivered as
rem  message.reasoning_content. While the trace is open, message.content stays
rem  EMPTY - an OpenAI client that only reads content sees a blank reply.
rem  REASONING=off (-rea off) puts the answer in content directly, which is the
rem  default here; REASONING=on for harder tasks, REASONING=auto to let the
rem  template decide.
rem
rem  sampling - the values stored in the GGUF itself (general.sampling.*):
rem  temperature 1.0, top_k 64, top_p 0.95. min-p is spelled out because
rem  llama.cpp's own default is 0.05 while this model ships 0.0. repeat-penalty
rem  1.0 = off, and that is the value to keep: anything above 1.0 suppresses the
rem  grammar backbone inside the penalty window and the model fills the gap with
rem  invented words. For thinking mode Google ships 0.6 / 0.95 / 64 instead.
rem
rem  ctx - the model is trained for 262,144 tokens (gemma4.context_length), so at
rem  or below that nothing needs rope scaling: no --rope-scale, no YaRN, no
rem  frequency override. 48 layers, and the sliding-window pattern
rem  keeps a full cache only on the 8 global layers (false at 5, 11, 17, 23, 29,
rem  35, 41, 47); the other 40 hold a 1024-token window, so the KV cache grows
rem  ~1.5 GiB per doubling instead of ~5. Measured on an RTX 5090 (build b12977,
rem  q8_0/q8_0 KV, -np 1, desktop ~2.9 GiB included):
rem      32768 -> 13 444 MiB      65536 -> 13 820 MiB
rem     131072 -> 14 554 MiB     262144 -> 16 028 MiB  (full native window)
rem  524288 is set below because -np splits it: 16 slots x 32768 tokens each, and 8192 is
rem  the floor an agentic turn needs. Slots do NOT multiply the cache -
rem  -np divides the same one - so the 16 GiB number above already covers 32.
rem
rem  ctx PAST 262144 - the trained window is a soft wall, not a hard one: llama.cpp
rem  will serve a bigger one, but those positions were never trained, so the angles
rem  must be scaled or the model answers noise. Setting CTX above TRAINED makes this
rem  script add --rope-scaling yarn --rope-scale CTX/262144 --yarn-orig-ctx 262144 by
rem  itself (yarn keeps the trained angles on the high-frequency pairs and is the
rem  method Strata's own setup picks for the same job). CTX=1048576 (1M) is factor 4
rem  and lands at ~24.3 GiB of the 32 GiB card: 11.5 GiB of KV - the measured ~11.5
rem  KiB per extra token above - beside the 9.8 GB of weights, ~7.5 GiB spare. 1M/32
rem  slots = 32768 tokens per session instead of 8192. Two honest caveats: only the
rem  8 global layers see the whole window (the other 40 are 1024-token local
rem  attention), so 1M buys retrieval depth, NOT 1M of reasoning; and at a filled 1M
rem  window every generated token re-reads ~12 GiB of KV, so expect tg to fall from
rem  ~90 to ~40 t/s. Ingesting a 1M prompt takes minutes and -b/-ub do not change
rem  that. A prompt over the window is still refused (HTTP 400), so the client's trim
rem  window keeps coming from /props per-slot n_ctx either way.
rem
rem  gpu - -ngl 99 = every layer on the card. Q6_K is ~9.8 GB of weights; with
rem  the KV figures above the 256K server sits at ~15.7 GiB total, so ~16 GiB of
rem  the 32 GiB card stay free. If a smaller card OOMs at load, drop CTX first,
rem  then KVK/KVV to q4_0, before touching NGL.
rem  cpu - 22 physical cores (Xeon E5-2699 v4): -t 22 for generation, which is
rem  memory-bound and gains nothing from SMT, -tb 44 for prompt ingestion.
rem  kv  - q8_0/q8_0 halves the f16 size and needs -fa on, which is set.
rem
rem  speed - what these knobs can and cannot do for tokens/sec. Generation reads
rem  the WHOLE weight file once per token, so tg is set by weight size / VRAM
rem  bandwidth, not by CPU. Measured on this box: 9.79 GB at 78.1 tok/s =
rem  ~765 GB/s, about 43% of the card's 1.79 TB/s. Nothing above moves that:
rem  -t/-tb are idle while every layer sits in VRAM, -b/-ub only size the prompt
rem  chunk, sampling flags cost microseconds, --jinja costs one render per turn.
rem  The levers that do change it, strongest first:
rem    ctx   the 8 global layers re-read their full KV at every token, so a long
rem          history drags tg down even with sliding windows on the other 40.
rem          This is the first thing to check when a session feels slow: 131072
rem          is generous for one agent, 32768 keeps 78 tok/s flat far longer.
rem    kv    f16 instead of q8_0 costs ~2x cache VRAM but skips a dequant per
rem          step: worth one try if VRAM is spare.
rem    quant Q4_K_M of the same model (~7.1 GB) is ~1.35x faster than Q6_K,
rem          ~5.5 GB of it gone, some quality lost. This is the only path to a
rem          different league - see the note at the bottom of this block.
rem  If tg drops to ~20 tok/s or below, it is not tuning: check the load log for
rem  "offloaded" layers, that -fa is on, and that nothing spills to PCIe.
rem
rem  For ~200 tok/s the weights have to fit in ~4 GB: 78 tok/s x (9.79/4.0) is
rem  the ceiling, and that is a 4B-class model, not this 12B. Same-family
rem  options exist (Gemma 3 4B / Gemma 3n E4B class GGUFs at Q6_K-Q8_0 land in
rem  3.2-4.4 GB) and they are genuinely 200-250 tok/s here, but they are a
rem  smaller model, not a faster setting of this one.
rem
rem  Usage:
rem    ZZZ_LLAMA_GEMMA_4_12B.bat            start the server, foreground
rem    ZZZ_LLAMA_GEMMA_4_12B.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_GEMMA_4_12B.bat --temp 0.7
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on D:) --------------------------
set "GGUFDIR=D:\AI\ZZ_models\Romanian_language_teacher\Gemma-4-12b"
set "MODEL=%GGUFDIR%\gemma-4-12b-it-Q6_K.gguf"
rem Exact file size, measured on this machine - a short file means a broken or
rem still-running download.
set "MODEL_BYTES=9786022720"

rem ---- serving knobs -------------------------------------------------------
set "PORT=8081"
set "HOST=0.0.0.0"
set "CTX=524288"
set "KVK=q8_0"
set "KVV=q8_0"
set "TEMP=1.0"
set "REPEAT=1.0"
set "TOPK=64"
set "TOPP=0.95"
set "MINP=0.0"
set "PRES=0.0"
set "REASONING=off"
set "JINJA=1"
set "THREADS=22"
set "THREADSB=44"
set "NGL=99"
rem  slots - --parallel N splits CTX across N slots, so the pair is what matters:
rem  CTX=524288 / PARALLEL=16 = 32768 tokens per slot, 4x the floor a tool/agentic turn
rem  needs (MIN_AGENTIC_CONTEXT_TOKENS = 8192). 16 is the shipped fleet size: it is what
rem  profiles.json "max_parallel_slots" and strata_servers.json 8081 "concurrency" say, and
rem  the three must agree or workspaces queue against a server that has room (see
rem  tests/test_parallel_slots.py). Going wider than 16 slots at this CTX pushes per-slot
rem  context down - 32 slots would leave 16384, still above the floor but half the room;
rem  past 64 slots (8192 each) the server would refuse every tool request. Going narrower
rem  wastes the card. 524288 is 2x this model's trained 262144 window, so the rope block
rem  below adds yarn x2 by itself; CTX=262144 (the trained window, no rope flags) with
rem  PARALLEL=32 would give 8192 per slot - exactly the floor, nothing to spare.
set "PARALLEL=16"
rem Batch sizes - these size the PROMPT ingestion chunk. They do not raise
rem tokens/sec: generation is one token per step, batch = 1 either way.
set "BATCH=2048"
set "UBATCH=512"
rem Load mode: this llama.cpp build replaced the old --no-mmap switch with
rem -lm / --load-mode (auto | none | mmap | mlock | mmap+mlock | dio).
rem "none" is the old --no-mmap behaviour: the 9.8 GB file is read straight in
rem instead of being streamed through the page cache, so no 9.8 GB of RAM stays
rem parked. Set LOADARGS= to fall back to the default (auto = mmap).
set "LOADARGS=-lm none"
set "ALIAS=gemma-4-12b-it-q6-k"
rem ---- multimodal projector (audio + vision) ---------------------------------
rem  Gemma 4 12B is encoder-free: the audio / image projections live in this
rem  175 MB file next to the GGUF (clip.audio.projector_type = gemma4ua).
rem  Without it llama-server reports modalities audio:false and an input_audio
rem  content part is refused. Source: unsloth/gemma-4-12b-it-GGUF mmproj-F16.gguf
set "MMPROJ=%GGUFDIR%\mmproj-F16.gguf"
set "MMPROJARGS="
if exist "%MMPROJ%" set MMPROJARGS=--mmproj "%MMPROJ%"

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
    echo      The download may still be running - check the Downloads panel.
    pause
    exit /b 2
)
set "GOT1=0"
for %%f in ("%MODEL%") do set "GOT1=%%~zf"
if not "%GOT1%"=="%MODEL_BYTES%" (
    echo  [x] %MODEL%
    echo      is !GOT1! bytes, the release file is %MODEL_BYTES%.
    echo      Partial download - wait for it to finish, or the quant tag changed.
    pause
    exit /b 2
)

rem ---- is the port free? ----------------------------------------------------
rem 8081 is shared with EuroLLM: one model on this port at a time.
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
    echo  [x] Port %PORT% is already taken by PID %%a - EuroLLM or another llama-server.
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
rem ---- rope scaling past the trained window ------------------------------------
rem  TRAINED is the window the weights know (gemma4.context_length = 262144). Above it the
rem  angles must be scaled or the model answers from positions it never saw, so CTX bigger
rem  than TRAINED derives the yarn factor here: CTX / TRAINED, printed with 3 decimals
rem  (1M -> 4.000). Pure cmd arithmetic - no PowerShell, no external tool at startup.
rem  No parentheses in the set /a expressions: inside an if-block cmd mis-parses them.
set "TRAINED=262144"
set /a YM=%CTX%*1000/%TRAINED%
set /a YI=YM/1000
set /a YFR=YM-1000*YI
set "YF3=00%YFR%"
set "YF3=!YF3:~-3!"
set "YARNARGS=--rope-scaling yarn --rope-scale %YI%.!YF3! --yarn-orig-ctx %TRAINED%"
if %CTX% LEQ %TRAINED% set "YARNARGS="

set /a CTXK=%CTX%/1024

set "ARGS=-m "%MODEL%" --alias "%ALIAS%" --host %HOST% --port %PORT% %JINJAARGS% %MMPROJARGS% -c %CTX% %YARNARGS% -ctk %KVK% -ctv %KVV% -fa on -ngl %NGL% -t %THREADS% -tb %THREADSB% -b %BATCH% -ub %UBATCH% %LOADARGS% %REAARGS% --temp %TEMP% --top-k %TOPK% --top-p %TOPP% --min-p %MINP% --presence-penalty %PRES% --repeat-penalty %REPEAT% -np %PARALLEL%"

echo.
echo  ============================================================
echo   llama-server   %ALIAS%
echo   engine     build %BUILD%   %EXE%
echo   model      %MODEL%
echo              ^(9.79 GB, Q6_K, Apache-2.0, Unsloth quant, gemma4 arch^)
echo   context    %CTX% tokens ^(%CTXK%K^)   KV %KVK%/%KVV%   flash-attn on   trained window 256K
if defined YARNARGS echo   rope       %YARNARGS%   ^(past the trained window - positions extrapolated^)
if not defined YARNARGS echo   rope       none ^(ctx fits the trained %TRAINED%, stock angles^)
echo   batch      -b %BATCH% / -ub %UBATCH%   ^(prompt ingestion only, not tokens/sec^)
echo   sampling   temp %TEMP%   top-k %TOPK%   top-p %TOPP%   min-p %MINP%
echo              presence-penalty %PRES%   repeat-penalty %REPEAT%
echo   reasoning  %REASONING%   ^(thinking channel; off = answer in message.content^)
if "%JINJA%"=="1" echo   template   --jinja ^(GGUF gemma4 template, tools + turn stop token^)
if not "%JINJA%"=="1" echo   template   builtin fallback, no --jinja
if defined MMPROJARGS echo   mmproj     %MMPROJ% ^(audio + vision input^)
if not defined MMPROJARGS echo   mmproj     none - audio input off ^(mmproj-F16.gguf not found^)
echo   cpu        -t %THREADS% generation / -tb %THREADSB% prompt
echo   gpu        -ngl %NGL% ^(every layer in VRAM^)
echo   slots      %PARALLEL%
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1/models
echo   web ui     http://%LANIP%:%PORT%/
echo   note      port 8081 is shared with EuroLLM - run one model, not both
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
