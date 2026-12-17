"""generate_image is a small package now: one tool module + same-package shared logic.

L3 (2026-12-15): the tool was a single 2542-line / 118 KB file. It is split into
generate_image.py (__tool_description__, generate_image()) and seven _gi_* same-package
modules that the SERVER ships as shared_deps (tool_scanner reads the tool source's
'from ._gi_x import ...' lines). These tests drive the REAL delivery path end to end:

  server: get_tool_source_code_with_deps()  ->  source_code + shared_deps + manifest
  client: validate_source_code -> transform_tool_source -> install_shared_deps -> exec
          -> the callable the loader extracts must be generate_image

and pin that the pure helpers still return the exact pre-split values (golden hashes
captured from the single-file module before the split).
"""

import hashlib
import importlib
import sys
import types

import pytest

from _client_imports import REPO

TOOLS_DIR = REPO / "CLIENT" / "tools" / "builtin"
GENERATE_DIR = TOOLS_DIR / "generate_tool"
_LOADER_DIR = REPO / "CLIENT" / "tools" / "remote_tools" / "loader"
_PKG = "cloader_genimg_test"

EXPECTED_DEPS = {
    "_gi_tiers", "_gi_worker_source", "_gi_progress_source", "_gi_model_prep",
    "_gi_model_bars", "_gi_model_merge", "_gi_model_cache",
}

# (len, sha256) of the generated prep script, captured from the single-file module.
GOLDEN_PREP = {
    "one": (18891, "03f7719803fca84b798f2724756072ba3b588b2265d7160aa3cf42dd0081031f"),
    "two": (18886, "aa5451ca8f8e314f1bd3e2076f8c15722b0d56274aee17f2bc2ffaafffe3a83b"),
}

CONFIG_CONSTANTS = {
    "IMAGE_GEN_TIER_OVERRIDE": "auto",
    "IMAGE_SUBPROCESS_TIMEOUT": 1800,
    "TOOLS_BOOTSTRAP_TIMEOUT_SEC": 10800,
}


def _load_loader_parts():
    """Import CLIENT's globals_builder + ast_guard under a synthetic package."""
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_LOADER_DIR)]
        sys.modules[_PKG] = pkg
    gb = importlib.import_module(_PKG + ".globals_builder")
    ag = importlib.import_module(_PKG + ".ast_guard")
    return gb, ag


@pytest.fixture
def delivered():
    """CLIENT-owned bundle for generate_image: tool source + same-folder deps + manifest."""
    from _client_imports import client_import_root

    with client_import_root():
        from tools.remote_tools import local_sources

        result = local_sources.get_tool_bundle("generate_image")
    yield result


def test_server_ships_tool_plus_its_same_package_deps(delivered):
    assert delivered["source_code"], "generate_image.py not located"
    assert (delivered["manifest"] or {}).get("runtime_name") == "generate_tool"
    assert set(delivered["shared_deps"]) == EXPECTED_DEPS
    for name, src in delivered["shared_deps"].items():
        assert src.strip(), name


def test_module_sizes_stay_small(delivered):
    sizes = {"generate_image.py": len(delivered["source_code"])}
    sizes.update({name + ".py": len(src) for name, src in delivered["shared_deps"].items()})
    assert sizes["generate_image.py"] <= 26000, sizes
    oversized = {k: v for k, v in sizes.items() if k != "generate_image.py" and v > 17000}
    assert not oversized, oversized  # the two embedded-source modules sit at ~16.6 KB


def test_tool_source_passes_the_ast_guard(delivered):
    _, ag = _load_loader_parts()
    assert ag.validate_source_code(delivered["source_code"], "generate_image") == []


def test_client_pipeline_compiles_and_extracts_the_callable(delivered):
    gb, _ = _load_loader_parts()
    from _client_imports import client_import_root

    with client_import_root():
        transform = importlib.import_module(_PKG + ".source_transform").transform_tool_source
        transformed = transform(delivered["source_code"], "generate_image")
        exec_globals = {"__name__": "tools.generate_image", "__package__": "tools",
                        "__builtins__": __builtins__}
        for k, v in CONFIG_CONSTANTS.items():
            exec_globals[k] = v
        exec_globals["TOOL_MANIFEST"] = delivered["manifest"]
        installed, failed = gb.install_shared_deps(
            "generate_image", delivered["shared_deps"], exec_globals, CONFIG_CONSTANTS)
        assert failed == []
        assert installed == len(EXPECTED_DEPS)
        exec(compile(transformed, "<generate_image>", "exec"), exec_globals)

    func = exec_globals.get("generate_image")
    assert callable(func), "loader would raise LookupError for generate_image"
    # every module-level symbol generate_image() resolves as a global
    for name in ("probe_gpu", "classify_tier", "client_image_gen_resolution", "tier_override",
                 "TIER_MIN_VRAM_MIB", "tier_config_for", "effective_timeout", "ensure_model_cached",
                 "bootstrap_timeout", "tool_env", "WORKER_SOURCE", "WORKER_FILENAME",
                 "_active_manifest", "_DEFAULT_MANIFEST", "logger"):
        assert name in exec_globals, name
    # TOOL_MANIFEST is read from the tool globals (injected by the loader), not a dep
    assert exec_globals["_active_manifest"]()["runtime_name"] == "generate_tool"


def test_cross_dep_helpers_run_in_client_exec_mode(delivered):
    """model_prep_script lives in _gi_model_prep and uses PROGRESS_TQDM_SOURCE from the
    _gi_progress_source sibling: calling it on the CLIENT-exec side proves the sibling
    symbol sharing works on the delivered bytes (golden values == pre-split module)."""
    gb, _ = _load_loader_parts()
    exec_globals = {"__name__": "tools.generate_image", "__package__": "tools",
                    "__builtins__": __builtins__}
    exec_globals.update(CONFIG_CONSTANTS)
    installed, failed = gb.install_shared_deps(
        "generate_image", delivered["shared_deps"], exec_globals, CONFIG_CONSTANTS)
    assert (installed, failed) == (len(EXPECTED_DEPS), [])

    for label, ids in (("one", ["Qwen/Qwen-Image"]), ("two", ["a/b", "c/d"])):
        script = exec_globals["model_prep_script"](ids)
        assert (len(script), hashlib.sha256(script.encode("utf-8")).hexdigest()) == GOLDEN_PREP[label]

    # no ids -> the default model (QWEN_MODEL_ID); used to raise NameError on a dead _MODEL_ID
    assert "models = ['Qwen/Qwen-Image']\n" in exec_globals["model_prep_script"]()

    assert exec_globals["classify_tier"]({"vram_mib": 6000}) == "low"
    assert exec_globals["classify_tier"]({"vram_mib": 30000}) == "high"
    assert exec_globals["tier_config_for"]("low")["model_id"] == "unsloth/Qwen-Image-GGUF"
    assert exec_globals["effective_timeout"](exec_globals["tier_config_for"]("low")) == 1800
    assert exec_globals["norm_bar_name"]("transformer/qwen-image-Q4_K_S.gguf: reconstructing file") \
        == "transformer/qwen-image-Q4_K_S.gguf"
    assert exec_globals["bootstrap_timeout"]() == 10800
    assert len(exec_globals["WORKER_SOURCE"]) == 16250
    assert len(exec_globals["PROGRESS_TQDM_SOURCE"]) == 15533


def test_scanner_finds_exactly_one_tool_in_the_folder():
    from _client_imports import client_import_root

    with client_import_root():
        from tools.remote_tools.scanner import scan_tool_definitions

        definitions, allowed, categories = scan_tool_definitions(str(TOOLS_DIR))
    in_folder = [name for name in allowed if categories.get(name) == "generate_tool"]
    assert in_folder == ["generate_image"], in_folder
    assert not [d for d in definitions
                if d["function"]["name"].startswith("_gi_")], "a _gi_ module was scanned as a tool"
    assert (GENERATE_DIR / "__init__.py").is_file()
