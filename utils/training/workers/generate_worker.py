"""Teacher-generation worker (kind=generate).

Runs in a subprocess on the SERVER. It calls an OpenAI-compatible teacher endpoint
(llama.cpp :8123, Basalt, a hosted API, ...) in a loop and appends each answer to a
dataset .jsonl under the training root, so the dataset is the durable output and the
job is resumable.

No torch/unsloth required: only ``requests`` (a hard server dependency). Config keys:

    teacher_endpoint    base URL of the teacher (e.g. "http://127.0.0.1:8123/v1")
    teacher_api_key     optional Bearer token
    teacher_model       model id to request (ignored by single-model llama-server)
    system_prompt       the system turn of every generated sample
    user_template       prompt template; {topic} {grade} {i} are substituted
    topics              list of curriculum topics
    samples_per_topic   how many samples to generate per topic
    grade               grade band string (e.g. "1-8")
    max_tokens          completion cap (default 512)
    temperature         sampling temperature (default 0.7)
    output_file         output .jsonl path (relative -> training root, absolute allowed;
                        default datasets/generated.jsonl)
    resume              reuse existing lines and skip duplicates (default True)
    dedupe              hash assistant answers and drop repeats (default True)
"""

import hashlib
import os
import sys

from . import common

try:
    import requests
except Exception:  # pragma: no cover - defensive
    requests = None


def _substitute(template: str, topic: str, grade: str, i: int) -> str:
    base = template or "Creează o problemă de matematică despre {topic} și rezolv-o pas cu pas."
    return (base.replace("{topic}", str(topic)).replace("{grade}", str(grade)).replace("{i}", str(i)))


def _content(resp) -> str:
    try:
        data = resp.json()
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
    except Exception:
        return ""


def _ask(endpoint: str, api_key: str, model: str, messages, max_tokens, temperature):
    if requests is None:
        raise RuntimeError("requests is not installed on the training interpreter")
    base = (endpoint or "").rstrip("/")
    url = base + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    payload = {
        "model": model or "default",
        "messages": messages,
        "max_tokens": int(max_tokens or 512),
        "temperature": float(temperature if temperature is not None else 0.7),
        "stream": False,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=300)
    resp.raise_for_status()
    return _content(resp)


def _resolve_output(job_id: str, output_file: str) -> str:
    from ..storage import resolve_output_path
    rel = (output_file or "datasets/generated.jsonl").replace("\\", "/")
    path = resolve_output_path(rel)
    if path is None:
        raise ValueError(f"Invalid output_file: {output_file!r}")
    return path


def _existing_hashes(path: str) -> set:
    seen = set()
    if not os.path.isfile(path):
        return seen
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    import json
                    obj = json.loads(line)
                except ValueError:
                    continue
                for msg in obj.get("messages", []) or []:
                    if msg.get("role") == "assistant":
                        seen.add(hashlib.md5((msg.get("content") or "").encode("utf-8")).hexdigest())
                        break
    except OSError:
        pass
    return seen


def run(job_id: str, cfg: dict) -> int:
    endpoint = (cfg.get("teacher_endpoint") or "").strip()
    if not endpoint:
        return common.fail(job_id, "generate requires teacher_endpoint (an OpenAI-compatible base URL)")

    output_path = _resolve_output(job_id, cfg.get("output_file"))
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    topics = list(cfg.get("topics") or [])
    if not topics:
        return common.fail(job_id, "generate requires at least one topic")
    samples = int(cfg.get("samples_per_topic") or 10)
    grade = str(cfg.get("grade") or "1-8")
    system_prompt = str(cfg.get("system_prompt") or
                        "Ești un profesor de matematică pentru clasele 1-8. Răspunde DOAR în limba română.")
    template = str(cfg.get("user_template") or
                   "Creează o problemă de matematică de clasa {grade} despre {topic} și rezolv-o pas cu pas.")
    model = cfg.get("teacher_model") or ""
    api_key = cfg.get("teacher_api_key") or ""
    max_tokens = int(cfg.get("max_tokens") or 512)
    temperature = float(cfg.get("temperature") if cfg.get("temperature") is not None else 0.7)
    dedupe = bool(cfg.get("dedupe", True))
    resume = bool(cfg.get("resume", True))

    seen = _existing_hashes(output_path) if (resume or dedupe) else set()

    import json
    total = len(topics) * samples
    produced = 0
    skipped = 0
    for topic in topics:
        for i in range(samples):
            if common.should_stop(job_id):
                common.mark_stopped(job_id)
                return common.STOPPED_EXIT
            prompt = _substitute(template, topic, grade, i + 1)
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ]
            try:
                answer = _ask(endpoint, api_key, model, messages, max_tokens, temperature)
            except Exception as exc:
                return common.fail(job_id, f"Teacher request failed for topic {topic!r}: {exc}")
            answer = (answer or "").strip()
            if not answer:
                skipped += 1
                continue
            digest = hashlib.md5(answer.encode("utf-8")).hexdigest()
            if dedupe and digest in seen:
                skipped += 1
                continue
            seen.add(digest)
            record = {"messages": messages + [{"role": "assistant", "content": answer}]}
            with open(output_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            produced += 1
            if produced % 10 == 0 or produced == total:
                common.emit(job_id, "progress",
                            message=f"Generated {produced}/{total} (skipped {skipped})",
                            produced=produced, total=total, skipped=skipped,
                            percent=round(100.0 * produced / total, 1) if total else None)

    common.emit(job_id, "log", message=f"Done: {produced} new samples -> {output_path}")
    common.emit(job_id, "result", produced=produced, total=total, skipped=skipped)
    return 0


def main() -> int:
    job_dir_path = common.parse_job_dir_arg()
    job_id = common.job_id_from_dir(job_dir_path)
    cfg = common.read_config(job_id)

    common.mark_running(job_id, os.getpid())
    common.emit(job_id, "log", message="Generate worker started")

    try:
        code = run(job_id, cfg)
    except Exception as exc:
        return common.fail(job_id, f"Generate failed: {exc}")
    if code == common.STOPPED_EXIT:
        return 0
    if code:
        return code
    common.mark_done(job_id, cfg.get("output_file") or "datasets/generated.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
