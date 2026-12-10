@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - Qwen4-35B-A3B UD-Q8_K_XL - 256K ctx - port 8083

rem ===========================================================================
rem  ZZZ_LLAMA_QWEN4_Q8_K_XL.bat
rem
rem  Starts ONE llama-server: Qwen4-35B-A3B Unsloth UD-Q8_K_XL (2 shards),
rem  256K context, q8_0 KV cache, MTP speculative decoding, port 8083.
rem  Sibling of ZZZ_LLAMA_QWEN4_IQ4_XS.bat (port 8082): same model, near
rem  lossless quant instead of 4-bit - do NOT run both at once, they compete
rem  for the same 32 GiB of VRAM.
rem
rem  Engine:  llama-server.exe + DLLs in THIS folder (kept current by update.bat).
rem  Weights: C:\Transfer\Models\qwen4-35b-q8-k-xl (named absolutely below).
rem
rem  sampling - identical to the IQ4_XS starter: Qwen's own card values for
rem  thinking mode (temp 1.0, top_p 0.95, top_k 20, min_p 0.0, repeat-penalty
rem  off in the card but kept at 1.2 here together with presence-penalty 0.3
rem  and DRY, because those three are the loop fixes that survived testing on
rem  this box). min_p is spelled out because llama.cpp defaults to 0.05 and
rem  Qwen ships 0.0. A sharper temp locks the sampler onto the token it just
rem  picked, and a repeat-penalty above ~1.0 eats the grammar backbone - so
rem  the anti-loop work is done by DRY (n-gram level) + presence_p (token
rem  level), never by cranking repeat-penalty.
rem
rem  template - --jinja makes llama-server use the Qwen4 Jinja chat template
rem  stored inside the GGUF. Without it the engine falls back to its built-in
rem  template table, which does not know the qwen4exp architecture, so the
rem  prompt is not wrapped the way the model was trained and <|im_end|> is not
rem  produced where expected - generation runs until the context is full.
rem  JINJA=0 switches it off.
rem
rem  MTP - the Unsloth GGUF already carries the MTP head (blk.40.nextn.* in
rem  shard 1), so --spec-type draft-mtp needs no draft file. Measured on the
rem  IQ4_XS weights on this box (RTX 5090, thinking off, ~340 tokens each):
rem    n-max 1  acceptance 0.75-0.80   131-137 tok/s
rem    n-max 2  acceptance 0.53-0.55   129-138 tok/s
rem    n-max 3  acceptance 0.40-0.41   121-127 tok/s
rem    n-max 4  acceptance 0.27-0.29    65-112 tok/s
rem  Q8 weights lift acceptance slightly (less quant noise for the head to
rem  fight), so the same depth 3 is the sane default; deeper guesses cost more
rem  verification work than they win once acceptance drops under ~0.4.
rem  MTP=0 disables speculative decoding entirely.
rem
rem  engram - the 20.3 GiB n-gram table is the single tensor in shard 2
rem  (per_layer_token_embd). -lm mmap -lzm on read its rows from disk on demand
rem  and -ot per_layer_token_embd=CPU keeps its buffer in host memory, so it
rem  costs neither VRAM nor RAM. Same trio as the IQ4_XS starter.
rem
rem  VRAM - this is the whole difference from the IQ4_XS file. Shard 1 is
rem  37.7 GiB of weights (IQ4_XS shard 1 was 19.1 GiB); the 5090 has 32 GiB.
rem  Rough split at Q8_K_XL: ~33 GiB MoE experts, ~4.5 GiB attention/SSM/
rem  output/MTP, then KV. KV at q8_0 costs ~17.5-22.7 KiB per token (only the
rem  11 full-attention layers 3,7,...,39,40 cache; the other 30 are SSM and
rem  hold a fixed-size state) plus the sparse-indexer key cache, so:
rem    262144 ctx -> ~5.1-6.6 GiB KV
rem    358400 ctx -> ~7.0-9.0 GiB KV   (350K may not fit at all on Q8)
rem  Budget for experts at 256K: 32 - ~1 GiB CUDA buffers - ~5.5 GiB KV
rem  - ~4.5 GiB dense = ~21 GiB. So ~12 GiB of experts must live in host RAM,
rem  which is -ncmoe 16 (experts of the first 16 of ~40 layers stay on CPU,
rem  ~40% of expert bytes). That is why CTX here is 256K and not the 350K the
rem  IQ4_XS file runs.
rem  Tuning loop: if it OOMs at load or the first long prompt, NCMOE += 4.
rem  If it loads with VRAM to spare (watch the "CUDA0 model buffer size"
rem  line), NCMOE -= 2 and/or CTX += 32768. MOECACHE (MiB) gives the
rem  CPU-resident experts a GPU-side cache - a real 2x on the offloaded part,
rem  but it is taken OUT of the VRAM budget, so leave it empty until the
rem  model loads and you know how much is left.
rem
rem  gpu - -ngl 99 = every layer on the card, minus the expert tensors of the
rem  first NCMOE layers. cpu - 22 physical cores (Xeon E5-2699 v4): -t 22 for
rem  generation (memory-bound, gains nothing from SMT), -tb 44 for prompt
rem  ingestion - the faster the CPU can stream the offloaded experts, the less
rem  the offload costs.
rem
rem  Usage:
rem    ZZZ_LLAMA_QWEN4_Q8_K_XL.bat            start the server, foreground
rem    ZZZ_LLAMA_QWEN4_Q8_K_XL.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_QWEN4_Q8_K_XL.bat --temp 0.7
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on C:) --------------------------
set "GGUFDIR=C:\Transfer\Models\qwen4-35b-q8-k-xl"
set "MODEL=%GGUFDIR%\Qwen4-35B-A3B-UD-Q8_K_XL-00001-of-00002.gguf"
set "SHARD2=%GGUFDIR%\Qwen4-35B-A3B-UD-Q8_K_XL-00002-of-00002.gguf"
rem Exact shard sizes as published in unsloth/Qwen4-35B-A3B-GGUF (UD-Q8_K_XL):
rem 40530169952 + 21760487616. A short file means a broken or partial download.
set "MODEL_BYTES=40530169952"
set "SHARD2_BYTES=21760487616"

rem ---- serving knobs -------------------------------------------------------
set "PORT=8083"
set "HOST=0.0.0.0"
set "CTX=262144"
set "KVK=q8_0"
set "KVV=q8_0"
set "TEMP=1.0"
set "REPEAT=1.2"
set "TOPK=20"
set "TOPP=0.95"
set "MINP=0.0"
set "PRES=0.3"
set "DRY=0.9"
set "DRYBASE=1.9"
set "DRYALLOW=4"
set "JINJA=1"
set "THREADS=22"
set "THREADSB=44"
set "NGL=99"
set "NCMOE=16"
set "MOECACHE="
set "MTP=1"
set "DRAFTMAX=3"
set "PARALLEL=1"
set "ALIAS=qwen4-35b-a3b-q8-k-xl"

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
    echo  [x] Model shard 1 missing: %MODEL%
    echo      Download it from unsloth/Qwen4-35B-A3B-GGUF, folder UD-Q8_K_XL.
    pause
    exit /b 2
)
if not exist "%SHARD2%" (
    echo  [x] Model shard 2 missing: %SHARD2%
    echo      llama.cpp needs BOTH shards; pass shard 1, it finds this one itself.
    echo      Finish the download of the -00002-of-00002 shard first.
    pause
    exit /b 2
)
set "GOT1=0"
for %%f in ("%MODEL%") do set "GOT1=%%~zf"
set "GOT2=0"
for %%f in ("%SHARD2%") do set "GOT2=%%~zf"
if not "%GOT1%"=="%MODEL_BYTES%" (
    echo  [x] %MODEL%
    echo      is !GOT1! bytes, the release shard is %MODEL_BYTES%. Partial download.
    pause
    exit /b 2
)
if defined SHARD2_BYTES if not "%GOT2%"=="%SHARD2_BYTES%" (
    echo  [x] %SHARD2%
    echo      is !GOT2! bytes, the release shard is %SHARD2_BYTES%. Partial download.
    pause
    exit /b 2
)

rem ---- is the port free? ----------------------------------------------------
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
    echo  [x] Port %PORT% is already taken by PID %%a. Stop that server first:
    echo        taskkill /PID %%a /F
    pause
    exit /b 5
)

set "LANIP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do if not defined LANIP set "LANIP=%%a"
if defined LANIP set "LANIP=!LANIP: =!"

rem ---- optional groups ------------------------------------------------------
set "SPECARGS="
if "%MTP%"=="1" set "SPECARGS=--spec-type draft-mtp --spec-draft-n-max %DRAFTMAX%"
set "MOEARGS="
if defined MOECACHE if not "%MOECACHE%"=="0" set "MOEARGS=--moe-cache-mib %MOECACHE%"
set "JINJAARGS="
if "%JINJA%"=="1" set "JINJAARGS=--jinja"
set "DRYARGS="
if defined DRY if not "%DRY%"=="0" set "DRYARGS=--dry-multiplier %DRY% --dry-base %DRYBASE% --dry-allowed-length %DRYALLOW%"

set /a CTXK=%CTX%/1024

set "ARGS=-m "%MODEL%" --alias "%ALIAS%" --host %HOST% --port %PORT% %JINJAARGS% -c %CTX% -ctk %KVK% -ctv %KVV% -fa on -ngl %NGL% -ncmoe %NCMOE% %MOEARGS% -t %THREADS% -tb %THREADSB% -lm mmap -lzm on -ot per_layer_token_embd=CPU %SPECARGS% --temp %TEMP% --top-k %TOPK% --top-p %TOPP% --min-p %MINP% --presence-penalty %PRES% --repeat-penalty %REPEAT% %DRYARGS% -np %PARALLEL%"

echo.
echo  ============================================================
echo   llama-server   %ALIAS%
echo   engine     build %BUILD%   %EXE%
echo   model      %MODEL%
echo              + shard 2 (engram, read from disk on demand)
echo   context    %CTX% tokens ^(%CTXK%K^)   KV %KVK%/%KVV%   flash-attn on   native 1M, no rope scaling
echo   sampling   temp %TEMP%   top-k %TOPK%   top-p %TOPP%   min-p %MINP%
echo              presence-penalty %PRES%   repeat-penalty %REPEAT%
if defined DRY if not "%DRY%"=="0" echo              dry %DRY% ^(base %DRYBASE%, allow len %DRYALLOW%^)
if "%JINJA%"=="1" echo   template   --jinja ^(GGUF Qwen4 template, correct stop token^)
if not "%JINJA%"=="1" echo   template   builtin fallback, no --jinja
echo   cpu        -t %THREADS% generation / -tb %THREADSB% prompt
if "%NCMOE%"=="0" echo   gpu        -ngl %NGL%   -ncmoe 0 ^(every expert tensor in VRAM^)
if not "%NCMOE%"=="0" echo   gpu        -ngl %NGL%   -ncmoe %NCMOE% ^(experts of first %NCMOE% layers in RAM^)
if "%MTP%"=="1" echo   mtp        draft-mtp, n-max %DRAFTMAX%
if not "%MTP%"=="1" echo   mtp        off
echo   slots      %PARALLEL%
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1/models
echo   web ui     http://%LANIP%:%PORT%/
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
