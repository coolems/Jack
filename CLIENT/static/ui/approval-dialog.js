/**
 * approval-dialog.js - UNIFIED consent dialog renderer (2026-07-18).
 *
 * ONE code path for ALL four consent card kinds. The backend
 * (CLIENT/app/chat_bus/consent_dialog.py, class ConsentDialog) emits a single
 * 'exec_approval_request' frame with a required `kind`; this file renders every
 * card from the kind -> config table below - different inputs, same code:
 *
 *   python    AI wants to run Python code on THIS machine        (code payload)
 *   url       browser tool to a blocked-but-consentable target: local file inside the
 *             working root, localhost or private/reserved IP (LAN / metadata / CGNAT)  (URL payload)
 *   file      sandboxed python_exec touching OUTSIDE working_root (op + path line)
 *   network   sandboxed python_exec connecting OUTSIDE the box    (socket call line)
 *
 * Header = kind icon + SHORT title (easy to read); the long context lives in the
 * description line. Buttons: Allow / "Allow until task done" (EVERY card) / Deny,
 * plus "Explain request" on EVERY card. Explain posts decision 'explain': nothing is
 * allowed; the AI answers in its required two-part format (what + why, then
 * `for continue plan <plan_name> — just say continue`) and re-issues the tool call,
 * which renders a fresh card.
 *
 * Auto-approve: per-kind values from COOLEMS.runtimeSettings.approvals[kind]
 * ({mode:'manual'|'auto', seconds}) - fully detached per category (Settings > Runtime).
 * Manual = wait forever; auto = the countdown submits 'allow' itself at zero, exactly
 * like a manual click. The countdown belongs to the REQUEST (see "auto-approve countdown"
 * below), never to the rendered card: ChatSocketPool arms it the moment the frame ARRIVES,
 * so it keeps running while the card waits in a hidden or still-queued workspace.
 * Legacy frames without `kind` resolve via ApprovalDialog.resolveKind()
 * (no kind + title => url, else python) so old recordings keep rendering.
 */

/** Single source of truth for every card variant - add/expand kinds HERE only. */
const APPROVAL_DIALOG_CONFIG = {
    python: {
        icon: '\u{1F40D}',                    // 🐍
        title: 'Python execute request',
        allowLabel: '&#10003; Allow this run',
        denyLabel: '&times; Do not run',
        runAllLabel: '&#9889; Allow until task done',  // same wording on every card
        statusAllow: '\u2705 Allowed - the code is running now.',
        statusRunAll: '\u26A1 Allow-until-task-done enabled: consent requests will be approved without asking until this task ends.',
        statusDeny: '\u274C Not run - you decided not to execute this code.'
    },
    url: {
        icon: '\u{1F310}',                    // 🌐
        title: 'URL open request',
        allowLabel: '&#10003; Open it',
        denyLabel: '&times; Do not open',
        runAllLabel: '&#9889; Allow until task done',
        statusAllow: '\u2705 Allowed - opening this URL in the browser now.',
        statusRunAll: '\u26A1 Auto-open enabled: consentable URL targets (local files, localhost and private/LAN addresses) will open without asking until this task ends.',
        statusDeny: '\u274C Not opened - you decided not to open this target. The AI was told and will continue differently.'
    },
    file: {
        icon: '\u{1F4C1}',                    // 📁
        title: 'File access request',
        allowLabel: '&#10003; Allow access',
        denyLabel: '&times; Deny access',
        runAllLabel: '&#9889; Allow until task done',
        statusAllow: '\u2705 Access allowed - the script may touch that path for this run.',
        statusRunAll: '\u26A1 Allow-until-task-done enabled: file access requests will be approved without asking until this task ends.',
        statusDeny: '\u274C Access denied - that path stayed blocked and the AI was told.'
    },
    subprocess: {
        icon: '\u{1F5A8}\uFE0F',               // 🔨 (spawning an external program)
        title: 'External program request',
        allowLabel: '&#10003; Allow this spawn',
        denyLabel: '&times; Block spawn',
        runAllLabel: '&#9889; Allow until task done',
        statusAllow: '\u2705 Spawn allowed - the program is running now (outside the sandbox).',
        statusRunAll: '\u26A1 Allow-until-task-done enabled: external-program requests will be approved without asking until this task ends.',
        statusDeny: '\u274C Spawn blocked - the program did not run and the AI was told.'
    },
    network: {
        icon: '\u26A0\uFE0F\u{1F30D}',        // ⚠️🌍 (warning kept for the risky one)
        title: 'Network access request',
        allowLabel: '&#10003; Allow connection',
        denyLabel: '&times; Block connection',
        runAllLabel: '&#9889; Allow until task done',
        statusAllow: '\u2705 Connection allowed - the script may reach that target now.',
        statusRunAll: '\u26A1 Allow-until-task-done enabled: network access requests will be approved without asking until this task ends.',
        statusDeny: '\u274C Connection denied - it stays blocked and the AI was told.'
    },
    import: {
        icon: '\u{1F4E6}',                    // 📦 (loading a native/restricted module)
        title: 'Restricted import request',
        allowLabel: '&#10003; Allow this import',
        denyLabel: '&times; Block import',
        runAllLabel: '&#9889; Allow until task done',
        statusAllow: '\u2705 Import allowed - the module may load now for this run.',
        statusRunAll: '\u26A1 Allow-until-task-done enabled: restricted imports will be approved without asking until this task ends.',
        statusDeny: '\u274C Import blocked - the module did not load and the AI was told.'
    },
    desktop: {
        icon: '\u{1F5A5}\uFE0F',              // 🖥️ (this machine's desktop / an app on it)
        title: 'Desktop access request',
        allowLabel: '&#10003; Allow this app',
        denyLabel: '&times; Block this app',
        runAllLabel: '&#9889; Allow until task done',
        statusAllow: '\u2705 Allowed - the AI may read/drive that app now (nothing is launched, activated or closed).',
        statusRunAll: '\u26A1 Allow-until-task-done enabled: desktop access requests will be approved without asking until this task ends.',
        statusDeny: '\u274C Blocked - that app was not read or touched, and the AI was told not to work around it.'
    },
    /**
     * NOT a permission gate: the payload is what the user ASKED FOR plus numbered
     * offers, and the answer is free text (body: _questionCardBody()). Never
     * auto-approved - the backend pins this kind to 'manual'. Tinted by
     * --question-accent (Settings > Runtime). No Skip / You-decide buttons.
     */
    question: {
        icon: '\u{1F4AC}',                    // 💬 (the AI asking the human)
        title: 'Question from the AI',
        statusAllow: '\u2705 Answered - the AI has your answer.',
        statusDeny: '\u274C The question could not be answered - the AI was told to state its assumption.'
    }
};

const ApprovalDialog = {
    /** Normalize a frame's kind marker (legacy-safe, mirrors backend resolve_kind()). */
    resolveKind(data) {
        const k = String((data && data.kind) || '').trim().toLowerCase();
        if (APPROVAL_DIALOG_CONFIG[k]) return k;
        if (!k && typeof data.title === 'string' && data.title.length > 0) return 'url'; // legacy URL-consent frame
        return 'python';
    },

    /** Render one consent card from the shared config table. Entry point for websocket.js.
     *
     * `mount` (2026-11-08 loop-history UI): when given, the card renders INSIDE that
     * element - the live strip of the current cycle block - instead of the chat stream.
     * The card is transient there: once answered, websocket.js receives `cycle_consent`
     * and CycleBlock.settleCard() removes it, leaving a decision row in the block body.
     * Dedupe is scoped to the mount, so two workspaces can never collide on a request_id.
     */
    appendCard(data, mount, force) {
        const container = mount || document.getElementById('chatContainer');
        if (!container) return;
        // (0-second auto-allow) this kind is set to auto with 0 seconds: the countdown
        // armed at frame arrival already delivered the 'allow', so the card is never
        // shown. The block's pending consent row still folds into its decision row when
        // the cycle_consent frame arrives, so the turn keeps its durable record.
        // *force* bypasses this for the one case that must stay answerable: a failed
        // instant auto-allow delivery (see _autoAllowFailed).
        if (!force && this.instantAutoAllowed(data)) return;
        const welcome = document.getElementById('welcome');
        if (welcome && welcome.style.display !== 'none') welcome.style.display = 'none';

        // Replay/duplicate safety: never render the same request twice (in THIS mount).
        if (data.request_id && container.querySelector('.exec-approval-card[data-request-id="' + data.request_id + '"]')) {
            return;
        }

        const kind = this.resolveKind(data);
        const cfg = APPROVAL_DIALOG_CONFIG[kind];

        // Header: icon + SHORT title. Legacy frames (no description) keep a context line.
        const headerHtml = '<span class="exec-approval-icon">' + cfg.icon + '</span> ' + escapeHtml(cfg.title);
        const descText = (typeof data.description === 'string' && data.description.length > 0)
            ? data.description
            : '';
        const descHtml = descText
            ? '<div class="exec-approval-desc">' + escapeHtml(descText) + '</div>'
            : '';

        const card = document.createElement('div');
        card.className = 'message assistant';

        const inner = document.createElement('div');
        inner.className = 'avatar';
        inner.textContent = 'AI';

        const body = document.createElement('div');
        body.className = 'message-content exec-approval-card';
        if (data.request_id) body.setAttribute('data-request-id', data.request_id);
        body.dataset.kind = kind;

        // A QUESTION card is not a permission gate: the payload is
        // {requirement, question, options, context} JSON, answered with an offer or free
        // text - no allow/deny buttons, no auto-approve countdown for this kind.
        if (kind === 'question') {
            body.innerHTML = this._questionCardBody(data, headerHtml, descHtml);
            card.appendChild(inner);
            card.appendChild(body);
            container.appendChild(card);
            this._wireQuestionCard(card, data);
            this._wireFleetMonitor(card, data);
            if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp) scrollToBottom();
            return;
        }

        const codeHtml = escapeHtml(String(data.code || ''));
        body.innerHTML =
            '<div class="exec-approval-header">' + headerHtml + '</div>' +
            descHtml +
            '<pre class="exec-approval-code"><code>' + codeHtml + '</code></pre>' +
            '<span class="exec-approval-status pending">Waiting for your decision (no time limit - answer whenever you are ready)</span>' +
            '<div class="exec-approval-actions">' +
                '<button type="button" class="exec-btn exec-btn-allow" data-decision="allow">' + cfg.allowLabel + '</button>' +
                (cfg.runAllLabel ? '<button type="button" class="exec-btn exec-btn-runall" data-decision="allow_category_until_done">' + cfg.runAllLabel + '</button>' : '') +
                '<button type="button" class="exec-btn exec-btn-deny" data-decision="deny">' + cfg.denyLabel + '</button>' +
                // (2026-07-18) Explain request: on EVERY card. Nothing is allowed - the AI
                // explains what this request is + why it matters, then re-asks with a fresh card.
                '<button type="button" class="exec-btn exec-btn-explain" data-decision="explain">&#128172; Explain request</button>' +
            '</div>';

        body.querySelectorAll('.exec-btn').forEach(btn => {
            btn.addEventListener('click', () => this.submitDecision(data, btn));
        });

        card.appendChild(inner);
        card.appendChild(body);
        container.appendChild(card);

        // Per-kind auto-approve countdown (manual mode = no timer at all). The timer belongs
        // to the REQUEST and is already armed when the frame arrived; this only hands the
        // painted card to it so it can show the remaining seconds.
        this.attachCountdown(card, data);

        if (COOLEMS.autoScrollEnabled && !COOLEMS.userScrolledUp) scrollToBottom();
    },

    /** Body of an ask_user_question card: what the user asked for, the question, numbered
     *  offer buttons (option 1 = the favourite, the closest candidate) and a free-text
     *  answer that is ALWAYS there. The payload is JSON from the tool; the backend already
     *  dropped off-topic and meta options. No Skip / You-decide button. */
    _questionCardBody(data, headerHtml, descHtml) {
        let q = { question: String(data.code || ''), options: [], context: '', requirement: '' };
        try {
            const parsed = JSON.parse(String(data.code || ''));
            if (parsed && typeof parsed === 'object') {
                q = {
                    question: String(parsed.question || ''),
                    options: Array.isArray(parsed.options) ? parsed.options : [],
                    context: String(parsed.context || ''),
                    requirement: String(parsed.requirement || ''),
                    monitor: !!(parsed && parsed.monitor),
                    failed_model: String((parsed && parsed.failed_model) || ''),
                    models: Array.isArray(parsed && parsed.models) ? parsed.models : [],
                    server_down: !!(parsed && parsed.server_down),
                };
            }
        } catch (e) { /* payload was plain text - use it as the question */ }

        // The requirement is shown so the offers can be checked against it at a glance.
        const askedHtml = q.requirement
            ? '<div class="exec-approval-asked"><span class="exec-approval-asked-label">What you asked</span>'
              + '<span class="exec-approval-asked-text">' + escapeHtml(q.requirement) + '</span></div>'
            : '';
        const contextHtml = q.context
            ? '<div class="exec-approval-desc">' + escapeHtml(q.context) + '</div>'
            : (descHtml || '');

        // Accept both payload shapes, then drop empty labels so the numbering stays dense.
        const candidates = q.options
            .map(function (opt) {
                if (typeof opt === 'string') {
                    return { label: opt, detail: '', deliverable: '', recommended: false, resume: false };
                }
                return {
                    label: String((opt && opt.label) || ''),
                    detail: String((opt && opt.detail) || ''),
                    deliverable: String((opt && opt.deliverable) || ''),
                    recommended: !!(opt && opt.recommended),
                    resume: !!(opt && opt.resume),
                };
            })
            .filter(function (c) { return c.label.length > 0; });
        // The favourite is ALWAYS option 1: the backend moves it there, and an older
        // payload with no flag still gets the mark on the first offer.
        if (candidates.length && !candidates.some(function (c) { return c.recommended; })) {
            candidates[0].recommended = true;
        }

        const optionHtml = candidates.length
            ? '<div class="exec-approval-options">' + candidates.map(function (c, i) {
                // escapeHtml() leaves quotes alone, so an attribute value needs the extra
                // step: a label containing '"' must not be able to close the attribute.
                return '<button type="button" class="exec-btn exec-btn-option'
                     + (c.recommended ? ' exec-btn-recommended' : '') + '" '
                     + (c.resume ? ' data-resume="1"' : '')
                     + ' data-answer="' + escapeHtml(c.label).replace(/"/g, '&quot;') + '">'
                     + '<span class="exec-option-no">' + (i + 1) + '</span>'
                     + '<span class="exec-option-body">'
                     + '<span class="exec-option-label">' + escapeHtml(c.label) + '</span>'
                     + (c.detail ? '<span class="exec-option-detail">' + escapeHtml(c.detail) + '</span>' : '')
                     + (c.deliverable ? '<span class="exec-option-kind">' + escapeHtml(c.deliverable) + '</span>' : '')
                     + '</span>'
                     + (c.recommended ? '<span class="exec-option-star" title="Closest to what you asked">&#9733; favourite</span>' : '')
                     + '</button>';
            }).join('') + '</div>'
            : '';

        // A live fleet panel for backend-outage questions (monitor=true): dots + slot
        // counts, refreshed in place by fleet_status frames (see updateFleet).
        const fleetHtml = q.monitor ? this._fleetPanelHtml(q.models || [], q.server_down) : '';

        return '<div class="exec-approval-header">' + headerHtml + '</div>' +
            askedHtml +
            contextHtml +
            fleetHtml +
            '<div class="exec-approval-question">' + escapeHtml(q.question) + '</div>' +
            optionHtml +
            '<div class="exec-approval-answer-row">' +
                '<input type="text" class="exec-approval-answer-input" placeholder="Or tell me exactly what you want\u2026" />' +
                '<button type="button" class="exec-btn exec-btn-free-answer">&#10003; Send answer</button>' +
            '</div>' +
            '<span class="exec-approval-status pending">' +
                (candidates.length
                    ? 'Pick one of the offers above, or type your own - answer whenever you are ready'
                    : 'Waiting for your answer (no time limit - answer whenever you are ready)') +
            '</span>';
    },

    // --- live fleet status panel (backend-outage questions, 2026-11 strata) ---------
    // Rendered inside the question card when the payload sets monitor=true; refreshed in
    // place by fleet_status frames. Dot: 🟢 served · 🟡 configured-but-down/loading · ⚪ off.

    _fleetDot(entry) {
        if (entry && entry.served) return '\u{1F7E2}';
        if (entry && entry.served_by && entry.served_by.length) return '\u{1F7E1}';
        return '\u26AA';
    },

    _findModel(models, name) {
        return (models || []).find((m) => String(m && m.name) === String(name || '')) || null;
    },

    _fleetRowsHtml(models, failedModel) {
        const rows = (models || []).map((m) => {
            const name = String(m.name || '');
            const slots = parseInt(m.online_slots || 0, 10);
            const dot = this._fleetDot(m);
            const isFailed = failedModel && name === failedModel;
            const backOnline = isFailed && m.served;
            let state;
            if (m.served) state = slots + ' slot(s)';
            else if (m.served_by && m.served_by.length) state = 'loading…';
            else state = 'down';
            return '<div class="exec-fleet-row" data-model="' + escapeHtml(name).replace(/"/g, '&quot;') + '">'
                 + '<span class="exec-fleet-dot">' + dot + '</span>'
                 + '<span class="exec-fleet-name">' + escapeHtml(name) + '</span>'
                 + '<span class="exec-fleet-slots">' + state + '</span>'
                 + (backOnline ? '<span class="exec-fleet-back">\u2705 back online</span>' : '')
                 + '</div>';
        }).join('');
        return rows;
    },

    _fleetEmptyHtml(serverDown) {
        return serverDown
            ? '<div class="exec-fleet-empty">SERVER down - waiting for it to return</div>'
            : '<div class="exec-fleet-empty">no model status available</div>';
    },

    _fleetPanelHtml(models, serverDown) {
        const rows = this._fleetRowsHtml(models, '');
        return '<div class="exec-approval-fleet">'
             + '<div class="exec-fleet-title">Model status (live)</div>'
             + (rows || this._fleetEmptyHtml(serverDown))
             + '</div>';
    },

    /** Mark the card as a monitored outage dialog and settle its resume button + panel. */
    _wireFleetMonitor(card, data) {
        let q = {};
        try {
            const parsed = JSON.parse(String(data.code || ''));
            if (parsed && typeof parsed === 'object') q = parsed;
        } catch (e) { return; }
        if (!q.monitor) return;
        const body = card.querySelector('.exec-approval-card');
        if (body) {
            body.dataset.monitor = '1';
            body.dataset.failedModel = String(q.failed_model || '');
        }
        this._applyFleet(card, q.models || [], String(q.failed_model || ''), !!(q.server_down));
    },

    /** Re-render one card's fleet panel and enable/disable its Resume button. */
    _applyFleet(card, models, failedModel, serverDown) {
        const body = card.querySelector('.exec-approval-card');
        const panel = body ? body.querySelector('.exec-approval-fleet') : null;
        if (panel) {
            panel.innerHTML = '<div class="exec-fleet-title">Model status (live)</div>'
                + (this._fleetRowsHtml(models, failedModel) || this._fleetEmptyHtml(serverDown));
        }
        const failed = this._findModel(models, failedModel);
        const online = !!(failed && failed.served);
        // Keep-waiting must stay clickable while the SERVER itself is down (there is no
        // catalog to gate on); "Resume now" stays gated on the model actually being served.
        card.querySelectorAll('.exec-btn-option[data-resume="1"]').forEach((btn) => {
            btn.disabled = serverDown ? false : !online;
        });
        const statusEl = body ? body.querySelector('.exec-approval-status') : null;
        if (statusEl) {
            if (serverDown) {
                statusEl.className = 'exec-approval-status pending';
                statusEl.textContent = '\u23F3 SERVER is down - waiting for it to return (keep waiting resumes automatically).';
            } else if (online) {
                statusEl.className = 'exec-approval-status done-allow';
                statusEl.textContent = '\u2705 ' + String(failedModel || '') + ' is back online - resume now.';
            } else {
                statusEl.className = 'exec-approval-status pending';
                statusEl.textContent = '\u23F3 Waiting for ' + String(failedModel || '') + ' to come back online (status updates live).';
            }
        }
    },

    /** Update every open backend-outage card from a pushed 'fleet_status' frame. */
    updateFleet(models, serverDown) {
        document.querySelectorAll('.exec-approval-card[data-monitor="1"]').forEach((body) => {
            const card = body.closest('.message') || body;
            const failedModel = body.dataset.failedModel || '';
            this._applyFleet(card, models || [], failedModel, !!serverDown);
        });
    },

    /** Wire one question card: option buttons + free-text answer post to /api/question. */
    _wireQuestionCard(card, data) {
        const input = card.querySelector('.exec-approval-answer-input');
        card.querySelectorAll('.exec-btn-option').forEach(btn => {
            btn.addEventListener('click', () => this.submitAnswer(data, btn.dataset.answer, btn));
        });
        const freeBtn = card.querySelector('.exec-btn-free-answer');
        if (freeBtn) {
            freeBtn.addEventListener('click', () => {
                const text = (input && input.value) ? input.value.trim() : '';
                if (!text) { if (input) input.focus(); return; }
                this.submitAnswer(data, text, freeBtn);
            });
        }
        if (input) {
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    const text = input.value.trim();
                    if (text) this.submitAnswer(data, text, freeBtn || input);
                }
            });
        }
        // No Skip / "You decide" buttons: the answer is a picked offer or typed text, so
        // this card has no data-decision path to wire.
        if (input) input.focus();
    },

    /** Post a free-text or option ANSWER for one question card. */
    submitAnswer(data, answer, clickedBtn) {
        const card = clickedBtn.closest('.exec-approval-card');
        if (!card || card.dataset.answered === '1') return;
        card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = true; });
        const statusEl = card.querySelector('.exec-approval-status');
        const convId = data.conv_id || COOLEMS.currentConversation;
        // A click that never reached the backend must stay clickable: a dead card would
        // silently lose the answer the user just typed.
        const retry = (msg) => {
            card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = false; });
            if (statusEl) { statusEl.className = 'exec-approval-status done-error'; statusEl.textContent = '\u26A0 ' + msg + ' - try again'; }
        };
        fetch('/api/question/' + encodeURIComponent(convId) + '/' + encodeURIComponent(data.request_id), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ answer: answer })
        })
            .then(response => response.json().catch(() => ({})).then(d => ({ ok: response.ok, d })))
            .then(({ ok, d }) => {
                if (!ok) {
                    const msg = (d && d.message) || 'The backend refused this answer';
                    // "already answered" = this card's future is gone: withdraw it instead of
                    // inviting a click that can never succeed. Anything else is retryable.
                    if (/already answered/i.test(msg)) this.cancelCard(data.request_id);
                    else retry(msg);
                    return;
                }
                card.dataset.answered = '1';
                this.dismissCard(card, 'answered');
            })
            .catch(err => retry(err && err.message ? err.message : 'Could not deliver your answer'));
    },

    // ===== auto-approve countdown (per REQUEST, never per DOM node) ==================
    // THE hidden-workspace fix: the countdown used to live on the rendered card and its
    // tick bailed out on `!card.isConnected`, so a workspace that was merely switched away
    // from (its DOM is DETACHED and parked by WorkspaceViews) killed the interval, and a
    // card whose frame was still QUEUED for a background workspace never got one at all.
    // Either way the parked turn hung until the user opened that workspace and clicked.
    // The countdown now belongs to the request_id: ChatSocketPool arms it when the frame
    // ARRIVES (any workspace), it survives a detached/queued card, and it delivers the
    // decision over HTTP where no DOM exists. The card is only a VIEW that paints the
    // remaining seconds while it happens to be on screen.
    //
    // INVARIANT (2026-11-28): the card AND its queued frame are dropped only by
    // _autoAllowDone(), i.e. after the decision was confirmed or proven moot. Otherwise the
    // auto-allow is delivery-independent of the UI but its failure is not: a permanently
    // undelivered allow leaves a clickable card (with the reason on it) behind, because the
    // backend waits for that decision with no timeout and a consent card lost to a reload is
    // never rebuilt.

    _autoApprovals: {},   // request_id -> { convId, kind, requestId, remaining, timer, card, armed }
    _autoSettled: {},     // request_id -> true once decided, so a replayed frame cannot re-arm

    /** The request id of a card wrapper OR of the .exec-approval-card body itself. */
    _requestIdOf(el) {
        if (!el || !el.dataset) return '';
        if (el.dataset.requestId) return el.dataset.requestId;
        const body = el.querySelector ? el.querySelector('.exec-approval-card[data-request-id]') : null;
        return body ? (body.dataset.requestId || '') : '';
    },

    /** Did the user already touch this card? submitDecision() sets the flag on the
     *  .exec-approval-card body while the countdown holds the .message wrapper - check both. */
    _userDecidedOn(card) {
        if (!card) return false;
        if (card._userDecided) return true;
        const body = card.querySelector ? card.querySelector('.exec-approval-card') : null;
        return !!(body && body._userDecided);
    },

    /**
     * Arm the countdown for one arriving card frame - ANY workspace, visible or queued.
     * Idempotent per request id; returns the state (null for 'question', which is never
     * auto-answered, and null once the request was already decided).
     */
    armAutoApprove(convId, data) {
        const rid = String((data && data.request_id) || '');
        if (!rid) return null;
        if (this.resolveKind(data) === 'question') return null;
        const known = this._autoApprovals[rid];
        if (known) return known;
        if (this._autoSettled[rid]) return null;              // already answered/fired
        const st = {
            convId: String(convId || (data && data.conv_id) || ''),
            kind: this.resolveKind(data),
            requestId: rid, remaining: 0, timer: null, card: null, armed: false,
            data: data,   // kept so a FAILED instant auto-allow (0 s) can still paint the card
        };
        this._autoApprovals[rid] = st;
        void this._armFromSettings(st);
        return st;
    },

    /** Hand a freshly painted card to its request's countdown. The arming normally already
     *  happened from the socket frame (every workspace, visible or queued); this is only the
     *  view side, and it arms as a safety net when a card is painted outside ChatSocketPool.
     *  KNOWN LIMIT: /api/runtime restores pending QUESTIONS only, so a consent card that a page
     *  reload destroyed is not rebuilt and does not restart its countdown - the turn then waits
     *  until the user stops it. */
    attachCountdown(card, data) {
        const st = this.armAutoApprove((data && data.conv_id) || '', data);
        if (!st) return;
        st.card = card;
        if (st.armed) this._paintCountdown(st);
    },

    /** Read THAT kind's saved mode/seconds. Returns the seconds for 'auto', null for 'manual'. */
    async _autoApproveSeconds(kind) {
        // Saved settings first (one /api/settings sync per page session; instant afterwards).
        if (typeof ensureRuntimeSettingsLoaded === 'function') {
            try { await ensureRuntimeSettingsLoaded(); } catch (e) { /* keep current values */ }
        }
        const rt = (typeof COOLEMS !== 'undefined' && COOLEMS.runtimeSettings) ? COOLEMS.runtimeSettings : null;
        // approvals[kind] is the detached per-category setting. Fall back to the legacy
        // top-level mode/seconds for python so an unsynced client behaves as before.
        let mode = 'manual', seconds = 5;
        if (rt && rt.approvals && rt.approvals[kind]) {
            mode = rt.approvals[kind].mode;
            seconds = rt.approvals[kind].seconds;
        } else if (rt) {
            mode = kind === 'python' ? rt.mode : 'manual';   // legacy shape: python only
            seconds = rt.seconds;
        }
        if (mode !== 'auto') return null;                    // manual: wait forever
        let s = parseInt(seconds, 10);
        if (!Number.isFinite(s)) s = 5;
        return Math.min(3600, Math.max(0, s));
    },

    /** Synchronous check for the render path: is this frame's kind set to auto-allow
     *  with 0 seconds? Then the card must NEVER be painted - armAutoApprove delivers
     *  the 'allow' the moment the frame arrives. Reads the cached runtime settings only
     *  (never awaits), so a not-yet-synced client falls back to painting the card. */
    instantAutoAllowed(data) {
        if (this.resolveKind(data) === 'question') return false;
        const rt = (typeof COOLEMS !== 'undefined' && COOLEMS.runtimeSettings) ? COOLEMS.runtimeSettings : null;
        const a = rt && rt.approvals ? rt.approvals[this.resolveKind(data)] : null;
        return !!(a && a.mode === 'auto' && parseInt(a.seconds, 10) === 0);
    },

    /** Resolve this request's auto-approve mode and start its 1 s countdown. */
    async _armFromSettings(st) {
        let seconds = null;
        try { seconds = await this._autoApproveSeconds(st.kind); }
        catch (e) { console.error('[APPROVAL-DIALOG] auto-approve settings read failed:', e); }
        if (this._autoApprovals[st.requestId] !== st) return;   // decided while we were reading
        if (seconds === null) { delete this._autoApprovals[st.requestId]; return; }
        if (seconds === 0) { this._fireAutoAllow(st); return; }  // 0 s: allow instantly, no card
        st.remaining = seconds;
        st.armed = true;
        this._paintCountdown(st);
        st.timer = setInterval(() => this._tickAutoApprove(st), 1000);
    },

    /** Paint the remaining seconds - only when the card is actually on screen. */
    _paintCountdown(st) {
        const card = st.card;
        if (!card || !card.isConnected || !card.querySelector) return;
        if (this._userDecidedOn(card)) return;
        const statusEl = card.querySelector('.exec-approval-status');
        if (!statusEl) return;
        statusEl.className = 'exec-approval-status pending';
        statusEl.textContent = '\u23F3 Auto-approve in ' + st.remaining + 's - click a button to decide sooner.';
    },

    /** One countdown tick: no DOM liveness check - a hidden workspace still counts down. */
    _tickAutoApprove(st) {
        if (this._autoApprovals[st.requestId] !== st) {
            if (st.timer) clearInterval(st.timer);
            st.timer = null;
            return;
        }
        // A manual click that FAILED to deliver re-enables the buttons so the user can retry.
        // The countdown must never fire 'allow' over that intent.
        if (this._userDecidedOn(st.card)) { this.forgetAutoApprove(st.requestId); return; }
        st.remaining -= 1;
        if (st.remaining > 0) { this._paintCountdown(st); return; }
        this._fireAutoAllow(st);
    },

    /** The countdown reached zero: allow this ONE request, with or without a card on screen. */
    _fireAutoAllow(st) {
        const rid = st.requestId;
        this.forgetAutoApprove(rid);           // stops this timer, marks the request settled
        console.log('[APPROVAL-DIALOG] auto-approve fired for request ' + rid +
                    ' (workspace ' + (st.convId || '?') + ')');
        // The card is NOT taken away here. It (or its still-queued frame) is the only way back
        // if this decision never reaches the backend - _autoAllowDone() removes it once the
        // answer is confirmed, or proven moot.
        this._markAutoPending(st);
        void this._deliverAutoAllow(st, 1);
    },

    /** Show that the countdown fired and the decision is in flight - only on a visible card. */
    _markAutoPending(st) {
        const card = st.card;
        if (!card || !card.isConnected || !card.querySelector) return;
        if (this._userDecidedOn(card)) return;
        const statusEl = card.querySelector('.exec-approval-status');
        if (!statusEl) return;
        statusEl.className = 'exec-approval-status pending';
        statusEl.textContent = '\u23F3 Auto-approving\u2026';
    },

    /** Deliver the auto-allow over HTTP - the transport that needs no DOM and no socket. */
    _deliverAutoAllow(st, attempt) {
        const conv = st.convId;
        const rid = st.requestId;
        // Never guess the workspace: a decision posted to the WRONG conversation is answered
        // with "No pending..." and the real request would hang behind a card already gone.
        if (!conv || !rid) { this._autoAllowFailed(st, 'its workspace is unknown'); return; }
        fetch('/api/exec-approval/' + encodeURIComponent(conv) + '/' + encodeURIComponent(rid), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ decision: 'allow' })
        })
            .then(r => r.json().catch(() => ({})).then(d => ({ ok: r.ok, d })))
            .then(({ ok, d }) => {
                if (ok) { this._autoAllowDone(st, 'allow'); return; }
                const msg = String((d && d.message) || '');
                // Its future is gone (turn ended, or it was already decided): there is nothing
                // left to answer, so the card is unsettled but undeliverable - withdraw it.
                if (/already answered|expired|No pending/i.test(msg)) {
                    console.log('[APPROVAL-DIALOG] auto-allow skipped for ' + rid + ': ' + msg);
                    this._autoAllowDone(st, 'withdrawn');
                    return;
                }
                this._retryAutoAllow(st, attempt);
            })
            .catch(() => this._retryAutoAllow(st, attempt));
    },

    /** A lost auto-allow would hang the turn, so retry a few times before giving up VISIBLY. */
    _retryAutoAllow(st, attempt) {
        if (attempt >= 5) {
            console.error('[APPROVAL-DIALOG] auto-allow could not be delivered for ' + st.requestId);
            this._autoAllowFailed(st, 'the app did not answer');
            return;
        }
        setTimeout(() => this._deliverAutoAllow(st, attempt + 1), 2000);
    },

    /** The decision is delivered (or its request no longer exists): NOW the card may go. A card
     *  still QUEUED for a hidden workspace must never paint afterwards as an answerable dialog. */
    _autoAllowDone(st, decision) {
        if (typeof WorkspaceViews !== 'undefined' && typeof WorkspaceViews.dropQueuedCard === 'function') {
            WorkspaceViews.dropQueuedCard(st.convId, st.requestId);
        }
        if (st.card) this.dismissCard(st.card, decision);
    },

    /**
     * The auto-allow never reached the backend. The turn is still waiting on it (the backend
     * waits with NO timeout) and a consent card is never rebuilt, so the card must stay
     * clickable with the reason on it - otherwise the turn is unrecoverable without a reload
     * that cannot help. A card that was never painted needs nothing: its frame is still
     * queued, so it renders answerable whenever the user opens that workspace.
     */
    _autoAllowFailed(st, why) {
        const card = st.card;
        // A 0-second auto-allow skipped the card on purpose. The delivery failed and the
        // backend still waits with NO timeout, so paint the card now - answerable - instead
        // of leaving the turn unrecoverable.
        if (!card) {
            if (st.data) this.appendCard(st.data, null, true);
            return;
        }
        if (!card.querySelector || card.dataset.answered === '1') return;
        card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = false; });
        const statusEl = card.querySelector('.exec-approval-status');
        if (statusEl) {
            statusEl.className = 'exec-approval-status done-error';
            statusEl.textContent = '\u26A0 Auto-approve could not reach the app (' + why + ') - click a button.';
        }
    },

    /** One request is decided/withdrawn: stop and forget its countdown (idempotent). */
    forgetAutoApprove(requestId) {
        const rid = String(requestId || '');
        if (!rid) return;
        const st = this._autoApprovals[rid];
        if (st) {
            if (st.timer) clearInterval(st.timer);
            st.timer = null;
            delete this._autoApprovals[rid];
        }
        // Bounded: the marker only prevents a replayed frame from re-arming a dead request.
        const keys = Object.keys(this._autoSettled);
        if (keys.length > 200) for (const k of keys.slice(0, 100)) delete this._autoSettled[k];
        this._autoSettled[rid] = true;
    },

    /** Every countdown of one conversation (its turn ended): nothing there can be answered. */
    forgetAutoApproveConv(convId) {
        if (!convId) return;
        for (const rid of Object.keys(this._autoApprovals)) {
            if (this._autoApprovals[rid].convId === convId) this.forgetAutoApprove(rid);
        }
    },

    /**
     * Remove one answered card from the DOM (user rule 2026-11-08): a consent dialog must
     * DISAPPEAR after ANY button click AND once the auto-approve decision is DELIVERED
     * (approval-dialog.js _autoAllowDone - not merely counted down). The card is
     * transient by design - the decision survives as a row of the turn block (cycle_consent),
     * so nothing is lost when the card goes away.
     *
     * Two shapes are handled, because a card lives either inside a block's live strip or, when
     * no block owned the frame, as a plain chat bubble:
     *   .cycle-card-mount > .message > .exec-approval-card   -> the whole mount goes
     *   .message > .exec-approval-card                       -> the whole bubble goes (the
     *     old removal only looked for mounts, so a chat-level card lingered forever)
     */
    dismissCard(card, decision) {
        if (!card) return;
        card.dataset.answered = '1';
        card.dataset.decision = decision || 'answered';
        // This request's countdown (and any ack still waiting for it) is over.
        const rid = this._requestIdOf(card);
        if (rid) {
            delete ApprovalDialog._acks[rid];
            this.forgetAutoApprove(rid);
        }
        card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = true; });
        const mount = card.closest('.cycle-card-mount');
        const target = mount || card.closest('.message') || card;
        target.remove();
    },

    /**
     * Deliver one decision (allow / deny / allow_category_until_done / explain) for a card.
     *
     * (2026-11-15 consent answer channel) PRIMARY transport = the chat's OWN WebSocket frame
     * 'exec_approval_decision' — the same socket that delivered this card, so the answer
     * survives a page reload, a workspace switch and a background workspace. The HTTP POST
     * is kept as a fallback for when that socket is not open. The old design had ONLY the
     * POST: a rejected fetch ("⚠ Failed to fetch") lost the click, and the card was already
     * marked answered with its buttons disabled — the user was left with a dead card and the
     * turn stayed parked on the pending future.
     *
     * The card is marked answered ONLY on a confirmed delivery. On failure the buttons are
     * re-enabled and the status line asks for a retry.
     */
    submitDecision(data, clickedBtn) {
        const card = clickedBtn.closest('.exec-approval-card');
        if (!card || card.dataset.answered === '1') return;
        const decision = clickedBtn.dataset.decision;
        const statusEl = card.querySelector('.exec-approval-status');
        const convId = data.conv_id || COOLEMS.currentConversation;
        card._userDecided = true;              // stops the auto-approve countdown for good
        card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = true; });
        if (statusEl) { statusEl.className = 'exec-approval-status pending'; statusEl.textContent = '\u23F3 Sending your decision...'; }

        const retry = (msg) => {
            delete card.dataset.answered;       // the user may click again
            // _userDecided stays true: once the user touched a button, the auto-approve
            // countdown must never fire 'allow' over their intent - even after a failed send.
            card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = false; });
            if (statusEl) {
                statusEl.className = 'exec-approval-status done-error';
                statusEl.textContent = '\u26A0 ' + msg + ' - click a button again.';
            }
        };

        const viaHttp = () => fetch('/api/exec-approval/' + encodeURIComponent(convId) + '/' + encodeURIComponent(data.request_id), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ decision: decision })
        })
            .then(r => r.json().catch(() => ({})).then(d => ({ ok: r.ok, d })))
            .then(({ ok, d }) => {
                if (!ok) {
                    const msg = (d && d.message) || ('HTTP ' + (d && d.detail ? JSON.stringify(d.detail) : ''));
                    // "already answered or expired" = this card's future is gone: withdraw it
                    // instead of inviting a click that can never succeed. Anything else (400,
                    // a 5xx) is a real failure the user can retry.
                    if (/already answered|expired|No pending/i.test(msg)) this.cancelCard(data.request_id);
                    else retry(msg);
                    return;
                }
                card.dataset.answered = '1';    // the backend answered - the card is done
                this.dismissCard(card, decision);
            })
            .catch(err => {
                // (2026-11-15) the old build marked the card answered here, so a rejected
                // fetch ("Failed to fetch") left a dead card and a lost click. Retry instead.
                retry(err && err.message ? err.message : 'Could not deliver your decision');
            });

        const ws = this._socketFor(convId);
        if (!ws) return viaHttp();             // no live socket for this chat: HTTP fallback

        let settled = false;
        const ackTimer = setTimeout(() => {
            if (settled) return;
            settled = true;
            void viaHttp();                    // no ack: the socket is gone or too old - fall back
        }, 4000);

        // The ack is correlated by request_id, so two cards on screen never cross-settle.
        ApprovalDialog._acks[data.request_id] = (ok, message) => {
            if (settled) return;
            settled = true;
            clearTimeout(ackTimer);
            if (ok) {
                card.dataset.answered = '1';
                this.dismissCard(card, decision);
            } else if (/already answered|expired|No pending/i.test(message || '')) {
                this.cancelCard(data.request_id);   // its future is gone - withdraw the card
            } else {
                retry(message || 'The backend refused this decision');
            }
        };

        try {
            ws.send(JSON.stringify({ type: 'exec_approval_decision', request_id: data.request_id, decision: decision }));
        } catch (e) {
            settled = true;
            clearTimeout(ackTimer);
            delete ApprovalDialog._acks[data.request_id];
            return viaHttp();
        }
        return undefined;
    },

    /** The pooled socket of a conversation, or null when it is not open. */
    _socketFor(convId) {
        const entry = (typeof ChatSocketPool !== 'undefined' && convId)
            ? ChatSocketPool.sockets[convId] : null;
        const ws = entry ? entry.ws : (typeof COOLEMS !== 'undefined' ? COOLEMS.ws : null);
        return (ws && ws.readyState === WebSocket.OPEN) ? ws : null;
    },

    /** One card's ack arrived (called by websocket.js). Settles the card or asks for a retry. */
    handleAck(data) {
        const rid = data && data.request_id;
        if (!rid) return false;
        this.forgetAutoApprove(rid);   // a decision already left this client - stop the countdown
        const cb = ApprovalDialog._acks[rid];
        if (!cb) return false;
        delete ApprovalDialog._acks[rid];
        cb(!!data.ok, data.message || '');
        return true;
    },

    /**
     * The backend withdrew a card (turn ended / stopped while it was unanswered).
     * A card whose future is gone can never be answered, so it must leave the screen and
     * settle as 'unanswered' in its turn block instead of inviting a click that does nothing.
     */
    cancelCard(requestId) {
        if (!requestId) return;
        delete ApprovalDialog._acks[requestId];
        this.forgetAutoApprove(requestId);   // the request is closed - its countdown must stop
        const sel = '.exec-approval-card[data-request-id="' + (typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(requestId) : requestId) + '"]';
        for (const card of Array.from(document.querySelectorAll(sel))) {
            card.dataset.answered = '1';
            card.dataset.decision = 'unanswered';
            card.querySelectorAll('.exec-btn').forEach(b => { b.disabled = true; });
            const mount = card.closest('.cycle-card-mount');
            const target = mount || card.closest('.message') || card;
            const statusEl = card.querySelector('.exec-approval-status');
            if (statusEl) {
                statusEl.className = 'exec-approval-status done-error';
                statusEl.textContent = '\u26A0 This request is closed - the turn ended before you answered.';
            }
            target.remove();
        }
        for (const mount of Array.from(document.querySelectorAll('.cycle-card-mount'))) {
            if (mount.dataset.requestId === requestId && !mount.querySelector('.exec-approval-card')) mount.remove();
        }
    }
};

/** request_id -> ack callback, set while a decision waits for its 'exec_approval_ack'. */
ApprovalDialog._acks = {};
