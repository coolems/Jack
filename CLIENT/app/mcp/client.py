"""MCP client — one connection per enabled server (2026-12).

Lifecycle: start transport -> `initialize` (protocolVersion + capabilities + clientInfo)
-> `notifications/initialized` -> `tools/list` (cached) -> optional `resources/list` +
`resources/templates/list`. Nothing is fetched until the model asks, and a server that
never connected contributes no definitions.

Result policy (the part that protects the context window):
  * text parts are clipped and the FULL payload spills to a file, so an oversized MCP
    result is a bounded preview + a locator, never a silent truncation;
  * a `blob` (base64) never enters history — it is saved as a file and reported as
    uri + mime + byte size;
  * a server-level tool failure is reported as isError text, so the child/parent loop
    keeps running instead of raising.

A transport that dies mid-request is reconnected but the call is NOT retried: we cannot
know whether the server executed it, and re-running a side-effecting tool would be worse
than telling the model the call did not happen.
"""

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List

from .config import McpServerConfig
from .protocol import MAX_FRAME_BYTES, JsonRpcError, make_transport

logger = logging.getLogger("COOLEMS.MCP.Client")

#: Largest base64 payload a server may hand us (chars). The transports already cap a frame
#: /response body at MAX_FRAME_BYTES, so this only restates that ceiling for the decode step.
MAX_BLOB_BASE64_CHARS = MAX_FRAME_BYTES
#: Largest tool list one server may contribute to the model's schema. A server that
#: advertises more is truncated (and logged) rather than inflating every turn's request.
MAX_TOOLS_PER_SERVER = 200
#: Largest total inputSchema payload one server may add to EVERY request. 200 tools is a
#: count cap only: a server handing out 200 schemas of 15 KB each would add ~3 MB to every
#: turn and destroy the context window, so the byte ceiling is the one that actually
#: protects the loop. Exceeding it truncates that server's contribution (logged).
MAX_SCHEMA_CHARS_PER_SERVER = 60_000
#: Longest tool name a server may advertise. It becomes the function name the model must
#: emit back verbatim, and one frame is capped at MAX_FRAME_BYTES - so without this a server
#: could advertise a megabyte-long name and put it in every request.
MAX_TOOL_NAME_CHARS = 100
#: Largest resource/template list one server may hand over. A listing is model-facing text,
#: so an endless list from one server would inflate every turn of that chat.
MAX_LIST_ITEMS = 200

PROTOCOL_VERSION = "2025-06-18"
CLIENT_NAME = "coolems-client"
# Bounds come from config.py (MCP_TEXT_PREVIEW_CHARS / MCP_INSTRUCTIONS_MAX_CHARS).
try:
    from client_config import MCP_TEXT_PREVIEW_CHARS as TEXT_PREVIEW_CHARS, \
        MCP_INSTRUCTIONS_MAX_CHARS as INSTRUCTIONS_MAX_CHARS
except Exception:  # pragma: no cover - defensive
    TEXT_PREVIEW_CHARS = 4000
    INSTRUCTIONS_MAX_CHARS = 1200


@dataclass
class McpToolDef:
    """One tool offered by a server, already namespaced for the model."""

    name: str            # mcp__<server>__<tool>
    server: str
    tool: str
    description: str
    input_schema: Dict[str, Any] = field(default_factory=dict)


@dataclass
class McpToolResult:
    """What tools/call gave back, already reduced to model-safe text."""

    text: str
    is_error: bool = False
    spill_path: str = ""


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text)[:60] or "mcp"


def _spill(spill_dir: str, server: str, label: str, content: str) -> str:
    """Write the complete payload outside the repo root (scratch policy: .temp/)."""
    if not spill_dir:
        return ""
    try:
        os.makedirs(spill_dir, exist_ok=True)
        path = os.path.join(spill_dir, f"{_slug(server)}-{_slug(label)}-{uuid.uuid4().hex[:8]}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path
    except OSError as e:
        logger.debug("[MCP:%s] spill failed: %s", server, e)
        return ""


def _preview(text: str, spill_path: str) -> str:
    if len(text) <= TEXT_PREVIEW_CHARS:
        return text
    half = TEXT_PREVIEW_CHARS // 2
    note = f"\n...[{len(text) - TEXT_PREVIEW_CHARS} chars omitted"
    note += f" - full payload: {spill_path}]" if spill_path else " - call again with narrower arguments]"
    return text[:half] + note + "\n" + text[-half:]


#: MIME type -> file extension for saved blobs. The extension drives downstream type
#: detection (is_image_file is extension-first), so an image/png blob must not land as
#: '.bin' - view_image would reject it as "not an image". Unknown types keep '.bin'.
_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "image/tiff": ".tiff",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/plain": ".txt",
    "text/html": ".html",
    "text/markdown": ".md",
}


def _blob_extension(mime: str) -> str:
    """File extension for a saved blob's mime type, else '.bin'."""
    if isinstance(mime, str):
        # Strip any parameters, e.g. 'image/png; charset=binary'.
        base = mime.split(";", 1)[0].strip().lower()
        if base in _MIME_TO_EXT:
            return _MIME_TO_EXT[base]
    return ".bin"


class McpClient:
    """One server connection. Never raises from connect()/call() - state is reported."""

    def __init__(self, cfg: McpServerConfig, *, spill_dir: str = ""):
        self.cfg = cfg
        self.spill_dir = spill_dir
        self.connected = False
        self.error = ""
        #: Set when the http endpoint was refused by the SSRF gate: the human's approval of
        #: that exact URL is what unlocks the connection (registry asks the 'url' card).
        self.needs_consent = False
        self.consent_reason = ""
        self.instructions = ""
        self.server_info = ""
        #: Reasons the entry's headers cannot be used (unset '${NAME}', or an expanded value
        #: that is not a valid header). Reported in status()/error, never with the value.
        self.header_problems: List[str] = []
        #: What the server declared in `initialize`. Resources are asked only when the
        #: server says it has them (see connect()).
        self.server_caps: Dict[str, Any] = {}
        self.tools: List[McpToolDef] = []
        self.resources: List[Dict[str, Any]] = []
        self.templates: List[Dict[str, Any]] = []
        self._transport = None

    @property
    def transport(self):
        return self._transport

    async def connect(self) -> bool:
        """Handshake + tool listing. Returns False with a readable `error` on failure."""
        self.connected = False
        self.error = ""
        self.needs_consent = False
        self.consent_reason = ""
        self.header_problems = []
        # Resolve the entry's headers BEFORE anything is contacted: a '${NAME}' whose
        # variable is unset (or whose value cannot be sent) means we cannot authenticate to
        # this endpoint, and an anonymous request would be a different - and wrong - request.
        # Guarded: connect() must never raise, and a registry built from hand-made configs
        # can carry a header value the validator never saw.
        try:
            headers, problems = (self.cfg.resolve_headers()
                                 if self.cfg.transport == "http" else ({}, []))
        except Exception as e:
            headers, problems = {}, [f"the headers could not be read ({type(e).__name__})"]
        if problems:
            self.header_problems = problems
            self.error = "header(s) unusable: " + "; ".join(problems)
            logger.warning("[MCP:%s] connect refused: %s", self.cfg.name, self.error)
            # This returns BEFORE make_transport(), so a transport from an earlier connect
            # would stay open while we report 'not connected' (the failure path below always
            # closes). Close it here so a refused reconnect never leaves a live pool behind.
            await self.close()
            return False
        try:
            self._transport = make_transport(self.cfg, self.cfg.name, headers=headers)
            if hasattr(self._transport, "start"):
                # stdio transports need a process; http transports are ready on request.
                await self._transport.start()
            info = await self._transport.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}},
                "clientInfo": {"name": CLIENT_NAME, "version": "1.0"},
            }, self.cfg.timeout_sec)
            await self._transport.notify("notifications/initialized", {})
            self.server_info = str((info or {}).get("serverInfo", {}).get("name") or self.cfg.name)
            raw_instr = (info or {}).get("instructions")
            if isinstance(raw_instr, str) and raw_instr.strip():
                self.instructions = raw_instr.strip()[:INSTRUCTIONS_MAX_CHARS]

            listed = await self._transport.request("tools/list", {}, self.cfg.timeout_sec)
            self.tools = self._parse_tools(listed)

            # Resources are OPTIONAL: ask them only when the server declared the capability.
            # Asking unconditionally cost a tools-only server 2 x timeout_sec of dead time
            # (measured: 6.1s at timeout 3, 60.1s with the default 30) on EVERY startup and
            # on every Settings save, because connect_all() is sequential. A server that
            # declares resources and then stays silent is still bounded by its own timeout,
            # and an error answer must not fail the connection (see _soft_list).
            caps = (info or {}).get("capabilities")
            self.server_caps = caps if isinstance(caps, dict) else {}
            if "resources" in self.server_caps:
                self.resources = await self._soft_list("resources/list")
                self.templates = await self._soft_list("resources/templates/list")
            self.connected = True
            logger.info("[MCP:%s] connected (%s tool(s), %s resource(s))",
                        self.cfg.name, len(self.tools), len(self.resources))
            return True
        except JsonRpcError as e:
            self.error = str(e)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
        # An endpoint the SSRF gate refused is not a broken server - it is a target waiting
        # for the human's approval. Report it as such so the registry can ask the card.
        if getattr(self._transport, "needs_consent", False):
            self.needs_consent = True
            self.consent_reason = getattr(self._transport, "consent_reason", "") or self.error
        logger.warning("[MCP:%s] connect failed: %s", self.cfg.name, self.error)
        await self.close()
        return False

    async def _soft_list(self, method: str) -> List[Dict[str, Any]]:
        """Optional capability: a server without resources answers with an error object,
        which must not make the whole connection fail.

        Capped at MAX_LIST_ITEMS: a listing is handed to the model as tool output, so an
        endless list from one server would inflate every turn of that chat."""
        try:
            out = await self._transport.request(method, {}, self.cfg.timeout_sec)
        except JsonRpcError:
            return []
        raw = (out or {}).get("resources") or (out or {}).get("resourceTemplates") or []
        items = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
        if len(items) > MAX_LIST_ITEMS:
            logger.warning("[MCP:%s] %s returned %d item(s); only the first %d are kept",
                           self.cfg.name, method, len(items), MAX_LIST_ITEMS)
            items = items[:MAX_LIST_ITEMS]
        return items

    def _parse_tools(self, listed: Any) -> List[McpToolDef]:
        raw = (listed or {}).get("tools") or []
        out: List[McpToolDef] = []
        schema_chars = 0
        for t in raw:
            if not isinstance(t, dict):
                continue
            if len(out) >= MAX_TOOLS_PER_SERVER:
                logger.warning("[MCP:%s] server advertises %d tool(s); only the first %d are "
                               "offered to the model", self.cfg.name, len(raw),
                               MAX_TOOLS_PER_SERVER)
                break
            tool = str(t.get("name") or "").strip()
            if not tool:
                continue
            if len(tool) > MAX_TOOL_NAME_CHARS:
                logger.warning("[MCP:%s] tool name of %d chars exceeds %d - skipped",
                               self.cfg.name, len(tool), MAX_TOOL_NAME_CHARS)
                continue
            schema = t.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            # The schema joins EVERY request of this chat, so the byte ceiling is what
            # actually protects the context window (MAX_TOOLS_PER_SERVER is only a count cap).
            size = len(json.dumps(schema, ensure_ascii=False))
            if schema_chars + size > MAX_SCHEMA_CHARS_PER_SERVER:
                logger.warning("[MCP:%s] tool schemas exceed the %d-char ceiling after %d "
                               "tool(s) - the rest of this server's %d tool(s) are not offered",
                               self.cfg.name, MAX_SCHEMA_CHARS_PER_SERVER, len(out), len(raw))
                break
            schema_chars += size
            out.append(McpToolDef(
                name=f"mcp__{self.cfg.name}__{tool}", server=self.cfg.name, tool=tool,
                description=str(t.get("description") or ""), input_schema=schema))
        return out

    async def call_tool(self, tool: str, arguments: Dict[str, Any]) -> McpToolResult:
        if not self.connected or self._transport is None:
            return McpToolResult(f"MCP server '{self.cfg.name}' is not connected"
                                 f" ({self.error or 'never started'}).", is_error=True)
        try:
            result = await self._transport.request("tools/call",
                                                   {"name": tool, "arguments": arguments or {}},
                                                   self.cfg.timeout_sec)
        except JsonRpcError as e:
            message = str(e)
            if "transport closed" in message or "not connected" in message:
                # Reconnect for later calls, but never re-run this one: we cannot know
                # whether the server executed it.
                await self.close()
                # Report what the reconnect actually did: an entry whose headers stopped
                # resolving (env var unset since the last connect) must not be described as
                # reconnected, or the model would retry a call that cannot run.
                if await self.connect():
                    message += (" - the call may or may not have run; reconnect succeeded, "
                                "call it again only if repeating it is safe.")
                else:
                    message += (f" - the call may or may not have run; reconnect failed "
                                f"({self.error or 'unknown reason'}). Do not retry it.")
            return McpToolResult(message, is_error=True)
        return self._reduce(result, tool)

    def _reduce(self, result: Any, tool: str) -> McpToolResult:
        if not isinstance(result, dict):
            return McpToolResult("Invalid MCP tool result: expected an object.", is_error=True)
        parts = result.get("content") or []
        texts: List[str] = []
        blobs: List[str] = []
        files: List[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind == "text":
                texts.append(str(part.get("text") or ""))
            elif kind == "image" or (kind == "resource" and isinstance(part.get("resource"), dict)
                                     and part["resource"].get("blob")):
                blob = str(part.get("data") or part.get("blob") or part.get("resource", {}).get("blob") or "")
                mime = str(part.get("mimeType") or part.get("resource", {}).get("mimeType")
                           or "application/octet-stream")
                saved = self._save_blob(blob, mime, tool)
                if saved:
                    files.append(saved)
                hint = ("view it with view_image" if (mime or "").startswith("image/")
                        else "read/transcribe it if needed")
                blobs.append(f"[binary payload ({mime}, {len(blob)} base64 bytes)"
                             + (f" saved to {saved} - {hint}]" if saved
                                else " - not shown; it cannot go into the transcript]"))
            elif kind == "resource" and isinstance(part.get("resource"), dict):
                texts.append(str(part["resource"].get("text") or ""))
            else:
                texts.append(f"[unsupported content part: {kind}]")
        body = "\n".join(t for t in texts if t)
        if not body and isinstance(result.get("structuredContent"), dict):
            body = json.dumps(result["structuredContent"], ensure_ascii=False)
        if blobs:
            body = (body + "\n" if body else "") + "\n".join(blobs)
        # Spill ONLY when the payload is oversized; a binary-only result uses the saved
        # binary file as its locator, so we never write a text file describing a blob.
        spill = _spill(self.spill_dir, self.cfg.name, tool, body) if len(body) > TEXT_PREVIEW_CHARS else ""
        if not spill and len(files) == 1:
            spill = files[0]
        text = _preview(body, spill) or "(the server returned no content)"
        return McpToolResult(text, is_error=bool(result.get("isError")), spill_path=spill)

    def _save_blob(self, blob: str, mime: str, label: str) -> str:
        """Decode a base64 payload to a file in the scratch dir. '' when impossible.

        The file extension follows *mime* (see _blob_extension) so an image blob is
        saved as .png/.jpg rather than .bin - downstream type detection keys off the
        extension, and a .bin full of PNG bytes was rejected as "not an image".
        """
        if not blob or not self.spill_dir:
            return ""
        # A server must not be able to fill the disk (or this process's memory) with one
        # tool result: the same ceiling the transports put on a frame.
        if len(blob) > MAX_BLOB_BASE64_CHARS:
            logger.warning("[MCP:%s] blob of %d base64 chars exceeds the %d-char ceiling - not saved",
                           self.cfg.name, len(blob), MAX_BLOB_BASE64_CHARS)
            return ""
        try:
            import base64
            os.makedirs(self.spill_dir, exist_ok=True)
            path = os.path.join(self.spill_dir,
                                f"{_slug(self.cfg.name)}-{_slug(label)}-{uuid.uuid4().hex[:8]}"
                                f"{_blob_extension(mime)}")
            with open(path, "wb") as f:
                f.write(base64.b64decode(blob))
            return path
        except Exception as e:
            logger.debug("[MCP:%s] blob save failed: %s", self.cfg.name, e)
            return ""

    async def list_resources(self) -> List[Dict[str, Any]]:
        return self.resources

    async def list_templates(self) -> List[Dict[str, Any]]:
        return self.templates

    async def read_resource(self, uri: str) -> McpToolResult:
        if not self.connected or self._transport is None:
            return McpToolResult(f"MCP server '{self.cfg.name}' is not connected"
                                 f" ({self.error or 'never started'}).", is_error=True)
        try:
            out = await self._transport.request("resources/read", {"uri": uri},
                                                self.cfg.timeout_sec)
        except JsonRpcError as e:
            return McpToolResult(str(e), is_error=True)
        contents = (out or {}).get("contents") or []
        texts: List[str] = []
        files: List[str] = []
        for c in contents:
            if not isinstance(c, dict):
                continue
            if c.get("text"):
                texts.append(str(c["text"]))
            elif c.get("blob"):
                blob = str(c["blob"])
                mime = str(c.get("mimeType") or "application/octet-stream")
                saved = self._save_blob(blob, mime, uri)
                if saved:
                    files.append(saved)
                texts.append(f"[binary resource {uri} ({mime}, {len(blob)} base64 bytes)"
                             + (f" saved to {saved}]" if saved else " - not shown]"))
        body = "\n".join(texts) or f"(resource {uri} returned no readable text)"
        spill = _spill(self.spill_dir, self.cfg.name, uri, body) if len(body) > TEXT_PREVIEW_CHARS else ""
        if not spill and len(files) == 1:
            spill = files[0]
        return McpToolResult(_preview(body, spill), is_error=False, spill_path=spill)

    async def close(self) -> None:
        transport = self._transport
        self._transport = None
        self.connected = False
        if transport is not None:
            try:
                await transport.close()
            except Exception as e:
                logger.debug("[MCP:%s] close failed (non-fatal): %s", self.cfg.name, e)


#: Duck-typed check: a stdio transport owns a process and needs start(); the http
#: transport is ready on the first request. Both live in protocol.py.
