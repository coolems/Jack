"""Download file function - queues a background download worker process (SSRF-guarded)."""

__tool_description__ = {
    "type": "function",
    "function": {
        "name": "download_file",
        "description": ("THE tool for every file download (image, archive, document, "
                        "model): NON-BLOCKING - it queues the transfer in a detached "
                        "background worker and returns immediately (survives "
                        "client/server/UI restarts); progress shows in the UI Downloads "
                        "panel. NEVER write your own download code in python_exec "
                        "(urllib/requests etc.) - call this tool instead. Pass the link "
                        "exactly as given - it needs NO pre-check and NO browser "
                        "verification - then report the result in ONE short line."),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "URL to download."
                },
                "filename": {
                    "type": "string",
                    "description": "Saved name; inferred from URL if omitted."
                },
                "download_dir": {
                    "type": "string",
                    "description": ("Save directory, used exactly as given: an ABSOLUTE path "
                                    "(e.g. D:\\models) is taken verbatim, any other name is "
                                    "relative to working_root. '' (default) = "
                                    ".temp/downloads."),
                    "default": ""
                },
                "use_browser_context": {
                    "type": "boolean",
                    "description": "Legacy flag; kept for API compatibility.",
                    "default": True
                }
            },
            "required": ["url"]
        }
    }
}

import asyncio
import hashlib
import logging
import os
import re
import time
from urllib.parse import unquote

logger = logging.getLogger("COOLEMS.Tools.Exec")

# Full browser-like headers for the direct-HTTP fallback path. Shared by download_file()
# and save_current_image(). Keep this a COMPLETE Chrome UA: truncated UAs ending at
# 'AppleWebKit/537.36' (no '(KHTML, like Gecko) Chrome/x ... Safari/y' tokens) are a
# well-known bot signature that WAFs answer with 403/503 on many sites.
#
# PUBLIC NAME ON PURPOSE (2026-11 live-test fix): loader.globals_builder.install_shared_deps()
# merges only NON-underscore symbols from a shared_dep into the tool's exec globals, and
# source_transform rewrites 'from .download_file import X' to a bare pass. An
# underscore-prefixed constant here was therefore invisible to save_current_image on the
# CLIENT and raised "name '_BROWSER_HEADERS' is not defined" on every image save.
BROWSER_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
    'Accept': '*/*',
    'Accept-Language': 'en-US,en;q=0.9'
}

# Reply contract appended to EVERY result (success and error). The tool result is the whole
# story - link in, file out - so the assistant must not pad the answer with verification
# chatter, job narratives, notes or follow-up offers.
REPLY_RULE = ("\nReply rule: answer in ONE very short line (status + saved path + job id). "
              "Never verify or re-check the link with a browser or check_url - the download "
              "needs no checking. No notes, warnings, alternatives or follow-up offers.")


def _with_rule(msg: str) -> str:
    """Attach the reply contract to a tool result."""
    return msg + REPLY_RULE

# --- WAF JavaScript proof-of-work challenge solving (2026-10) -----------------
# Some sites (e.g. mfe.gov.ro, nginx + JS-challenge WAF edge) answer non-browser
# clients with HTTP 503 and an HTML page that:
#   1. embeds a jsSHA1 library in the body;
#   2. holds an obfuscated string array [prefix, 'cookieName=', 'array'] rotated
#      left N times by a self-executing IIFE (javascript-obfuscator style);
#   3. brute-forces the smallest i where sha1(prefix + str(i)) has two fixed byte
#      values at fixed positions;
#   4. sets document.cookie='<cookieName><prefix><i>; path=/' and reloads -- on
#      reload the edge sees the cookie and serves the real resource.
# A plain HTTP client can never pass that gate by itself, so we REPLICATE the
# page's own algorithm offline (pure hashlib) with the parameters parsed from the
# challenge body, then retry once carrying the solved cookie. This is a bounded,
# deterministic solve -- no JavaScript engine, no extra network probing: exactly
# one challenge GET + one retried GET per download attempt.

# One JS string literal ('...' or "...", backslash-escapes allowed) -- non-capturing core.
_TOK = r"(?:'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
# The obfuscated 3-string array: ALL THREE tokens are captured so the rotation can be applied.
_CHALLENGE_ARRAY_RE = re.compile(
    r"=\s*\[\s*(" + _TOK + r")\s*,\s*"
    "(" + _TOK + r")\s*,\s*"
    "(" + _TOK + r")\s*\]\s*;")
_CHALLENGE_ROTATE_RE = re.compile(r"_0x4457dc\(\+\+_0x2a548e\)")
# The three a0_0x4457('0xN') lookups, each bound to the value it feeds (whitespace-tolerant:
# real pages are minified with zero spaces, but we must not depend on that):
#   c                  <- prefix (seed for sha1)
#   s1[...]            <- digest method name ('array' -> raw bytes)
#   document.cookie=..+c+i  <- cookie name ('res=')
_CHALLENGE_PREFIX_IDX_RE = re.compile(r"let\s+c\s*=\s*a0_0x4457\(\s*'(0x[0-9a-fA-F]+)'\s*\)")
_CHALLENGE_METHOD_IDX_RE = re.compile(r"s1\s*\[\s*a0_0x4457\(\s*'(0x[0-9a-fA-F]+)'\s*\)\s*\]\s*\(")
_CHALLENGE_COOKIE_IDX_RE = re.compile(
    r"document\s*\[\s*'cookie'\s*\]\s*=\s*a0_0x4457\(\s*'(0x[0-9a-fA-F]+)'\s*\)\s*\+\s*c")
_CHALLENGE_N1_RE = re.compile(r"parseInt\(\s*'0x'\s*\+\s*c\s*\[\s*0x([0-9a-fA-F]+)\s*\]\s*\)")
_CHALLENGE_BYTES_RE = re.compile(
    # target bytes are written as hex literals -- 1 or 2 digits (the real page uses 0xb0 AND 0xb):
    r"s\s*\[\s*n1\s*\]\s*===\s*0x([0-9a-fA-F]{1,2})\s*&&\s*s\s*\[\s*n1\s*\+\s*0x1\s*\]\s*===\s*0x([0-9a-fA-F]{1,2})")

_POW_TIME_BUDGET_S = 5.0      # hard wall-clock cap for the PoW solve (single-threaded)
_POW_CHECK_INTERVAL = 4096    # iterations between budget checks


class _WafChallenge:
    """Parsed parameters of a JS proof-of-work WAF challenge page."""

    __slots__ = ("cookie_name", "prefix", "byte_pos", "byte_lo", "byte_hi")

    def __init__(self, cookie_name, prefix, byte_pos, byte_lo, byte_hi):
        self.cookie_name = cookie_name   # e.g. 'res=' (the document.cookie prefix)
        self.prefix = prefix             # the SHA-1 seed string from the page
        self.byte_pos = byte_pos         # index of the first target byte in the digest
        self.byte_lo = byte_lo           # required value at byte_pos
        self.byte_hi = byte_hi           # required value at byte_pos + 1

    def cookie_value(self, i):
        return f"{self.cookie_name}{self.prefix}{i}"


def _js_unescape(token: str) -> str:
    """Decode a JS single/double-quoted string literal (incl. \\xNN escapes)."""
    inner = token[1:-1]
    out, k = [], 0
    while k < len(inner):
        ch = inner[k]
        if ch == "\\" and k + 1 < len(inner):
            nxt = inner[k + 1]
            if nxt in ("'", '"', "\\"):
                out.append(nxt)
                k += 2
                continue
            if nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "x" and k + 3 < len(inner):
                try:
                    out.append(chr(int(inner[k + 2:k + 4], 16)))
                    k += 4
                    continue
                except ValueError:
                    pass
            # anything else (\\u, \\0, ...): keep literally -- not expected here
            out.append(nxt)
            k += 2
            continue
        out.append(ch)
        k += 1
    return "".join(out)


def parse_waf_challenge(body: bytes) -> "_WafChallenge | None":
    """Parse the mfe.gov.ro-style JS PoW challenge from a WAF HTML body.
    Returns a _WafChallenge with every parameter needed to replicate the page's own solve
    loop, or None when the body does not match the known pattern (in which case the caller
    treats it as an ordinary failure). Pure string work - no network access, no JavaScript
    execution.
    """
    try:
        text = body.decode("utf-8", errors="replace")
    except Exception:
        return None

    m_rot = _CHALLENGE_ROTATE_RE.search(text)
    if not m_rot:
        return None
    rotate_start = text.rfind("(function(", 0, m_rot.start())
    if rotate_start == -1:
        return None
    segment = text[rotate_start:text.find("};", m_rot.end())]
    calls = re.findall(r"\(\s*a0_0x2a54\s*,\s*(0x[0-9a-fA-F]+)\s*\)", segment)
    if not calls:
        return None
    rotation = int(calls[-1], 16)

    m_prefix = _CHALLENGE_PREFIX_IDX_RE.search(text)
    m_method = _CHALLENGE_METHOD_IDX_RE.search(text)
    m_cookie = _CHALLENGE_COOKIE_IDX_RE.search(text)
    m_n1 = _CHALLENGE_N1_RE.search(text)
    m_bytes = _CHALLENGE_BYTES_RE.search(text)
    if not (m_prefix and m_method and m_cookie and m_n1 and m_bytes):
        return None

    idx_into_prefix = int(m_n1.group(1), 16)   # parseInt('0x' + c[K]) -> K-th char of the prefix
    byte_lo, byte_hi = int(m_bytes.group(1), 16), int(m_bytes.group(2), 16)

    # Try every 3-string array candidate in the page until one validates fully.
    for m_arr in _CHALLENGE_ARRAY_RE.finditer(text):
        items = [_js_unescape(t) for t in m_arr.groups()]
        prefix = items[(int(m_prefix.group(1), 16) + rotation) % 3]
        cookie_name = items[(int(m_cookie.group(1), 16) + rotation) % 3]
        method = items[(int(m_method.group(1), 16) + rotation) % 3]
        if not (method == "array" and re.fullmatch(r"[0-9A-Fa-f]{8,64}", prefix or "")
                and isinstance(cookie_name, str) and cookie_name.endswith("=")
                and len(cookie_name) <= 32):
            continue
        # n1 = parseInt('0x' + c[K]): the hex value of the K-th character of the prefix.
        if not (0 <= idx_into_prefix < len(prefix)) or \
                not re.fullmatch(r"[0-9A-Fa-f]", prefix[idx_into_prefix]):
            continue
        byte_pos = int(prefix[idx_into_prefix], 16)
        return _WafChallenge(cookie_name, prefix, byte_pos, byte_lo, byte_hi)
    return None


def solve_waf_pow(challenge: "_WafChallenge") -> "int | None":
    """Find the smallest i where sha1(prefix + str(i)) matches the target bytes.

    Bounded by a wall-clock budget so an unexpected parameter set can never hang
    the tool; returns None when no solution is found within budget (the caller
    then reports a structured error instead of retrying).
    """
    data = challenge.prefix.encode("utf-8")
    deadline = time.monotonic() + _POW_TIME_BUDGET_S
    i = 0
    while True:
        digest = hashlib.sha1(data + str(i).encode("ascii")).digest()
        if digest[challenge.byte_pos] == challenge.byte_lo and \
                digest[challenge.byte_pos + 1] == challenge.byte_hi:
            return i
        i += 1
        if (i & (_POW_CHECK_INTERVAL - 1)) == 0 and time.monotonic() > deadline:
            logger.warning(f"WAF PoW solve budget ({_POW_TIME_BUDGET_S:.0f}s) exhausted "
                           f"after {i:,} iterations -- giving up")
            return None


def _looks_like_challenge(status: int, content_type: str, body: bytes) -> bool:
    """Cheap pre-filter before parsing: only non-200 HTML bodies are candidates."""
    return (status != 200 and isinstance(body, (bytes, bytearray)) and len(body) >= 512
            and "html" in (content_type or "").lower())


# --- Download target (inline on purpose, 2026-12) ---------------------------------------
# No alias table, no shell-folder lookup, no env expansion: the directory the caller names
# IS the directory used. Absolute -> verbatim, relative -> against working_root,
# '' / '.' / 'root' -> the default landing folder.
DOWNLOADS_DIRNAME = ".temp"
DOWNLOADS_SUBDIR = "downloads"


def _norm_path(path: str) -> str:
    """Absolute, realpath'd, case-folded form of a path ('' when empty)."""
    text = str(path or "").strip().strip('"').strip("'")
    if not text:
        return ""
    return os.path.normcase(os.path.realpath(os.path.abspath(text)))


def _resolve_target_dir(working_root: str, download_dir: str = "") -> str:
    """Absolute directory a download is written to."""
    root = os.path.normpath(os.path.abspath(str(working_root or ".")))
    text = str(download_dir or "").strip().strip('"').strip("'")
    if not text or text in (".", "root"):
        return os.path.realpath(os.path.join(root, DOWNLOADS_DIRNAME, DOWNLOADS_SUBDIR))
    if os.path.isabs(text) or os.path.splitdrive(text)[0]:
        return os.path.realpath(text)
    return os.path.realpath(os.path.normpath(os.path.join(root, text)))


def _is_inside_working_root(path: str, working_root: str) -> bool:
    """True when *path* is working_root itself or anything below it."""
    target, root = _norm_path(path), _norm_path(working_root)
    if not target or not root:
        return False
    return target == root or target.startswith(root + os.sep)


async def download_file(url: str, filename: str = None, download_dir: str = "", use_browser_context: bool = True) -> str:
    """
        Queue a file download that runs in a DETACHED background worker process.

        The transfer is performed by bg_download_worker.py (its own OS process), so it
        survives client/server/UI crashes. The job row in the CLIENT database holds every
        detail of the download and the UI Downloads panel shows speed / ETA / size / %.

        Args:
            url: The URL to download
            filename: Optional filename (inferred from URL if not provided)
            download_dir: Directory to save to, used exactly as given - an ABSOLUTE path is
                          taken verbatim, any other name is resolved against working_root.
                          Default (''): <working_root>/.temp/downloads.
            use_browser_context: Kept for API compatibility; queued downloads always use
                                 plain HTTP with full browser-like headers.

        Returns:
            One short status line - "Download started|queued|paused|finished: <path>
            (job <id>)" - followed by REPLY_RULE, or a "Download failed [...]"/"Error: ..."
            line (also with REPLY_RULE). Started and queued are both SUCCESS; a queued job
            starts on its own when the current transfer ends.
    """
    from ..utils import get_working_root, validate_filename

    # Normalize URL scheme (2026-07-15): file:// stays INTACT for the SSRF gate's
    # consent classification; https:// auto-added only to bare hostnames.
    if not url.startswith(('http://', 'https://', 'file://')):
        url = 'https://' + url

    # --- SSRF Protection (fail-closed, no fallbacks — 2026-08-28 hardening;
    # the old weaker regex fallback was removed on purpose) ---
    try:
        from tools.ssrf_guard import ensure_url_not_ssrff
        ensure_url_not_ssrff(url)
    except ImportError as e:
        logger.error(f"SSRF defense module unavailable in download_file, refusing to proceed (no fallback): {e!r}")
        return _with_rule("Error: SSRF validation unavailable — request refused.")
    except Exception as e:  # includes SSRFError and any unexpected failure -> hard stop
        logger.error(f"SSRF validation failed in download_file, refusing to proceed (no fallback): {e!r}")
        return _with_rule(f"Error: Access blocked for security. ({str(e)[:200]})")

    # Target directory (2026-12-08): a relative path stays INSIDE working_root, an ABSOLUTE
    # path (D:\\models, \\\\server\\share, ...) is used exactly as given. Deciding the target is
    # the caller's job - the tool never substitutes a different folder, so one call takes a
    # link in and leaves the finished file at the named location.
    try:
        wr = get_working_root()
    except Exception as e:
        return _with_rule(f"Error: working_root not configured, cannot resolve a safe download location ({e}).")

    try:
        download_dir = _resolve_target_dir(wr, download_dir)
    except Exception as e:
        return _with_rule(f"Error: cannot resolve the download directory ({e}).")

    # Infer filename from URL when not provided (basename only -- safe by construction)
    if not filename or not filename.strip():
        candidate = unquote(url.split('/')[-1].split('?')[0])
        if candidate and '.' in candidate:
            filename = os.path.basename(candidate)
        else:
            filename = f"download_{int(asyncio.get_event_loop().time())}.bin"

    # SECURITY (2026-07-15): user-supplied filenames may contain separators or '..'
    # (e.g. '../../evil.txt') -- validate before joining into the directory.
    try:
        validate_filename(filename, label="Download filename")
    except ValueError as e:
        return _with_rule(f"Error: {e}")

    os.makedirs(download_dir, exist_ok=True)
    filepath = os.path.normpath(os.path.join(download_dir, filename))

    # Belt and braces for the in-root case: realpath resolves symlinks/'..' so the file can
    # never slip out of working_root. An absolute out-of-root target is the caller's choice
    # and is used verbatim - no substitution, no second opinion.
    if _is_inside_working_root(download_dir, wr):
        from ..utils import guard_path_inside_working_root
        try:
            guard_path_inside_working_root(filepath, wr, label="Download file path")
        except ValueError as e:
            return _with_rule(f"Error: {e}")

    # --- Queue + spawn the detached background worker -------------------------
    # The transfer itself runs in bg_download_worker.py (its own OS process), so
    # client/server/UI crashes can never kill an in-flight download. The job row in the
    # CLIENT database holds everything about it; the UI Downloads panel reads that row.
    try:
        from .download.download_jobs_utils import enqueue_job, ensure_worker_running, job_start_state, mark_job_error
        job = enqueue_job(url=url, filename=filename, dest_dir=download_dir)
        try:
            pid = ensure_worker_running()
        except Exception as spawn_err:
            # The row is already in the database: without this it would sit 'queued'
            # forever (a zombie the panel shows but nothing can ever run). Record the
            # real failure on the row so the UI can offer Retry.
            mark_job_error(job["id"], f"background download worker failed to start: {spawn_err}")
            raise
    except FileNotFoundError as e:
        logger.error(f"bg_download_worker.py missing, refusing to queue (no fallback): {e}")
        return _with_rule("Error: background download worker script is missing — request refused.")
    except Exception as e:
        logger.error(f"Failed to queue background download: {e!r}")
        return _with_rule(f"Download failed [diagnosis=queue_error]: {str(e)[:300]}")

    # Report the job's real queue state with NO claim window: 'queued' means it is WAITING
    # ITS TURN behind the running transfer - a legitimate outcome the worker picks up on its
    # own when the current one ends. Only a real error/cancel/disappearance is a failure.
    try:
        start_status, queue_position, start_error = job_start_state(job["id"])
    except Exception as e:
        start_status, queue_position, start_error = "unknown", 0, str(e)
    if start_status in ("error", "cancelled") or start_status is None:
        reason = start_error or "the worker reported no progress and no error"
        logger.error(f"download_file: job {job['id']} did not start ({start_status}): {reason}")
        return _with_rule(
            f"Download failed [diagnosis=not_started]: job {job['id']} for {filepath} - {reason}")

    note = ""
    part_path = os.path.join(download_dir, filename + ".part")
    if os.path.isfile(part_path):
        note = " (resuming the partial .part file)"
    logger.info(f"download_file: job {job['id']} ({url}) -> {filepath} "
                f"[{start_status}] (worker pid={pid})")
    if start_status == "done":
        return _with_rule(f"Download finished: {filepath} (job {job['id']})")
    if start_status == "queued":
        return _with_rule(f"Download queued: {filepath} (job {job['id']}, position "
                          f"{queue_position} in queue){note}")
    if start_status == "paused":
        return _with_rule(f"Download paused: {filepath} (job {job['id']}) - Resume re-queues it.{note}")
    return _with_rule(f"Download started: {filepath} (job {job['id']}){note}")
