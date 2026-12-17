"""First-run setup helpers for the SERVER (used by the Server UI Setup wizard).

The console ZZZ_initial_init flow is gone. app/server_ui/setup.py runs the callable steps
in utils/init_setup/steps.py (GPU detect -> quant menu -> llama.cpp download -> model /
mmproj / OCR downloads -> credentials + config wiring -> license) and reports progress to
the Setup tab. Every module here is STDLIB-ONLY: no server config-package imports.

Module map:
    constants.py   verified URLs / sizes / quant table (HuggingFace + GitHub; Windows + Linux)
    errors.py      InitError
    paths.py       SERVER ROOT + providers dir + CLIENT_UI_PORT reader (text parse, no imports)
    ui.py          console helpers + tiny json write helper
    gpu.py         nvidia-smi detection + VRAM tier table
    downloads.py   resumable HTTP download engine + flat zip / tar.gz extraction
    llama.py       llama.cpp binary install (pinned build, per platform)
    models.py      quant table lookup + model / mmproj / OCR downloads
    wiring.py      config wiring (API keys, profiles, context window)
    licensing.py   license_state.json writer (save_choice)
    steps.py       callable step functions the Setup wizard calls
"""
