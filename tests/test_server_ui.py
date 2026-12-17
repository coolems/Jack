"""Tests for the SERVER UI API (app/server_ui routers) on temp data files."""

import io
import json
import os

import pytest
from fastapi.testclient import TestClient

from app.server_ui import (
    allowed_tools, api_keys, blocked_libs, logs, profiles, provider_configs, providers,
    servers, store, setup as setup_mod,
)
from app.server_ui.app import create_server_ui_app
from app.server_ui.runtime import ServerRuntime

SAMPLE_PROFILES = {
    "admin": {"description": "all", "allowed_models": None, "max_parallel_slots": 4,
              "ocr_model": None, "allowed_tools": ["read_file"], "python_exec_blocked_libs": "",
              "max_rate_limit": 1000, "max_connections": 10, "show_provider_balance": True},
    "user": {"description": "basic", "allowed_models": ["m.gguf"], "max_parallel_slots": 1,
             "ocr_model": None, "allowed_tools": ["web_search"], "python_exec_blocked_libs": "",
             "max_rate_limit": 30, "max_connections": 1, "show_provider_balance": False},
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / ".api_keys.json").write_text("[]", encoding="utf-8")
    (cfg / "profiles.json").write_text(json.dumps(SAMPLE_PROFILES), encoding="utf-8")
    (cfg / "llama_servers.json").write_text("[]", encoding="utf-8")
    (cfg / "strata_servers.json").write_text("[]", encoding="utf-8")
    (cfg / "deepseek_servers.json").write_text("[]", encoding="utf-8")
    (cfg / "openai_servers.json").write_text("[]", encoding="utf-8")
    (cfg / "provider_dir.json").write_text(json.dumps({"providers_dir": ""}), encoding="utf-8")
    (cfg / "config.py").write_text(
        'SERVER_BACKEND: str = "dynamic"\nLOG_MODE: str = "min"\n'
        'USE_WEB_SERVER: Optional[str] = None\n'
        'WEB_RELAY_VERIFY_SSL_CERTS: bool = False\n'
        'WEB_RELAY_CERT_PIN_FINGERPRINT: str = ""\n',
        encoding="utf-8")

    keys_file = str(cfg / ".api_keys.json")
    prof_file = str(cfg / "profiles.json")

    monkeypatch.setattr(store, "API_KEYS_FILE", keys_file)
    monkeypatch.setattr(api_keys, "API_KEYS_FILE", keys_file)
    monkeypatch.setattr(store, "PROFILES_FILE", prof_file)
    monkeypatch.setattr(api_keys, "PROFILES_FILE", prof_file)
    monkeypatch.setattr(profiles, "PROFILES_FILE", prof_file)
    monkeypatch.setattr(providers, "CONFIG_PY_FILE", str(cfg / "config.py"))
    monkeypatch.setattr(providers, "PROVIDERS_DIR_FILE", str(cfg / "provider_dir.json"))
    monkeypatch.setattr(logs, "CONFIG_PY_FILE", str(cfg / "config.py"))
    monkeypatch.setattr(blocked_libs, "CONFIG_DIR", str(cfg))
    (cfg / "blocked_libs_admin.json").write_text(json.dumps(
        {"name": "blocked_libs_admin", "description": "admin", "modules": []}), encoding="utf-8")
    (cfg / "blocked_libs_regular_user.json").write_text(json.dumps(
        {"name": "blocked_libs_regular_user", "description": "regular",
         "modules": ["os", "subprocess"]}), encoding="utf-8")
    monkeypatch.setattr(allowed_tools, "CONFIG_DIR", str(cfg))
    (cfg / "allowed_tools_admin.json").write_text(json.dumps(
        {"name": "allowed_tools_admin", "description": "admin", "tools": []}), encoding="utf-8")
    (cfg / "allowed_tools_regular_user.json").write_text(json.dumps(
        {"name": "allowed_tools_regular_user", "description": "regular",
         "tools": ["read_file", "web_search"]}), encoding="utf-8")
    (cfg / "local_servers.json").write_text("[]", encoding="utf-8")
    for kind, fname in (("local_servers", "local_servers.json"),
                        ("deepseek", "deepseek_servers.json"), ("openai", "openai_servers.json")):
        monkeypatch.setitem(store.SERVER_FILES, kind, str(cfg / fname))
    prov_dir = tmp_path / "providers"
    prov_dir.mkdir()
    monkeypatch.setattr(provider_configs, "get_providers_dir", lambda: str(prov_dir))
    monkeypatch.setattr(logs, "LOGS_DIR", str(tmp_path / "logs"))
    (tmp_path / "logs").mkdir()

    # startup check: pretend first-run setup is needed so the app never autostarts the relay
    monkeypatch.setattr(setup_mod, "needs_setup_info", lambda: {
        "needs_setup": True, "reasons": ["test"], "warnings": [], "checks": {},
        "gpu": {"name": None, "vram_mb": None}, "tier": {}, "quants": [], "recommended": "",
    })

    app = create_server_ui_app(ServerRuntime())
    with TestClient(app) as c:
        yield c


def test_index_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "COOLEMS" in r.text
    assert "/static/ui/app.js" in r.text


def test_nav_has_providers_above_servers(client):
    html = client.get("/").text
    assert html.index('data-tab="providers"') < html.index('data-tab="servers"')


def test_nav_setup_sits_above_logs(client):
    html = client.get("/").text
    assert html.index('data-tab="servers"') < html.index('data-tab="setup"')
    assert html.index('data-tab="setup"') < html.index('data-tab="logs"')


def test_relay_ui_inside_collapsed_advanced_block(client):
    html = client.get("/").text
    assert '<details class="panel advanced" id="prov-advanced">' in html
    adv = html[html.index('id="prov-advanced"'):]
    adv = adv[:adv.index("</details>")]
    # collapsed by default (no open attribute) and holds both relay panels
    assert " open" not in adv.split(">", 1)[0]
    for el_id in ("prov-relay", "prov-start", "prov-stop", "wr-address", "wr-save"):
        assert 'id="' + el_id + '"' in adv
    # nothing relay-related left outside the Advanced block
    outside = html[:html.index('id="prov-advanced"')] + html[html.index("</details>", html.index('id="prov-advanced"')):]
    for el_id in ("prov-relay", "prov-start", "prov-stop", "wr-address", "wr-save"):
        assert 'id="' + el_id + '"' not in outside


def test_dashboard_relay_has_upload_info_and_address_config(client):
    """Dashboard Relay panel: relay-code upload info + the relay address config."""
    html = client.get("/").text
    dash = html[html.index('id="tab-dashboard"'):html.index('id="tab-setup"')]
    # the whole relay (status, start/stop, code upload, address config) sits inside a
    # collapsed Advanced block
    assert '<details class="panel advanced" id="dash-relay-advanced">' in dash
    adv = dash[dash.index('id="dash-relay-advanced"'):]
    adv = adv[:adv.index("</details>")]
    assert " open" not in adv.split(">", 1)[0]
    relay_ids = ("dash-relay-body", "dash-restart", "dash-stop", "dash-relay-upload",
                 "dash-wr-address", "dash-wr-save", "dash-wr-verify", "dash-wr-pin")
    for el_id in relay_ids:
        assert 'id="' + el_id + '"' in adv
    outside = dash[:dash.index('id="dash-relay-advanced"')] + dash[dash.index("</details>", dash.index('id="dash-relay-advanced"')):]
    for el_id in relay_ids:
        assert 'id="' + el_id + '"' not in outside
    js = client.get("/static/ui/dashboard.js").text
    # the info says the relay code must be uploaded to a public web server
    assert "web_server_relay/index.php" in js and "must be uploaded to your public web server" in js
    # the address config is loaded/saved through the web-relay endpoints
    assert "/api/web-relay" in js and "dash-wr-save" in js
    assert "relay_code_dir" in js and "dash-wr-address" in js


def test_runtime_restart_endpoint(monkeypatch):
    """POST /api/runtime/restart reboots the runtime; the dashboard offers Restart + Stop only."""
    import asyncio
    from fastapi import FastAPI
    from app.server_ui import providers as providers_mod

    calls = []

    class FakeRuntime:
        async def restart(self):
            calls.append("restart")
            return {"ok": True, "state": "starting"}

    mini = FastAPI()
    mini.include_router(providers_mod.create_providers_router(FakeRuntime()))
    with TestClient(mini) as c:
        r = c.post("/api/runtime/restart")
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "state": "starting"}
    assert calls == ["restart"]

    # ServerRuntime.restart() = stop() then start()
    rt = ServerRuntime()
    order = []
    monkeypatch.setattr(rt, "stop", lambda: asyncio.sleep(0, result=order.append("stop")))
    monkeypatch.setattr(rt, "start", lambda: asyncio.sleep(0, result=order.append("start")))
    asyncio.run(rt.restart())
    assert order == ["stop", "start"]


def test_dashboard_runtime_buttons_are_restart_and_stop(client):
    """Dashboard Advanced panel: Restart + Stop behind a confirmation modal, no plain Start."""
    html = client.get("/").text
    dash = html[html.index('id="tab-dashboard"'):html.index('id="tab-setup"')]
    assert 'id="dash-restart"' in dash and 'id="dash-stop"' in dash
    assert 'id="dash-start"' not in dash
    js = client.get("/static/ui/dashboard.js").text
    assert "/api/runtime/restart" in js and "/api/runtime/stop" in js
    assert "U.openModal({" in js and "'/api/runtime/start'" not in js


def test_providers_dir_edited_in_providers_tab(client):
    html = client.get("/").text
    # the editable providers-directory panel lives in the Providers tab (before Advanced)
    providers_tab = html[html.index('id="tab-providers"'):html.index('id="prov-advanced"')]
    assert 'id="prov-dir"' in providers_tab and 'id="prov-dir-save"' in providers_tab
    assert "Providers directory" in providers_tab
    # nothing left in the Setup tab
    js = client.get("/static/ui/setup.js").text
    assert "setup-prov-dir" not in js and "/api/providers/dir" not in js
    # input + save -> POST /api/providers/dir, handled by the Providers tab
    pjs = client.get("/static/ui/providers.js").text
    assert "prov-dir" in pjs and "/api/providers/dir" in pjs
    # the dashboard no longer has a Providers dir card
    djs = client.get("/static/ui/dashboard.js").text
    assert "Providers dir" not in djs
    r = client.get("/api/providers/dir")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["providers_dir"] and "dir_value" in data


def test_providers_dir_field_shows_active_folder(client, monkeypatch, tmp_path):
    from app import paths as paths_mod
    from config import config as cfgmod
    dir_json = tmp_path / "config" / "provider_dir.json"
    monkeypatch.setattr(paths_mod, "PROVIDERS_DIR_FILE", str(dir_json))

    # the input is pre-filled with the active folder (providers_dir from GET /api/providers/dir)
    js = client.get("/static/ui/providers.js").text
    assert "el.value = d.providers_dir" in js and "/api/providers/dir" in js

    default_dir = os.path.join(paths_mod.SERVER_ROOT, "providers")
    data = client.get("/api/providers/dir").json()
    assert data["providers_dir"] == default_dir and data["dir_value"] == ""
    assert data["config_path"] == str(dir_json)

    # the folder is NOT a config.py constant anymore
    assert not hasattr(cfgmod, "PROVIDERS_DIR") and not hasattr(cfgmod, "set_providers_dir")

    # saving the pre-filled default folder keeps provider_dir.json empty instead of pinning the path
    r = client.post("/api/providers/dir", json={"path": default_dir})
    assert r.status_code == 200, r.text
    assert r.json()["providers_dir"] == default_dir
    assert r.json()["dir_value"] == ""
    assert json.loads(dir_json.read_text("utf-8")) == {"providers_dir": ""}

    # another folder is stored in provider_dir.json and read back as the active folder
    other = tmp_path / "other_providers"
    r = client.post("/api/providers/dir", json={"path": str(other)})
    assert r.status_code == 200, r.text
    assert r.json()["dir_value"] == str(other)
    assert other.is_dir()
    assert r.json()["providers_dir"] == str(other)
    assert json.loads(dir_json.read_text("utf-8")) == {"providers_dir": str(other)}
    assert paths_mod.get_providers_dir() == str(other)

    # "" restores the default folder
    r = client.post("/api/providers/dir", json={"path": ""})
    assert r.status_code == 200, r.text
    assert r.json()["providers_dir"] == default_dir
    assert json.loads(dir_json.read_text("utf-8")) == {"providers_dir": ""}


def test_status_counts(client):
    r = client.get("/api/status")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["counts"]["api_keys"] == 0
    assert data["counts"]["profiles"] == 2
    assert data["counts"]["servers_running"] == []


def test_status_servers_running(client, monkeypatch):
    """Dashboard Servers card: local entries count only while their port is open;
    deepseek/openai entries count when an api_key is set."""
    from app.server_ui import app as app_mod
    client.post("/api/servers/deepseek", json={"name": "no_key", "base_url": "https://api.deepseek.com"})
    client.post("/api/servers/openai", json={"name": "with_key", "base_url": "https://api.openai.com/v1",
                                             "api_key": "sk-test"})
    client.post("/api/servers/local_servers", json={"name": "live", "host": "127.0.0.1", "port": 5000})
    client.post("/api/servers/local_servers", json={"name": "dead", "host": "127.0.0.1", "port": 5001})
    monkeypatch.setattr(app_mod, "_tcp_open", lambda host, port, timeout=0.3: int(port) == 5000)
    data = client.get("/api/status").json()
    assert data["counts"]["servers_running"] == ["with_key", "live"]


def test_local_servers_health(client, monkeypatch):
    """GET /api/servers/local_servers/health probes every local entry (index-aligned with
    the list) and never contacts deepseek/openai entries."""
    client.post("/api/servers/local_servers", json={"name": "up", "host": "127.0.0.1", "port": 5000})
    client.post("/api/servers/local_servers", json={"name": "down", "host": "127.0.0.1", "port": 5001})
    client.post("/api/servers/deepseek", json={"name": "ds", "base_url": "https://api.deepseek.com",
                                               "api_key": "k"})
    calls = []

    def fake_probe(kind, body, timeout=5.0):
        calls.append((kind, body.host, body.port, timeout))
        return {"ok": body.port == 5000, "detail": "healthy" if body.port == 5000 else "ConnectError"}

    monkeypatch.setattr(servers, "_probe_sync", fake_probe)
    r = client.get("/api/servers/local_servers/health")
    assert r.status_code == 200, r.text
    assert [x["ok"] for x in r.json()["results"]] == [True, False]
    assert sorted(calls) == [("local_servers", "127.0.0.1", 5000, 2.0),
                             ("local_servers", "127.0.0.1", 5001, 2.0)]


def test_api_keys_crud(client):
    r = client.post("/api/api-keys", json={"email": "a@b.c", "role": "admin", "max_connections": 5})
    assert r.status_code == 200, r.text
    entry = r.json()["entry"]
    assert len(entry["key"]) == 64
    assert entry["email"] == "a@b.c"

    r = client.get("/api/api-keys")
    assert len(r.json()["entries"]) == 1

    r = client.put("/api/api-keys/0", json={"email": "x@y.z", "role": "user",
                                             "is_active": False, "max_connections": 2})
    assert r.status_code == 200
    assert r.json()["entry"]["email"] == "x@y.z"
    assert r.json()["entry"]["is_active"] is False

    r = client.post("/api/api-keys", json={"email": "bad@x", "role": "nope"})
    assert r.status_code == 400

    r = client.delete("/api/api-keys/0")
    assert r.status_code == 200
    assert client.get("/api/api-keys").json()["entries"] == []


def test_api_keys_generate(client):
    r = client.post("/api/api-keys/generate")
    assert r.status_code == 200
    assert len(r.json()["key"]) == 64


def test_api_keys_role_hover_text_points_to_profiles(client):
    # the role field in the API key modal carries plain hover text pointing at the Profiles tab
    js = client.get("/static/ui/apikeys.js").text
    assert 'title="Roles are defined in the Profiles tab - add or edit roles there."' in js
    assert "Roles are defined in the Profiles tab" in js
    # no popover / detour code in the key modal
    assert "role-pop" not in js and "openEditByName" not in js and "onClose" not in js
    pjs = client.get("/static/ui/profiles.js").text
    assert "openEditByName" not in pjs
    css = client.get("/static/ui/css/server.css").text
    assert ".role-pop" not in css


def test_profiles_crud(client):
    r = client.get("/api/profiles")
    names = [e["name"] for e in r.json()["entries"]]
    assert names == ["admin", "user"]

    body = {"name": "viewer", "description": "read only", "allowed_models": ["a.gguf"],
            "max_parallel_slots": 1, "allowed_tools": ["read_file"], "max_rate_limit": 5,
            "max_connections": 1}
    r = client.post("/api/profiles", json=body)
    assert r.status_code == 200, r.text

    r = client.put("/api/profiles/viewer", json={**body, "description": "changed"})
    assert r.status_code == 200
    assert r.json()["profile"]["description"] == "changed"

    r = client.delete("/api/profiles/viewer")
    assert r.status_code == 200
    assert client.delete("/api/profiles/viewer").status_code == 404


def test_servers_local_crud(client):
    r = client.post("/api/servers/local_servers",
                    json={"name": "local", "host": "127.0.0.1", "port": 5000,
                          "description": "anything goes"})
    assert r.status_code == 200, r.text
    assert r.json()["entry"]["description"] == "anything goes"
    r = client.get("/api/servers/local_servers")
    assert r.json()["entries"][0]["port"] == 5000

    r = client.put("/api/servers/local_servers/0",
                   json={"name": "local2", "host": "127.0.0.1", "port": 5001,
                         "description": "basalt"})
    assert r.status_code == 200
    assert r.json()["entry"]["port"] == 5001
    assert r.json()["entry"]["description"] == "basalt"

    assert client.delete("/api/servers/local_servers/0").status_code == 200
    assert client.get("/api/servers/local_servers").json()["entries"] == []


def test_servers_old_kinds_gone(client):
    assert client.get("/api/servers/llama").status_code == 404
    assert client.get("/api/servers/strata").status_code == 404


def test_setup_hardware_and_models(client):
    r = client.get("/api/setup/hardware")
    assert r.status_code == 200
    hw = r.json()["hardware"]
    assert "gpus" in hw and "ram" in hw and "cpu" in hw
    r = client.get("/api/setup/models")
    data = r.json()
    assert r.status_code == 200
    assert "llama" in data["providers"] and "strata" in data["providers"]
    assert data["gguf"] and all(row["url"].startswith("https://huggingface.co/") for row in data["gguf"])
    if data["blackwell"]:
        assert "basalt" in data["providers"] and data["basalt"]
    else:
        assert data["basalt"] == []


def test_provider_configs_crud_and_list(client, tmp_path):
    r = client.post("/api/provider-configs/llama", json={"type": "llama"})
    assert r.status_code == 200, r.text
    r = client.post("/api/provider-configs/llama", json={"type": "llama"})
    assert r.status_code == 409

    r = client.get("/api/provider-configs")
    names = [e["name"] for e in r.json()["entries"]]
    assert names == ["llama"]
    assert r.json()["entries"][0]["has_config"] is True

    r = client.put("/api/provider-configs/llama", json={
        "type": "llama", "description": "d",
        "server": {"host": "127.0.0.1", "port": 5001},
        "model": {"path": "models/x.gguf", "download_url": "https://example.com/x.gguf"},
    })
    assert r.status_code == 200
    assert r.json()["config"]["server"]["port"] == 5001
    saved = json.loads((tmp_path / "providers" / "llama" / "provider.json").read_text("utf-8"))
    assert saved["model"]["download_url"] == "https://example.com/x.gguf"

    r = client.delete("/api/provider-configs/llama")
    assert r.status_code == 200
    assert client.get("/api/provider-configs").json()["entries"][0]["has_config"] is False


def test_provider_config_starter_defaults(client):
    """A new provider config is seeded from the starter .bat files (args / ctx / basalt knobs)."""
    r = client.post("/api/provider-configs/llama", json={"type": "llama"})
    args = r.json()["config"]["launch"]["args"]
    assert "--jinja" in args and args[args.index("-c") + 1] == "262144"
    assert "--spec-type" in args and args[args.index("-ncmoe") + 1] == "22"

    r = client.post("/api/provider-configs/strata", json={"type": "strata"})
    assert r.json()["config"]["launch"]["args"] == ["--parallel", "4"]

    r = client.post("/api/provider-configs/basalt", json={"type": "basalt"})
    cfg = r.json()["config"]
    assert cfg["model"]["ctx"] == 524288
    assert cfg["basalt"]["ple-io"] == "ram" and cfg["basalt"]["spec"] == 8

    # editing one knob keeps the other starter values
    r = client.put("/api/provider-configs/basalt", json={
        "type": "basalt", "description": "b",
        "server": {"host": "127.0.0.1", "port": 8082},
        "model": {"path": "models", "ctx": 524288},
        "basalt": {"temperature": 0.7},
    })
    assert r.status_code == 200, r.text
    b = r.json()["config"]["basalt"]
    assert b["temperature"] == 0.7 and b["reasoning-effort"] == "low" and b["spec"] == 8

    # the Config dialog exposes the basalt run config as an editable JSON field
    js = client.get("/static/ui/providers.js").text
    assert 'id="pc-basalt"' in js and "basalt run config" in js


def test_provider_config_add_dialog_uses_config_form(client):
    """+ Add provider config renders the same form as Config and empty fields keep starter defaults."""
    js = client.get("/static/ui/providers.js").text
    assert "function pcFormHtml" in js and "bodyHtml: pcFormHtml(" in js
    assert "pcFormHtml({ type: 'llama'" in js and 'id="pcn-name"' in js

    # payload the Add dialog sends with empty optional fields
    r = client.post("/api/provider-configs/newprov", json={
        "type": "llama", "description": "", "enabled": True,
        "server": {"host": "127.0.0.1", "port": 5000},
        "model": {}, "launch": {}, "auto_start": False,
    })
    assert r.status_code == 200, r.text
    cfg = r.json()["config"]
    assert "--jinja" in cfg["launch"]["args"]
    assert cfg["model"]["path"].endswith(os.path.join("newprov", "models"))


def test_provider_config_visibility_local_or_network(client, monkeypatch):
    """Provider config: local only (127.0.0.1) vs visible on network (0.0.0.0 -> LAN host:port)."""
    monkeypatch.setattr(provider_configs, "_lan_ip", lambda: "192.168.1.50")

    client.post("/api/provider-configs/localonly", json={"type": "llama"})
    client.post("/api/provider-configs/netbox", json={"type": "custom",
                                                      "server": {"host": "0.0.0.0", "port": 8090}})
    client.post("/api/provider-configs/pinned", json={"type": "custom",
                                                      "server": {"host": "10.0.0.7", "port": 8091}})
    data = client.get("/api/provider-configs").json()
    assert data["lan_ip"] == "192.168.1.50"
    by_name = {e["name"]: e for e in data["entries"]}
    assert by_name["localonly"]["network_address"] == ""
    assert by_name["netbox"]["network_address"] == "192.168.1.50:8090"
    assert by_name["pinned"]["network_address"] == "10.0.0.7:8091"

    # a provider bound to 0.0.0.0 is still reachable over loopback in local_servers
    entries = {e["name"]: e for e in client.get("/api/servers/local_servers").json()["entries"]}
    assert entries["netbox"]["host"] == "127.0.0.1"

    # switching visibility via PUT stores the bind host
    r = client.put("/api/provider-configs/localonly", json={
        "type": "llama", "description": "", "enabled": True,
        "server": {"host": "0.0.0.0", "port": 5000},
    })
    assert r.status_code == 200, r.text
    assert r.json()["config"]["server"]["host"] == "0.0.0.0"

    # the config form exposes the visibility select (no read-only address field)
    js = client.get("/static/ui/providers.js").text
    for needle in ('id="pc-vis"', "visible on network", "local only", "pcFormHost"):
        assert needle in js
    assert 'id="pc-netaddr"' not in js


def test_provider_config_adds_local_server_entry(client):
    r = client.post("/api/provider-configs/llama", json={"type": "llama"})
    assert r.status_code == 200, r.text
    assert r.json()["local_server_added"] is True
    entries = client.get("/api/servers/local_servers").json()["entries"]
    assert entries == [{"name": "llama", "host": "127.0.0.1", "port": 5000,
                        "description": "llama"}]

    # same server type again -> no second entry for that type
    r = client.post("/api/provider-configs/llama2", json={"type": "llama", "server": {"port": 5001}})
    assert r.status_code == 200, r.text
    assert r.json()["local_server_added"] is False
    assert len(client.get("/api/servers/local_servers").json()["entries"]) == 1

    # missing types get added (strata, basalt) and a custom provider uses its folder name
    assert client.post("/api/provider-configs/strata", json={"type": "strata"}).json()["local_server_added"] is True
    assert client.post("/api/provider-configs/basalt", json={"type": "basalt"}).json()["local_server_added"] is True
    assert client.post("/api/provider-configs/mybox", json={"type": "custom"}).json()["local_server_added"] is True
    entries = client.get("/api/servers/local_servers").json()["entries"]
    assert [e["port"] for e in entries] == [5000, 8081, 8082, 8090]
    assert [e["description"] for e in entries] == ["llama", "strata", "basalt", "mybox"]


def test_provider_download_requires_url(client, tmp_path):
    client.post("/api/provider-configs/llama", json={"type": "llama"})
    r = client.post("/api/provider-configs/llama/download", json={})
    assert r.status_code == 400


def test_servers_hosted_validation(client):
    bad = client.post("/api/servers/deepseek", json={"name": "x", "base_url": "not-a-url"})
    assert bad.status_code == 400
    good = client.post("/api/servers/openai", json={"name": "o", "base_url": "https://api.openai.com/v1",
                                                    "api_key": "sk-test"})
    assert good.status_code == 200
    assert good.json()["entry"]["api_key"] == "sk-test"


def test_logs_snapshot_and_clear(client):
    import logging
    from app import ui_log_buffer
    buf = ui_log_buffer.install_ui_log_buffer()
    buf.clear()
    logging.getLogger("COOLEMS.Test").error("hello-logs-test")
    r = client.get("/api/logs?since_seq=0")
    assert r.status_code == 200
    msgs = [x["msg"] for x in r.json()["records"]]
    assert any("hello-logs-test" in m for m in msgs)
    assert client.post("/api/logs/clear").status_code == 200
    assert client.get("/api/logs?since_seq=0").json()["records"] == []


def test_logs_files_endpoint(client, tmp_path):
    (tmp_path / "logs" / "coolems.log").write_text("line1\nline2\n", encoding="utf-8")
    prov = tmp_path / "logs" / "providers"
    prov.mkdir()
    (prov / "basalt.log").write_text("p1\np2\n", encoding="utf-8")
    r = client.get("/api/logs/files")
    assert [f["name"] for f in r.json()["files"]] == ["coolems.log", "providers/basalt.log"]
    r = client.get("/api/logs/file", params={"name": "coolems.log", "tail": 10})
    assert r.json()["lines"] == ["line1", "line2"]
    r = client.get("/api/logs/file", params={"name": "providers/basalt.log", "tail": 10})
    assert r.json()["lines"] == ["p1", "p2"]
    assert client.get("/api/logs/file", params={"name": "nope.log"}).status_code == 404
    # empty truncates the selected file on disk
    r = client.post("/api/logs/file/empty", json={"name": "providers/basalt.log"})
    assert r.status_code == 200 and r.json()["name"] == "providers/basalt.log"
    assert (prov / "basalt.log").read_text(encoding="utf-8") == ""
    assert client.post("/api/logs/file/empty", json={"name": "../x.log"}).status_code == 404


def test_log_mode_endpoint(client):
    r = client.get("/api/logs/mode")
    assert r.json()["mode"] in ("min", "med", "full")
    r = client.post("/api/logs/mode", json={"mode": "bogus"})
    assert r.status_code == 400


def test_providers_and_backend_switch(client, monkeypatch):
    import config as cfgpkg
    from config import config as cfgmod
    for name, val in (("SERVER_BACKEND", "dynamic"), ("USE_WEB_SERVER", None),
                      ("WEB_RELAY_VERIFY_SSL_CERTS", False),
                      ("WEB_RELAY_CERT_PIN_FINGERPRINT", "")):
        monkeypatch.setattr(cfgpkg, name, val, raising=False)
        monkeypatch.setattr(cfgmod, name, val, raising=False)

    r = client.get("/api/providers")
    data = r.json()
    assert data["ok"] is True
    assert data["options"] == ["local", "deepseek", "openai", "dynamic"]
    assert client.post("/api/providers/backend", json={"backend": "nope"}).status_code == 400

    r = client.post("/api/providers/backend", json={"backend": "local"})
    assert r.status_code == 200, r.text
    assert r.json()["backend"] == "local"
    # legacy name is accepted and stored as the canonical "local"
    r = client.post("/api/providers/backend", json={"backend": "strata"})
    assert r.status_code == 200, r.text
    assert r.json()["backend"] == "local"
    cfg_py = client.get("/api/providers").json()["config_path"]
    assert 'SERVER_BACKEND: str = "local"' in io.open(cfg_py, encoding="utf-8").read()


def test_web_relay_settings(client, monkeypatch, tmp_path):
    import config as cfgpkg
    from config import config as cfgmod
    for name, val in (("USE_WEB_SERVER", None), ("WEB_RELAY_VERIFY_SSL_CERTS", False),
                      ("WEB_RELAY_CERT_PIN_FINGERPRINT", "")):
        monkeypatch.setattr(cfgpkg, name, val, raising=False)
        monkeypatch.setattr(cfgmod, name, val, raising=False)

    r = client.get("/api/web-relay")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["active_mode"] == "direct"
    assert data["address"] == "" and data["guide"]

    # no TLS trust and non-empty address -> refused (the brain fails closed)
    assert client.post("/api/web-relay", json={"address": "relay.example.com:8443",
                                               "verify_ssl": False, "cert_pin": ""}).status_code == 400
    # bad address
    assert client.post("/api/web-relay", json={"address": "wss://relay:8443"}).status_code == 400

    r = client.post("/api/web-relay", json={"address": "relay.example.com:8443",
                                            "verify_ssl": True, "cert_pin": ""})
    assert r.status_code == 200, r.text
    assert r.json()["address"] == "relay.example.com:8443"
    assert r.json()["active_mode"] == "web_relay"
    assert cfgpkg.USE_WEB_SERVER == "relay.example.com:8443"

    cfg_py = client.get("/api/providers").json()["config_path"]
    src = io.open(cfg_py, encoding="utf-8").read()
    assert 'USE_WEB_SERVER: Optional[str] = "relay.example.com:8443"' in src
    assert "WEB_RELAY_VERIFY_SSL_CERTS: bool = True" in src

    # empty address goes back to direct mode and writes None
    r = client.post("/api/web-relay", json={"address": "", "verify_ssl": False, "cert_pin": ""})
    assert r.status_code == 200
    assert r.json()["active_mode"] == "direct"
    assert "USE_WEB_SERVER: Optional[str] = None" in io.open(cfg_py, encoding="utf-8").read()

    # cert pin instead of CA verify
    r = client.post("/api/web-relay", json={"address": "relay.example.com", "verify_ssl": False,
                                            "cert_pin": "sha256/AAAA"})
    assert r.status_code == 200, r.text
    assert 'WEB_RELAY_CERT_PIN_FINGERPRINT: str = "sha256/AAAA"' in io.open(cfg_py, encoding="utf-8").read()


def test_setup_steps_checks_and_gpu_menu():
    from utils.init_setup import steps as st
    checks = st.setup_checks()
    assert set(("api_key", "llama_binary", "basalt_binary", "models", "providers_dir")) <= set(checks)
    gpu = st.gpu_status()
    assert gpu["quants"] and gpu["recommended"]
    assert gpu["recommended_kind"] in ("basalt", "gguf")
    assert gpu["recommended_gguf"] and any(q["label"] == gpu["recommended_gguf"] for q in gpu["quants"])
    assert gpu["recommended_reason"]


def test_setup_checks_lists_basalt_models(tmp_path, monkeypatch):
    """Models on disk + Models dir cover every local provider (llama .gguf + basalt packs)."""
    from utils.init_setup import steps as st
    prov = tmp_path / "providers"
    llama_models = prov / "llama" / "models"
    basalt_models = prov / "basalt" / "models"
    llama_models.mkdir(parents=True)
    basalt_models.mkdir(parents=True)
    (llama_models / "m.gguf").write_text("x", encoding="utf-8")
    (llama_models / "mmproj-F16.gguf").write_text("x", encoding="utf-8")
    (basalt_models / "pack.basalt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(st, "models_root", lambda: str(llama_models))
    monkeypatch.setattr(st, "basalt_models_root", lambda: str(basalt_models))
    checks = st.setup_checks()
    assert checks["models"] == ["m.gguf", "pack.basalt"]
    assert checks["models_dirs"] == [str(llama_models), str(basalt_models)]

    # with no model on disk the llama models dir is still shown
    (llama_models / "m.gguf").unlink()
    (basalt_models / "pack.basalt").unlink()
    checks = st.setup_checks()
    assert checks["models"] == []
    assert checks["models_dirs"] == [str(llama_models)]


def test_setup_models_choices_groups(client):
    data = client.get("/api/setup/models").json()
    assert data["choices"]
    for g in data["choices"]:
        assert g["provider"] in data["providers"]
        assert g["default"] in [m["value"] for m in g["models"]]
        assert any(m["recommended"] for m in g["models"])
    rec = [g for g in data["choices"] if g["recommended"]]
    assert len(rec) == 1
    if data["blackwell"]:
        assert rec[0]["provider"] == "basalt"
        assert rec[0]["default"] == "Qwen4-35B-A3B-NVFP4.basalt"
    else:
        assert rec[0]["provider"] in ("llama", "strata")


def test_setup_start_rejects_bad_selection(client):
    r = client.post("/api/setup/start", json={"models": [{"provider": "nope", "model": "x"}]})
    assert r.status_code == 400
    r = client.post("/api/setup/start", json={"models": [{"provider": "llama", "model": "NOPE"}]})
    assert r.status_code == 400
    assert client.get("/api/setup/job").json()["job"] is None


def test_setup_normalize_models_validation():
    llama = setup_mod.ModelSelectionIn(provider="llama", model="Q6_K_L")
    out = setup_mod._normalize_models(setup_mod.SetupStartIn(models=[llama, llama]), "other")
    assert len(out) == 1 and out[0]["provider"] == "llama" and out[0]["kind"] == "gguf"

    basalt = setup_mod.ModelSelectionIn(provider="basalt",
                                        model="Qwen4-35B-A3B-NVFP4.basalt")
    outb = setup_mod._normalize_models(setup_mod.SetupStartIn(models=[basalt]), "blackwell")
    assert outb[0]["kind"] == "basalt"
    assert outb[0]["path"].endswith("Qwen4-35B-A3B-NVFP4.basalt")
    with pytest.raises(Exception):                     # basalt is not offered on non-Blackwell
        setup_mod._normalize_models(setup_mod.SetupStartIn(models=[basalt]), "other")

    # legacy single-quant body still maps to one llama GGUF selection
    legacy = setup_mod._normalize_models(setup_mod.SetupStartIn(quant="Q6_K_L"), "other")
    assert [s["model"] for s in legacy] == ["Q6_K_L"]
    # empty selection (nothing checked) is allowed
    assert setup_mod._normalize_models(setup_mod.SetupStartIn(models=[]), "other") == []


def test_setup_steps_per_model_selection():
    from utils.init_setup import steps as st
    sel_llama = st.selection_info("llama", "Q6_K_L")
    sel_basalt = st.selection_info("basalt", "Qwen4-35B-A3B-NVFP4.basalt")
    opts = {"selections": [sel_llama, sel_basalt], "download_mmproj": True,
            "download_ocr": False}
    ids = [s["id"] for s in setup_mod._build_steps(opts)]
    assert ids == ["llama", "basalt_engine", "model:llama:Q6_K_L",
                   "model:basalt:Qwen4-35B-A3B-NVFP4.basalt",
                   "mmproj", "providers", "wire", "license"]
    # basalt only -> Basalt engine (no llama.cpp binaries), no mmproj step (no GGUF selection)
    opts2 = {"selections": [sel_basalt], "download_mmproj": True, "download_ocr": True}
    ids2 = [s["id"] for s in setup_mod._build_steps(opts2)]
    assert ids2 == ["basalt_engine", "model:basalt:Qwen4-35B-A3B-NVFP4.basalt",
                    "ocr", "providers", "wire", "license"]
    assert setup_mod._pick_primary([sel_basalt, sel_llama]) is sel_llama
    assert setup_mod._pick_primary([sel_basalt]) is sel_basalt
    assert setup_mod._pick_primary([]) is None


def test_setup_skip_download_selection(monkeypatch):
    """'Skip download' keeps the selection (engine + wiring) but downloads nothing."""
    from utils.init_setup import steps as st
    skip = setup_mod.ModelSelectionIn(provider="llama", model="Q6_K_L", skip=True)
    out = setup_mod._normalize_models(setup_mod.SetupStartIn(models=[skip]), "other")
    assert out[0]["skip"] is True and out[0]["path"].endswith("Qwen3.8-27B-UD-Q6_K_L.gguf")

    def boom(*a, **k):
        raise AssertionError("download must not run for a skipped model")
    monkeypatch.setattr(st, "run_model_step", boom)
    opts = {"selections": out, "download_mmproj": True, "download_ocr": False}
    res = setup_mod._sync_step(f"model:llama:{out[0]['model']}", opts, None)
    assert res["skipped"] is True and out[0]["filename"] in res["message"]

    # OCR skip returns the folder to copy the files into
    opts_ocr = {"selections": [], "download_mmproj": True, "download_ocr": True,
                "ocr_skip": True, "ocr": {"folder": "/x/glm_ocr"}}
    res = setup_mod._sync_step("ocr", opts_ocr, None)
    assert res["skipped"] is True and res["folder"] == "/x/glm_ocr"


def test_setup_models_choices_carry_dest_paths(client):
    data = client.get("/api/setup/models").json()
    for g in data["choices"]:
        for row in g["models"]:
            assert row["filename"] and row["path"]
            assert row["path"].endswith(row["filename"])
    assert data["ocr"]["folder"] and data["ocr"]["choices"][0]["files"]
    js = client.get("/static/ui/setup.js").text
    assert "data-model-skip" in js and "Skip download" in js
    assert "setup-ocr-skip" in js and "ocr_skip" in js


def test_install_basalt_engine_downloads_and_extracts(tmp_path, monkeypatch):
    import zipfile

    from utils.init_setup import basalt, paths as ipaths
    prov = tmp_path / "providers"
    monkeypatch.setattr(basalt, "read_providers_dir", lambda: str(prov))
    monkeypatch.setattr(basalt, "ROOT", str(tmp_path))
    monkeypatch.setattr(basalt, "_ensure_venv", lambda folder, progress=None: "venv skipped")
    monkeypatch.setattr(basalt, "_asset_suffix", lambda: "windows-x64.zip")
    monkeypatch.setattr(basalt, "latest_release", lambda: {
        "version": "9.9.9", "tag": "v9.9.9",
        "asset": {"name": "basalt-v9.9.9-windows-x64.zip", "size": 0, "sha256": "",
                  "url": "https://example.com/basalt-v9.9.9-windows-x64.zip"}})

    def fake_download(url, dest, expected_size=None, label="", progress=None):
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("basalt-v9.9.9-windows-x64/bin/basalt.exe", "MZ")
            zf.writestr("basalt-v9.9.9-windows-x64/uv.lock", "lock")
    monkeypatch.setattr(basalt, "download_file", fake_download)

    res = basalt.install_basalt_engine()
    assert res["ok"] is True and res["skipped"] is False and res["version"] == "9.9.9"
    assert basalt.basalt_installed() is True
    assert (prov / "basalt" / "bin" / basalt.basalt_binary_name()).exists()
    assert (prov / "basalt" / ".basalt_version").read_text("utf-8").strip() == "9.9.9"

    # second run is a skip (no download)
    monkeypatch.setattr(basalt, "download_file", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must not download again")))
    again = basalt.install_basalt_engine()
    assert again["skipped"] is True
    assert ipaths.read_providers_dir  # imported module is untouched

    # setup_checks exposes the engine check
    from utils.init_setup import steps as st
    assert "basalt_binary" in st.setup_checks()


def test_run_providers_step_uses_selected_models(tmp_path, monkeypatch):
    from utils.init_setup import steps as st
    prov = tmp_path / "providers"
    prov.mkdir()
    (tmp_path / "config").mkdir()
    monkeypatch.setattr(st, "read_providers_dir", lambda: str(prov))
    monkeypatch.setattr(st, "ROOT", str(tmp_path))
    sel_llama = {"provider": "llama", "kind": "gguf", "model": "Q6_K_L", "label": "Q6_K_L",
                 "filename": "x.gguf",
                 "folder": str(prov / "llama" / "models" / "qwen38-27b-q6_k_l"),
                 "path": str(prov / "llama" / "models" / "qwen38-27b-q6_k_l" / "x.gguf"),
                 "download_url": "https://huggingface.co/r/resolve/main/x.gguf"}
    sel_basalt = {"provider": "basalt", "kind": "basalt",
                  "model": "Qwen4-35B-A3B-NVFP4.basalt", "label": "NVFP4",
                  "filename": "Qwen4-35B-A3B-NVFP4.basalt",
                  "folder": str(prov / "basalt" / "models"),
                  "path": str(prov / "basalt" / "models" / "Qwen4-35B-A3B-NVFP4.basalt"),
                  "download_url": "https://example.com/Qwen4-35B-A3B-NVFP4.basalt"}
    res = st.run_providers_step("blackwell", selections=[sel_llama, sel_basalt])
    assert res["created"] == ["llama", "strata", "basalt"]

    llama_cfg = json.loads((prov / "llama" / "provider.json").read_text("utf-8"))
    assert llama_cfg["model"]["path"] == sel_llama["path"]
    basalt_cfg = json.loads((prov / "basalt" / "provider.json").read_text("utf-8"))
    assert basalt_cfg["model"]["path"] == sel_basalt["folder"]
    assert basalt_cfg["model"]["filename"] == "Qwen4-35B-A3B-NVFP4.basalt"
    strata_cfg = json.loads((prov / "strata" / "provider.json").read_text("utf-8"))
    assert strata_cfg["model"]["path"] == str(prov / "strata" / "models")
    entries = json.loads((tmp_path / "config" / "local_servers.json").read_text("utf-8"))
    assert [e["description"] for e in entries] == ["llama", "strata", "basalt"]


def test_wire_configs_without_gguf_model(tmp_path):
    from utils.init_setup.wiring import wire_configs
    cfgdir = tmp_path / "config"
    cfgdir.mkdir()
    (cfgdir / ".api_keys.json").write_text("[]", encoding="utf-8")
    (cfgdir / "profiles.json").write_text(json.dumps({
        "admin": {"allowed_models": None, "ocr_model": None},
        "user": {"allowed_models": [], "ocr_model": None},
    }), encoding="utf-8")
    (cfgdir / "config.py").write_text("CONTEXT_WINDOW_TOKENS: int = 32768\n", encoding="utf-8")
    ctx = {"root": str(tmp_path), "email": "a@b.c", "api_key": "k" * 64,
           "model_kind": "basalt", "final_model_name": "Qwen4-35B-A3B-NVFP4.basalt",
           "model_path": str(tmp_path / "p.basalt"), "model_folder": str(tmp_path),
           "tier": {"ctx": 32768, "id": "A"}}
    wire_configs(ctx)
    keys = json.loads((cfgdir / ".api_keys.json").read_text("utf-8"))
    assert keys and keys[0]["key"] == "k" * 64
    prof = json.loads((cfgdir / "profiles.json").read_text("utf-8"))
    # the Basalt pack is wired into the profile's allowed list (no llama-specific files)
    assert prof["user"]["allowed_models"] == ["Qwen4-35B-A3B-NVFP4.basalt"]
    assert not (cfgdir / ".last_model_loaded.json").exists()
    assert not (cfgdir / "llama_node.json").exists()


def test_setup_custom_model_link_selection(tmp_path, monkeypatch):
    from utils.init_setup import models as mm
    from utils.init_setup import steps as st
    prov = tmp_path / "providers"
    prov.mkdir()
    monkeypatch.setattr(mm, "read_providers_dir", lambda: str(prov))
    monkeypatch.setattr(st, "read_providers_dir", lambda: str(prov))

    url = "https://example.com/models/my-model.Q4_K_M.gguf?download=true"
    sel = st.selection_info("llama", "", custom_url=url)
    assert sel["custom"] is True and sel["kind"] == "gguf"
    assert sel["filename"] == "my-model.Q4_K_M.gguf"
    assert sel["path"] == str(prov / "llama" / "models" / "custom" / "my-model.Q4_K_M.gguf")
    assert sel["download_url"] == url

    bsel = st.selection_info("basalt", "", custom_url="https://example.com/p/my.basalt")
    assert bsel["kind"] == "basalt" and bsel["folder"] == str(prov / "basalt" / "models")

    ssel = st.selection_info("strata", "", custom_url="https://example.com/p/pack.bin")
    assert ssel["kind"] == "custom"
    assert ssel["folder"] == str(prov / "strata" / "models" / "custom")

    for bad in ("ftp://x/y.gguf", "not-a-url", "https://example.com/"):
        with pytest.raises(ValueError):
            st.selection_info("llama", "", custom_url=bad)

    # wizard body: custom link replaces the catalog model, no mmproj step for it
    c = setup_mod.ModelSelectionIn(provider="llama", model="", custom_url=url)
    out = setup_mod._normalize_models(setup_mod.SetupStartIn(models=[c]), "other")
    assert len(out) == 1 and out[0]["custom"] is True
    opts = {"selections": out, "download_mmproj": True, "download_ocr": False}
    ids = [s["id"] for s in setup_mod._build_steps(opts)]
    assert ids == ["llama", f"model:llama:{out[0]['model']}", "providers", "wire", "license"]

    with pytest.raises(Exception):                     # bad link -> 400
        setup_mod._normalize_models(setup_mod.SetupStartIn(
            models=[setup_mod.ModelSelectionIn(provider="llama", custom_url="nope")]), "other")
    with pytest.raises(Exception):                     # basalt custom not offered on non-Blackwell
        setup_mod._normalize_models(setup_mod.SetupStartIn(
            models=[setup_mod.ModelSelectionIn(provider="basalt", custom_url=url)]), "other")


def test_blocked_libs_tab_above_profiles(client):
    html = client.get("/").text
    assert html.index('data-tab="blockedlibs"') < html.index('data-tab="profiles"')
    assert html.index('data-tab="blockedlibs"') < html.index('data-tab="providers"')
    assert 'id="tab-blockedlibs"' in html and 'id="bl-add"' in html
    assert "/static/ui/blockedlibs.js" in html


def test_blocked_libs_crud_and_templates(client, tmp_path):
    r = client.get("/api/blocked-libs")
    assert r.status_code == 200
    data = r.json()
    names = [e["filename"] for e in data["entries"]]
    assert names == ["blocked_libs_admin.json", "blocked_libs_regular_user.json"]
    assert data["entries"][0]["modules"] == [] and data["entries"][0]["count"] == 0
    keys = [t["key"] for t in data["templates"]]
    assert keys == ["admin", "power_user", "regular_user"]
    by_key = {t["key"]: t for t in data["templates"]}
    assert by_key["admin"]["modules"] == []
    assert by_key["power_user"]["modules"] and by_key["regular_user"]["modules"]
    # the power-user set is a subset of the strict regular-user set
    assert set(by_key["power_user"]["modules"]) <= set(by_key["regular_user"]["modules"])

    # create
    r = client.post("/api/blocked-libs", json={"name": "team_a", "description": "d",
                                               "modules": ["os", "subprocess", "os"]})
    assert r.status_code == 200, r.text
    assert r.json()["filename"] == "blocked_libs_team_a.json"
    assert r.json()["entry"]["modules"] == ["os", "subprocess"]
    saved = json.loads((tmp_path / "config" / "blocked_libs_team_a.json").read_text("utf-8"))
    assert saved == {"name": "blocked_libs_team_a", "description": "d",
                     "modules": ["os", "subprocess"]}
    # duplicate name -> 409
    assert client.post("/api/blocked-libs", json={"name": "team_a"}).status_code == 409
    # invalid name / module -> 400
    assert client.post("/api/blocked-libs", json={"name": "../x"}).status_code == 400
    assert client.post("/api/blocked-libs", json={"name": "ok", "modules": ["bad module"]}).status_code == 400

    # update
    r = client.put("/api/blocked-libs/blocked_libs_team_a.json",
                   json={"description": "changed", "modules": []})
    assert r.status_code == 200, r.text
    assert r.json()["entry"]["modules"] == [] and r.json()["entry"]["count"] == 0
    assert r.json()["entry"]["name"] == "blocked_libs_team_a"
    assert client.put("/api/blocked-libs/nope.json", json={}).status_code == 404

    # delete
    assert client.delete("/api/blocked-libs/blocked_libs_team_a.json").status_code == 200
    assert client.delete("/api/blocked-libs/blocked_libs_team_a.json").status_code == 404
    assert "blocked_libs_team_a.json" not in [e["filename"] for e in
                                              client.get("/api/blocked-libs").json()["entries"]]


def test_profiles_blocked_libs_dropdown(client):
    js = client.get("/static/ui/profiles.js").text
    assert '<select id="pf-libs">' in js
    assert "/api/blocked-libs" in js


def test_allowed_tools_tab_between_blockedlibs_and_profiles(client):
    html = client.get("/").text
    assert html.index('data-tab="blockedlibs"') < html.index('data-tab="allowedtools"')
    assert html.index('data-tab="allowedtools"') < html.index('data-tab="profiles"')
    assert 'id="tab-allowedtools"' in html and 'id="al-add"' in html
    assert 'id="al-available"' in html
    assert "/static/ui/allowedtools.js" in html


def test_allowed_tools_crud_and_templates(client, tmp_path):
    r = client.get("/api/allowed-tools")
    assert r.status_code == 200
    data = r.json()
    names = [e["filename"] for e in data["entries"]]
    assert names == ["allowed_tools_admin.json", "allowed_tools_regular_user.json"]
    assert data["entries"][0]["tools"] == [] and data["entries"][0]["count"] == 0
    keys = [t["key"] for t in data["templates"]]
    assert keys == ["admin", "power_user", "regular_user"]
    by_key = {t["key"]: t for t in data["templates"]}
    assert by_key["admin"]["tools"] == []
    assert by_key["power_user"]["tools"]
    assert not any(t.startswith("cua_") for t in by_key["power_user"]["tools"])
    # the available tools list is the scanned system list, and templates only name real tools
    avail = [t["name"] for t in data["available"]]
    assert "python_exec" in avail and data["available_count"] == len(avail)
    assert set(by_key["power_user"]["tools"]) <= set(avail)
    assert set(by_key["regular_user"]["tools"]) <= set(avail)

    # create (duplicates removed)
    r = client.post("/api/allowed-tools", json={"name": "team_a", "description": "d",
                                                "tools": ["read_file", "web_search", "read_file"]})
    assert r.status_code == 200, r.text
    assert r.json()["filename"] == "allowed_tools_team_a.json"
    assert r.json()["entry"]["tools"] == ["read_file", "web_search"]
    saved = json.loads((tmp_path / "config" / "allowed_tools_team_a.json").read_text("utf-8"))
    assert saved == {"name": "allowed_tools_team_a", "description": "d",
                     "tools": ["read_file", "web_search"]}
    # duplicate name -> 409
    assert client.post("/api/allowed-tools", json={"name": "team_a"}).status_code == 409
    # invalid name / tool name -> 400
    assert client.post("/api/allowed-tools", json={"name": "../x"}).status_code == 400
    assert client.post("/api/allowed-tools", json={"name": "ok", "tools": ["bad tool"]}).status_code == 400

    # update (empty list = ALL tools)
    r = client.put("/api/allowed-tools/allowed_tools_team_a.json",
                   json={"description": "changed", "tools": []})
    assert r.status_code == 200, r.text
    assert r.json()["entry"]["tools"] == [] and r.json()["entry"]["count"] == 0
    assert r.json()["entry"]["name"] == "allowed_tools_team_a"
    assert client.put("/api/allowed-tools/nope.json", json={}).status_code == 404

    # delete
    assert client.delete("/api/allowed-tools/allowed_tools_team_a.json").status_code == 200
    assert client.delete("/api/allowed-tools/allowed_tools_team_a.json").status_code == 404
    assert "allowed_tools_team_a.json" not in [e["filename"] for e in
                                               client.get("/api/allowed-tools").json()["entries"]]


def test_profiles_allowed_tools_dropdown(client):
    js = client.get("/static/ui/profiles.js").text
    assert '<select id="pf-tools">' in js
    assert "/api/allowed-tools" in js
    assert "toolsOptions" in js
    body = {"name": "viewer", "description": "v", "allowed_models": None,
            "max_parallel_slots": 1, "ocr_model": None,
            "allowed_tools": "allowed_tools_admin.json", "python_exec_blocked_libs": "",
            "max_rate_limit": 5, "max_connections": 1, "show_provider_balance": False}
    r = client.post("/api/profiles", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["profile"]["allowed_tools"] == "allowed_tools_admin.json"
    # a legacy list is still accepted (kept as a list)
    r = client.put("/api/profiles/viewer", json={**body, "allowed_tools": ["read_file"]})
    assert r.status_code == 200, r.text
    assert r.json()["profile"]["allowed_tools"] == ["read_file"]


def test_auth_expands_empty_allowed_tools_set(tmp_path, monkeypatch):
    from app.auth_gateway import auth_core
    from app.client_dist.tool_list import all_tool_names

    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / ".api_keys.json").write_text(json.dumps([
        {"key": "k-admin", "email": "a@x", "role": "admin", "is_active": True},
        {"key": "k-empty", "email": "e@x", "role": "empty", "is_active": True},
        {"key": "k-list", "email": "l@x", "role": "legacy", "is_active": True},
        {"key": "k-missing", "email": "m@x", "role": "missing", "is_active": True},
    ]), encoding="utf-8")
    (cfg / "profiles.json").write_text(json.dumps({
        "admin": {"max_parallel_slots": 1, "allowed_models": None,
                  "allowed_tools": "allowed_tools_admin.json"},
        "empty": {"max_parallel_slots": 1, "allowed_models": None, "allowed_tools": ""},
        "legacy": {"max_parallel_slots": 1, "allowed_models": None,
                   "allowed_tools": ["read_file"]},
        "missing": {"max_parallel_slots": 1, "allowed_models": None,
                    "allowed_tools": "allowed_tools_nope.json"},
    }), encoding="utf-8")
    (cfg / "allowed_tools_admin.json").write_text(
        json.dumps({"name": "allowed_tools_admin", "tools": []}), encoding="utf-8")

    monkeypatch.setattr(auth_core, "_resolve_config_dir", lambda: str(cfg))
    gw = auth_core.AuthGateway()

    info = gw.authenticate("k-admin")                      # empty set -> ALL tools
    assert info is not None
    assert set(info["allowed_tools"]) == set(all_tool_names())
    assert "python_exec" in info["allowed_tools"]
    assert gw.authenticate("k-empty")["allowed_tools"] == []   # unset -> no tools
    assert gw.authenticate("k-list")["allowed_tools"] == ["read_file"]
    assert gw.authenticate("k-missing") is None                # missing set -> deny


def test_setup_ocr_choices_and_default(client):
    data = client.get("/api/setup/models").json()
    ocr = data["ocr"]
    assert ocr["default"] == "glm-ocr-q8_0"
    assert ocr["choices"] and ocr["choices"][0]["default"] is True
    assert ocr["choices"][0]["files"] == ["GLM-OCR-Q8_0.gguf", "mmproj-GLM-OCR-Q8_0.gguf"]
    assert ocr["choices"][0]["url"].startswith("https://huggingface.co/ggml-org/GLM-OCR-GGUF")
    # the custom OCR link fields are prefilled from these (links of the current model)
    durls = ocr["choices"][0]["download_urls"]
    assert durls["model"] == ("https://huggingface.co/ggml-org/GLM-OCR-GGUF/resolve/main/"
                              "GLM-OCR-Q8_0.gguf?download=true")
    assert durls["mmproj"] == ("https://huggingface.co/ggml-org/GLM-OCR-GGUF/resolve/main/"
                               "mmproj-GLM-OCR-Q8_0.gguf?download=true")
    js = client.get("/static/ui/setup.js").text
    assert 'id="setup-ocr-select"' in js and 'id="setup-ocr-custom"' in js
    assert 'id="setup-ocr-custom-model"' in js and 'id="setup-ocr-custom-mmproj"' in js
    assert "download_urls" in js and "durls.model" in js and "durls.mmproj" in js


def test_setup_ocr_selection_default_and_custom(tmp_path, monkeypatch):
    from utils.init_setup import models as mm
    from utils.init_setup import steps as st
    prov = tmp_path / "providers"
    prov.mkdir()
    monkeypatch.setattr(mm, "read_providers_dir", lambda: str(prov))

    sel = st.ocr_selection_info("")
    assert sel["custom"] is False and sel["model"] == "glm-ocr-q8_0"
    assert sel["folder"] == str(prov / "llama" / "models" / "glm_ocr")
    assert sel["model_file"] == "GLM-OCR-Q8_0.gguf"
    assert [d["label"] for d in sel["downloads"]] == ["GLM-OCR-Q8_0.gguf",
                                                     "mmproj-GLM-OCR-Q8_0.gguf"]
    assert all(d["size_bytes"] > 0 for d in sel["downloads"])

    c = st.ocr_selection_info("", "https://example.com/ocr/my-ocr.gguf",
                              "https://example.com/ocr/my-ocr-mmproj.gguf")
    assert c["custom"] is True and c["folder"] == str(prov / "llama" / "models" / "ocr_custom")
    assert c["model_file"] == "my-ocr.gguf"
    assert [os.path.basename(d["dest"]) for d in c["downloads"]] == ["my-ocr.gguf",
                                                                    "my-ocr-mmproj.gguf"]

    # custom OCR needs both links, must be http(s) and use distinct file names
    with pytest.raises(ValueError):
        st.ocr_selection_info("", "https://example.com/ocr/my-ocr.gguf", "")
    with pytest.raises(ValueError):
        st.ocr_selection_info("", "", "https://example.com/ocr/my-ocr-mmproj.gguf")
    with pytest.raises(ValueError):
        st.ocr_selection_info("", "nope", "https://example.com/b.gguf")
    with pytest.raises(ValueError):
        st.ocr_selection_info("", "https://example.com/a.gguf", "https://example.com/a.gguf")
    with pytest.raises(KeyError):
        st.ocr_selection_info("nope")

    # wizard step id + title carry the selected OCR model
    opts = {"selections": [], "download_mmproj": True, "download_ocr": True, "ocr": sel}
    ocr_steps = [s for s in setup_mod._build_steps(opts) if s["id"] == "ocr"]
    assert len(ocr_steps) == 1 and "GLM-OCR Q8_0" in ocr_steps[0]["title"]


def test_setup_start_rejects_bad_ocr_custom(client):
    r = client.post("/api/setup/start", json={
        "models": [], "download_ocr": True, "ocr_model": "",
        "ocr_custom_model_url": "https://example.com/ocr.gguf", "ocr_custom_mmproj_url": ""})
    assert r.status_code == 400
    r = client.post("/api/setup/start", json={"models": [], "download_ocr": True,
                                             "ocr_model": "nope"})
    assert r.status_code == 400
    assert client.get("/api/setup/job").json()["job"] is None


def test_build_wire_context_for_uses_ocr_folder(tmp_path, monkeypatch):
    from utils.init_setup import models as mm
    from utils.init_setup import steps as st
    prov = tmp_path / "providers"
    prov.mkdir()
    monkeypatch.setattr(mm, "read_providers_dir", lambda: str(prov))
    sel = st.ocr_selection_info("")
    ctx = st.build_wire_context_for(None, "a@b.c", "k" * 64, {"ctx": 32768, "id": "A"},
                                    ocr_folder_path=sel["folder"])
    assert ctx["ocr_folder"] == sel["folder"]
    assert "ocr_folder" not in st.build_wire_context_for(None, "a@b.c", "k" * 64,
                                                          {"ctx": 32768, "id": "A"})


def test_wire_configs_sets_ocr_folder_in_profiles(tmp_path):
    from utils.init_setup.wiring import wire_configs
    cfgdir = tmp_path / "config"
    cfgdir.mkdir()
    (cfgdir / ".api_keys.json").write_text("[]", encoding="utf-8")
    (cfgdir / "profiles.json").write_text(json.dumps({
        "admin": {"allowed_models": None, "ocr_model": None},
        "user": {"allowed_models": [], "ocr_model": None},
    }), encoding="utf-8")
    (cfgdir / "config.py").write_text("CONTEXT_WINDOW_TOKENS: int = 32768\n", encoding="utf-8")
    ocr_dir = str(tmp_path / "providers" / "llama" / "models" / "ocr_custom")
    ctx = {"root": str(tmp_path), "email": "a@b.c", "api_key": "k" * 64,
           "model_kind": "none", "final_model_name": "", "model_path": "",
           "model_folder": "", "tier": {"ctx": 32768, "id": "A"}, "ocr_folder": ocr_dir}
    wire_configs(ctx)
    prof = json.loads((cfgdir / "profiles.json").read_text("utf-8"))
    assert prof["admin"]["ocr_model"] == ocr_dir
    assert prof["user"]["ocr_model"] == ocr_dir


def test_autostart_tab_between_providers_and_servers(client):
    html = client.get("/").text
    assert 'data-tab="autostart"' in html
    assert html.index('data-tab="providers"') < html.index('data-tab="autostart"')
    assert html.index('data-tab="autostart"') < html.index('data-tab="servers"')
    assert 'id="tab-autostart"' in html and 'id="as-body"' in html
    assert "/static/ui/autostart.js" in html
    js = client.get("/static/ui/autostart.js").text
    assert "/api/provider-autostart" in js


def test_provider_autostart_api(client, tmp_path):
    client.post("/api/provider-configs/llama", json={"type": "llama"})

    r = client.get("/api/provider-autostart")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["delays"] == {"first": 10, "second": 30, "max": 600}
    entry = data["entries"][0]
    assert entry["name"] == "llama" and entry["auto_start"] is False
    assert entry["local"] is True and entry["state"] == "off"

    r = client.post("/api/provider-autostart/llama", json={"auto_start": True})
    assert r.status_code == 200, r.text
    assert r.json()["auto_start"] is True
    saved = json.loads((tmp_path / "providers" / "llama" / "provider.json").read_text("utf-8"))
    assert saved["auto_start"] is True
    assert client.get("/api/provider-autostart").json()["entries"][0]["auto_start"] is True

    assert client.post("/api/provider-autostart/nope", json={"auto_start": True}).status_code == 404

    # a remote provider config is reported as not local (supervisor logs an error, does nothing)
    client.post("/api/provider-configs/remote", json={"type": "llama",
                                                      "server": {"host": "10.0.0.5", "port": 5001}})
    entries = {e["name"]: e for e in client.get("/api/provider-autostart").json()["entries"]}
    assert entries["remote"]["local"] is False


def test_launchers_document_auto_and_help(client):
    bat = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "ZZZ_SERVER.bat"), encoding="utf-8").read()
    sh = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "ZZZ_SERVER.sh"), encoding="utf-8").read()
    assert "--auto" in bat and ":help" in bat
    assert "--auto" in sh and "usage()" in sh
    code = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "code.py"), encoding="utf-8").read()
    assert '"--auto"' in code and '"--help"' in code and "run_auto_setup" in code


def test_license_resend_button(client, monkeypatch, tmp_path):
    """Setup tab shows the license state and a button that gets the confirmation again."""
    from app import license_server

    state_file = tmp_path / "config" / "license_state.json"
    monkeypatch.setattr(license_server, "STATE_FILE", str(state_file))
    monkeypatch.setattr(license_server, "LICENSE_DIR", str(tmp_path / "config"))

    # no license registered yet -> nothing to resend
    assert client.post("/api/setup/license/resend").status_code == 400
    assert client.get("/api/setup/status").json()["license"]["choice"] == ""

    # private license saved -> status exposes it, not confirmed yet
    license_server.save_state({"choice": "private", "email": "a@b.c"})
    lic = client.get("/api/setup/status").json()["license"]
    assert lic["choice"] == "private" and lic["email"] == "a@b.c"
    assert lic["confirmed"] is False

    # resend runs one fresh check right now and reports the pending confirmation
    calls = []

    def fake_check(state=None, timeout=0):
        calls.append(1)
        st = license_server.load_state()
        st["last_check"] = {"licensed": False, "checked_at": "2026-01-01 00:00:00"}
        license_server.save_state(st)
        return {"status": "pending", "reason": "confirmation_pending"}

    monkeypatch.setattr(license_server, "perform_check", fake_check)
    r = client.post("/api/setup/license/resend")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending" and calls == [1]
    assert "a@b.c" in body["message"]
    assert body["license"]["checked_at"] == "2026-01-01 00:00:00"

    # private without an e-mail cannot be resent
    license_server.save_state({"choice": "private", "email": ""})
    assert client.post("/api/setup/license/resend").status_code == 400

    # UI: license panel + button wired to the endpoint
    js = client.get("/static/ui/setup.js").text
    assert "lic-resend" in js and "/api/setup/license/resend" in js
    assert "Send confirmation e-mail again" in js
