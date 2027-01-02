"""SERVER side of the CLIENT update stream (the update wire protocol).

One UpdateSession per authenticated connection (direct WS: a local in the message
loop; relay: one per relayed client id). The session snapshots the SERVER-owned
CLIENT file list + final hash at 'begin' and then streams exactly one file per
'next' request - in memory only, nothing is stored on disk (no manifest):

    C->S  client_update_begin            -> S->C client_update_started
                                              {final_hash, total_files, total_bytes,
                                               keep: {dirs, names, suffixes, prefixes}}
    C->S  client_update_next {seq}       -> S->C client_update_file
                                              {seq, total, path, encoding, content,
                                               size, sha256}
    C->S  client_update_next {seq: N+1}  -> S->C client_update_complete
                                              {final_hash, files_sent}
    any problem                          -> S->C client_update_error {message}

seq is 1-based. A file counts as sent once the client asks for the next one, and
'complete' is only answered after the whole list was sent (seq == total + 1).
encoding is 'utf-8' for text files and 'base64' for anything that is not UTF-8.
size/sha256 are sent on every file frame so the CLIENT can verify what arrived
before trusting it; old updaters ignore the extra fields.
"""

import base64
import hashlib
import logging
import os

from . import version

logger = logging.getLogger("COOLEMS.ClientDist")

# One file per JSON frame; the WS cap is 10 MiB (WEB_RELAY_MAX_MESSAGE_SIZE).
# Refuse to start a stream that would die mid-pull on an oversized file.
# Binary files go base64 (+33% inflation): a 7 MiB file becomes a ~9.4 MiB
# frame, still under the cap with room for the JSON envelope.
MAX_FILE_BYTES = 7 * 1024 * 1024


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_file(path: str) -> tuple[str, str, int, str]:
    """(encoding, content, size, sha256) for one file: 'utf-8' when it decodes, else 'base64'."""
    with open(path, "rb") as f:
        data = f.read()
    try:
        return "utf-8", data.decode("utf-8"), len(data), _sha256_bytes(data)
    except UnicodeDecodeError:
        return "base64", base64.b64encode(data).decode("ascii"), len(data), _sha256_bytes(data)


def _error(message: str) -> dict:
    return {"type": "client_update_error", "message": message}


class UpdateSession:
    """One update stream: snapshot at begin, one file per next, complete at the end."""

    def __init__(self):
        self.root = ""
        self.files: list[str] = []
        self.final_hash = ""
        self.total_bytes = 0
        self.sent = 0
        self.active = False

    def begin(self) -> dict:
        """Snapshot the SERVER-owned file list for this stream."""
        root = version.client_dir()
        files = version.current_files()
        final = version.current_hash()
        total_bytes = 0
        for rel in files:
            try:
                size = os.path.getsize(os.path.join(root, rel))
            except OSError as e:
                logger.error("[CLIENT-DIST] refusing update stream: owned file %s missing: %s", rel, e)
                return _error(f"owned file {rel} is missing on the SERVER")
            if size > MAX_FILE_BYTES:
                logger.error("[CLIENT-DIST] refusing update stream: %s is %d bytes (> %d)",
                             rel, size, MAX_FILE_BYTES)
                return _error(f"owned file {rel} is too large for the update stream "
                              f"({size} bytes > {MAX_FILE_BYTES})")
            total_bytes += size
        self.root = root
        # The launcher travels FIRST so a crash right after the wipe still leaves a
        # desktop.py in place (the pending check routes the next start to the updater).
        self.files = [f for f in files if f == "desktop.py"] + [f for f in files if f != "desktop.py"]
        self.final_hash = final
        self.total_bytes = total_bytes
        self.sent = 0
        self.active = True
        logger.info("[CLIENT-DIST] update stream started: %d file(s), %d bytes, hash=%s",
                    len(files), total_bytes, final[:16])
        return {
            "type": "client_update_started",
            "final_hash": final,
            "total_files": len(files),
            "total_bytes": total_bytes,
            # the small keep list: the CLIENT wipes everything else before pulling
            "keep": version.keep_spec(),
        }

    def next(self, seq) -> dict:
        """Answer one client_update_next: the requested file, complete, or an error."""
        if not self.active:
            return _error("update session not started (send client_update_begin first)")
        try:
            seq = int(seq)
        except (TypeError, ValueError):
            return _error(f"client_update_next needs an integer seq, got {seq!r}")
        total = len(self.files)
        if seq == total + 1 and self.sent == total:
            # The client asked for the file after the last one: the list is exhausted.
            self.active = False
            logger.info("[CLIENT-DIST] update stream complete: %d file(s) sent", self.sent)
            return {
                "type": "client_update_complete",
                "final_hash": self.final_hash,
                "files_sent": self.sent,
            }
        if seq != self.sent + 1 or seq < 1 or seq > total:
            return _error(f"out-of-order client_update_next seq={seq} (expected {self.sent + 1})")
        rel = self.files[seq - 1]
        try:
            encoding, content, size, sha256 = encode_file(os.path.join(self.root, rel))
        except OSError as e:
            return _error(f"cannot read {rel}: {e}")
        self.sent = seq
        return {
            "type": "client_update_file",
            "seq": seq,
            "total": total,
            "path": rel,
            "encoding": encoding,
            "content": content,
            "size": size,
            "sha256": sha256,
        }


def update_frame(session, msg: dict):
    """Handle one client_update_* request frame -> (session, response_frame).

    *session* is the per-connection UpdateSession or None. A finished session is
    dropped (None) so the next client_update_begin starts a fresh stream.
    """
    t = msg.get("type")
    if t == "client_update_begin":
        session = UpdateSession()
        return session, session.begin()
    if t == "client_update_next":
        if session is None:
            return None, _error("update session not started (send client_update_begin first)")
        frame = session.next(msg.get("seq"))
        if frame.get("type") == "client_update_complete":
            session = None
        return session, frame
    return session, _error(f"unknown update request {t!r}")
