/*
 * console-panel.js - Console dock (default view) + full console rail panel (2026-12-17).
 *
 * The console shows ONLY the shell commands the user runs from its prompt (workspace-scoped:
 * GET /api/console/history returns the rows of the ACTIVE workspace, plus `cwd` = the
 * console's current directory). POST /api/console/run starts a command in that directory,
 * which starts as the workspace folder but follows the user's `cd` anywhere on disk; its
 * output streams into the row. The terminal rendering lives in console/console-log.js.
 *
 * Two views of the same history:
 *   - #consoleMini (in #inputSideBar, under the icons, default view): the console dock.
 *   - #consoleBody (in #consolePanel, the right-side rail opened by the Console icon): the
 *     whole panel is the console. While it is open #headerActions is relocated into the
 *     panel's top tools slot (same place it has in the Files/Training/Downloads/Settings
 *     rails), so the icon row stays at the top of every rail.
 * The Console icon is active by default (dock view); when another rail is open
 * #headerActions is relocated into that rail and CSS drops the accent there.
 */

(function () {
    'use strict';

    if (typeof window.COQ !== 'object') window.COQ = {};
    if (window.COQ.console === true) return; // idempotent
    window.COQ.console = true;

    var state = {
        open: false,
        entries: [],
        convId: '',
        cwd: '',           // console directory right now (from the history response)
        sig: '',
        fastTimer: null,   // 500 ms poll while the panel is open
        slowTimer: null,   // 2.5 s poll that keeps the dock console fresh
    };

    // Every place the same terminal history is rendered (panel body + dock body).
    var LOG_TARGETS = [
        { id: 'consoleBody', empty: 'No commands yet - type one below and press Enter.' },
        { id: 'consoleMiniBody', empty: 'No commands yet - type one below and press Enter.' },
    ];

    // ---------------------------------------------------------------------
    // Small helpers
    // ---------------------------------------------------------------------
    function _activeConvId() {
        if (typeof currentConvId === 'function') {
            try {
                var id = currentConvId();
                if (id) return String(id);
            } catch (e) { /* ignore */ }
        }
        return (typeof COOLEMS !== 'undefined' && COOLEMS.currentConversation)
            ? String(COOLEMS.currentConversation) : '';
    }

    function _notify(msg, kind) {
        if (typeof window.showNotification === 'function') {
            try { window.showNotification(msg, kind || 'info'); } catch (e) { /* ignore */ }
        } else {
            console.warn('[console]', msg);
        }
    }

    function _updateBadge() {
        var badge = document.getElementById('consoleBadge');
        if (!badge) return;
        var running = 0;
        for (var i = 0; i < state.entries.length; i++) {
            if (state.entries[i].status === 'running') running++;
        }
        if (running > 0) {
            badge.hidden = false;
            badge.textContent = String(Math.min(running, 99));
        } else {
            badge.hidden = true;
        }
    }

    function _renderPromptCwd() {
        // The directory the next command will run in (the last `cd` the user typed).
        var ids = ['consolePromptCwd', 'consoleMiniCwd'];
        for (var i = 0; i < ids.length; i++) {
            var el = document.getElementById(ids[i]);
            if (!el) continue;
            el.textContent = ConsoleLog.shortPath(state.cwd || '');
            el.title = state.cwd || '';
        }
    }

    function _workingRootText() {
        // Workspace folder shown as the first line of the console scrollback.
        try {
            if (typeof currentWorkingRoot !== 'undefined' && currentWorkingRoot) {
                return String(currentWorkingRoot);
            }
        } catch (e) { /* ignore */ }
        return '';
    }

    function _renderAll(force) {
        var root = _workingRootText();
        var sig = ConsoleLog.signature(state.entries) + '#' + state.cwd + '#' + root;
        if (!force && sig === state.sig) return;
        state.sig = sig;
        ConsoleLog.renderLogs(state.entries, state.convId, LOG_TARGETS, force, root);
        _updateBadge();
        _renderPromptCwd();
    }

    // ---------------------------------------------------------------------
    // History polling (workspace-scoped)
    // ---------------------------------------------------------------------
    async function _fetchHistory() {
        var conv = _activeConvId();
        if (!conv) {
            if (state.convId || state.entries.length || state.cwd) {
                state.convId = '';
                state.entries = [];
                state.cwd = '';
                state.sig = '';
                _renderAll(true);
            }
            return;
        }
        if (conv !== state.convId) {
            // Workspace switched: drop the old workspace's rows before loading the new ones.
            state.convId = conv;
            state.entries = [];
            state.cwd = '';
            state.sig = '';
            _renderAll(true);
        }
        try {
            var data = await ConsoleLog.json('/history?limit=200&conversation_id=' + encodeURIComponent(conv));
            if (conv !== _activeConvId()) return; // switched while the request was in flight
            state.entries = data.entries || [];
            state.cwd = data.cwd || '';
            _renderAll(false);
        } catch (e) {
            /* keep the last render - the API may be mid-restart */
        }
    }

    function _startFast() {
        _stopFast();
        _fetchHistory();
        state.fastTimer = setInterval(_fetchHistory, 500);
    }

    function _stopFast() {
        if (state.fastTimer) { clearInterval(state.fastTimer); state.fastTimer = null; }
    }

    function _startSlow() {
        if (state.slowTimer) return;
        state.slowTimer = setInterval(function () {
            if (!state.open) _fetchHistory();
        }, 2500);
    }

    // ---------------------------------------------------------------------
    // Dock / panel layout switches
    // ---------------------------------------------------------------------
    function _getInputSideBar() { return document.getElementById('inputSideBar'); }

    // Header-actions relocation (mirrors training-panel.js / downloads-panel.js): while
    // the console rail is open the shared icon row sits at the very top of this panel.
    function _relocateIntoConsole() {
        var actions = document.getElementById('headerActions');
        var tools = document.getElementById('consolePanelTools');
        if (!actions || !tools) return;
        actions.classList.remove('in-files-panel', 'in-training-panel', 'in-downloads-panel', 'in-settings-panel');
        actions.classList.add('in-console-panel');
        tools.appendChild(actions);
        var slot = _getInputSideBar();
        if (slot) slot.classList.add('is-empty');
    }

    function _relocateToInputArea() {
        var actions = document.getElementById('headerActions');
        var slot = _getInputSideBar();
        if (!actions || !slot) return;
        actions.classList.remove('in-console-panel');
        // Before #consoleMini (the console dock) - the icons stay above the console.
        slot.insertBefore(actions, document.getElementById('consoleMini'));
        slot.classList.remove('is-empty');
    }

    function _setDockMode(docked) {
        // docked = default view: the slot is the console frame (css/16-console-panel.css).
        var slot = _getInputSideBar();
        if (slot) slot.classList.toggle('console-docked', !!docked);
        document.body.classList.toggle('console-panel-open', !docked);
    }

    function _closeOtherRails() {
        if (typeof window.TrainingPanel === 'object' && window.TrainingPanel.isOpen()) {
            try { window.TrainingPanel.close(); } catch (e) { /* ignore */ }
        }
        if (typeof window.DownloadsPanel === 'object' && window.DownloadsPanel.isOpen()) {
            try { window.DownloadsPanel.close(); } catch (e) { /* ignore */ }
        }
        if (typeof window.SettingsPanel === 'object' && window.SettingsPanel.isOpen()) {
            try { window.SettingsPanel.close(); } catch (e) { /* ignore */ }
        }
        if (typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen) {
            try { if (typeof window.toggleFilesPanel === 'function') window.toggleFilesPanel(); }
            catch (e) { /* ignore */ }
        }
    }

    // ---------------------------------------------------------------------
    // Panel object
    // ---------------------------------------------------------------------
    var ConsolePanel = {
        isOpen: function () { return state.open; },

        open: function () {
            if (state.open) return;
            _closeOtherRails();
            state.open = true;
            var panel = document.getElementById('consolePanel');
            if (panel) panel.classList.remove('collapsed');
            // The console icon stays active: the console is the view being shown.
            _setDockMode(false);
            _relocateIntoConsole();
            _renderAll(true);
            _startFast();
            var input = document.getElementById('consoleCommandInput');
            if (input) setTimeout(function () { input.focus(); }, 60);
        },

        close: function () {
            if (!state.open) return;
            state.open = false;
            var panel = document.getElementById('consolePanel');
            if (panel) panel.classList.add('collapsed');
            _setDockMode(true);
            _relocateToInputArea();
            _stopFast();
            _renderAll(true);
            _fetchHistory();
        },

        toggle: function () { if (state.open) ConsolePanel.close(); else ConsolePanel.open(); },

        refresh: function () { _fetchHistory(); },

        clearHistory: async function () {
            var conv = _activeConvId();
            if (!conv) return;
            try {
                await ConsoleLog.json('/history?conversation_id=' + encodeURIComponent(conv), { method: 'DELETE' });
            } catch (e) {
                _notify('Clear console failed: ' + e.message, 'error');
            }
            _fetchHistory();
        },

        runCommand: async function (inputId) {
            // Both prompt lines (panel + dock) run on Enter only - there is no Run button.
            var input = document.getElementById(inputId || 'consoleCommandInput');
            if (!input) return;
            var command = String(input.value || '').trim();
            if (!command) return;
            var conv = _activeConvId();
            if (!conv) { _notify('Open a workspace first', 'error'); return; }
            try {
                await ConsoleLog.json('/run', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ conversation_id: conv, command: command }),
                });
                input.value = '';
                await _fetchHistory();
            } catch (e) {
                _notify('Console error: ' + e.message, 'error');
            } finally {
                input.focus();
            }
        },

        stopCommand: async function (id) {
            var conv = _activeConvId();
            if (!conv) return;
            try {
                await ConsoleLog.json('/stop', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ conversation_id: conv, id: id }),
                });
            } catch (e) {
                _notify('Stop failed: ' + e.message, 'error');
            }
            _fetchHistory();
        },
    };

    window.ConsolePanel = ConsolePanel;
    window.toggleConsolePanel = function () { ConsolePanel.toggle(); };

    // Mutual exclusion: opening Files / Training / Downloads / Settings closes Console.
    function _wrapOtherToggle(name, isOpenFn) {
        var orig = window[name];
        if (typeof orig !== 'function') return;
        window[name] = function () {
            if (state.open && !isOpenFn()) ConsolePanel.close();
            return orig.apply(this, arguments);
        };
    }
    _wrapOtherToggle('toggleFilesPanel', function () {
        return !!(typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen);
    });
    _wrapOtherToggle('toggleTrainingPanel', function () {
        return !!(window.TrainingPanel && window.TrainingPanel.isOpen());
    });
    _wrapOtherToggle('toggleDownloadsPanel', function () {
        return !!(window.DownloadsPanel && window.DownloadsPanel.isOpen());
    });
    _wrapOtherToggle('toggleSettingsPanel', function () {
        return !!(window.SettingsPanel && window.SettingsPanel.isOpen());
    });
    // openSettings() opens the settings rail directly (not through its toggle), so wrap
    // it too: the panel that relocates #headerActions last must be the settings rail.
    (function () {
        var orig = window.openSettings;
        if (typeof orig !== 'function') return;
        window.openSettings = function () {
            if (state.open) ConsolePanel.close();
            return orig.apply(this, arguments);
        };
    })();

    // ---------------------------------------------------------------------
    // Resize handle (mirrors downloads-panel.js)
    // ---------------------------------------------------------------------
    (function initResize() {
        var MIN = 280, MAX_RATIO = 0.7;
        var panel = document.getElementById('consolePanel');
        var handle = document.getElementById('consoleResizeHandle');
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
            panel.style.setProperty('--console-panel-width', w + 'px');
            localStorage.setItem('consolePanelWidth', String(w));
        });
        document.addEventListener('mouseup', function () {
            if (!resizing) return;
            resizing = false; handle.classList.remove('active');
            document.body.classList.remove('resizing-panel');
        });
        setTimeout(function () {
            var saved = localStorage.getItem('consolePanelWidth');
            if (Number(saved) >= MIN) panel.style.setProperty('--console-panel-width', Number(saved) + 'px');
        }, 100);
    })();

    // The panel <aside> must be a DIRECT child of <body> (rails are flex siblings of .main).
    function _ensurePanelMounted() {
        var panel = document.getElementById('consolePanel');
        if (panel && panel.parentNode !== document.body) document.body.appendChild(panel);
    }

    function _hasSelection() {
        try { return String(window.getSelection() || '') !== ''; } catch (e) { return false; }
    }

    function _init() {
        _ensurePanelMounted();
        _setDockMode(!state.open);
        // A click anywhere on the dock console opens the full panel - unless the user is
        // selecting text or clicking the dock's own prompt line (that one is for typing).
        var mini = document.getElementById('consoleMini');
        if (mini) {
            mini.addEventListener('click', function (e) {
                if (e.target.closest && e.target.closest('.console-prompt')) return;
                if (e.target.closest && e.target.closest('.con-stop')) return;
                if (!_hasSelection()) ConsolePanel.open();
            });
        }
        // In the open panel the console body behaves like a terminal: a click puts the
        // caret in the prompt line (text selection is kept intact).
        var body = document.getElementById('consoleBody');
        if (body) {
            body.addEventListener('click', function () {
                if (_hasSelection()) return;
                var input = document.getElementById('consoleCommandInput');
                if (input) input.focus();
            });
        }
        _fetchHistory();
        _startSlow();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', _init);
    } else {
        _init();
    }
})();
