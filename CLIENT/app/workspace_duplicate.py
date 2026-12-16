"""Duplicate a workspace (settings + full chat history) under a fresh workspace id.

Called by ``POST /api/conversations/{id}/duplicate`` inside its own write transaction, so
the clone is atomic: either the new workspace exists with its complete history or nothing
was written.

What the copy carries:
  * the workspace's own settings: title (marked " (copy)"), model, system_prompt, color,
    working_root, workspace_note and parent (kept only when this client owns that parent,
    otherwise the copy lands at Root);
  * every ``messages`` row, cloned with a FRESH uuid id (timestamps and content verbatim);
  * every ``turn_log`` row: new row id, ``message_id`` remapped to the cloned message's id,
    and ``payload.turn_id`` replaced by a fresh uuid - the UI keys cycle blocks by
    (conv_id, turn_id) and refuses a turn_id another workspace already owns, so sharing the
    source's turn_id would silently drop the copy's turn blocks on reload.

``unread_finished`` is left at its default 0: the copy is not an unseen background result.
"""

import json
import uuid

from fastapi import HTTPException

from app.workspace_access import NO_OWNER
from app.workspace_tree import allocate_workspace_id

COPY_SUFFIX = " (copy)"


def _copyable_parent(cursor, parent_id, owner_ip):
    """The source's parent id when this client owns it, else None (copy goes to Root)."""
    if not parent_id:
        return None
    row = cursor.execute(
        "SELECT ip_address FROM conversations WHERE id = ?", (parent_id,)
    ).fetchone()
    if row is None:
        return None
    owner = row[0]
    if owner not in (None, "", NO_OWNER) and owner != owner_ip:
        return None
    return parent_id


def _fresh_turn_payload(raw):
    """Clone a turn_log payload with a new turn_id.

    Non-JSON / non-object payloads are copied verbatim: the reader (app.turn_log.parse_payload)
    already skips them, and there is no turn_id to rewrite.
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(data, dict):
        return raw
    data["turn_id"] = str(uuid.uuid4())
    return json.dumps(data, ensure_ascii=False)


def duplicate_workspace(cursor, source_id: str, owner_ip: str):
    """Clone workspace *source_id* for *owner_ip*; caller holds the write lock.

    Returns ``(new_id, new_title, message_count, turn_log_count)``.
    """
    source = cursor.execute(
        "SELECT title, model, system_prompt, color, parent_id, working_root, workspace_note "
        "FROM conversations WHERE id = ?",
        (source_id,),
    ).fetchone()
    if source is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    new_id = allocate_workspace_id(cursor)
    new_title = f"{source[0] or 'New Workspace'}{COPY_SUFFIX}"
    parent_id = _copyable_parent(cursor, source[4], owner_ip)

    cursor.execute(
        "INSERT INTO conversations (id, title, model, system_prompt, ip_address, "
        "parent_id, working_root, color, workspace_note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (new_id, new_title, source[1], source[2], owner_ip, parent_id,
         source[5], source[3], source[6]),
    )

    message_ids = {}
    cursor.execute(
        "SELECT id, role, content, media_urls, file_contents, is_steer, timestamp "
        "FROM messages WHERE conversation_id = ? ORDER BY timestamp, rowid",
        (source_id,),
    )
    for row in cursor.fetchall():
        clone_id = str(uuid.uuid4())
        message_ids[row[0]] = clone_id
        cursor.execute(
            "INSERT INTO messages (id, conversation_id, role, content, media_urls, "
            "file_contents, is_steer, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (clone_id, new_id, row[1], row[2], row[3], row[4], row[5], row[6]),
        )
    message_count = len(message_ids)

    cursor.execute(
        "SELECT id, message_id, payload, created_at FROM turn_log "
        "WHERE conversation_id = ? ORDER BY created_at, rowid",
        (source_id,),
    )
    turn_rows = cursor.fetchall()
    for row in turn_rows:
        cursor.execute(
            "INSERT INTO turn_log (id, conversation_id, message_id, payload, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), new_id, message_ids.get(row[1]),
             _fresh_turn_payload(row[2]), row[3]),
        )

    return new_id, new_title, message_count, len(turn_rows)
