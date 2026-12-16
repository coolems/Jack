"""Compare/eval worker (kind=compare).

Runs N models (OpenAI-compatible endpoints) over one prompt or a JSONL test set and
scores each answer with cheap, dependency-free heuristics. Results are written to
results.json in the job dir AND emitted as a single "result" event so the panel can show
them without another endpoint.

Config keys:
    models        [{name, endpoint, api_key, model}]  (>= 1, usually 2)
    prompt        single prompt (used when testset_path is empty)
    testset_path  optional .jsonl of {"prompt","expected"} lines (relative -> training
                  root, absolute allowed)
    temperature / max_tokens / seed   shared across all models (fair comparison)
"""

import json
import os
import re
import sys

from . import common

try:
    import requests
except Exception:  # pragma: no cover - defensive
    requests = None

_EN_WORDS = (" the ", " and ", " is ", " answer", "therefore", " because ", "let ",
             "first ", " then ", "we ", "we need", "result", "solution")
_RO_WORDS = ("ă", "â", "î", "ș", "ț", " și ", " din ", "este ", "răspuns", "român")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9ăâîșț/]", "", (s or "").lower())


def _scores(text: str, expected=None):
    lowered = (" " + (text or "") + " ").lower()
    ro_only = any(m in lowered for m in _RO_WORDS) and not any(m in lowered for m in _EN_WORDS)
    shows_steps = bool(text and ("\n" in text or "=" in text or " + " in text or " - " in text))
    correct = None
    if expected is not None and expected != "":
        correct = _norm(expected) in _norm(text)
    return {"ro_only": ro_only, "shows_steps": shows_steps, "correct": correct}


def _ask(model: dict, messages, max_tokens, temperature, seed):
    if requests is None:
        raise RuntimeError("requests is not installed on the training interpreter")
    base = (model.get("endpoint") or "").rstrip("/")
    url = base + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if model.get("api_key"):
        headers["Authorization"] = "Bearer " + model["api_key"]
    payload = {
        "model": model.get("model") or "default",
        "messages": messages,
        "max_tokens": int(max_tokens or 256),
        "temperature": float(temperature if temperature is not None else 0.7),
        "seed": int(seed) if seed is not None else None,
        "stream": False,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=300)
    resp.raise_for_status()
    try:
        return ((resp.json().get("choices") or [{}])[0].get("message", {}).get("content", ""))
    except Exception:
        return ""


def _load_testset(path: str) -> list:
    if not path:
        return []
    from ..storage import resolve_dataset_path
    resolved = resolve_dataset_path(path)
    if resolved is None or not os.path.isfile(resolved):
        raise ValueError(f"Test set not found: {path}")
    items = []
    with open(resolved, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except ValueError:
                continue
    return items


def run(job_id: str, cfg: dict) -> int:
    models = list(cfg.get("models") or [])
    if not models:
        return common.fail(job_id, "compare requires at least one model {name, endpoint}")

    testset = _load_testset(cfg.get("testset_path") or "")
    prompt = cfg.get("prompt") or ""
    max_tokens = int(cfg.get("max_tokens") or 256)
    temperature = float(cfg.get("temperature") if cfg.get("temperature") is not None else 0.7)
    seed = cfg.get("seed")

    prompts = testset if testset else [{"prompt": prompt}]

    results = {"mode": "testset" if testset else "single", "models": [], "summary": {}}
    for mi, model in enumerate(models):
        entries = []
        for pi, item in enumerate(prompts):
            if common.should_stop(job_id):
                common.mark_stopped(job_id)
                return common.STOPPED_EXIT
            messages = [{"role": "user", "content": item.get("prompt", "")}]
            if item.get("system"):
                messages.insert(0, {"role": "system", "content": item["system"]})
            try:
                text = _ask(model, messages, max_tokens, temperature, seed)
                err = None
            except Exception as exc:
                text, err = "", str(exc)
            entries.append({
                "prompt": item.get("prompt", ""),
                "expected": item.get("expected"),
                "text": text,
                "error": err,
                "scores": _scores(text, item.get("expected")) if not err else None,
            })
            overall = len(models) * len(prompts)
            common.emit(job_id, "progress",
                        message=f"model {mi + 1}/{len(models)} · prompt {pi + 1}/{len(prompts)}",
                        model=model.get("name"), prompt=pi + 1, total=len(prompts),
                        model_index=mi + 1, models=len(models),
                        prompt_index=pi + 1, prompts=len(prompts),
                        percent=round(100.0 * (mi * len(prompts) + pi + 1) / overall, 1)
                        if overall else None)

        scored = [e for e in entries if e.get("scores")]
        results["models"].append({
            "name": model.get("name") or f"model {mi + 1}",
            "entries": entries,
        })
        results["summary"][model.get("name") or f"model {mi + 1}"] = {
            "total": len(entries),
            "correct": sum(1 for e in scored if e["scores"]["correct"] is True),
            "ro_only": sum(1 for e in scored if e["scores"]["ro_only"]),
            "shows_steps": sum(1 for e in scored if e["scores"]["shows_steps"]),
        }

    # Persist + emit one compact result event for the panel.
    result_path = os.path.join(common.job_dir(job_id), "results.json")
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    common.emit(job_id, "result", results=results)
    return 0


def main() -> int:
    job_dir_path = common.parse_job_dir_arg()
    job_id = common.job_id_from_dir(job_dir_path)
    cfg = common.read_config(job_id)

    common.mark_running(job_id, os.getpid())
    common.emit(job_id, "log", message="Compare worker started")

    try:
        code = run(job_id, cfg)
    except Exception as exc:
        return common.fail(job_id, f"Compare failed: {exc}")
    if code == common.STOPPED_EXIT:
        return 0
    if code:
        return code
    common.mark_done(job_id, os.path.join(job_dir_path, "results.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
