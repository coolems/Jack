#!/usr/bin/env bash
# COOLEMS SERVER launcher (Linux).
#   ./ZZZ_SERVER.sh                       -> UI over HTTP on 127.0.0.1:8800 (+ relay)
#   ./ZZZ_SERVER.sh --auto                -> install what is missing, then start (no questions)
#   ./ZZZ_SERVER.sh --headless            -> relay only, no UI
# Args are passed through to code.py (provider=, --port, --ui-host, --ui-port, log=...).
set -euo pipefail

usage() {
  cat <<'EOF'
COOLEMS SERVER launcher (Linux)

Usage: ./ZZZ_SERVER.sh [options]

  (no options)        start the SERVER app UI over HTTP (127.0.0.1:8800) + relay
  --auto              install anything missing first (llama.cpp binaries, best model
                      for this machine, OCR model, provider configs, admin API key,
                      profiles, license) without asking, set the chosen provider to
                      auto_start and then start normally (relay + provider up). Anything
                      already present is left untouched. The admin client (email +
                      API key) is logged.
  --headless          relay only, no UI (also: headless=1)
  provider=NAME       local | deepseek | openai | dynamic (legacy llama|strata = local)
  --port N / port=N   WS relay port (COOLEMS_DIRECT_WS_PORT)
  --ui-host HOST      UI HTTP bind host (default 127.0.0.1; 0.0.0.0 for LAN)
  --ui-port N         UI HTTP port (default 8800)
  log=min|med|full    log verbosity (env COOLEMS_LOG_MODE)
  --help, -h          this help

Examples:
  ./ZZZ_SERVER.sh                      UI (browser / ssh -L 8800:127.0.0.1:8800 host) + relay
  ./ZZZ_SERVER.sh --auto               first start on a new machine, no questions
  ./ZZZ_SERVER.sh --auto --headless    unattended server (relay only)
EOF
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
esac

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [ ! -x "venv/bin/python" ]; then
  echo "[VENV] Creating virtual environment in venv/ ..."
  python3 -m venv venv
fi

# shellcheck disable=SC1091
source venv/bin/activate
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" || {
  echo "[ERROR] COOLEMS SERVER needs Python 3.12 or newer."; exit 1; }

pip install -q -r requirements.txt
exec python code.py "$@"
