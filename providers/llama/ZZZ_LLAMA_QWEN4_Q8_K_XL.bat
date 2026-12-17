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
rem  Weights: C:\Transfer\Models\qwen4-35b-gguf (named absolutely below).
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
rem  37.75 GiB of weights (IQ4_XS shard 1 was 19.1 GiB); the 5090 has 32 GiB
rem  (nvidia-smi: 32191 MiB usable = 32607 total - 416 WDDM reserve). One
rem  -ncmoe step (one layer's routed experts to host RAM) is 816 MiB of VRAM
rem  (CUDA0 model buffer 25070.77 MiB at 16 -> 21806.77 MiB at 20). KV at q8_0
rem  is ~13.3 KiB/token for the main context (11 full-attention layers cache,
rem  the other 30 are SSM with a fixed state) plus the indexer key cache, and
rem  the MTP draft context carries its own: at 262144 ctx ~3.4 GiB main KV +
rem  0.6 GiB draft KV + 1.1 + 0.5 GiB compute buffers.
rem
rem  RESERVES - the same rule as the Basalt starter
rem  (ZZZ_BASALT_CLI_QWEN4_MXFP8.bat) and ZZZ_LLAMA_KIMI_LINEAR_48B_A3B_Q6_K.bat:
rem  while this server runs, VRAM_RESERVE (4096 MiB) of VRAM and RAM_RESERVE_GB
rem  (8 GiB) of RAM stay free for the desktop and everything else. Measured on
rem  this box, CTX=262144, q8_0 KV, draft-mtp 3, desktop idle (~1300 MiB),
rem  nvidia-smi after "listening on", /v1/chat/completions 128 tokens:
rem     NCMOE   VRAM used   VRAM free   decode
rem       16     31484 MiB    680 MiB   5.5-5.8 tok/s   <- old value: no headroom left,
rem                                                      decode collapses to a third
rem       20     29489 MiB   2700 MiB   17.3-18.7 tok/s
rem       21     28672 MiB   3519 MiB   17.3-18.3 tok/s
rem       22     27836 MiB   4355 MiB   15.6-16.7 tok/s  <- default, 4096 reserve holds
rem       23     27013 MiB   5178 MiB   -
rem       24/26      -          -      15.0-15.9 tok/s  (~6.0 / ~7.6 GiB free)
rem  (VRAM used includes the ~1300 MiB desktop; free = 32191 - used.)
rem
rem  NCMOE is the REQUESTED offload, not a promise the card can meet: it was
rem  measured on an idle desktop. The preflight reads free VRAM first and, when
rem  the card cannot hold this NCMOE plus the reserve, raises NCMOE by exactly
rem  the shortfall (816 MiB a step) up to NCMOE_MAX=40 (every expert layer in
rem  RAM). A busier card therefore still starts, just more offloaded; the start
rem  is refused only when even 40 cannot keep the reserve.
rem  Tuning: VRAM_RESERVE=3072 keeps NCMOE 21 (~18 tok/s, ~3.4 GiB free) - the
rem  only reason the default is not 21. OOM at load -> the preflight already
rem  raised NCMOE; by hand NCMOE += 1 frees 816 MiB and costs speed. CTX is
rem  the other lever and costs no decode speed: 131072 frees ~2.0 GiB KV,
rem  65536 frees ~3.0 GiB. MOECACHE (MiB, --moe-cache-mib) gives the CPU
rem  experts a GPU cache but is taken OUT of this budget (it would eat the
rem  reserve) - leave it empty until the model has loaded.
rem
rem  load time - measured cold: 14.5-19 s launch -> "model loaded" (37.75 GiB
rem  mapped at ~1.6-2 GB/s = the drive's own rate; pack_prewarm.py --bench:
rem  1.9 GB/s in 4 KiB reads, 1.5 GB/s in 8 MiB x4). Basalt needs
rem  pack_prewarm.py because basalt.exe reads in small requests (~350 MB/s);
rem  llama-server mmaps the GGUF and is already at the drive limit. The same
rem  big-block prewarm was tested and left out: warming shard 1 first did not
rem  shorten the load (27 s warm vs 16.7 s cold) and warming the 20.3 GiB
rem  engram shard changed decode not at all (15.96 -> 15.59 tok/s).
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
set "GGUFDIR=C:\Transfer\Models\qwen4-35b-gguf"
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
rem NCMOE = how many leading layers keep their routed experts in host RAM.
rem One step frees 816 MiB of VRAM and costs some decode speed. 22 is what an
rem idle card carries while still keeping the 4096 MiB VRAM reserve (measured
rem 4355 MiB free, ~16 tok/s); 16 - the old value - left 680 MiB free and
rem decode collapsed to 5.5 tok/s. The preflight below raises NCMOE by itself
rem when the free VRAM cannot hold this value plus the reserve, so keep the
rem request low and let it adapt to the card.
set "NCMOE=22"
set "MOECACHE="
rem Reserves that must stay untouched while this server runs. The preflight
rem below keeps them by raising NCMOE first, and only refuses to start when
rem even NCMOE_MAX cannot.
set "VRAM_RESERVE=4096"
rem Measured model-only VRAM (desktop excluded) at the reference NCMOE=22,
rem CTX=262144, q8_0 KV, draft-mtp 3: 27836 MiB used - 1271 MiB desktop.
rem One NCMOE step moves 816 MiB of experts off the card.
set "VRAM_REF=22"
set "VRAM_BASE_MIB=26565"
set "VRAM_STEP_MIB=816"
rem 40 = the model's 40 repeating layers: every expert layer in host RAM.
set "NCMOE_MAX=40"
set "RAM_RESERVE_GB=8"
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

rem ---- VRAM and RAM reserves ------------------------------------------------
rem 4096 MiB of VRAM and 8 GiB of RAM must stay free while this server runs.
rem NCMOE is only the REQUESTED offload: when the card cannot hold that plus the
rem reserve, the shortfall is covered by raising NCMOE here (one step = 816 MiB
rem of experts to host RAM) instead of refusing to start. Refusal is left for
rem the case where even NCMOE_MAX (= 40, every expert layer in RAM) is not
rem enough. nvidia-smi is read through a throw-away file in this folder: its "="
rem query syntax does not survive being inlined into a for /f command.
set "NCMOE_CFG=%NCMOE%"
set "VRAM_AUTO=0"
set /a VRAM_MODEL_MIB=%VRAM_BASE_MIB%-(%NCMOE%-%VRAM_REF%)*%VRAM_STEP_MIB%
if %VRAM_MODEL_MIB% LSS 0 set "VRAM_MODEL_MIB=0"
set "FREEVRAM="
set "VRAMTMP=%ROOT%vram_free.tmp"
nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits > "%VRAMTMP%" 2>nul
if exist "%VRAMTMP%" for /f "usebackq tokens=1" %%a in ("%VRAMTMP%") do if not defined FREEVRAM set "FREEVRAM=%%a"
if exist "%VRAMTMP%" del "%VRAMTMP%" >nul 2>nul
if defined FREEVRAM set "FREEVRAM=!FREEVRAM: =!"
if defined FREEVRAM echo !FREEVRAM!|findstr /r /c:"^[0-9][0-9]*$" >nul || set "FREEVRAM="
if not defined FREEVRAM (
    echo  [note] nvidia-smi not readable - VRAM reserve not checked
    goto vram_checked
)

set /a VRAM_ALLOWED=!FREEVRAM!-%VRAM_RESERVE%
if !VRAM_MODEL_MIB! GTR !VRAM_ALLOWED! (
    set /a "VRAM_STEPS=(!VRAM_MODEL_MIB!-!VRAM_ALLOWED!+%VRAM_STEP_MIB%-1)/%VRAM_STEP_MIB%"
    set /a NCMOE=!NCMOE!+!VRAM_STEPS!
    if !NCMOE! GTR %NCMOE_MAX% set /a NCMOE=%NCMOE_MAX%
    set /a "VRAM_MODEL_MIB=%VRAM_BASE_MIB%-(!NCMOE!-%VRAM_REF%)*%VRAM_STEP_MIB%"
    if !VRAM_MODEL_MIB! LSS 0 set "VRAM_MODEL_MIB=0"
    set "VRAM_AUTO=1"
)
if !VRAM_MODEL_MIB! GTR !VRAM_ALLOWED! (
    set /a VRAM_NEED=!VRAM_MODEL_MIB!+%VRAM_RESERVE%
    echo  [x] VRAM: !FREEVRAM! MiB free, even -ncmoe %NCMOE_MAX% still needs !VRAM_MODEL_MIB! MiB
    echo      for the model plus the %VRAM_RESERVE% MiB reserve = !VRAM_NEED! MiB.
    echo      Every expert layer is already in RAM - close whatever holds the card,
    echo      or lower CTX in this file ^(131072 frees ~2.0 GiB of KV cache^).
    pause
    exit /b 6
)
echo  [ok] VRAM !FREEVRAM! MiB free   model ~!VRAM_MODEL_MIB! MiB   reserve %VRAM_RESERVE% MiB kept
if "!VRAM_AUTO!"=="1" echo  [auto] NCMOE %NCMOE_CFG% -^> !NCMOE! ^(only !FREEVRAM! MiB free, +!VRAM_STEPS! step^(s^) of ~%VRAM_STEP_MIB% MiB^)
:vram_checked
set "FREERAM_GB="
for /f "tokens=1 delims=.," %%a in ('powershell -NoProfile -Command "$m=Get-CimInstance Win32_OperatingSystem;$m.FreePhysicalMemory/1048576" 2^>nul') do if not defined FREERAM_GB set "FREERAM_GB=%%a"
if defined FREERAM_GB echo %FREERAM_GB%|findstr /r /c:"^[0-9][0-9]*$" >nul || set "FREERAM_GB="
rem The refusals below sit at the top level on purpose: an "exit /b N" nested in
rem an if(...) block returns 0 to the caller, a top-level one keeps the code.
if not defined FREERAM_GB (
    echo  [note] free RAM not readable - RAM reserve not checked
    goto ram_noted
)
if !FREERAM_GB! LSS %RAM_RESERVE_GB% (
    echo  [x] RAM: only !FREERAM_GB! GiB free, %RAM_RESERVE_GB% GiB must stay free.
    echo      The NCMOE experts are mmap'ed and need ~%NCMOE% x 816 MB of host page cache.
    pause
    exit /b 7
)
echo  [ok] RAM  !FREERAM_GB! GiB free   reserve %RAM_RESERVE_GB% GiB kept

rem An auto-raised NCMOE lives in host page cache, so warn when RAM is thin.
if not "%VRAM_AUTO%"=="1" goto ram_noted
set /a NCMOE_RAM_GB=%NCMOE%*816/1024
if !FREERAM_GB! LSS !NCMOE_RAM_GB! echo  [note] NCMOE !NCMOE! keeps ~!NCMOE_RAM_GB! GiB of experts in page cache, only !FREERAM_GB! GiB RAM free - the CPU side may read from disk per token.
:ram_noted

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
set /a EXPRAM_GB=%NCMOE%*816/1024
set "VRAM_LEFT=?"
if defined FREEVRAM set /a VRAM_LEFT=FREEVRAM-VRAM_MODEL_MIB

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
if not "%NCMOE%"=="0" echo   gpu        -ngl %NGL%   -ncmoe %NCMOE% ^(experts of first %NCMOE% layers in RAM, ~%EXPRAM_GB% GB^)
if defined MOECACHE if not "%MOECACHE%"=="0" echo   moecache   %MOECACHE% MiB ^(taken out of the VRAM budget^)
if "%MTP%"=="1" echo   mtp        draft-mtp, n-max %DRAFTMAX%
if not "%MTP%"=="1" echo   mtp        off
echo   slots      %PARALLEL%
echo   vram       ~%VRAM_MODEL_MIB% MiB for the model   ~%VRAM_LEFT% MiB will stay free ^(reserve %VRAM_RESERVE% MiB^)
echo   ram        ~%EXPRAM_GB% GB of experts in host page cache   %RAM_RESERVE_GB% GiB kept free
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
