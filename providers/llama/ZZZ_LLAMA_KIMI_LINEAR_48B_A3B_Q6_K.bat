@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title Llama.cpp - Kimi-Linear-48B-A3B-Instruct Q6_K - 256K ctx - port 8082

rem ===========================================================================
rem  ZZZ_LLAMA_KIMI_LINEAR_48B_A3B_Q6_K.bat
rem
rem  Starts ONE llama-server: moonshotai/Kimi-Linear-48B-A3B-Instruct, Q6_K
rem  (single 40.46 GB file, MIT), 256K context, f16 KV cache - the ONLY cache
rem  type this architecture accepts, fp8 included, see "KV CACHE" - flash-attn,
rem  port 8082, and it leaves >= 4096 MiB of VRAM and >= 8 GiB of RAM free.
rem
rem  Engine:  llama-server.exe + DLLs in THIS folder (kept current by update.bat,
rem           build b12977 knows the "kimi-linear" architecture and ships the
rem           KDA kernels in ggml-cuda.dll).
rem  Weights: C:\Transfer\Models\kimi\moonshotai_Kimi-Linear-48B-A3B-Instruct-Q6_K.gguf
rem           40460212128 bytes - ONE file, no second shard, no .part leftover.
rem
rem  PORT 8082 is SHARED with ZZZ_LLAMA_QWEN4_IQ4_XS.bat: two weights, one
rem  slot - the two starters are alternatives, never neighbours. The port
rem  preflight below refuses to start when 8082 is already taken, so they can
rem  never fight over it. Jack reaches whatever runs there through
rem  config/strata_servers.json (127.0.0.1:8082), so swapping Qwen4 for Kimi
rem  needs no config change.
rem
rem  WHAT THE MODEL IS - a hybrid: 27 blocks, of which only SEVEN carry real
rem  KV attention (blocks 3, 7, 11, 15, 19, 23, 26 - the ones whose
rem  kimi-linear.attention.head_count_kv entry is 1 instead of 0). Those seven
rem  are MLA: kv_lora_rank 512, key_length_mla 192, value_length_mla 128,
rem  rope.dimension_count 64, so a token stores 512+64 = 576 elements per MLA
rem  block instead of a key+value pair. The other TWENTY blocks are KDA (Kimi
rem  delta attention) - linear-attention blocks (ssm_a, ssm_conv1d_*,
rem  ssm_dt, ssm_f_*, ssm_g_*, ssm_beta, ssm_norm in the tensor table) whose
rem  state is a fixed-size matrix, so they do NOT grow with the token count.
rem  That is the whole reason 1M context is possible on one card.
rem
rem  FFN - block 0 is the single dense leading block (feed_forward_length 9216).
rem  Blocks 1..26 are the MoE: expert_count 256, expert_used_count 8,
rem  expert_group_used_count 1, expert_feed_forward_length 1024, plus ONE
rem  always-on shared expert (ffn_*_shexp, stored Q8_0) and a routed scaling
rem  factor of 2.446. Per block the 256 experts weigh 1486 MB, the shared
rem  expert + gate_inp + norms another 12 MB - so ~38.6 GB of the 40.46 GB file
rem  IS the expert stack. Only 8 of 256 fire per token, which keeps generation
rem  cheap in compute, but the bytes still have to be somewhere: VRAM or RAM.
rem
rem  ctx - native window is 1,048,576 tokens (kimi-linear.context_length) with
rem  rope.freq_base 10000 and NO rope scaling of any kind. 256K below is a
rem  quarter of that, so nothing is capped and no YaRN/rope-scale is needed.
rem
rem  KV CACHE - f16, and f16 is the floor: fp8 does NOT work on this model and
rem  no build will make it work, because the refusal is by architecture, not by
rem  build. Measured on build b12977 with -c 4096:
rem    -ctk f8_e4m3 -ctv f8_e4m3
rem      "FP8 cache is not supported for architecture 'kimi-linear'"
rem    (the type itself exists - this build lists f32, f16, bf16, f8_e4m3,
rem    q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1 for -ctk/-ctv - but the engine
rem    refuses fp8 for MLA/hybrid architectures like this one. bf16 loads and
rem    saves exactly nothing, it is the same 2 bytes per element; f32 doubles
rem    to 4.4 GiB and is strictly worse.)
rem    -ctk q8_0 -ctv q8_0   (also q4_0, q5_1, iq4_nl - all measured)
rem      "V cache type q8_0 with block size 32 does not divide n_embd_head_v=72"
rem      kimi-linear.attention.value_length is 72 (head_dim 72 x 32 heads = the
rem      2304 embedding) and every quantized type here has block size 32, so
rem      none of them can ever divide it.
rem    -ctk q8_0 -ctv f16     (K alone would be legal: 576 = 18 x 32)
rem      "model does not support different K (q8_0) and V (f16) cache types"
rem  So -ctk f16 -ctv f16 is what stays. What that costs, for the seven MLA
rem  blocks (576 K + 72 V elements, 2 B each, 8.86 KiB per token):
rem      65536  ctx -> ~0.55 GiB
rem      262144 ctx -> ~2.21 GiB   (the default here)
rem      1048576 ctx -> ~8.8 GiB   (native; needs NCMOE up by 4-5 to fit)
rem  The twenty KDA blocks add a constant few hundred MB of state, independent
rem  of ctx. If the 2.21 GiB has to shrink, the ONLY lever left is CTX itself
rem  (128K = 1.10 GiB, 64K = 0.55 GiB) - not the cache type. Weigh that against
rem  the experts: they own ~24 GB of the card and the cache is ~2 GB of it.
rem
rem  VRAM - 40.46 GB of weights on a 32 GiB RTX 5090 cannot fit, so part of the
rem  expert stack must stay in host RAM. Measured sizes from the GGUF tensor
rem  table: experts 1486 MB per MoE block, attention/SSM + shared expert +
rem  norms ~45 MB per block, embeddings + output 619 MB, i.e. ~1.88 GB of
rem  non-expert weights in total. NCMOE moves the experts of the first N blocks
rem  to RAM, one block = 1486 MiB of VRAM, and they are still mmap'ed from the
rem  file, so that part lives in host page cache (64 GiB here).
rem
rem  RESERVES - while this server runs, 4096 MiB of VRAM and 8 GiB of RAM have
rem  to stay free for everything else. Measured on this box with the idle
rem  desktop (1366 MiB) in use, -c 262144, f16 KV, nvidia-smi right after
rem  "listening on" - the "VRAM used" column is model-only, desktop excluded:
rem      NCMOE   VRAM used   VRAM free   RAM available   verdict
rem        12     27497 MiB    4694 MiB     28.1 GiB      too tight (598 MiB over the reserve)
rem        13     26102 MiB    6089 MiB     29.2 GiB      first value that really holds 4 GiB
rem        14     24583 MiB    7608 MiB     30.2 GiB      safer, ~7% slower generation
rem  NCMOE is therefore the REQUESTED offload, not a promise the card can meet:
rem  it was measured on an idle desktop. The preflight below measures the card
rem  first and raises NCMOE by exactly the shortfall (one step = 1486 MiB) up to
rem  NCMOE_MAX=26, i.e. every expert block in host RAM. A card that is busy with
rem  a browser or another GPU process therefore still starts, just more
rem  offloaded; the start is refused only when even 26 cannot keep the reserve.
rem  Tuning loop:
rem    - OOM at load or on the first long prompt -> NCMOE += 1 (frees ~1486 MiB,
rem      costs speed); the preflight does that by itself, and it refuses to
rem      start only when even NCMOE=26 cannot keep the 4096 MiB reserve.
rem    - NCMOE below 13 breaks the reserve: 10 loads (30195 MiB used, ~2.0 GB
rem      free) but leaves nothing for the desktop, and 8 asks for more VRAM
rem      than the card has.
rem    - NCMOE=0 needs ~41 GB of VRAM - impossible on this card, do not try.
rem  The offloaded experts are still mmap'ed from the file, so the ~17.8 GB in
rem  host RAM is really page cache: the machine must have that much spare RAM
rem  or the CPU side starts reading from disk per token and tg collapses to
rem  single digits.
rem
rem  MOECACHE (MiB) gives the CPU-resident experts a GPU-side cache with
rem  --moe-cache-mib - a real speedup on the offloaded part, but it is taken
rem  OUT of the VRAM budget above, so leave it empty until the model loads and
rem  you can see how much is left.
rem
rem  gpu - -ngl 99 = every layer on the card, minus the expert tensors of the
rem  first NCMOE blocks. -fa on keeps the MLA blocks on the flash-attention
rem  path (fattn_mla in this build).
rem  cpu - 22 physical cores (Xeon E5-2699 v4): -t 22 for generation (memory
rem  bound, gains nothing from SMT), -tb 44 for prompt ingestion - the faster
rem  the CPU streams the offloaded experts, the less the offload costs.
rem
rem  template - the GGUF carries moonshot's own chat template (tokenizer.pre
rem  kimi-k2). Turns are <|im_user|>user<|im_middle|>...<|im_end|>,
rem  <|im_assistant|>assistant<|im_middle|> opens the reply, eos_token_id is
rem  163585 (<|im_end|>), bos is 163584 and padding 163839. --jinja makes
rem  llama-server use that template, which keeps the stop token exact and
rem  unlocks native tool calling: the template renders the tool schemas as
rem  <|im_system|>tool_declare<|im_middle|>[...]<|im_end|> and the model answers
rem  with <|tool_calls_section_begin|><|tool_call_begin|>... blocks, so tool
rem  schemas travel as a tool block instead of prompt text. JINJA=0 switches it
rem  off (builtin fallback - expect wrong turn markers and runaway generation).
rem
rem  reasoning - this is an INSTRUCT model with no thinking channel: the
rem  template has no <think> section, so the answer comes straight back in
rem  message.content and there is no -rea switch in the command line below.
rem
rem  sampling - the GGUF ships NO general.sampling.* block, so the numbers come
rem  from moonshot's own instruct guidance rather than from the file: temp 0.6,
rem  top_p 0.95. top-k 20 is left at the llama.cpp neighbourhood the sibling
rem  starters use, min-p is spelled out as 0.0 because the engine default is
rem  0.05, and repeat-penalty stays at 1.0 = off (anything above 1.0 eats the
rem  grammatical backbone inside the penalty window). Raise TEMP towards 0.8
rem  only for creative writing; for tool calling stay at 0.6.
rem
rem  no draft model - unlike the Qwen4 files there is NO MTP/nextn head in this
rem  GGUF (the tensor table ends at ffn_up_shexp per block), so --spec-type
rem  draft-mtp is not an option here and no speculative decoding is configured.
rem
rem  load mode - left at the engine default (mmap): the 40.46 GB file is read
rem  from disk on demand instead of being copied into 40 GB of RAM first, and
rem  the offloaded experts come from the same page-cache mapping. Add
rem  LOADARGS=-lm mmap to keep it explicit; do NOT use -lm none here.
rem
rem  Usage:
rem    ZZZ_LLAMA_KIMI_LINEAR_48B_A3B_Q6_K.bat            start, foreground
rem    ZZZ_LLAMA_KIMI_LINEAR_48B_A3B_Q6_K.bat check      run the checks, print the command
rem    extra arguments are passed through:  ZZZ_LLAMA_KIMI_LINEAR_48B_A3B_Q6_K.bat --temp 0.8
rem ===========================================================================

set "ROOT=%~dp0"
set "MODE=%~1"

rem ---- the model this file starts (absolute, on C:) --------------------------
set "GGUFDIR=C:\Transfer\Models\kimi"
set "MODEL=%GGUFDIR%\moonshotai_Kimi-Linear-48B-A3B-Instruct-Q6_K.gguf"
rem Exact file size as delivered by the download (single file, no shard 2).
set "MODEL_BYTES=40460212128"

rem ---- serving knobs ---------------------------------------------------------
set "PORT=8082"
set "HOST=0.0.0.0"
set "CTX=262144"
rem KV cache: f16 is the only type this architecture accepts - fp8 (f8_e4m3) is
rem refused by name for kimi-linear, every quantized type fails the 32-block vs
rem value_length 72 test, and K/V may not differ. See "KV CACHE" in the header.
set "KVK=f16"
set "KVV=f16"
set "TEMP=0.6"
set "REPEAT=1.0"
set "TOPK=20"
set "TOPP=0.95"
set "MINP=0.0"
set "PRES=0.0"
set "JINJA=1"
set "THREADS=22"
set "THREADSB=44"
set "NGL=99"
rem NCMOE = how many leading blocks keep their 256 experts in host RAM.
rem One step frees ~1486 MiB of VRAM and costs speed. 12 is what an idle card
rem carries (13 is the first value with a real 4 GiB cushion) - see the
rem RESERVES table in the header for 12 / 13 / 14. The preflight below raises
rem it automatically when the free VRAM cannot hold this value plus the
rem reserve, so keep the request low and let it adapt to the card.
set "NCMOE=12"
set "MOECACHE="
rem Reserves that must stay untouched while this server runs. The preflight
rem below keeps them by raising NCMOE first, and only refuses to start when
rem even the maximum NCMOE cannot.
set "VRAM_RESERVE=4096"
rem Measured for NCMOE=13 / 262144 ctx / f16 KV: 26102 MiB used incl. the 1366
rem MiB idle desktop, i.e. 24736 MiB for the model itself. One NCMOE step
rem moves 1486 MiB of experts off the card.
set "VRAM_BASE_MIB=24736"
set "RAM_RESERVE_GB=8"
rem Batch sizes size PROMPT ingestion, not tokens/sec. Bigger ubatch helps here
rem because the experts stream from RAM, so keep 2048/512.
set "BATCH=2048"
set "UBATCH=512"
set "LOADARGS="
set "PARALLEL=1"
set "ALIAS=kimi-linear-48b-a3b-instruct-q6-k"

set "EXE=%ROOT%llama-server.exe"
set "BUILD=?"
if exist "%ROOT%.llama_build" for /f "usebackq delims=" %%v in ("%ROOT%.llama_build") do set "BUILD=%%v"

rem ---- preflight -------------------------------------------------------------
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
    echo      is !GOT1! bytes, the release file is %MODEL_BYTES%. Partial download.
    pause
    exit /b 2
)

rem ---- VRAM and RAM reserves ------------------------------------------------
rem 4096 MiB of VRAM and 8 GiB of RAM must stay free while this server runs.
rem NCMOE is only the REQUESTED offload: when the card cannot hold that plus the
rem reserve, the shortfall is covered by raising NCMOE here (one step = 1486 MiB
rem of experts to host RAM) instead of refusing to start. Refusal is left for
rem the case where even NCMOE_MAX (= 26, every expert block in RAM) is not
rem enough. nvidia-smi is read through a throw-away file in this folder: its "="
rem query syntax does not survive being inlined into a for /f command.
set "NCMOE_CFG=%NCMOE%"
set "NCMOE_MAX=26"
set "VRAM_AUTO=0"
set /a VRAM_MODEL_MIB=%VRAM_BASE_MIB%-(%NCMOE%-13)*1486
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
    set /a "VRAM_STEPS=(!VRAM_MODEL_MIB!-!VRAM_ALLOWED!+1485)/1486"
    set /a NCMOE=!NCMOE!+!VRAM_STEPS!
    if !NCMOE! GTR %NCMOE_MAX% set /a NCMOE=%NCMOE_MAX%
    set /a "VRAM_MODEL_MIB=%VRAM_BASE_MIB%-(!NCMOE!-13)*1486"
    if !VRAM_MODEL_MIB! LSS 0 set "VRAM_MODEL_MIB=0"
    set "VRAM_AUTO=1"
)
if !VRAM_MODEL_MIB! GTR !VRAM_ALLOWED! (
    set /a VRAM_NEED=!VRAM_MODEL_MIB!+%VRAM_RESERVE%
    echo  [x] VRAM: !FREEVRAM! MiB free, even -ncmoe %NCMOE_MAX% still needs !VRAM_MODEL_MIB! MiB
    echo      for the model plus the %VRAM_RESERVE% MiB reserve = !VRAM_NEED! MiB.
    echo      Every expert block is already in RAM - close whatever holds the card,
    echo      or lower CTX in this file - the f16 KV cache is the only other lever.
    pause
    exit /b 6
)
echo  [ok] VRAM !FREEVRAM! MiB free   model ~!VRAM_MODEL_MIB! MiB   reserve %VRAM_RESERVE% MiB kept
if "!VRAM_AUTO!"=="1" echo  [auto] NCMOE %NCMOE_CFG% -^> !NCMOE! ^(only !FREEVRAM! MiB free, +!VRAM_STEPS! step^(s^) of ~1486 MiB^)
:vram_checked
set "FREERAM_GB="
for /f "tokens=1 delims=.," %%a in ('powershell -NoProfile -Command "$m=Get-CimInstance Win32_OperatingSystem;$m.FreePhysicalMemory/1048576" 2^>nul') do if not defined FREERAM_GB set "FREERAM_GB=%%a"
if defined FREERAM_GB echo %FREERAM_GB%|findstr /r /c:"^[0-9][0-9]*$" >nul || set "FREERAM_GB="
if defined FREERAM_GB (
    if !FREERAM_GB! LSS %RAM_RESERVE_GB% (
        echo  [x] RAM: only !FREERAM_GB! GiB free, %RAM_RESERVE_GB% GiB must stay free.
        echo      The NCMOE experts are mmap'ed and need ~%NCMOE% x 1486 MB of host page cache.
        pause
        exit /b 7
    )
    echo  [ok] RAM  !FREERAM_GB! GiB free   reserve %RAM_RESERVE_GB% GiB kept
) else (
    echo  [note] free RAM not readable - RAM reserve not checked
)

rem An auto-raised NCMOE lives in host page cache, so warn when RAM is thin.
if not "%VRAM_AUTO%"=="1" goto ram_noted
if not defined FREERAM_GB goto ram_noted
set /a NCMOE_RAM_GB=%NCMOE%*1486/1024
if !FREERAM_GB! LSS !NCMOE_RAM_GB! echo  [note] NCMOE !NCMOE! keeps ~!NCMOE_RAM_GB! GiB of experts in page cache, only !FREERAM_GB! GiB RAM free - the CPU side may read from disk per token.
:ram_noted

rem ---- is the port free? -----------------------------------------------------
rem 8082 is shared with ZZZ_LLAMA_QWEN4_IQ4_XS.bat: one model at a time.
for /f "tokens=5" %%a in ('netstat -ano ^| findstr LISTENING ^| findstr ":%PORT%"') do (
    echo  [x] Port %PORT% is already taken by PID %%a - Qwen4-35B-A3B IQ4_XS or another llama-server.
    echo      Stop it first, then start this one:
    echo        taskkill /PID %%a /F
    pause
    exit /b 5
)

set "LANIP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do if not defined LANIP set "LANIP=%%a"
if defined LANIP set "LANIP=!LANIP: =!"

rem ---- optional groups -------------------------------------------------------
set "MOEARGS="
if defined MOECACHE if not "%MOECACHE%"=="0" set "MOEARGS=--moe-cache-mib %MOECACHE%"
set "JINJAARGS="
if "%JINJA%"=="1" set "JINJAARGS=--jinja"

set /a CTXK=%CTX%/1024
set /a EXPRAM_GB=%NCMOE%*1486/1024
set "VRAM_LEFT=?"
if defined FREEVRAM set /a VRAM_LEFT=FREEVRAM-VRAM_MODEL_MIB

set "ARGS=-m "%MODEL%" --alias "%ALIAS%" --host %HOST% --port %PORT% %JINJAARGS% -c %CTX% -ctk %KVK% -ctv %KVV% -fa on -ngl %NGL% -ncmoe %NCMOE% %MOEARGS% -t %THREADS% -tb %THREADSB% -b %BATCH% -ub %UBATCH% %LOADARGS% --temp %TEMP% --top-k %TOPK% --top-p %TOPP% --min-p %MINP% --presence-penalty %PRES% --repeat-penalty %REPEAT% -np %PARALLEL%"

echo.
echo  ============================================================
echo   llama-server   %ALIAS%
echo   engine     build %BUILD%   %EXE%
echo   model      %MODEL%
echo              ^(40.46 GB, Q6_K, MIT, kimi-linear, 48B total / 8 of 256 experts, 7 MLA + 20 KDA blocks^)
echo   context    %CTX% tokens ^(%CTXK%K^)   KV %KVK%/%KVV%   flash-attn on   native 1M, no rope scaling
echo   batch      -b %BATCH% / -ub %UBATCH%   ^(prompt ingestion only, not tokens/sec^)
echo   sampling   temp %TEMP%   top-k %TOPK%   top-p %TOPP%   min-p %MINP%
echo              presence-penalty %PRES%   repeat-penalty %REPEAT%
if "%JINJA%"=="1" echo   template   --jinja ^(GGUF kimi template, tools + im_end stop token^)
if not "%JINJA%"=="1" echo   template   builtin fallback, no --jinja
echo   cpu        -t %THREADS% generation / -tb %THREADSB% prompt
if "%NCMOE%"=="0" echo   gpu        -ngl %NGL%   -ncmoe 0 ^(every expert tensor in VRAM - will not fit^)
if not "%NCMOE%"=="0" echo   gpu        -ngl %NGL%   -ncmoe %NCMOE% ^(experts of first %NCMOE% blocks in RAM, ~%EXPRAM_GB% GB^)
if defined MOECACHE if not "%MOECACHE%"=="0" echo   moecache   %MOECACHE% MiB ^(taken out of the VRAM budget^)
echo   mtp        none in this file ^(no MTP/nextn head in the GGUF^)
echo   slots      %PARALLEL%
echo   vram       ~%VRAM_MODEL_MIB% MiB for the model   ~%VRAM_LEFT% MiB will stay free ^(reserve %VRAM_RESERVE% MiB^)
echo   ram        ~%EXPRAM_GB% GB of experts in host page cache   %RAM_RESERVE_GB% GiB kept free
echo   cache      f16 only - fp8 is refused by the engine for kimi-linear, every 32-block quant fails on value_length 72
echo   listening  http://%HOST%:%PORT%   local network: http://%LANIP%:%PORT%
echo   OpenAI     http://%LANIP%:%PORT%/v1/models
echo   web ui     http://%LANIP%:%PORT%/
echo   note      port 8082 is shared with ZZZ_LLAMA_QWEN4_IQ4_XS.bat - run one model
echo  ============================================================
echo.

if /i "%MODE%"=="check" (
    echo  [check] command:
    echo    "%EXE%" %ARGS% %2 %3 %4 %5
    echo  [check] done - nothing started.
    exit /b 0
)

rem ---- start (foreground; Ctrl+C stops it) -----------------------------------
cd /d "%ROOT%"
"%EXE%" %ARGS% %2 %3 %4 %5

echo.
echo  llama-server exited (code %ERRORLEVEL%).
pause
endlocal
