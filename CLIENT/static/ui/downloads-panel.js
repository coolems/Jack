/*
 * downloads-panel.js - background download manager panel (2026-12-08).
 *
 * Right-side rail (sibling of Files / Training) fed by GET /api/downloads/state, which
 * reads the download_jobs table of the CLIENT database - every card is one database row,
 * written live by the DETACHED worker process (bg_download_worker.py). Downloads keep
 * running no matter what crashes here. Only one of Files / Training / Downloads is open
 * at a time because all three relocate the shared #headerActions group.
 *
 * Loads AFTER training-panel.js so it can reuse its relocation pattern and wrap
 * window.toggleFilesPanel() / window.toggleTrainingPanel() for mutual exclusion.
 */

(function () {
    'use strict';

    if (typeof window.COQ !== 'object') window.COQ = {};
    if (typeof window.COQ.downloads === 'object') return; // idempotent
    window.COQ.downloads = true;

    var state = {
        open: false,
        jobsTimer: null,      // fast poll while the panel is open
        badgeTimer: null,     // slow always-on poll that lights the toggle icon
        lastJobs: [],
    };

    // ---------------------------------------------------------------------
    // Header-actions relocation (mirrors files/training panels)
    // ---------------------------------------------------------------------
    function _getHeaderActions() { return document.getElementById('headerActions'); }
    function _getDownloadsTools() { return document.getElementById('downloadsPanelTools'); }
    function _getInputSideBar() { return document.getElementById('inputSideBar'); }

    function _relocateIntoDownloads() {
        var actions = _getHeaderActions();
        var tools = _getDownloadsTools();
        if (!actions || !tools) return;
        actions.classList.remove('in-files-panel', 'in-training-panel', 'in-settings-panel', 'in-console-panel');
        actions.classList.add('in-downloads-panel');
        tools.appendChild(actions);
        var slot = _getInputSideBar();
        if (slot) slot.classList.add('is-empty');
    }

    function _relocateToInputArea() {
        var actions = _getHeaderActions();
        var slot = _getInputSideBar();
        if (!actions || !slot) return;
        actions.classList.remove('in-downloads-panel');
        // Before #consoleMini (the console dock) - the icons stay above the console.
        slot.insertBefore(actions, document.getElementById('consoleMini'));
        slot.classList.remove('is-empty');
    }

    // ---------------------------------------------------------------------
    // Small helpers
    // ---------------------------------------------------------------------
    function _esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function _fmtSize(bytes) {
        if (bytes == null || isNaN(bytes)) return '';
        var n = Number(bytes);
        if (n < 1024) return n + ' B';
        if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
        if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
        return (n / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
    }
    function _fmtSpeed(bps) {
        if (!bps || bps <= 0) return '';
        return _fmtSize(bps) + '/s';
    }
    function _fmtEta(sec) {
        if (sec == null || isNaN(sec) || sec < 0) return '';
        sec = Math.round(sec);
        if (sec < 60) return sec + 's';
        if (sec < 3600) return Math.floor(sec / 60) + 'm ' + (sec % 60) + 's';
        return Math.floor(sec / 3600) + 'h ' + Math.floor((sec % 3600) / 60) + 'm';
    }
    async function _json(path, opts) {
        var resp = await fetch('/api/downloads' + path, opts);
        var body = null;
        try { body = await resp.json(); } catch (e) { /* non-json */ }
        if (!resp.ok) {
            var detail = (body && body.detail) ? body.detail : ('HTTP ' + resp.status);
            throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
        }
        return body;
    }    // ---------------------------------------------------------------------
    // Rendering: one card per job
    // ---------------------------------------------------------------------
    var STATUS_LABEL = {
        queued: 'queued', running: 'downloading', done: 'done', error: 'error',
        cancelled: 'cancelled', interrupted: 'interrupted', paused: 'paused',
    };

    function _renderCard(job) {
        var id = _esc(job.id);
        var name = _esc(job.filename || '(unknown)');
        var status = String(job.status || '');
        var pct = null;
        if (job.total_bytes > 0 && job.downloaded_bytes != null) {
            pct = Math.min(100, Math.round(job.downloaded_bytes / job.total_bytes * 100));
        } else if (status === 'done') {
            pct = 100;
        }
        var barPct = pct == null ? 0 : pct;
        var sizeText = job.total_bytes
            ? _fmtSize(job.downloaded_bytes) + ' / ' + _fmtSize(job.total_bytes)
            : (_fmtSize(job.downloaded_bytes) || '');
        var metaParts = [];
        if (sizeText) metaParts.push(sizeText);
        if (pct != null) metaParts.push(pct + '%');
        if (status === 'running') {
            if (job.speed_bps > 0) metaParts.push(_fmtSpeed(job.speed_bps));
            if (job.eta_s != null) metaParts.push('ETA ' + _fmtEta(job.eta_s));
        }
        // Per-job controls. Every card gets Erase job / Erase file; the transfer buttons
        // depend on state: Pause|Resume while active, Cancel always for unfinished, Retry
        // for finished-failures, Restart on anything that already produced bytes.
        var actions = '';
        function btn(act, label, cls) {
            return '<button class="dl-btn small' + (cls ? ' ' + cls : '') + '" data-act="' + act + '" data-id="' + id + '">' + label + '</button>';
        }
        if (status === 'running' || status === 'queued') {
            actions += btn('pause', 'Pause');
            actions += btn('cancel', 'Cancel', 'danger');
        } else if (status === 'paused') {
            actions += btn('resume', 'Resume');
            actions += btn('cancel', 'Cancel', 'danger');
        } else if (status === 'error' || status === 'interrupted' || status === 'cancelled') {
            actions += btn('retry', 'Retry');
        }
        if (status !== 'queued' && (job.downloaded_bytes > 0 || status === 'done')) {
            actions += btn('restart', 'Restart');
        }
        actions += btn('eraseJob', 'Erase job');
        // Erase file only makes sense while something exists on disk (`has_file`, computed
        // by the API from the real filesystem) and never while a job is being written.
        // Erasing the file keeps the job row, so the card stays without this button.
        if (status !== 'running' && status !== 'queued' && job.has_file) {
            actions += btn('eraseFile', 'Erase file', 'danger');
        }
        // 'Open location' (lower-right corner, CSS margin-left:auto): only while the job
        // still has something on disk - has_file is computed per poll from the real disk.
        if (job.has_file) {
            actions += btn('openLocation', 'Open location', 'open-location');
        }
        // The state badge (done / downloading / queued / any other) carries the full save
        // path as its hover tooltip; the file NAME keeps the source URL as its tooltip.
        var pathTitle = job.path ? ' title="' + _esc(job.path) + '"' : '';
        var errLine = (status === 'error' && job.error)
            ? '<div class="dl-card-error">' + _esc(String(job.error).slice(0, 300)) + '</div>' : '';
        return '<div class="dl-card" data-status="' + _esc(status) + '">' +
            '<div class="dl-card-top"><span class="dl-card-name" title="' + _esc(job.url || '') + '">' + name + '</span>' +
            '<span class="dl-badge-state ' + _esc(status) + '"' + pathTitle + '>' + _esc(STATUS_LABEL[status] || status) + '</span></div>' +
            '<div class="dl-bar"><i style="width:' + barPct + '%"></i></div>' +
            '<div class="dl-card-meta">' + _esc(metaParts.join(' · ')) + '</div>' +
            errLine +
            (actions ? '<div class="dl-card-actions">' + actions + '</div>' : '') +
            '</div>';
    }

    function _renderBody() {
        var body = document.getElementById('downloadsBody');
        if (!body) return;
        if (!state.lastJobs.length) {
            body.innerHTML = '<div class="dl-empty">No downloads yet.<br>Ask Jack to download a file - every transfer lands here.</div>';
            return;
        }
        // Delegated click handler is bound once in _init; re-render only replaces cards.
        body.innerHTML = state.lastJobs.map(_renderCard).join('');
    }

    function _updateBadge(activeCount) {
        var badge = document.getElementById('downloadsBadge');
        if (!badge) return;
        if (activeCount > 0) {
            badge.hidden = false;
            badge.textContent = String(Math.min(activeCount, 99));
        } else {
            badge.hidden = true;
        }
    }

    // ---------------------------------------------------------------------
    // Polling
    // ---------------------------------------------------------------------
    async function _pollState(fast) {
        try {
            var data = await _json('/state');
            state.lastJobs = data.jobs || [];
            // data.source is 'database' when the panel was served from chat_history.db,
            // 'file' when the router degraded to the transport file - surfaced for ops only.
            state.source = data.source || '';
            _updateBadge(data.active_count || 0);
            if (fast && state.open) _renderBody();
        } catch (e) { /* keep last render; the API may be mid-restart */ }
    }

    function _startPolling() {
        _stopPolling();
        _pollState(true);
        state.jobsTimer = setInterval(function () { _pollState(true); }, 1500);
    }
    function _stopPolling() {
        if (state.jobsTimer) { clearInterval(state.jobsTimer); state.jobsTimer = null; }
    }

    async function _cancelJob(id) {
        try { await _json('/' + encodeURIComponent(id) + '/cancel', { method: 'POST' }); }
        catch (e) { console.warn('[downloads] cancel failed:', e.message); }
        _pollState(true);
    }
    async function _retryJob(id) {
        try { await _json('/' + encodeURIComponent(id) + '/retry', { method: 'POST' }); }
        catch (e) { console.warn('[downloads] retry failed:', e.message); }
        _pollState(true);
    }
    async function _pauseJob(id) {
        try { await _json('/' + encodeURIComponent(id) + '/pause', { method: 'POST' }); }
        catch (e) { console.warn('[downloads] pause failed:', e.message); }
        _pollState(true);
    }
    async function _resumeJob(id) {
        try { await _json('/' + encodeURIComponent(id) + '/resume', { method: 'POST' }); }
        catch (e) { console.warn('[downloads] resume failed:', e.message); }
        _pollState(true);
    }
    async function _restartJob(id) {
        try { await _json('/' + encodeURIComponent(id) + '/restart', { method: 'POST' }); }
        catch (e) { console.warn('[downloads] restart failed:', e.message); }
        _pollState(true);
    }
    async function _openLocation(id) {
        try { await _json('/' + encodeURIComponent(id) + '/open-location', { method: 'POST' }); }
        catch (e) { _notify('Open location failed: ' + e.message, 'error'); }
    }
    function _notify(msg, kind) {
        // message.js defines showNotification(message, type); degrade to console when absent.
        if (typeof window.showNotification === 'function') {
            try { window.showNotification(msg, kind || 'info'); } catch (e) { /* ignore */ }
        } else {
            console.warn('[downloads]', msg);
        }
    }
    // Two separate actions, deliberately:
    //  'Erase file' recycles the file (final + .part) and KEEPS the job row, so the entry
    //    stays in the list as history; the button disappears because has_file is now false.
    //  'Erase job' deletes the row from the database, so the entry leaves the list.
    // Both are optimistic on screen and always report a failure through a toast.
    function _patchJob(id, patch) {
        state.lastJobs = state.lastJobs.map(function (j) {
            if (j.id !== id) return j;
            var copy = {};
            for (var k in j) if (Object.prototype.hasOwnProperty.call(j, k)) copy[k] = j[k];
            for (var p in patch) if (Object.prototype.hasOwnProperty.call(patch, p)) copy[p] = patch[p];
            return copy;
        });
    }

    async function _eraseFile(id) {
        _patchJob(id, { has_file: false });      // button goes away at once, card stays
        _renderBody();
        try {
            await _json('/' + encodeURIComponent(id) + '?erase_file=true', { method: 'DELETE' });
        } catch (e) {
            _notify('Erase file failed: ' + e.message, 'error');
        }
        _pollState(true);                        // server truth wins either way
    }

    async function _eraseJobRow(id) {
        var prev = state.lastJobs;
        state.lastJobs = state.lastJobs.filter(function (j) { return j.id !== id; });
        _renderBody();
        try {
            await _json('/' + encodeURIComponent(id), { method: 'DELETE' });
        } catch (e) {
            state.lastJobs = prev;   // restore the card - nothing was lost
            _renderBody();
            _notify('Erase job failed: ' + e.message, 'error');
        }
        _pollState(true);
    }    // ---------------------------------------------------------------------
    // Panel object + mutual exclusion
    // ---------------------------------------------------------------------
    var DownloadsPanel = {
        isOpen: function () { return state.open; },

        open: function () {
            if (state.open) return;
            // Close the other rails first (they restore headerActions to the input slot).
            if (typeof window.TrainingPanel === 'object' && window.TrainingPanel.isOpen()) {
                try { window.TrainingPanel.close(); } catch (e) { /* ignore */ }
            }
            if (typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen) {
                try { if (typeof window.toggleFilesPanel === 'function') window.toggleFilesPanel(); }
                catch (e) { /* ignore */ }
            }
            state.open = true;
            var panel = document.getElementById('downloadsPanel');
            var btn = document.getElementById('downloadsToggleBtn');
            if (panel) panel.classList.remove('collapsed');
            if (btn) btn.classList.add('active');
            _relocateIntoDownloads();
            _renderBody();
            _startPolling();
        },

        close: function () {
            if (!state.open) return;
            state.open = false;
            var panel = document.getElementById('downloadsPanel');
            var btn = document.getElementById('downloadsToggleBtn');
            if (panel) panel.classList.add('collapsed');
            if (btn) btn.classList.remove('active');
            _relocateToInputArea();
            _stopPolling();
        },

        toggle: function () { if (state.open) DownloadsPanel.close(); else DownloadsPanel.open(); },

        clearHistory: async function () {
            try {
                await _json('/history', { method: 'DELETE' });
                _pollState(true);
            } catch (e) { console.warn('[downloads] clear history failed:', e.message); }
        },
    };

    window.DownloadsPanel = DownloadsPanel;
    window.toggleDownloadsPanel = function () { DownloadsPanel.toggle(); };

    // Mutual exclusion: opening Files or Training closes Downloads.
    var _origToggleFiles = window.toggleFilesPanel;
    if (_origToggleFiles) {
        window.toggleFilesPanel = function () {
            if (state.open && !(typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen)) DownloadsPanel.close();
            _origToggleFiles();
        };
    }
    var _origToggleTraining = window.toggleTrainingPanel;
    if (_origToggleTraining) {
        window.toggleTrainingPanel = function () {
            if (state.open) DownloadsPanel.close();
            _origToggleTraining();
        };
    }

    // ---------------------------------------------------------------------
    // Resize handle + delegated card buttons
    // ---------------------------------------------------------------------
    (function initResize() {
        var MIN = 280, MAX_RATIO = 0.7;
        var panel = document.getElementById('downloadsPanel');
        var handle = document.getElementById('downloadsResizeHandle');
        if (!panel || !handle) return;
        var resizing = false, startX = 0, startW = 0;
        handle.addEventListener('mousedown', function (e) {
            e.preventDefault(); e.stopPropagation();
            resizing = true; startX = e.clientX; startW = panel.offsetWidth;
            handle.classList.add('active');
            document.body.classList.add('resizing-panel');
        });
        document.addEventListener('mousemove', function (e) {
            if (!resizing) return;
            var w = Math.max(MIN, Math.min(startW + (startX - e.clientX), window.innerWidth * MAX_RATIO));
            panel.style.setProperty('--downloads-panel-width', w + 'px');
            localStorage.setItem('downloadsPanelWidth', String(w));
        });
        document.addEventListener('mouseup', function () {
            if (!resizing) return;
            resizing = false; handle.classList.remove('active');
            document.body.classList.remove('resizing-panel');
        });
        setTimeout(function () {
            var saved = localStorage.getItem('downloadsPanelWidth');
            if (Number(saved) >= MIN) panel.style.setProperty('--downloads-panel-width', Number(saved) + 'px');
        }, 100);
    })();

    // The panel <aside> must be a DIRECT child of <body>: the rails are flex siblings of
    // .main. If a template/include change ever nests it elsewhere (e.g. inside the settings
    // modal), the whole layout collapses when it opens - so mount it correctly here as a
    // self-heal. No-op while index.html include order is right.
    function _ensurePanelMounted() {
        var panel = document.getElementById('downloadsPanel');
        if (panel && panel.parentNode !== document.body) document.body.appendChild(panel);
    }

    function _init() {
        _ensurePanelMounted();
        var body = document.getElementById('downloadsBody');
        if (body) {
            body.addEventListener('click', function (e) {
                var btn = e.target.closest ? e.target.closest('button[data-act]') : null;
                if (!btn) return;
                var id = btn.getAttribute('data-id');
                var act = btn.getAttribute('data-act');
                if (act === 'cancel') _cancelJob(id);
                else if (act === 'retry') _retryJob(id);
                else if (act === 'pause') _pauseJob(id);
                else if (act === 'resume') _resumeJob(id);
                else if (act === 'restart') _restartJob(id);
                else if (act === 'eraseJob') _eraseJobRow(id);
                else if (act === 'eraseFile') _eraseFile(id);
                else if (act === 'openLocation') _openLocation(id);
            });
        }
        // Always-on slow badge poll: the icon lights up when a download is active
        // even with the panel closed (and after any UI restart - state is on disk).
        _pollState(false);
        state.badgeTimer = setInterval(function () { _pollState(false); }, 5000);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', _init);
    } else {
        _init();
    }
})();