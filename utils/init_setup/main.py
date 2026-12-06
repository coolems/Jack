"""The step-by-step init flow (main entry).

ONLY TWO QUESTIONS AT INIT: the LICENSING choice and, at the very end, WHAT TO START.
Everything else runs on defaults: nvidia-smi decides the engine (RTX 5090-class -> Basalt
with its NVFP4 pack; any other card / CPU-only -> llama.cpp with its automatic quant pick),
llama binaries go into providers/llama/code/, mmproj + GLM-OCR downloads happen silently,
and config wiring never overwrites an admin's file. Re-running init is always safe.
"""

import os
import secrets
import shutil
import sys

from .constants import (BASALT_PACKS, HF_MMPROJ_FILE, LLAMA_BUILD, MMPROJ_SIZE, MIN_PYTHON,
                        OCR_FILES, RG_RUNTIME_NAME)
from .errors import InitError
from .gpu import choose_engine, detect_gpu
from .llama import install_llama_libs
from .models import download_model_files, pick_default_quant
from .paths import ROOT, _read_client_ui_port
from .ripgrep import install_ripgrep
from .ui import header, human, info, line, ok, warn, ask_yn, _utf8_console
from .wiring import wire_configs

try:                                  # Basalt is optional - only set up when the folder exists
    from .basalt import basalt_present, copy_binaries_to_code, download_default_packs, pack_present
except ImportError:                   # pragma: no cover - defensive for stripped clones
    def basalt_present() -> bool: return False
    def copy_binaries_to_code(force: bool = False) -> None: pass
    def download_default_packs() -> None: pass
    def pack_present(fname: str, size: int) -> bool: return False


def _ask_what_to_start() -> str:
    """The ONLY non-license question of init: what should be started right now?"""
    print()
    while True:
        val = input(
            "  What do you want to start NOW?\n"
            "      [1] Server only   (ZZZ_SERVER.bat)\n"
            "      [2] Client only   (CLIENT\\ZZZ_CLIENT.bat)\n"
            "      [3] Both          (server first, then client)\n"
            "      [S] Skip / nothing for now\n"
            "  Choice [Enter = 3]: "
        ).strip().lower()
        if val == "":
            return "both"
        if val in ("1", "server"):
            return "server"
        if val in ("2", "client"):
            return "client"
        if val in ("3", "both"):
            return "both"
        if val in ("s", "skip"):
            return "skip"
        warn("Please enter 1, 2, 3 or S")


def main() -> int:
    _utf8_console()
    if sys.version_info < MIN_PYTHON:
        print(f"\n  [ERROR] Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required (you have "
              f"{sys.version_info.major}.{sys.version_info.minor}).")
        print("  Install it from https://www.python.org/downloads/ and re-run.\n")
        return 2

    print()
    print(line("="))
    print("   COOLEMS - ZZZ initial init (fresh-clone setup)")
    print(f"   Repo root: {ROOT}")
    print(line("="))

    if not os.path.isdir(os.path.join(ROOT, "providers", "llama")) or \
       not os.path.isfile(os.path.join(ROOT, "config", "config.py")):
        raise InitError("This does not look like the COOLEMS repo root. Run ZZZ_initial_init.bat from the cloned repo.")

    try:
        # ---- STEP 1: GPU detection + engine decision (AUTOMATIC) ---------------
        header("STEP 1 - HARDWARE DETECTION & ENGINE CHOICE")
        gpu_name, vram_mb = detect_gpu()
        if gpu_name:
            ok(f"GPU: {gpu_name} ({human(vram_mb)} VRAM)")
        else:
            warn("No NVIDIA GPU found via nvidia-smi. Continuing in CPU-only mode (slow).")
        basalt_on_disk = basalt_present()
        engine = choose_engine(gpu_name, vram_mb)
        if engine == "basalt" and not basalt_on_disk:
            info("RTX 5090-class card detected but no providers\\basalt folder exists - falling back to llama.cpp.")
            engine = "llama"
        if engine == "basalt":
            ok("Engine choice (automatic): BASALT - Qwen4-35B-A3B NVFP4 pack "
               "(no llama model download on this machine)")
        else:
            quant_entry, tier = pick_default_quant(gpu_name, vram_mb)
            q_label, _q_fname, q_size, _q_repo = quant_entry
            ok(f"Engine choice (automatic): LLAMA.CPP - Qwen3.8-27B-{q_label} "
               f"({human(q_size)}) - context target {tier['ctx']} tokens")

        # ---- STEP 2a: disk pre-check (everything downloads by default) --------
        header("STEP 2a - DISK CHECK")
        need = 0
        if engine == "llama":
            need += q_size + MMPROJ_SIZE + sum(s for _f, s in OCR_FILES)
            if not os.path.exists(os.path.join(ROOT, "providers", "llama", "code", "llama-server.exe")):
                need += 1_500_000_000          # rough size of the CUDA binary set
        else:
            missing_packs = [s for _l, _r, f, s in BASALT_PACKS if not pack_present(f, s)]
            need += sum(missing_packs)
            from .basalt import code_dir as _b_code_dir
            if not os.path.isdir(_b_code_dir()):
                need += 400_000_000            # rough size of bin+serve+tools+data+docs mirror
        need = int(need * 1.25)
        free = shutil.disk_usage(ROOT).free
        if free < need:
            raise InitError(
                f"Not enough disk space: need ~{human(need)} free on the drive holding this repo, "
                f"only {human(free)} available. Free up space and re-run init (downloads resume where they stopped)."
            )
        ok(f"Disk space OK ({human(free)} free, ~{human(need)} needed)")

        # ---- STEP 3: engine binaries ------------------------------------------
        if engine == "llama":
            header("STEP 3 - LLAMA.CPP BINARIES (providers\\llama\\code)")
            install_llama_libs(gpu_name)

        header("STEP 3b - SEARCH ENGINE (RIPGREP)")
        install_ripgrep()

        if engine == "basalt":
            header("STEP 3c - BASALT BINARIES (providers\\basalt\\code)")
            copy_binaries_to_code()        # ---- THE ONLY MODEL QUESTION: download the default model(s)? -----------
        want_models = ask_yn("Download the DEFAULT MODELS now? (resumable; Ctrl+C keeps partial progress)", True)
        if not want_models:
            info("Skipped - re-run ZZZ_initial_init.bat any time to fetch them later.")

        ctx = {"root": ROOT}
        if want_models and engine == "llama":
            header("STEP 4 - MODEL DOWNLOADS (providers\\llama\\models)")
            ctx.update({
                "quant_entry": quant_entry,
                "tier": tier,
                "want_ocr": True,
                "models_root": os.path.join(ROOT, "providers", "llama", "models"),
                "model_folder": os.path.join(ROOT, "providers", "llama", "models", f"qwen38-27b-{q_label.lower()}"),
            })
            download_model_files(ctx)
        elif want_models and engine == "basalt":
            header("STEP 4 - BASALT PACK DOWNLOADS (providers\\basalt\\models)")
            download_default_packs()

        # ---- credentials + config wiring --------------------------------------
        header("STEP 5 - CREDENTIALS & CONFIG WIRING")
        email = "admin@localhost"          # fixed default - NOT asked at init anymore
        api_key = secrets.token_hex(32)
        ctx.update({"email": email, "api_key": api_key})
        wire_configs(ctx)

        # ---- LICENSING (the ONLY part of init that asks anything) -------------
        header("STEP 6 - LICENSING")
        from .licensing import run_licensing_step
        ctx["license"] = run_licensing_step()

        # ---- FINAL REPORT -------------------------------------------------------
        header("INIT COMPLETE")
        print()
        if engine == "llama":
            ok(f"llama.cpp {LLAMA_BUILD}:      providers\\llama\\code\\llama-server.exe")
            rg_exe = os.path.join(ROOT, "CLIENT", "tools", "runtimes", RG_RUNTIME_NAME, "rg.exe")
            if os.path.isfile(rg_exe):
                ok(f"ripgrep (search tools):   {rg_exe}")
            else:
                warn("ripgrep (SKIPPED - offline/SSL): grep + glob_files fetch it themselves on first use")
            if want_models:
                ok(f"Model:                        {ctx['model_path']}")
                info("MTP spec decoding auto-enables at server start - the head is baked into the "
                     "model file and detected from its GGUF header (no extra weights loaded)")
                ok(f"Vision projector (mmproj):    {os.path.join(ctx['model_folder'], HF_MMPROJ_FILE)}")
                if ctx.get("ocr_folder"):
                    ok(f"OCR model:                  {ctx['ocr_folder']}")
            else:
                info("Models were SKIPPED - re-run ZZZ_initial_init.bat to download them.")
        else:
            b_exe = os.path.join(ROOT, "providers", "basalt", "code", "bin", "basalt.exe")
            if os.path.isfile(b_exe):
                ok(f"Basalt binaries:              {b_exe}")
            else:
                warn("Basalt binaries:   code\\ mirror incomplete - restart Basalt, then run ZZZ_BASALT_UPDATE.bat")
            if want_models:
                for _l, _r, f, s in BASALT_PACKS:
                    p = os.path.join(ROOT, "providers", "basalt", "models", f)
                    (ok if os.path.isfile(p) else info)(f"Pack [{_l}]:                   {p}"
                                                        + ("" if os.path.isfile(p) else " (not downloaded yet)"))
            else:
                info("Packs were SKIPPED - re-run ZZZ_initial_init.bat to download them.")
            info("Start Basalt with providers\\basalt\\ZZZ_BASALT_CLI_QWEN4_NVFP4.bat.")
        lic = ctx.get("license") or {}
        if lic.get("choice") == "company":
            ok(f"License:                    COMPANY ({lic.get('company')}) - pending server confirmation; the UI badge shows the live status")
        else:
            ok("License:                    PRIVATE USE (no license needed)")
        print()
        ctx_tokens = tier["ctx"] if engine == "llama" else 185_000
        info(f"Context window set to {ctx_tokens} tokens (config/config.py) - matches your GPU tier.")
        ui_port = _read_client_ui_port()
        ui_url = f"https://127.0.0.1:{ui_port}/" if ctx.get("ui_certs_ok") else f"http://127.0.0.1:{ui_port}/"

        # ---- LAST QUESTION: what to start now ---------------------------------
        header("WHAT TO START NOW?")
        choice = _ask_what_to_start()
        step = 1
        if choice in ("server", "both"):
            info(f"  {step}. ZZZ_SERVER.bat   (first run creates the venv + installs deps - takes a few minutes)")
            info("         The local llama node starts automatically with the settings init wrote to")
            info("         config/llama_node.json. Admins who want custom nodes:")
            info("         utils/start_llama_node/ZZZ_LLAMA_NODE.bat (configure + start any node).")
            step += 1
        if choice in ("client", "both"):
            info(f"  {step}. CLIENT\\ZZZ_CLIENT.bat   (first run creates the venv)")
            step += 1
        if choice != "skip":
            info(f"  {step}. Open {ui_url} in a browser and log in:")
            info("         Settings -> Authentication: enter the EMAIL + KEY from 'YOUR UI CREDENTIALS',")
            info(f"         EMAIL:  {email}")
            info(f"         KEY:    {api_key}")
            print()
            info("         then press 'Set API Key' - it validates your credentials and refreshes the page automatically.")
        else:
            info("  Nothing started. Run ZZZ_SERVER.bat (and CLIENT\\ZZZ_CLIENT.bat) whenever you are ready,")
            info("  then open " + ui_url + " and log in with the EMAIL + KEY printed above.")
        if ctx.get("ui_certs_ok"):
            print()
            info(f"UI certificates: CLIENT will serve https://127.0.0.1:{_read_client_ui_port()}/ with a locally trusted CA.")
            info("   One-time import of the CA (CLIENT\\certs\\ca.crt) was printed above - do it once per PC.")
        print()
        return 0

    except InitError as e:
        print()
        warn(str(e))
        return 1
    except KeyboardInterrupt:
        print("\n\n  Aborted by user. Partial downloads are kept - re-run init to resume.\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())