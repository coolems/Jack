"""SERVER UI backend package - FastAPI app + JSON config routers for the SERVER app.

Modules:
    app.py         create_server_ui_app() - routers, static tree, index page
    store.py       JSON data-file helpers (config/*.json)
    api_keys.py    /api/api-keys     config/.api_keys.json CRUD
    profiles.py    /api/profiles     config/profiles.json CRUD
    servers.py     /api/servers/*    llama / strata / deepseek / openai server lists + probe
    runtime.py     ServerRuntime - provider + relay lifecycle (start/stop/status)
    providers.py   /api/providers    backend switch, fleet health, relay controls
    logs.py        /api/logs         live ring buffer, log files, log mode
    setup.py       /api/setup/*      first-run wizard (status, start, job progress)
"""
