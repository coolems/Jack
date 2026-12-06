"""ZZZ provider updater - refreshes ONE pinned provider build into its code/ folder.

Entry points: providers\\llama\\ZZZ_LLAMA_UPDATE.bat and providers\\basalt\\
ZZZ_BASALT_UPDATE.bat find Python >= 3.12 and hand off here with a provider name.

STDLIB-ONLY (no pip packages, no venv needed) - same contract as utils/zzz_init.py.
  llama  : re-downloads the PINNED build (constants.LLAMA_BUILD), replaces whatever sits
           in providers/llama/code/, records the build in code/.llama_build.
  basalt : fetches the NEWEST GitHub release archive and mirrors ONLY its runtime folders
           (bin serve tools data docs) into providers/basalt/code/ - never touches the
           legacy flat tree, so a running engine keeps working until you restart it.
"""

import argparse
import os
import sys

# Ensure the repo ROOT is on sys.path so `utils.init_setup` resolves no matter where this
# script is launched from (the .bat runs it as a plain file).
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # <repo>/utils/zzz_llama_update.py -> <repo>
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def main() -> int:
    p = argparse.ArgumentParser(prog="zzz_llama_update.py", description="Refresh one provider's code/ folder.")
    p.add_argument("provider", choices=("llama", "basalt"), nargs="?", default="llama")
    args = p.parse_args()

    print()
    print("=" * 60)
    print(f"   COOLEMS - ZZZ {args.provider} updater")
    print("=" * 60)
    print()

    if args.provider == "llama":
        return _update_llama()
    return _update_basalt()


def _update_llama() -> int:
    from utils.init_setup.constants import LLAMA_BUILD
    from utils.init_setup.errors import InitError
    from utils.init_setup.gpu import detect_gpu
    from utils.init_setup.llama import install_llama_libs
    from utils.init_setup.ui import info, ok, warn

    gpu_name, _vram_mb = detect_gpu()
    if gpu_name:
        info(f"GPU detected: {gpu_name} -> CUDA build will be installed.")
    else:
        warn("No NVIDIA GPU detected -> CPU build will be installed.")
    info(f"Pinned build: {LLAMA_BUILD}")
    try:
        install_llama_libs(gpu_name, force=True)
    except InitError as e:
        print()
        warn(str(e))
        return 1
    ok("Update finished - llama-server.exe ready in providers\\llama\\code\\")
    return 0


def _update_basalt() -> int:
    from utils.init_setup.basalt import basalt_present, mirror_latest_release_into_code
    from utils.init_setup.errors import InitError
    from utils.init_setup.ui import error, info, ok, warn

    if not basalt_present():
        warn("providers\\basalt does not exist on this machine - nothing to update.")
        return 1
    try:
        new_ver = mirror_latest_release_into_code()
    except InitError as e:
        print()
        error(str(e))
        return 1
    ok(f"Update finished - Basalt v{new_ver} mirrored into providers\\basalt\\code\\")
    info("The legacy flat folders were NOT touched (a running engine holds them). Restart")
    info("Basalt, then delete the unused flat bin\\ serve\\ tools\\ data\\ docs\\ by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())