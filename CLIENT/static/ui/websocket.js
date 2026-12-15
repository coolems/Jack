/**
 * websocket.js - WebSocket connection, message handling, and streaming logic.
 * Uses COOLEMS shared state from app.js.
 *
 * FIXED: Race condition when switching conversations with max_connections=1
 * - Added delay between closing old connection and creating new one
 * - Proper cleanup of old WebSocket event handlers
 * - Separated connection creation into dedicated function
 *
 * TOKEN STATISTICS:
 * - Listens for 'token_stats' message type which is pushed by the server
 *   after EVERY chat_stream() call (normal mode and every ReAct iteration).
 * - Updates the history status bar LIVE with real token counts from the provider.
 * - No polling needed — data is pushed to the exact WebSocket connection.
 *
 * FIXED: Token stats display now correctly shows:
 * - 128K ctx | X.XK sent | XX.XK left
 * - Generation speed (tok/s)
 * - Real prompt_tokens and generated_tokens from provider
 */


// (2026-09-08 multi-chat) connectWebSocket / createNewWebSocket now live in
// chat-socket-pool.js: each chat owns its own socket and switching chats NEVER closes
// another chat's connection. The pool is loaded before this file (see index.html).
function updateConnectionStatus(status, message) {
    const el = document.getElementById('connectionStatus');
    if (!el) return;

    // Keep the base connection label separate from the workspace activity suffix.
    COOLEMS._lastConnectionStatus = status;
    COOLEMS._lastConnectionMessage = message;

    el.className = 'connection-status ' + status;
    const span = el.querySelector('span');
    if (span) span.textContent = message;
    // The chip only gets the room left on the clock's line, so a long label is ellipsised;
    // the title always holds the untruncated text for hover.
    el.title = message;

    // Also update the status in COOLEMS state for debugging
    COOLEMS.connectionStatus = status;
    ChatSocketPool._updatePill();
}

function handleSendClick() {
    if (COOLEMS.isStreaming) stopGeneration();
    else sendMessage();
}

function setButtonState(streaming) {
    const btn = document.getElementById('sendBtn');
    const icon = document.getElementById('sendIcon');
    if (!btn || !icon) return;

    if (streaming) {
        btn.classList.add('stop');
        btn.title = 'Stop generation';
        icon.innerHTML = '<rect x="6" y="6" width="12" height="12" rx="1"></rect>';
    } else {
        btn.classList.remove('stop');
        btn.title = 'Send message';
        icon.innerHTML = '<line x1="22" y1="2" x2="11" y2="13"></line><polygon points="22 2 15 22 11 13 2 9 22 2"></polygon>';
    }
    // (2026-10-23 live steering) the prompt stays usable while an AGENTIC turn runs:
    // Enter steers that task. The stop button keeps its existing cancel behavior.
    _updateSteerUi(streaming);
}

function _updateSteerUi(streaming) {
    const hint = document.getElementById('steerHint');
    const input = document.getElementById('messageInput');
    const canSteer = !!streaming && !!COOLEMS.streamingAgentMode;
    if (hint) hint.classList.toggle('visible', canSteer);
    if (input) {
        input.placeholder = canSteer
            ? 'Steer the running task… (Enter to send · Shift+Enter for a new line)'
            : 'Message Jack...';
    }
}

// Abort controller for stop requests - prevents multiple concurrent stops
let stopAbortController = null;

function stopGeneration() {
    if (!COOLEMS.currentConversation) {
        showNotification('No active workspace', 'warning');
        return;
    }

    pendingChatSends.delete(COOLEMS.currentConversation);

    // CRITICAL FIX: Always reset UI state immediately to prevent button from getting stuck.
    // (2026-09-10 stale-task fix) This runs FIRST, so the red stop button is cleared even if
    // the backend call below fails or times out - clicking Stop can never leave a ghost state.
    COOLEMS.isStreaming = false;
    setButtonState(false);
    // (2026-11-24) the alias proxies into ChatStreamState for THIS conversation.
    COOLEMS.streamingBuffer = '';
    COOLEMS.thinkingPending = '';

    // Abort any pending stop request to prevent multiple concurrent stops
    if (stopAbortController) {
        stopAbortController.abort();
    }
    stopAbortController = new AbortController();

    // (2026-09-08 multi-chat) the socket STAYS OPEN: stopping now goes through /api/stop,
    // which sets the chat's channel stop event on the CLIENT backend. The background turn
    // aborts and sends its 'system' + 'done' frames over this very socket — closing it here
    // (the old behaviour) would have detached the subscriber before those arrived.
    if (typeof ChatSocketPool !== 'undefined') {
        ChatSocketPool.updateChatStatus(COOLEMS.currentConversation, 'idle');
    }

    // Send stop request to the CLIENT backend (bus-aware, 2026-09-10 stale-task fix).
    // The endpoint ALWAYS answers ok for a known conversation - either it stopped a live
    // session or it honestly reports "nothing was running" - so clicking Stop can never be
    // left with an error toast while the red state is already cleared above. A bounded
    // timeout keeps this call from hanging when the backend is unresponsive.
    const _stopTimeout = AbortSignal.timeout ? AbortSignal.timeout(3000) : null;
    fetch(`/api/stop/${COOLEMS.currentConversation}`, {
        method: "POST",
        signal: _stopTimeout || stopAbortController.signal
    })
        .then(response => response.json())
        .then(data => {
            if (data && data.status === 'error') {
                showNotification(data.message || "Stop failed", "warning");
            } else {
                showNotification((data && data.message) || "Generation stopped", "info");
            }
        })
        .catch(error => {
            // UI state was already cleared at the top of this function - the red button is
            // gone no matter what. If even the stop call failed, say so honestly instead of
            // pretending the signal arrived (the backend also stops everything on close).
            if (error.name === 'AbortError') {
                log('Stop request was aborted (new stop requested)');
            } else {
                logError('Stop error:', error);
                showNotification("Could not reach server - stopping local state only", "warning");
            }
        });
}

// (2026-10-04) ALWAYS-VISIBLE SETUP/TIER REPORT: every generated-image card now carries a
// compact one-liner telling which TIER served the image, on which GPU, with which model
// line, and what was installed/downloaded THIS run - or an honest "already cached" note.
// The data arrives in the 'image_generated' frame (setup/pipeline/model_id/dtype keys),
// filled by CLIENT/logic/tool_executor.py from generate_image's per-run setup block. On a
// fully-cached machine nothing was downloaded, so instead of staying silent this line says
// exactly that - the process is visible even when it "passes in a blink".
function _formatSetupLine(data) {
    if (!data || typeof data !== 'object') return '';
    const s = (data.setup && typeof data.setup === 'object') ? data.setup : null;
    const parts = [];

    // Tier + how it was chosen.
    let tierTxt = '';
    if (s && s.tier) {
        tierTxt = String(s.tier);
        if (s.tier_note) tierTxt += ' (' + s.tier_note + ')';
    } else if (data.pipeline || data.model_id) {
        // No setup block (older server / error path): fall back to the top-level keys.
        tierTxt = String(data.pipeline || '');
    }
    if (tierTxt) parts.push('\u2699\ufe0f tier ' + tierTxt);

    // GPU.
    if (s && s.gpu) parts.push(String(s.gpu));

    // Model line: prefer the setup block, fall back to top-level model_id/dtype/pipeline.
    const model = (s && s.model) || data.model_id;
    const dtype = (s && s.dtype) || data.dtype;
    if (model) parts.push(model + (dtype ? ' ' + dtype : ''));

    // What was installed / downloaded THIS run (or the honest cached note).
    if (s) {
        if (s.note) {
            parts.push(s.note);
        } else {
            const bits = [];
            if (s.venv === 'created this run') bits.push('venv created');
            else if (s.venv) bits.push(String(s.venv));
            if (typeof s.pip_packages === 'number' && s.pip_packages > 0) {
                bits.push(s.pip_packages + ' pip package' + (s.pip_packages > 1 ? 's' : '') + ' installed');
            }
            const mf = String(s.model_files || '');
            if (mf && mf !== '0') {
                let m = 'model files ' + mf;
                if (typeof s.model_bytes === 'number' && s.model_bytes > 0) m += ' (~' + _fmtGB(s.model_bytes) + ')';
                bits.push(m);
            }
            if (bits.length) parts.push(bits.join(' \u00b7 '));
        }
    }
    return parts.join('  \u00b7  ');
}

// Small GB/MB formatter for the setup line.
function _fmtGB(bytes) {
    const gb = bytes / (1024 * 1024 * 1024);
    if (gb >= 1) return gb.toFixed(1).replace(/\.0$/, '') + ' GB';
    const mb = bytes / (1024 * 1024);
    return Math.round(mb) + ' MB';
}

// (2026-11-08 loop-history UI) appendGeneratedImage() and appendRecoveryWarning() are
// GONE: a generated image is a row of its turn block (CycleBlock.addImage) and a recovery
// / provider error is a notice row (or a .cycle-system node when no block owns it).
// The old flat bubble renderers were removed with the conversational UI.

/**
 * Update the history status bar with token statistics.
 * Called from WebSocket token_stats messages (live, per-user, after every chat_stream call).
 *
 * @param {Object} data - Token stats data object with:
 *   - prompt_tokens: tokens sent to provider as input
 *   - generated_tokens: tokens generated by provider
 *   - generation_speed: tokens per second
 *   - context_window: total context window size
 *   - tokens_remaining: how much room is left
 */
function updateHistoryStatusBar(data) {
    const el = document.getElementById('historyStatusText');
    if (!el) {
        console.warn('[TokenStats] historyStatusText element not found');
        return;
    }

    // Get the context window from the data, or fallback to default
    const windowTokens = data.context_window || COOLEMS.contextWindowTokens || 131072;
    const sentTokens = data.prompt_tokens !== undefined && data.prompt_tokens !== null ? data.prompt_tokens : 0;
    const generatedTokens = data.generated_tokens !== undefined && data.generated_tokens !== null ? data.generated_tokens : 0;
    const speed = data.generation_speed;

    // Calculate remaining tokens if not provided or invalid
    let remaining = data.tokens_remaining;
    if (remaining === undefined || remaining === null || remaining < 0) {
        remaining = Math.max(0, windowTokens - sentTokens - generatedTokens);
    }

    // Ensure remaining is a valid number
    if (isNaN(remaining)) {
        remaining = 0;
    }

    // Format K values (divide by 1024 for KB display)
    const windowK = (windowTokens / 1024).toFixed(0);
    const sentK = (sentTokens / 1024).toFixed(1);
    const remainingK = (remaining / 1024).toFixed(1);

    // Build the display string
    let text = `${windowK}K ctx | ${sentK}K sent | ${remainingK}K left`;

    // Store for debugging
    COOLEMS.tokensSentToOllama = sentTokens;
    COOLEMS.contextWindowTokens = windowTokens;

    // Add speed if available and positive
    if (speed !== null && speed !== undefined && !isNaN(speed) && speed > 0) {
        text += ` | ⚡${speed.toFixed(1)} t/s`;
        COOLEMS.lastGenerationSpeed = speed;
    } else if (generatedTokens > 0) {
        // Calculate approximate speed if we have generated tokens and time
        // This uses the total_duration from the stats if available
        const totalDuration = data.total_duration;
        if (totalDuration && totalDuration > 0 && generatedTokens > 0) {
            const approxSpeed = (generatedTokens / totalDuration).toFixed(1);
            text += ` | ⚡${approxSpeed} t/s (est)`;
        }
    }

    // Update the display
    el.textContent = text;

    // Log for debugging
    console.log(`[TokenStats] Updated: prompt=${sentTokens}, gen=${generatedTokens}, speed=${speed}, remaining=${remaining}, window=${windowTokens}`);
}

// ===== PER-CONVERSATION STREAM STATE (2026-11-24 multi-chat mix fix) ====================
// THE FIX for the cross-workspace content mix: streamingBuffer / _inReplay /
// _baselineAssistant used to be ONE global set of variables shared by every workspace.
// With two concurrent long jobs, a frame from background workspace A arriving during an
// await window (or right after switching) would overwrite the freshly reset globals that
// belonged to the view on screen - text from one chat rendered into another.
// Every piece of per-turn render state now lives in ChatStreamState, keyed by the conv id
// that OWNS the frame (threaded through handleWebSocketMessage(data, ownerConvId)), never
// by whichever workspace happens to be current at delivery time.
const ChatStreamState = {
    states: {},   // convId -> { streamingBuffer, thinkingPending, inReplay, baselineAssistant }

    /** Get (or lazily create) the render state of one conversation. */
    get(convId) {
        if (!convId) return null;
        let s = this.states[convId];
        if (!s) {
            s = { streamingBuffer: '', thinkingPending: '', inReplay: false, baselineAssistant: 0 };
            this.states[convId] = s;
        }
        return s;
    },

    /** Drop one conversation's render state (workspace deleted / view dropped). */
    drop(convId) { if (convId && this.states[convId]) delete this.states[convId]; },

    clearAll() { this.states = {}; },
};

// Legacy aliases: COOLEMS.streamingBuffer / _inReplay / _baselineAssistant still work for
// the CURRENT conversation (message.js send path, switch paths) - they proxy into
// ChatStreamState instead of holding their own copy.
(function defineLegacyStreamingAliases() {
    function alias(prop, key) {
        Object.defineProperty(COOLEMS, prop, {
            get: () => {
                const s = COOLEMS.currentConversation ? ChatStreamState.get(COOLEMS.currentConversation) : null;
                return s ? s[key] : (key === 'streamingBuffer' || key === 'thinkingPending' ? '' : 0);
            },
            set: v => {
                if (!COOLEMS.currentConversation) return;   // no view - nothing to bind to
                ChatStreamState.get(COOLEMS.currentConversation)[key] = v;
            }
        });
    }
    alias('streamingBuffer', 'streamingBuffer');
    alias('thinkingPending', 'thinkingPending');
    alias('_inReplay', 'inReplay');
    alias('_baselineAssistant', 'baselineAssistant');
})();

// ===== CYCLE-BLOCK REPLAY GUARD (2026-11-08 loop-history UI) =====================
// The old bubble-count baseline guarded assistant bubbles. The new view renders ONE
// collapsed block per agentic turn, so the guard is per TURN: a replayed frame whose
// turn_id already has a block in this view is a duplicate and must be dropped, and a
// replay of a turn that finished while we were away is dropped too (its history comes
// from turn_log via conversation.js rebuild, not from frames).
function _replayShouldRenderCycleFrame(ownerConvId, turnId) {
    const convId = ownerConvId || COOLEMS.currentConversation;
    const st0 = convId ? ChatStreamState.get(convId) : null;
    if (!st0 || !st0.inReplay) return true;                    // live frame - always render
    const st = (typeof ChatSocketPool !== 'undefined' && convId)
        ? (ChatSocketPool.statuses[convId] || 'idle') : 'idle';
    if (st === 'idle') return false;                           // turn finished while away - DB rebuild owns it
    if (typeof CycleBlock === 'undefined') return false;
    if (turnId && CycleBlock.get(convId, turnId)) return false; // block already rendered live
    return !CycleBlock.current(convId);                        // no open block yet -> first frame of the turn
}

/** The block a frame belongs to: turn_id first, else the turn running in this workspace. */
function _cycleTarget(convId, data) {
    if (typeof CycleBlock === 'undefined' || !convId) return null;
    const turnId = (data && data.turn_id) || '';
    return turnId ? CycleBlock.target(convId, turnId) : CycleBlock.current(convId);
}

// ===== NORMAL-MODE THINKING SURFACE ==================================
// A one-shot (non-agentic) turn has no cycle block, so reasoning renders in the answer
// bubble as a collapsible panel - created ONLY when reasoning frames actually arrive.
// The SERVER sends them only when a thinking level was picked, so a turn with thinking
// off has no panel at all.

/** The streaming assistant bubble of a normal turn, or null when it does not exist yet. */
function _streamingBubble(chatContainer) {
    const last = chatContainer.lastElementChild;
    if (last && last.classList.contains('assistant') && last.dataset.streaming) return last;
    return null;
}

/** Paint/refresh the reasoning panel inside one answer bubble. Idempotent; grows as chunks
    arrive. ``done`` (the first answer chunk) stops the pulse and renames the header, because
    reasoning is over at that point. */
function _paintNormalThinking(bubble, st, done = false) {
    const mc = bubble.querySelector('.message-content');
    if (!mc) return;
    const text = (st && st.thinkingPending) ? String(st.thinkingPending) : '';
    if (!text) return;
    let blk = mc.querySelector('.thinking-block');
    if (!blk) {
        blk = document.createElement('div');
        blk.className = 'thinking-block';
        const head = document.createElement('div');
        head.className = 'thinking-header';
        head.textContent = 'Thinking';
        head.onclick = () => blk.classList.toggle('collapsed');
        const body = document.createElement('div');
        body.className = 'thinking-content';
        blk.appendChild(head);
        blk.appendChild(body);
        mc.insertBefore(blk, mc.querySelector('.content-text') || null);
    }
    const body = blk.querySelector('.thinking-content');
    if (body) body.textContent = text;
    const head = blk.querySelector('.thinking-header');
    if (done) {
        blk.classList.add('done');
        if (head) head.textContent = 'Thought process';
    }
    // LIVE token counter (user request 2026-11-21): how many tokens this thinking process
    // generated so far, updating in real time. The provider only reports the exact count
    // when a call finishes, so while the stream runs the counter counts the accumulated
    // chars / 4 (the same estimate the backend uses). "K" only above 1000, plain below.
    let cnt = blk.querySelector('.thinking-count');
    if (!cnt) {
        cnt = document.createElement('span');
        cnt.className = 'thinking-count';
        head.appendChild(cnt);
    }
    const n = Math.ceil(text.length / 4);
    cnt.textContent = (n >= 1000 ? (n / 1000).toFixed(1) + 'K' : String(n)) + ' tok';
}

function handleWebSocketMessage(data, ownerConvId) {
    // (2026-11-24 mix fix) every frame is handled against the state of the conversation that
    // OWNS it - never the one that happens to be on screen at delivery time. All live call
    // sites pass the owner explicitly (socket pool / flushFrames); a frame without an owner
    // has no view it belongs to and must not touch any render state.
    const convId = ownerConvId || COOLEMS.currentConversation;
    if (!convId) return;
    const st = ChatStreamState.get(convId);
    const chatContainer = document.getElementById('chatContainer');

    // THE core mix fix: if this frame's own view is not the one on screen (mid-switch rebuild,
    // or a stale handler call), re-queue it for its workspace instead of rendering into a
    // container that already shows another workspace. On restore, flushFrames() replays it in
    // order - nothing is lost and nothing crosses over.
    if (convId && convId !== COOLEMS.currentConversation) {
        WorkspaceViews.queueFrame(convId, data);
        return;
    }

    const wasNearBottom = isNearBottom(chatContainer);

    // ===== LIVE FLEET STATUS (2026-11 strata outage) ==========================
    // The CLIENT forwards the SERVER's pushed fleet snapshot; an open outage dialog
    // updates its per-model dots/slots in place and enables "Resume" when the model is
    // back online. No card on screen -> a no-op.
    if (data.type === 'fleet_status') {
        if (typeof ApprovalDialog !== 'undefined') {
            ApprovalDialog.updateFleet(data.models || [], !!data.server_down);
        }
        // The pushed catalog also carries each model's discovered `thinking` block.
        // Refresh the Think chip from it: loadModels() only runs on page load, so a model
        // that (re)loads after that (node restart, new endpoint) would leave the chip
        // stuck on "Think: n/a" / "Thinking not available" until a page reload.
        if (Array.isArray(data.models) && data.models.length > 0) {
            COOLEMS.thinkingCaps = {};
            data.models.forEach(m => { if (m && m.name) COOLEMS.thinkingCaps[m.name] = m.thinking || null; });
            // Rebuild the picker whenever the push differs from what it shows. Comparing
            // the whole catalog signature (fleetCatalogSignature in ui-controls.js) - not
            // just model NAMES - is what catches a model the picker already lists GRAYED
            // OUT ("— no node") flipping to served when its node comes online; a name-only
            // check never fires for it and the entry stayed dead until a page reload.
            // loadModels() re-fetches /api/models and repaints picker + chip. Never on an
            // empty/partial list (guarded above): that would blank the picker.
            const pushedSig = (typeof fleetCatalogSignature === 'function')
                ? fleetCatalogSignature(data.models) : null;
            const pickerStale = pushedSig !== null
                ? pushedSig !== (COOLEMS.fleetCatalogSig || '')
                : data.models.some(m => {
                    const sel = document.getElementById('modelSelector');
                    const known = sel ? new Set(Array.from(sel.options).map(o => o.value)) : null;
                    return m && m.name && (!known || !known.has(m.name));
                });
            if (pickerStale) {
                if (typeof loadModels === 'function') loadModels().catch(() => {});
            } else if (typeof updateThinkingUI === 'function') {
                updateThinkingUI();
            }
        }
        return;
    }

    // End of the buffered-tail replay: live streaming resumes from here on.
    if (data.type === 'replay_end') {
        if (st) st.inReplay = false;
        return;
    }

    // Marker frame: this turn's streamed answer is now in the DB history (sent by the bus
    // right after persistence, replayed before replay_end on re-attach). Nothing to render.
    if (data.type === 'answer_persisted') {
        return;
    }

    // ===== LOOP-HISTORY BLOCKS (2026-11-08) ===========================================
    // An agentic turn is ONE collapsed block, not a stream of bubbles. Every frame below
    // resolves its block through _cycleTarget(), which refuses a turn_id owned by another
    // workspace - so frames of workspace A can never land in workspace B's block.

    if (data.type === 'cycle_start') {
        if (!_replayShouldRenderCycleFrame(convId, data.turn_id)) return;
        CycleBlock.open(convId, data.turn_id, data, null, true);
        if (typeof VoiceUI !== 'undefined') VoiceUI.onStreamReset(convId);
        // A steering message typed in the first instants of the turn (or while this view
        // was being rebuilt) had no block to land in - paint those rows now.
        if (typeof paintPendingSteers === 'function') paintPendingSteers(convId, data.turn_id);
        return;
    }

    if (data.type === 'cycle_end') {
        // The block settles BEFORE 'done' arrives (backend order). A replayed cycle_end whose
        // block is gone (turn finished while we were away) rebuilds it from the payload.
        const payload = data.payload || {};
        const block = _cycleTarget(convId, data);
        // Paint any steer row of this turn that had no block yet (typed before cycle_start
        // or while the view was away) BEFORE settling - a settled block accepts no rows.
        if (block && typeof paintPendingSteers === 'function') paintPendingSteers(convId, data.turn_id);
        if (block) {
            CycleBlock.settle(block, (payload.final && payload.final.text) || '',
                              !!(payload.final && payload.final.stopped));
        } else if (data.turn_id && payload.turn_id) {
            CycleShell.rebuild(convId, { id: data.turn_id, payload: payload }, null);
        }
        // (2026-11-26) voice: an agentic turn settles HERE, before 'done' arrives. The final
        // answer text lives in the payload - hand it to the speaker NOW. By the time 'done'
        // runs, settle() has set block.open=false, so CycleBlock.current() is null and the
        // text would be lost (the old 'done' read path silently dropped every agentic answer).
        // Only LIVE turns speak: a replayed cycle_end must never re-speak an old answer.
        if (typeof VoiceUI !== 'undefined' && (!st || !st.inReplay)) {
            VoiceUI.onTurnDone(convId, (payload.final && payload.final.text) || '');
        }
        return;
    }

    if (data.type === 'cycle_step') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addStep(block, data);
        return;
    }
    if (data.type === 'cycle_speech') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addSpeech(block, data);
        return;
    }
    if (data.type === 'cycle_tool') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addTool(block, data);
        return;
    }
    if (data.type === 'cycle_consent_pending') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addCard(block, data);
        return;
    }
    if (data.type === 'cycle_consent') {
        // The card is transient: remove it, keep the decision as a row inside the block.
        // (2026-11-08 user rule) a dialog must disappear on ANY decision or timer auto-allow,
        // so a fold that finds no row still removes the card by request id (it may have been
        // rendered as a plain chat bubble because no block owned the frame).
        const block = _cycleTarget(convId, data);
        if (!block || !CycleBlock.settleCard(block, data.request_id, data.decision)) {
            CycleShell.removeCard(data.request_id);
        }
        return;
    }
    if (data.type === 'cycle_grant') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addGrant(block, data);
        return;
    }
    if (data.type === 'cycle_feedback') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addNotice(block, data);
        return;
    }
    if (data.type === 'cycle_steer') {
        // The recorder's row for a steering message: a fact of the turn, painted INSIDE the
        // block at the moment the user typed it. Never a chat-level message.
        if (typeof handleSteerFrame === 'function') handleSteerFrame(data, convId);
        return;
    }
    // ===== ask_user_question =========================================================
    // A question card is transient (like a consent card); this frame is its durable row
    // inside the turn's block - the card itself arrives as 'exec_approval_request'.
    if (data.type === 'cycle_question') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.setQuestion(block, data);
        return;
    }
    if (data.type === 'cycle_final') {
        // The answer row opened - the final AI response is being delivered. The last-tool
        // strip is live-work only, so it is REMOVED here (user rule 2026-11-08, revised:
        // visible while a tool runs, gone once the answer starts being delivered).
        // settle() drops it too, for turns that end without this frame.
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.clearLastTool(block);
        return;
    }

    // ===== FINAL-ANSWER LANGUAGE HEADER ==========================================
    // The model opens its final answer with [LANG:xx]. The transport strips that header
    // and sends the language HERE, before the answer's first content chunk: for the
    // auto-speaker this frame is the "final answer started" signal + the language.
    if (data.type === 'lang') {
        if (typeof VoiceUI !== 'undefined' && (!st || !st.inReplay)) {
            VoiceUI.onStreamLang(convId, data.lang || '');
        }
        return;
    }

    // ===== AI stream ============================================================
    // Inside a block: chunks go to that turn's AI-response strip (visible while collapsed).
    // Outside a block (a normal one-shot turn): the plain streaming answer bubble.
    // A normal turn's thinking surface: reasoning is painted in a collapsible
    // .thinking-block above the answer text, and only when a thinking level was picked -
    // the SERVER sends reasoning frames only then. Agentic turns use CycleBlock's
    // per-step strip instead.

    if (data.type === 'content' || data.type === 'thinking') {
        const kind = data.type === 'thinking' ? 'thinking' : 'answer';
        const block = _cycleTarget(convId, data);
        if (block) {
            if (!_replayShouldRenderCycleFrame(convId, data.turn_id)) return;
            // An ANSWER chunk means the AI is delivering its response. The last-tool strip
            // is live work-in-progress, so it goes away HERE (user rule 2026-11-08: visible
            // while a tool runs, gone once the answer starts being delivered). Thinking
            // chunks are reasoning, not the delivered answer, so they leave the strip up.
            // A later tool_start re-opens it - a tool is running again.
            if (kind === 'answer') CycleBlock.clearLastTool(block);
            CycleBlock.addStreamChunk(block, kind, data.content || '');
            if (kind === 'answer' && typeof VoiceUI !== 'undefined' && (!st || !st.inReplay)) {
                VoiceUI.onStreamChunk(convId, data.content || '', true);
            }
            if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp && wasNearBottom) scrollToBottom();
            else if (COOLEMS.userScrolledUp && COOLEMS.isStreaming) showScrollIndicator();
            return;
        }
        if (!_replayShouldRenderCycleFrame(convId, data.turn_id)) return;

        if (kind === 'thinking') {
            // Buffer first: the answer bubble may not exist yet (reasoning arrives before the
            // first answer chunk), and appendMessage is async. Painted once the bubble is there.
            st.thinkingPending += (data.content || '');
            const bubble = _streamingBubble(chatContainer);
            if (!bubble) {
                // Reasoning arrives before the first answer chunk, so the bubble may not
                // exist yet: open the streaming answer bubble, then paint into it once the
                // async append has actually landed in the DOM.
                void appendMessage('assistant', '', true)
                    .then(() => {
                        const b = _streamingBubble(chatContainer);
                        if (b) _paintNormalThinking(b, st);
                    })
                    .catch(e => console.error('[WS] appendMessage failed:', e));
                return;
            }
            _paintNormalThinking(bubble, st);
            if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp && wasNearBottom) scrollToBottom();
            else if (COOLEMS.userScrolledUp && COOLEMS.isStreaming) showScrollIndicator();
            return;
        }

        if (typeof VoiceUI !== 'undefined' && (!st || !st.inReplay)) {
            VoiceUI.onStreamChunk(convId, data.content || '', false);
        }

        st.streamingBuffer += data.content;
        let lastMsg = chatContainer.lastElementChild;
        if (lastMsg && lastMsg.classList.contains('assistant') && lastMsg.dataset.streaming) {
            const contentDiv = lastMsg.querySelector('.content-text');
            if (contentDiv) {
                contentDiv.innerHTML = parseMarkdown(st.streamingBuffer, true);
                if (typeof mdImages === 'function') mdImages(contentDiv);
            }
            const messageContent = lastMsg.querySelector('.message-content');
            if (messageContent) messageContent.setAttribute('data-raw-content', st.streamingBuffer);
            // The answer has started: reasoning is finished, so the panel settles (no pulse,
            // renamed to "Thought process").
            _paintNormalThinking(lastMsg, st, true);
        } else {
            st.streamingBuffer = data.content;
            // SECURITY fix 2026-10-05: appendMessage is async - fire-and-forget in this sync handler.
            void appendMessage('assistant', st.streamingBuffer, true)
                // This path created the bubble, so paint the buffered reasoning too - a
                // no-op when nothing was buffered, which is the ordinary no-thinking case.
                .then(() => {
                    const b = _streamingBubble(chatContainer);
                    if (b) _paintNormalThinking(b, st, true);
                })
                .catch(e => console.error('[WS] appendMessage failed:', e));
        }
        if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp && wasNearBottom) scrollToBottom();
        else if (COOLEMS.userScrolledUp && COOLEMS.isStreaming) showScrollIndicator();
        return;
    }

    if (data.type === 'tool_start') {
        // (2026-11-27) Files panel "File tools sync": while the toggle is on, the panel
        // reveals (expands + marks) the file this call works on - it never switches the
        // folder being shown (frames carry `sync_file`). Replayed frames of an older turn
        // are skipped - only live calls move the panel.
        if (typeof fileToolsSyncOnToolStart === 'function') {
            fileToolsSyncOnToolStart(data, convId, !!(st && st.inReplay));
        }
        // Tool row + the live last-tool strip (live timer, input 5 / output 4). The strip
        // appears with the FIRST running tool of the turn and is removed once the final
        // answer starts being delivered (cycle_final / settle).
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addToolStart(block, data);
        if (typeof VoiceUI !== 'undefined') VoiceUI.onStreamReset(convId);
        return;
    }

    if (data.type === 'tool_end') {
        // (2026-11-27) Files panel: a write/delete/move/rename re-reads the SHOWN folder so
        // the change is visible (toggle-independent); with "File tools sync" on the panel
        // then reveals the file the call worked on. Replayed frames are skipped - nothing
        // changed now.
        if (typeof fileToolsSyncOnToolEnd === 'function') {
            fileToolsSyncOnToolEnd(data, convId, !!(st && st.inReplay));
        }
        const block = _cycleTarget(convId, data);
        if (block) {
            const out = String(data.output || '');
            // Same rule as logic/tool_executor.result_is_error(): only the HEAD marks a
            // failure, so a report that merely mentions "error" stays honest as ok.
            // An explicit success:false from the backend (e.g. a user-aborted
            // python_exec, whose result does not start with "error:") is a failure too.
            const head = out.trimStart().slice(0, 12).toLowerCase();
            const failed = data.success === false ||
                head.startsWith('error:') || head.startsWith('error ');
            CycleBlock.addTool(block, {
                step_no: block.counts.turns,
                at_ts: data.finished_at || (Date.now() / 1000),
                tool: {
                    name: data.tool, ok: !failed,
                    output: out, call_id: data.call_id || '',
                    duration_ms: data.duration_ms, args: _asText(data.input),
                    // The file identity belongs on the info line, next to the tool name
                    // (user request 2026-11-08); the input frame is the content only.
                    target: data.target || '',
                },
            });
        }
        return;
    }

    if (data.type === 'image_generated') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addImage(block, data);
        return;
    }

    // (2026-12-12) The DURABLE image row of a turn (cycle_recorder.image): carries the
    // workspace-relative path, never base64. Painted as the image row of this block, so a
    // reload rebuilds the same card from the persisted turn_log payload.
    if (data.type === 'cycle_image') {
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addImage(block, Object.assign({ image: data.image }, data));
        return;
    }

    if (data.type === 'exec_approval_request') {
        // Consent card. Inside a block it mounts in that block's live strip (answerable while
        // collapsed) and disappears once answered; a card with no owning block falls back to
        // the chat container so the user can still decide.
        const block = _cycleTarget(convId, data);
        if (block) CycleBlock.addCard(block, data);
        else ApprovalDialog.appendCard(data);
        return;
    }

    // ===== CONSENT CARD TRANSPORT (2026-11-15) =====================================
    // 'exec_approval_ack' confirms that the decision the user clicked actually reached the
    // backend (the answer now rides this chat's own WebSocket). Without an ack the card
    // re-enables its buttons and asks for a retry instead of dying on "Failed to fetch".
    if (data.type === 'exec_approval_ack') {
        ApprovalDialog.handleAck(data);
        return;
    }
    if (data.type === 'consent_cancelled') {
        // The turn ended with this card unanswered: withdraw it (and settle its block row as
        // 'unanswered') instead of leaving a card that can never be answered.
        if (typeof ChatSocketPool !== 'undefined') ChatSocketPool._removePendingCard(convId, data.request_id);
        const block = _cycleTarget(convId, data);
        if (data.kind === 'question') {
            if (block) CycleBlock.setQuestion(block, { request_id: data.request_id,
                                                       decision: 'unanswered', pending: false });
            ApprovalDialog.cancelCard(data.request_id);
            return;
        }
        if (!block || !CycleBlock.settleCard(block, data.request_id, 'unanswered')) {
            ApprovalDialog.cancelCard(data.request_id);
        }
        return;
    }

    // ===== LIVE STEERING (2026-10-23; block rows since 2026-11-08) ==================
    // A steering message is LOOP WORK: it never paints as a chat-level user message.
    // These three ack frames settle the ROW inside the running turn's block
    // (cycle-block.js CycleBlock.setSteer), placed at the moment the user typed it.
    // `cycle_steer` (handled above with the cycle_* frames) is the recorder's own row.
    if (data.type === 'steer_received') {
        // (2026-10-23 live steering) the backend queued the message for the running loop.
        if (typeof handleSteerFrame === 'function') handleSteerFrame(data, convId);
        return;
    }
    if (data.type === 'steer_applied') {
        // The ReAct loop actually injected it into its next provider call.
        if (typeof handleSteerFrame === 'function') handleSteerFrame(data, convId);
        return;
    }
    if (data.type === 'steer_rejected') {
        // Too late / not an agentic turn / turn stopped before the next boundary.
        if (typeof handleSteerFrame === 'function') handleSteerFrame(data, convId);
        return;
    }

    if (data.type === 'system') {
        showNotification(data.content, 'info');
        return;
    }

    if (data.type === 'token_stats') {
        // LIVE token stats pushed from server after every chat_stream() call.
        // (2026-11-24 mix fix) the status bar is a SINGLE view-level element: only frames
        // owned by the workspace on screen may write it - a background job's stats used to
        // overwrite the visible one ("stats jumping between workspaces").
        if (!convId || convId === COOLEMS.currentConversation) {
            updateHistoryStatusBar(data);
            const block = _cycleTarget(convId, data);
            if (block) {
                if (data.session_generated_tokens) block.generated = Math.max(block.generated, data.session_generated_tokens);
                block.genLiveEst = 0;   // the confirmed count replaces the live estimate
                if (data.generation_speed) block.speed = data.generation_speed;
                CycleBlock._renderSummary(block);
            }
        }
        return;
    }

    if (data.type === 'recovery_warning' || data.type === 'provider_error' || data.type === 'ollama_error') {
        // Loop-level facts land inside the block; with no block they read as a system notice.
        const text = data.message || data.content || '';
        const block = _cycleTarget(convId, data);
        if (block) {
            CycleBlock.addNotice(block, { text: text, at_ts: Date.now() / 1000, level: 'error' });
        } else {
            CycleShell.systemNotice(text, data.status === 'success' ? 'warning' : 'error');
        }
        if (data.type === 'provider_error' || data.type === 'ollama_error') {
            st.streamingBuffer = '';
            st.thinkingPending = '';
            if (!convId || convId === COOLEMS.currentConversation) {
                COOLEMS.isStreaming = false;
                setButtonState(false);
                // This request failed, not the browser socket. Keep the error
                // on the turn, without changing the shared connection badge.
            }
        }
        return;
    }

    if (data.type === 'done') {
        // (2026-11-24 mix fix) 'done' settles the conversation that OWNS it. The send button,
        // file panel and scroll state belong to the view on screen - a background workspace's
        // completion must not clear them while another job is visibly running.
        const block = CycleBlock.current(convId);
        if (block) {
            // Safety net: cycle_end normally settles first. settle() removes the last-tool
            // strip - it is live work-in-progress only, so it never outlives the answer
            // (normally it is already gone at the first answer chunk / cycle_final).
            CycleBlock.settle(block, block.finalText || '', false);
        }
        // (2026-11-26) voice: auto-speak the final answer when the speaker toggle is
        // on. Normal (non-block) turns carry the answer in the stream buffer - read it
        // BEFORE the reset below. Agentic turns were already spoken at cycle_end; their
        // stream buffer is empty here, so this is a no-op.
        if (typeof VoiceUI !== 'undefined' && (!st || !st.inReplay)) {
            VoiceUI.onTurnDone(convId, (block ? (block.finalText || '') : '') || st.streamingBuffer || '');
        }
        st.streamingBuffer = '';
        st.thinkingPending = '';
        if (!convId || convId === COOLEMS.currentConversation) {
            COOLEMS.isStreaming = false;
            setButtonState(false);
            const lastMsg = chatContainer.lastElementChild;
            if (lastMsg && lastMsg.dataset.streaming) {
                delete lastMsg.dataset.streaming;
                lastMsg.querySelectorAll('.streaming-code').forEach(el => el.classList.remove('streaming-code'));
            }
            if (COOLEMS.filesPanelOpen && typeof loadWorkingRootFiles === 'function') loadWorkingRootFiles();
            COOLEMS.userScrolledUp = false;
            COOLEMS.autoScrollEnabled = true;
            hideScrollIndicator();
            // (2026-11 balance chip) a response finished - the provider just spent
            // money. Refresh the chip (throttled to 30s inside the helper).
            if (typeof refreshBalanceThrottled === 'function') refreshBalanceThrottled(false);
        }
        return;
    }

    if (data.type === 'search_web') {
        const d = document.createElement('div'); d.className = 'search-web-link';
        d.innerHTML = `<a href="#" onclick="triggerWebSearch('${escapeJsAttr(data.query)}'); return false;">\u{1F50D} Search same question on internet</a>`;
        chatContainer.appendChild(d);
        if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp) scrollToBottom();
        return;
    }

    if (data.type === 'error') {
        logError('Server error:', data.content);
        showNotification(data.content, 'error');
        const block = CycleBlock.current(convId);
        if (block) {
            CycleBlock.addNotice(block, { text: String(data.content || ''), at_ts: Date.now() / 1000, kind: 'error' });
            // settle() drops the last-tool strip: the turn ended (error), so it is no longer live.
            CycleBlock.settle(block, block.finalText || '', true);
        }
        // (2026-11-24 mix fix) only the view on screen owns the button/steer state.
        if (!convId || convId === COOLEMS.currentConversation) {
            COOLEMS.isStreaming = false;
            COOLEMS.streamingAgentMode = false;
            setButtonState(false);
            if (typeof settlePendingSteerRows === 'function') {
                settlePendingSteerRows('the response failed before this could be applied.');
            }
        }
    }
}

// ===== CONSENT CARDS (2026-07-18 unified dialog, 2026-11-08 block-mounted) ==========
// ApprovalDialog (static/ui/approval-dialog.js) renders every card kind from one config
// table, mounted into the owning turn block's live strip, so a card lives inside its turn
// instead of the chat stream. That object is the only entry point: this file used to
// forward it through page-global shims (appendExecApprovalCard / submitExecApproval /
// startExecAutoApproveCountdown), which never had a caller in any revision of index.html
// or anywhere else - they were removed 2026-11-28. Call ApprovalDialog.<method> directly.

function triggerWebSearch(query) {
    // (2026-11-08) the last AI text is either the newest block's answer strip or the last
    // plain assistant bubble - the flat transcript no longer exists.
    const container = document.getElementById('chatContainer');
    let lastAiResponse = '';
    const blocks = container.querySelectorAll('.cycle-block');
    for (let i = blocks.length - 1; i >= 0; i--) {
        const answers = blocks[i].querySelectorAll('.cycle-ai-answer');
        if (answers.length) { lastAiResponse = answers[answers.length - 1].textContent; break; }
    }
    if (!lastAiResponse) {
        const messages = container.querySelectorAll('.message');
        for (let i = messages.length - 1; i >= 0; i--) {
            if (messages[i].classList.contains('assistant')) {
                lastAiResponse = messages[i].textContent;
                break;
            }
        }
    }
    COOLEMS.isStreaming = false;
    COOLEMS.streamingBuffer = '';
    COOLEMS.thinkingPending = '';
    setButtonState(false);
    const fullMessage = lastAiResponse ? `/search ${query}\n\nPrevious answer for comparison:\n${lastAiResponse}` : `/search ${query}`;
    document.getElementById('messageInput').value = fullMessage;
    sendMessage();
}

// Helper function to manually reconnect (exposed for debugging)
window.forceReconnect = function() {
    if (COOLEMS.currentConversation) {
        log('Manual reconnect requested');
        // (2026-09-08 multi-chat) pool-aware: drop ONLY this chat's socket, then re-open it.
        ChatSocketPool.close(COOLEMS.currentConversation, true);
        connectWebSocket(COOLEMS.currentConversation);
    } else {
        showNotification('No active workspace to reconnect to', 'warning');
    }
};
