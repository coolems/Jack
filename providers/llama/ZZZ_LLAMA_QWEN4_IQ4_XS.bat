@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - Qwen4-35B-A3B UD-IQ4_XS - 350K ctx - port 8082

rem ===========================================================================
rem  ZZZ_LLAMA_QWEN4_IQ4_XS.bat
rem
rem  Starts ONE llama-server: Qwen4-35B-A3B Unsloth UD-IQ4_XS (2 shards), 350K
rem  context, q8_0 KV cache, MTP speculative decoding, port 8082.
rem
rem  Engine:  llama-server.exe + DLLs in THIS folder (kept current by update.bat).
rem  Weights: D:\AI\ZZ_models\qwen4-35b-a3b-iq4 (named absolutely below).
rem
rem  sampling - Qwen's own numbers for THIS model, thinking mode (model card
rem  "API Usage", same values also stored in the GGUF as general.sampling.*):
rem  temperature 1.0, top_p 0.95, top_k 20, min_p 0.0, presence_penalty 0.0,
rem  repetition_penalty 1.0 (= off). Non-thinking mode is a different set
rem  (0.7 / 0.80 / 20 / 0.0 / 1.5 / 1.0); this server runs thinking, which is
rem  Qwen4's default. min_p is spelled out on purpose - llama.cpp's own default
rem  is 0.05, Qwen ships 0.0.
rem  TEMP and REPEAT stay at the card values on purpose: a sharpened temp
rem  (0.6) locks the sampler onto the token it just picked, which is what a
rem  repetition loop physically is, and a repeat penalty above 1.0 suppresses
rem  the grammar backbone inside the 64-token window (the, of, is, and, comma,
rem  digits), so the model has to fill the gap with stray symbols and invented
rem  words. Card value 1.0 = penalty off.
rem
rem  anti-loop - loops are a sequence problem, repeat-penalty is a token
rem  problem. DRY penalises repeated n-grams and leaves single common tokens
rem  alone, so it breaks a cycle without costing vocabulary:
rem    --dry-multiplier 0.9  --dry-base 1.9  --dry-allowed-length 4
rem  DRY=0 switches it off.
rem  (2026-12 loop fix) raised from 0.8/1.75/2: allowed-length 2 only
rem  penalises 2-token repeats, but the observed loops are LONG-range
rem  (the model re-derives a decision made thousands of tokens ago), which
rem  a narrow window never touches. allow-length 4 + base 1.9 widens the
rem  penalty to longer repeated spans. presence_penalty 0.3 (was 0.0, the
rem  Qwen card value) is the token-level lever left once repeat-penalty
rem  stays 1.0: it suppresses already-used tokens without the grammar
rem  damage a repeat-penalty above 1.0 causes.
rem
rem  template - --jinja makes llama-server use the Qwen4 Jinja chat template
rem  stored inside the GGUF. Without it the engine falls back to its built-in
rem  template table, which does not know the qwen4exp architecture, so the
rem  prompt is not wrapped the way the model was trained and the <|im_end|>
rem  stop token is not produced where expected - generation then runs until
rem  the context is full. --jinja also enables chat_template_kwargs
rem  (enable_thinking). JINJA=0 switches it off.
rem
rem  MTP - the Unsloth GGUF already carries the MTP head (blk.40.nextn.* in
rem  shard 1), so --spec-type draft-mtp needs no draft file. DRAFTMAX is how
rem  many tokens the head may guess ahead per step. Measured on this box
rem  (RTX 5090, 256K ctx, q8_0 KV, IQ4_XS, thinking off, ~340 tokens each):
rem    n-max 1  acceptance 0.75-0.80   131-137 tok/s
rem    n-max 2  acceptance 0.53-0.55   129-138 tok/s
rem    n-max 3  acceptance 0.40-0.41   121-127 tok/s
rem    n-max 4  acceptance 0.27-0.29    65-112 tok/s
rem    n-max 5  acceptance 0.23-0.25   104 tok/s
rem  3 is the requested value: guess up to 3 tokens, most of the speed of
rem  depth 1-2 with headroom on repetitive text. Deeper guesses cost more
rem  verification work than they win once acceptance drops under ~0.4.
rem  3 is also llama.cpp's own default for --spec-draft-n-max, so the flag is
rem  passed explicitly only to keep the value visible and easy to change.
rem  MTP=0 disables speculative decoding entirely.
rem
rem  ctx - the model is trained for 1,048,576 tokens
rem  (qwen4exp.context_length), so 350K needs NO rope scaling: no --rope-scale,
rem  no YaRN, no frequency override. The only limit is VRAM. Per token the KV
rem  cache costs 11.7 KiB (only the 11 full-attention layers 3,7,...,39,40 keep
rem  a cache; the other 30 are SSM/recurrent and hold a fixed-size state), plus
rem  a 5.5-11 KiB sparse-indexer key cache. That is ~17.5-22.7 KiB/token at
rem  q8_0, so 350K (358400) needs ~2.1 GiB more than 256K did. Card had 3.1 GiB
rem  free, so 350K fits with roughly 1 GiB to spare; the next stop is 384K
rem  (393216, +2.8 GiB) which is the edge, and 512K (+5.7 GiB) which does not
rem  fit. If a future build/card OOMs at load, drop CTX to 327680 (+1.4 GiB) or
rem  give experts back to the CPU with NCMOE=2.
rem
rem  engram - the 20B n-gram table is the single tensor in shard 2
rem  (per_layer_token_embd). -lm mmap -lzm on read its rows from disk on demand
rem  and -ot ...=CPU keeps its buffer in host memory, so it costs neither VRAM
rem  nor RAM. That trio is Unsloth's llama.cpp recipe for this model.
rem
rem  gpu - -ngl 99 = every layer on the card, NCMOE=0 = zero expert tensors in
rem  CPU RAM (~16.8 GiB of experts in VRAM). Raise NCMOE if a smaller card or a
rem  larger context runs out of memory; when you do offload experts, set
rem  MOECACHE (MiB of GPU cache for the CPU-resident experts) for a 2x gain.
rem  cpu - 22 physical cores (Xeon E5-2699 v4): -t 22 for generation, which is
rem  memory-bound and gains nothing from SMT, -tb 44 for prompt ingestion.
rem  kv  - q8_0/q8_0 halves the f16 size and needs -fa on, which is set.
rem
rem  Usage:
rem    ZZZ_LLAMA_QWEN4_IQ4_XS.bat            start the server, foreground
rem    ZZZ_LLAMA_QWEN4_IQ4_XS.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_QWEN4_IQ4_XS.bat --temp 0.7
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on D:) --------------------------
set "GGUFDIR=D:\AI\ZZ_models\qwen4-35b-a3b-iq4"
set "MODEL=%GGUFDIR%\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
set "SHARD2=%GGUFDIR%\Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"
rem Exact shard sizes, measured on this machine - a short file means a broken
rem or resumed download.
set "MODEL_BYTES=20516282464"
set "SHARD2_BYTES=11520258240"

rem ---- serving knobs -------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "CTX=358400"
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
set "NCMOE=0"
set "MOECACHE="
set "MTP=1"
set "DRAFTMAX=3"
set "PARALLEL=1"
set "ALIAS=qwen4-35b-a3b-iq4-xs"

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
