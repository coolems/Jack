/**
 * message.js - Message rendering, markdown parsing, copy, edit functionality.
 * Uses COOLEMS shared state from app.js.
 */

/**
 * (2026-11-08) ONE clipboard path for every copy button: the async Clipboard API when the
 * page is a secure context, the hidden-textarea fallback otherwise. Shared by the message
 * bubbles and the turn-block Copy chip so both behave identically.
 */
async function copyTextToClipboard(raw) {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(raw); return; }
    const ta = document.createElement('textarea');
    ta.value = raw; ta.style.cssText = 'position:fixed;left:-999999px';
    document.body.appendChild(ta); ta.select();
    try {
        if (!document.execCommand('copy')) throw new Error('copy failed');
    } finally {
        ta.remove();
    }
}

function _markCopied(btn) {
    const orig = btn.innerHTML;
    btn.classList.add('copied');
    btn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"></polyline></svg> Copied!';
    setTimeout(() => { btn.classList.remove('copied'); btn.innerHTML = orig; }, 2000);
}

/**
 * The bubble a Copy/Edit chip belongs to. Since 2026-12-08 the chips live in ONE action bar
 * under the bubble (instead of four floating chips over the text), so the button is a SIBLING
 * of the bubble inside the row - `closest('.message-content')` no longer reaches it.
 * Both row shapes are supported: a prompt (.cycle-user > .cycle-user-bubble) and a plain
 * answer bubble (.message.assistant > .message-content).
 */
function _messageBody(el) {
    const row = el ? (el.closest('.cycle-user') || el.closest('.message')) : null;
    if (!row) return null;
    return row.querySelector('.cycle-user-bubble') || row.querySelector('.message-content');
}

/** Clock label for the action bar: HH:MM today, DD.MM. HH:MM for an older row. */
function mdTimeLabel(ts) {
    const n = Number(ts || 0);
    if (!n) return '';
    const d = new Date(n > 1e12 ? n : n * 1000);
    if (isNaN(d.getTime())) return '';
    const pad = (v) => String(v).padStart(2, '0');
    const hm = pad(d.getHours()) + ':' + pad(d.getMinutes());
    return d.toDateString() === new Date().toDateString()
        ? hm
        : pad(d.getDate()) + '.' + pad(d.getMonth() + 1) + '. ' + hm;
}

/**
 * Collapse a very long answer (2026-12-08): above MD_CLIP_CHARS the text is clipped by CSS
 * with a fade and a "Show more" toggle under it, so one 40k-char answer no longer pushes the
 * rest of the conversation off the page. The decision uses the SOURCE length, not a layout
 * measurement: a rebuilt turn's segment is still display:none when it is painted, so
 * scrollHeight would read 0 and the clip would never be applied.
 */
const MD_CLIP_CHARS = 4000;

function mdApplyCollapse(el, rawLength) {
    if (!el || !el.parentNode) return;
    const prev = el.nextElementSibling;
    if (prev && prev.classList && prev.classList.contains('md-more')) prev.remove();
    el.classList.remove('md-clipped');
    if (!rawLength || rawLength <= MD_CLIP_CHARS) return;
    el.classList.add('md-clipped');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'md-more';
    btn.textContent = 'Show more';
    btn.onclick = function () {
        const clipped = el.classList.toggle('md-clipped');
        btn.textContent = clipped ? 'Show more' : 'Show less';
    };
    el.parentNode.insertBefore(btn, el.nextSibling);
}

async function copyMessage(btn) {
    // (2026-11-08) works on both shapes: a user prompt (.cycle-user-bubble) and a plain
    // assistant bubble (.message-content).
    const holder = _messageBody(btn);
    const raw = holder ? holder.getAttribute('data-raw-content') : null;
    if (!raw) { showNotification('Nothing to copy', 'warning'); return; }
    try {
        await copyTextToClipboard(raw);
        _markCopied(btn);
    } catch (e) { showNotification('Failed to copy', 'error'); }
}

/**
 * (2026-11-08, user request "copy options lost") Copy the AI answer of one turn block.
 * Since the loop-history UI the AI's text lives in the block's AI strip (.cycle-ai-answer
 * segments), not in a bubble - so the strip's Copy chip reads those segments' RAW text
 * (dataset.raw, protocol markers scrubbed via scrubAiText) and joins the segments of this
 * turn. Raw text, not innerHTML: the clipboard gets the real markdown, not rendered markup.
 */
async function copyCycleAnswer(btn) {
    const block = btn.closest('.cycle-block');
    const strip = block ? block.querySelector('.cycle-ai') : null;
    if (!strip) { showNotification('Nothing to copy', 'warning'); return; }
    const scrub = (typeof scrubAiText === 'function') ? scrubAiText : (t => t);
    const parts = Array.from(strip.querySelectorAll('.cycle-ai-answer'))
        .map(el => scrub(el.dataset.raw || ''))
        .filter(Boolean);
    const raw = parts.join('\n\n');
    if (!raw) { showNotification('This turn has no answer text yet', 'warning'); return; }
    try {
        await copyTextToClipboard(raw);
        _markCopied(btn);
    } catch (e) { showNotification('Failed to copy', 'error'); }
}



function startEditMessage(btn) {
    // (2026-11-08) the user prompt is a .cycle-user node now; the old .message shape is
    // still supported so an edit box works in either view.
    const messageDiv = btn.closest('.cycle-user') || btn.closest('.message');
    const messageContent = _messageBody(btn);
    const rawContent = messageContent.getAttribute('data-raw-content');
    if (!rawContent) { showNotification('Cannot edit this message', 'warning'); return; }
    if (COOLEMS.isStreaming) { showNotification('Please wait', 'warning'); return; }
    messageDiv.classList.add('editing');
    const textarea = document.createElement('textarea'); textarea.className = 'edit-textarea'; textarea.rows = 3; textarea.value = rawContent;
    const actionsDiv = document.createElement('div'); actionsDiv.className = 'edit-actions';
    actionsDiv.innerHTML = '<button class="edit-save-btn" onclick="saveEditMessage(this)"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="margin-right:4px"><polyline points="20 6 9 17 4 12"></polyline></svg> Save & Submit</button><button class="edit-cancel-btn" onclick="cancelEditMessage(this)">Cancel</button>';
    const contentText = messageContent.querySelector('.content-text');
    contentText.parentNode.insertBefore(textarea, contentText);
    contentText.parentNode.insertBefore(actionsDiv, textarea.nextSibling);
    // Auto-grow the edit box to fit content (a few lines up, then scroll), and re-fit on window resize
    const autoGrowEdit = () => { textarea.style.height = 'auto'; textarea.style.height = Math.min(textarea.scrollHeight, 320) + 'px'; };
    requestAnimationFrame(autoGrowEdit); setTimeout(autoGrowEdit, 50);
    const onWinResize = () => autoGrowEdit(); window.addEventListener('resize', onWinResize);
    messageDiv._editCleanup = () => { window.removeEventListener('resize', onWinResize); const t2 = messageContent.querySelector('.edit-textarea'); const a2 = messageContent.querySelector('.edit-actions'); if (t2) t2.remove(); if (a2) a2.remove(); };
    textarea.focus();
    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
    textarea.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); saveEditMessage(actionsDiv.querySelector('.edit-save-btn')); } if (e.key === 'Escape') cancelEditMessage(actionsDiv.querySelector('.edit-cancel-btn')); });
}



function saveEditMessage(btn) {
    const messageDiv = btn.closest('.cycle-user') || btn.closest('.message');
    const messageContent = _messageBody(btn);
    const newContent = messageContent.querySelector('.edit-textarea').value.trim();
    if (!newContent) { showNotification('Message cannot be empty', 'warning'); return; }
    messageDiv.classList.remove('editing');
    const ta = messageContent.querySelector('.edit-textarea'); const act = messageContent.querySelector('.edit-actions');
    if (messageDiv._editCleanup) { messageDiv._editCleanup(); delete messageDiv._editCleanup; } else { if (ta) ta.remove(); if (act) act.remove(); }
    editAndResend(parseInt(messageDiv.dataset.messageIndex), newContent);
}



function cancelEditMessage(btn) {
    const messageDiv = btn.closest('.cycle-user') || btn.closest('.message');
    const messageContent = _messageBody(btn);
    messageDiv.classList.remove('editing');
    const ta = messageContent.querySelector('.edit-textarea'); const act = messageContent.querySelector('.edit-actions');
    if (messageDiv._editCleanup) { messageDiv._editCleanup(); delete messageDiv._editCleanup; } else { if (ta) ta.remove(); if (act) act.remove(); }
}



/**
 * The chat markdown renderer (2026-12-08 rewrite).
 *
 * PIPELINE - the order is the contract, each pass hands a clean shape to the next:
 *   1. fenced code      -> markdown-code.js (chrome + highlighting), stored as a placeholder
 *   2. unclosed fence   -> same, while an answer is still streaming
 *   3. inline code      -> placeholder, so no later pass can touch its content
 *   4. HTML-escape      -> & < > become entities exactly once
 *   5. GFM tables       -> markdown-table.js; cells get the inline pass (markdown-blocks.js)
 *   6. blocks           -> markdown-blocks.js: headings, lists, quotes, rules, paragraphs
 *   7. restore          -> tables first, then code/inline-code placeholders
 *
 * Steps 1-3 only lift the code out of the way; steps 5-6 never see a fence, so a "```" or a
 * "|" inside a snippet cannot open a block, and step 6 never sees raw HTML from the user.
 */
function parseMarkdown(text, isStreaming = false) {
    if (!text) return '';

    const placeholders = [];
    function store(html) {
        const idx = placeholders.length;
        placeholders.push(html);
        return '\x00' + idx + '\x00';
    }
    const inline = (t) => mdInline(t, store);

    text = text.replace(/```([^\n`]*)\n([\s\S]*?)```/g, function(match, info, code) {
        return store(mdCodeHtml(code, info, false));
    });

    if (isStreaming || (typeof COOLEMS !== 'undefined' && COOLEMS.isStreaming)) {
        text = text.replace(/```([^\n`]*)\n([\s\S]*)$/g, function(match, info, code) {
            return store(mdCodeHtml(code, info, true));
        });
    }

    text = text.replace(/`([^`]+)`/g, function(match, code) {
        return store('<code class="md-icode">' + escapeHtml(code) + '</code>');
    });

    let html = text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

    // GFM tables (2026-11-28, markdown-table.js) run here: the document is escaped and code
    // spans are placeholders, so a `|` inside a snippet cannot split a row. Each table leaves
    // a \x02N\x02 sentinel that the block pass must not wrap in <p>.
    let tables = [];
    const found = mdExtractTables(html, inline);
    if (found) { html = found.text; tables = found.tables; }

    html = mdRenderBlocks(html, inline);

    for (let i = 0; i < tables.length; i++) {
        html = html.split('\x02' + i + '\x02').join(tables[i]);
    }
    // RESTORE IN REVERSE: a placeholder can CONTAIN another one - a link label may hold an
    // inline code span (`[see `x.py`](url)`), and the label's span was stored BEFORE the
    // anchor. Restoring newest-first puts the anchor in first, so the older placeholder it
    // wraps is still in the text when its own turn comes.
    for (let i = placeholders.length - 1; i >= 0; i--) {
        html = html.split('\x00' + i + '\x00').join(placeholders[i]);
    }
    return html;
}



function showNotification(message, type = 'info') {
    const existing = document.querySelector('.notification');
    if (existing) existing.remove();
    const div = document.createElement('div');
    div.className = 'notification notification-' + type;
    div.textContent = message;
    document.body.appendChild(div);
    setTimeout(() => { div.style.opacity = '0'; setTimeout(() => div.remove(), 300); }, 5000);
}



// ============================================================
// LIVE STEERING (2026-10-23, block rows since 2026-11-08)
// While an agentic task is running, the prompt box keeps accepting text. Pressing
// Enter sends it as a steer frame (never a new turn, never a stop).
//
// THE UI CONTRACT THE USER ASKED FOR (2026-11-08): a steering message must NEVER appear
// in the chat as a user message. It is loop work, so it enters the RUNNING turn's
// loop-history block as a row at the moment it was typed (at_ts = received_at), and its
// status line settles as the backend acks: sending -> queued -> applied / not applied.
// The row lives inside CycleBlock; this module only owns the steer_id -> row registry so
// a late ack can still settle a row whose block has already settled.
// ============================================================
const _steerRows = {};    // steer_id -> {el, convId, state, text, at_ts}
const _STEER_RANK = window._STEER_STATE_RANK || { sending: 0, received: 1, applied: 2, rejected: 2 };

/** Paint (or settle) one steering row of a turn block. Never paints a chat bubble. */
function markSteerRow(steerId, state, data) {
    data = data || {};
    if (!steerId) return false;
    const convId = data.conv_id || COOLEMS.currentConversation;
    const reason = data.message || data.reason || '';
    const text = data.text || data.content || '';
    const rec = _steerRows[steerId];

    if (rec) {
        // A late ack must never downgrade a settled row (applied/rejected are final).
        if ((_STEER_RANK[state] || 0) < (_STEER_RANK[rec.state] || 0)) return true;
        rec.state = state;
        if (text && !rec.text) rec.text = text;
        if (rec.el) {
            rec.el.dataset.steerState = state;
            const status = rec.el.querySelector('.cycle-steer-status');
            if (status && typeof _steerStatusLabel === 'function') {
                status.textContent = _steerStatusLabel(state, reason);
            }
        }
    } else if (typeof CycleBlock !== 'undefined') {
        // First frame for this steer: create the row inside the turn's block.
        const block = data.turn_id ? CycleBlock.target(convId, data.turn_id)
                                   : CycleBlock.current(convId);
        if (!block) return false;              // no block on screen for this turn yet
        const el = CycleBlock.setSteer(block, {
            steer_id: steerId, text, state, reason,
            at_ts: data.at_ts, step_no: data.step_no,
        });
        _steerRows[steerId] = { el, convId, state, text, at_ts: data.at_ts };
    }
    return true;
}

/**
 * One entry point for every steer frame: cycle_steer (recorder row at typed time),
 * steer_received (queued), steer_applied (injected), steer_rejected (never applied).
 */
function handleSteerFrame(data, convId) {
    const steerId = data.steer_id || '';
    if (!steerId) return;
    let state = 'received';
    if (data.type === 'steer_applied') state = 'applied';
    else if (data.type === 'steer_rejected') state = 'rejected';
    else if (data.type === 'cycle_steer') state = data.applied ? 'applied' : 'received';

    const ok = markSteerRow(steerId, state, Object.assign({}, data, { conv_id: convId }));

    if (state === 'rejected') {
        const reason = data.message || 'the task ended before it could be applied.';
        showNotification('Steering not applied: ' + reason, 'warning');
        // Nothing the user wrote is lost: put the text back in the prompt box when they
        // have not typed anything new.
        const input = document.getElementById('messageInput');
        const text = data.content || data.text || (_steerRows[steerId] && _steerRows[steerId].text) || '';
        if (input && !input.value.trim() && text) {
            input.value = text;
            if (typeof autoResize === 'function') autoResize(input);
            input.focus();
        }
        // A steer whose row could not be painted (no block yet) still needs a visible
        // answer - say it plainly instead of leaving the user with no feedback.
        if (!ok) showNotification('Steering message was not applied to this turn.', 'warning');
    }
}

/** Paint steering rows that arrived before their block existed (typed in the first
 *  instants of a turn, or while the workspace view was being rebuilt). */
function paintPendingSteers(convId, turnId) {
    if (typeof CycleBlock === 'undefined') return;
    const block = turnId ? CycleBlock.target(convId, turnId) : CycleBlock.current(convId);
    if (!block) return;
    for (const id of Object.keys(_steerRows)) {
        const rec = _steerRows[id];
        if (rec.el || rec.convId !== convId) continue;
        const el = CycleBlock.setSteer(block, {
            steer_id: id, text: rec.text, state: rec.state,
            at_ts: rec.at_ts, step_no: block.counts.turns,
        });
        if (el) rec.el = el;
    }
}

/** Fallback on done/error: anything still waiting in THIS workspace can no longer run.
 *  Rows belonging to a stashed/background workspace are deliberately skipped - their own
 *  frames (or the backend's steer_rejected) settle them when the user returns. */
function settlePendingSteerRows(message) {
    for (const id of Object.keys(_steerRows)) {
        const rec = _steerRows[id];
        if (!rec || rec.convId !== COOLEMS.currentConversation) continue;
        if (rec.state === 'sending' || rec.state === 'received') {
            markSteerRow(id, 'rejected', {
                conv_id: rec.convId, content: rec.text || '',
                message: message || 'the task ended before this could be applied.',
            });
        }
    }
}

/** Drop this workspace's steer rows (view dropped / workspace deleted). */
function clearSteerRows(convId) {
    for (const id of Object.keys(_steerRows)) {
        if (_steerRows[id].convId === convId) delete _steerRows[id];
    }
}

async function sendSteerMessage() {
    const input = document.getElementById('messageInput');
    const message = input ? input.value.trim() : '';
    if (!message) return;
    if (!COOLEMS.currentConversation) return;

    // streamingAgentMode is the authoritative per-turn flag. The agent toggle is a
    // fallback for the rare case where the status restore could not tell us the
    // live turn's mode - the backend still refuses steering for a normal turn.
    if (!COOLEMS.streamingAgentMode && !COOLEMS.agentMode) {
        showNotification('Steering is available while an Agent-mode task is running. Use Stop to interrupt this response.', 'warning');
        return;
    }
    if (COOLEMS.selectedFiles.length > 0) {
        showNotification('Remove attachments to steer the running task.', 'warning');
        return;
    }

    const entry = (typeof ChatSocketPool !== 'undefined')
        ? ChatSocketPool.sockets[COOLEMS.currentConversation] : null;
    const ws = entry ? entry.ws : COOLEMS.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
        showNotification('Connection is not open — steering message not sent.', 'error');
        return;
    }

    const steerId = 'steer_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
    // The row goes into the RUNNING turn's block immediately (state 'sending'), so the
    // user sees their interjection in the loop history, not as a chat message.
    markSteerRow(steerId, 'sending', { conv_id: COOLEMS.currentConversation, content: message, at_ts: Date.now() / 1000 });
    input.value = '';
    input.style.height = 'auto';
    if (typeof autoResize === 'function') autoResize(input);

    try {
        ws.send(JSON.stringify({
            message: message,
            steer: true,
            steer_id: steerId,
            // The running turn already owns its model/mode; a steer must not
            // re-validate/override them.
            model: null,
            agent_mode: true,
            media_files: [],
            enable_thinking: COOLEMS.enableThinking
        }));
    } catch (e) {
        markSteerRow(steerId, 'rejected', {
            conv_id: COOLEMS.currentConversation, content: message,
            message: 'the connection failed while sending.',
        });
        showNotification('Steering not applied: the connection failed while sending.', 'warning');
    }
}

// A send waiting for its socket belongs to that workspace, even if the user leaves.
const pendingChatSends = new Map();
let preparingChatSend = false;

async function sendMessage() {
    if (isConversationSwitching()) return;
    const input = document.getElementById('messageInput');
    const message = input.value.trim();
    if (!message && COOLEMS.selectedFiles.length === 0) return;
    if (COOLEMS.isStreaming) { showNotification('Please wait for current response...', 'warning'); return; }
    if (!COOLEMS.currentConversation) await newChat();
    const convId = COOLEMS.currentConversation;
    if (!convId || pendingChatSends.has(convId)) return;
    const files = COOLEMS.selectedFiles.slice();
    const payload = {
        message,
        model: workspaceModel(convId),
        agent_mode: COOLEMS.agentMode,
        media_files: files.map(f => f.url),
        enable_thinking: COOLEMS.enableThinking
    };

    COOLEMS.userScrolledUp = false;
    COOLEMS.autoScrollEnabled = true;
    hideScrollIndicator();
    const fileContents = files.filter(f => f.content).map(f => ({ filename: f.name, content: f.content, type: 'text' }));
    preparingChatSend = true;
    try {
        await appendMessage('user', message, false, payload.media_files, fileContents, Date.now() / 1000);
    } finally {
        preparingChatSend = false;
    }
    input.value = ''; input.style.height = 'auto'; document.getElementById('filePreview').innerHTML = '';
    COOLEMS.selectedFiles = [];
    COOLEMS._inReplay = false;
    COOLEMS.streamingAgentMode = !!payload.agent_mode;
    COOLEMS.isStreaming = true;
    COOLEMS.streamingBuffer = '';
    COOLEMS.thinkingPending = '';
    setButtonState(true);

    pendingChatSends.set(convId, payload);
    ChatSocketPool.updateChatStatus(convId, 'queued');
    ChatSocketPool.ensure(convId);
    let tries = 0;
    const sendWhenOpen = () => {
        if (pendingChatSends.get(convId) !== payload) return;
        const ws = ChatSocketPool.sockets[convId]?.ws;
        if (ws?.readyState === WebSocket.OPEN) {
            pendingChatSends.delete(convId);
            ws.send(JSON.stringify(payload));
            // (2026-06, user request) the workspace was just WORKED in, so it belongs at the
            // top of the flat "Access Time" order - let the sidebar re-sort once the message
            // is stored (the scheduled refresh is a no-op for every other sort).
            window.ConversationMgr?._scheduleSortRefresh?.();
        } else if (++tries < 50) {
            setTimeout(sendWhenOpen, 100);
        } else {
            pendingChatSends.delete(convId);
            ChatSocketPool.updateChatStatus(convId, 'idle');
            if (COOLEMS.currentConversation === convId) {
                COOLEMS.isStreaming = false;
                COOLEMS.streamingAgentMode = false;
                setButtonState(false);
            }
            showNotification('Could not send the message: workspace connection unavailable.', 'error');
        }
    };
    sendWhenOpen();
}



// Build an authenticated inline URL for a saved media file (working_root-relative).
// SECURITY fix 2026-10-05: <img> tags cannot send auth headers, so instead of the
// master key travelling as ?api_key=...&email=..., we mint a short-lived, single-use,
// path-bound media token via header auth (window.getMediaToken, from the preview
// module) and pass ?t=<token>. The master key no longer appears in ANY URL.
async function buildMediaUrl(url) {
    const rel = String(url || '').replace(/^\/files\//, '');
    if (typeof window.getMediaToken !== 'function') throw new Error('media token helper unavailable');
    const token = await window.getMediaToken(rel);
    return withConv('/api/download?path=' + encodeURIComponent(rel) + '&inline=true&t=' + encodeURIComponent(token));
}

// Click handler: open the full-size image in a new tab.
// SECURITY fix 2026-10-05: mint a FRESH token on click - tokens are short-lived
// (60 s TTL, max 3 uses) and the <img> only stores data-path, never a URL.
async function openMessageImage(img) {
    try {
        // The <img> carries data-path (working_root-relative, /files/-stripped by buildMediaUrl callers).
        const rel = String(img.dataset.path || '').replace(/^\/files\//, '');
        const token = await window.getMediaToken(rel);
        const u = new URL('/api/download', window.location.origin);
        u.searchParams.set('path', rel);
        u.searchParams.set('inline', 'true');
        u.searchParams.set('t', token);
        applyConvToUrl(u);
        window.open(u.toString(), '_blank');
    } catch (e) {
        showNotification('Could not open image', 'error');
    }
}

// Fallback when the file is missing/unauthorized: degrade to a small file tag
// (path+name visible) instead of a broken-image icon.
function messageImageError(img) {
    const div = document.createElement('div');
    div.className = 'file-tag';
    div.textContent = '\u{1F5BC}\uFE0F ' + (img.getAttribute('data-name') || 'image');
    if (img.parentNode) img.parentNode.replaceChild(div, img);
}

// ============================================================
// IMAGES IN THE ANSWER (2026-12-14)
// The AI presents a picture by writing a markdown image in its own answer -
// ![Mercedes](.temp/images/mercedes.jpg) - no tool call involved. markdown-blocks.js
// turns a workspace-relative target into a PENDING <img class="md-img-pending">
// (data-path, no src). This pass mints the short-lived media token for each one and
// fills the src through the authenticated /api/download endpoint - the same security
// path user attachments and the Files panel already use, so no master key in any URL.
// It runs after every parseMarkdown() paint (history reload, live stream, turn-block
// speech rows); already-resolved images are skipped, so a repaint never re-mints.
// ============================================================
function mdImages(root) {
    const imgs = (root && root.querySelectorAll)
        ? root.querySelectorAll('img.md-img-pending:not([src])')
        : [];
    if (!imgs.length) return;
    imgs.forEach(img => {
        const rel = String(img.dataset.path || '').replace(/^\/files\//, '');
        if (!rel) { messageImageError(img); return; }
        img.classList.remove('md-img-pending');
        if (typeof window.getMediaToken !== 'function') { messageImageError(img); return; }
        window.getMediaToken(rel).then(token => {
            img.src = withConv('/api/download?path=' + encodeURIComponent(rel)
                + '&inline=true&t=' + encodeURIComponent(token));
        }).catch(() => messageImageError(img));
    });
}
window.mdImages = mdImages;

// Click a presented image -> full size in a new tab (fresh token; see openMessageImage).
// Delegated on the document so it covers every paint path (bubbles, turn blocks, rebuilds).
document.addEventListener('click', (ev) => {
    const img = ev.target && ev.target.closest ? ev.target.closest('img.md-img') : null;
    if (!img) return;
    if (img.dataset.path) { openMessageImage(img); return; }
    if (img.src) window.open(img.src, '_blank', 'noopener');
});


/**
 * The message action bar (2026-12-08): ONE row under the bubble, revealed on hover, holding
 * Copy (+ Edit on a prompt) and the time the message was stored. Before this the chips were
 * absolutely positioned INSIDE the bubble at its top and bottom edge, so they covered the
 * first/last line of text; that is also why .message-content and .cycle-user-bubble carried a
 * min-height reserve. The row is a flex child of the message row and is positioned absolutely
 * by CSS in the padding-free band under the bubble, so it never shifts the conversation.
 */
const MD_ICON_COPY = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>';
const MD_ICON_EDIT = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"></path><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path></svg>';

function messageActionsHtml(isUser, ts) {
    const time = mdTimeLabel(ts);
    return '<div class="msg-actions">'
        + (isUser ? '<button class="act-btn" type="button" title="Edit and resend" onclick="startEditMessage(this)">' + MD_ICON_EDIT + ' Edit</button>' : '')
        + '<button class="act-btn" type="button" title="Copy the markdown source" onclick="copyMessage(this)">' + MD_ICON_COPY + ' Copy</button>'
        + (time ? '<span class="act-time">' + escapeHtml(time) + '</span>' : '')
        + '</div>';
}

async function appendMessage(role, content, streaming = false, mediaUrls = [], fileContents = null, ts = 0) {
    const container = document.getElementById('chatContainer');
    const welcome = document.getElementById('welcome');
    if (welcome && welcome.style.display !== 'none') welcome.style.display = 'none';

    // (2026-11-08 loop-history UI) THE ONLY chat-level message the new view keeps is the
    // user's own prompt. Everything the AI says belongs to a turn block; a normal one-shot
    // turn still renders as a plain streaming answer bubble (role assistant).
    const messageDiv = document.createElement('div');
    messageDiv.className = role === 'user' ? 'cycle-user' : 'message assistant';
    if (streaming) messageDiv.dataset.streaming = 'true';
    // The index sent to DELETE /messages/truncate is the position among CHAT-LEVEL items, and
    // the server counts the same set: every messages row that is not a steering row
    // (is_steer = 1). A steer is loop work shown inside the turn block, so it has no node here
    // either and both sides skip it. A turn block counts only when it stands for an answer row,
    // which is why a block rebuilt for a turn with no answer (message_id NULL) is marked
    // data-orphan and excluded.
    messageDiv.dataset.messageIndex =
        container.querySelectorAll('.cycle-user, .message, .cycle-block:not([data-orphan])').length;
    let mediaHtml = '';

    // BUG FIX (2026-10-03): declared OUTSIDE the if-block on purpose - the
    // token loop below runs unconditionally, so a text-only message (empty
    // mediaUrls) used to hit `imageEntries is not defined` and killed the whole
    // workspace load ('Failed to load workspace').
    const imageEntries = [];
    if (mediaUrls && mediaUrls.length > 0) {
        // SECURITY (2026-08-25): /files/ is no longer public - render message images
        // through the authenticated download endpoint. History stores "/files/<name>"
        // or plain "<name>"; both normalize to a working_root-relative path.
        // SECURITY fix 2026-10-05: tokens are minted ASYNC (header auth) - the <img>
        // starts with an empty src and gets its ?t= URL once the token arrives. No
        // credential ever sits in the DOM or in a static URL.
        mediaHtml = '<div class="' + (role === 'user' ? 'cycle-user-images' : 'message-images') + '">' + mediaUrls.map(url => {
            const name = String(url).split('/').pop();
            if (url.match(/\.(jpg|jpeg|png|webp|gif)$/i)) {
                imageEntries.push({ rel: url, name });
                return '<img data-path="' + escapeAttr(url) + '" data-name="' + escapeAttr(name) + '" class="message-image message-image-pending" onclick="openMessageImage(this)" onerror="messageImageError(this)" title="Click to open full size">';
            }
            return '<div class="file-tag">' + escapeHtml(name) + '</div>';
        }).join('') + '</div>';
    }
    let fileContentHtml = '';
    if (fileContents && fileContents.length > 0) {
        const textFiles = fileContents.filter(fc => fc.type === 'text');
        if (textFiles.length > 0) {
            fileContentHtml = '<div class="file-contents">' + textFiles.map(fc => {
                const displayContent = fc.content.length > 1000 ? fc.content.substring(0, 1000) + '...' : fc.content;
                return '<div class="file-content-preview"><div class="file-header">📄 ' + escapeHtml(fc.filename) + '</div><pre class="file-content-text">' + escapeHtml(displayContent) + '</pre></div>';
            }).join('') + '</div>';
        }
    }
    if (role === 'user') {
        // (2026-12-08) The prompt stays PLAIN text (that is the convention everywhere: what
        // you typed is what you see). The four floating chips are now one action bar under
        // the bubble, so no chip can cover a line of the prompt.
        messageDiv.innerHTML =
            '<div class="cycle-user-bubble">' +
                mediaHtml + fileContentHtml +
                '<div class="content-text">' + escapeHtml(content).replace(/\n/g, '<br>') + '</div>' +
            '</div>' +
            messageActionsHtml(true, ts);
        messageDiv.querySelector('.cycle-user-bubble').setAttribute('data-raw-content', content);
    } else {
        // (2026-12-01 response language tag) The answer opens with [LANG:xx] where
        // xx is the ISO 639-1 code of the answer's language (en, de, ro, ru, fr ...
        // any language - the list is not hardcoded). It is plumbing, not speech,
        // so strip it before painting the bubble (live stream, history reload and
        // copy all go through here).
        content = String(content || '').replace(/^\s*\[LANG:\s*[a-z]{2}\][ \t]*\r?\n?/i, '');
        const contentHtml = parseMarkdown(content);
        messageDiv.innerHTML =
            '<div class="avatar">AI</div>' +
            '<div class="message-content">' +
                mediaHtml + fileContentHtml +
                '<div class="content-text">' + contentHtml + '</div>' +
            '</div>' +
            messageActionsHtml(false, ts);
        messageDiv.querySelector('.message-content').setAttribute('data-raw-content', content);
        mdApplyCollapse(messageDiv.querySelector('.content-text'), content.length);
        mdImages(messageDiv);
    }

    // SECURITY fix 2026-10-05: mint media tokens now (appendMessage is async; every
    // caller already awaits or fire-and-forgets it). Each <img> gets its ?t= URL as
    // soon as its token arrives - no master key in any URL, ever.
    if (imageEntries.length > 0) {
        await Promise.all(imageEntries.map(async entry => {
            const imgEl = messageDiv.querySelector('img.message-image-pending[data-path="' + CSS.escape(entry.rel) + '"]');
            if (!imgEl) return;
            try {
                const token = await window.getMediaToken(String(entry.rel).replace(/^\/files\//, ''));
                imgEl.src = withConv('/api/download?path=' + encodeURIComponent(String(entry.rel).replace(/^\/files\//, '')) + '&inline=true&t=' + encodeURIComponent(token));
            } catch (e) {
                messageImageError(imgEl);
            }
        }));
    }
    container.appendChild(messageDiv);

    if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp) { scrollToBottom(); }
}

// (2026-10-23 live steering) exposed explicitly so websocket.js / app.js can use
// them regardless of classic-script load order.
window.handleSteerFrame = handleSteerFrame;
window.markSteerRow = markSteerRow;
window.paintPendingSteers = paintPendingSteers;
window.settlePendingSteerRows = settlePendingSteerRows;
window.clearSteerRows = clearSteerRows;
window.sendSteerMessage = sendSteerMessage;
// (2026-11-08) cycle-block.js renders the AI strip's Copy chip with onclick="copyCycleAnswer(this)"
// and is loaded BEFORE this file, so the handler must be an explicit global.
window.copyCycleAnswer = copyCycleAnswer;
window.copyMessage = copyMessage;

