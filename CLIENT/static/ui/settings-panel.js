/*
 * settings-panel.js - Settings rail panel (2026-12-16).
 *
 * Settings used to be a centered popup (#settingsModal). It is now a right-side rail,
 * sibling of Files / Training / Downloads: same collapsed rail, same #headerActions
 * relocation into the panel's tools slot, same resize handle, only one rail open at a
 * time. The inside is unchanged - the tabs and panes (06..11, 16) are still switched by
 * switchSettingsTab()/applyStoredSettingsTab() in ui-controls.js, and the setup-mode lock
 * (api-key.js) still toggles a class on the panel element.
 *
 * Loads AFTER ui-controls.js and the other rail scripts (downloads-panel.js, which itself
 * wraps toggleFilesPanel/toggleTrainingPanel) so it can wrap all three toggles for mutual
 * exclusion. It also keeps the old openSettings()/closeSettings() names alive: the app-wide
 * Escape handler (app.js) and any caller of the former popup API keep working.
 */

(function () {
    'use strict';

    if (typeof window.COQ !== 'object') window.COQ = {};
    if (window.COQ.settings === true) return; // idempotent
    window.COQ.settings = true;

    var state = { open: false };

    // ---------------------------------------------------------------------
    // Header-actions relocation (mirrors training-panel.js / downloads-panel.js)
    // ---------------------------------------------------------------------
    function _getHeaderActions() { return document.getElementById('headerActions'); }
    function _getSettingsTools() { return document.getElementById('settingsPanelTools'); }
    function _getInputSideBar() { return document.getElementById('inputSideBar'); }

    function _relocateIntoSettings() {
        var actions = _getHeaderActions();
        var tools = _getSettingsTools();
        if (!actions || !tools) return;
        actions.classList.remove('in-files-panel', 'in-training-panel', 'in-downloads-panel', 'in-console-panel');
        actions.classList.add('in-settings-panel');
        tools.appendChild(actions);
        var slot = _getInputSideBar();
        if (slot) slot.classList.add('is-empty');
    }

    function _relocateToInputArea() {
        var actions = _getHeaderActions();
        var slot = _getInputSideBar();
        if (!actions || !slot) return;
        actions.classList.remove('in-settings-panel');
        // Before #consoleMini (the console dock) - the icons stay above the console.
        slot.insertBefore(actions, document.getElementById('consoleMini'));
        slot.classList.remove('is-empty');
    }

    // Close the other rails first: each close() puts #headerActions back into the input
    // slot, so the relocation done at the end of open() is always the last one.
    function _closeOtherRails() {
        if (typeof window.TrainingPanel === 'object' && window.TrainingPanel.isOpen()) {
            try { window.TrainingPanel.close(); } catch (e) { /* ignore */ }
        }
        if (typeof window.DownloadsPanel === 'object' && window.DownloadsPanel.isOpen()) {
            try { window.DownloadsPanel.close(); } catch (e) { /* ignore */ }
        }
        if (typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen) {
            try { if (typeof window.toggleFilesPanel === 'function') window.toggleFilesPanel(); }
            catch (e) { /* ignore */ }
        }
    }

    // Same refreshers the popup ran on every open (ui-controls.js openSettings).
    function _loadSettingsData() {
        if (typeof applyStoredSettingsTab === 'function') applyStoredSettingsTab(); // last-used tab
        if (typeof loadSettings === 'function') loadSettings();
        if (typeof loadSearchEngineSettings === 'function') loadSearchEngineSettings(); // search_engines.json
        if (typeof loadRuntimeSettings === 'function') loadRuntimeSettings(); // runtime settings keys
        if (typeof loadMcpServers === 'function') loadMcpServers(); // mcp_servers.json
        if (typeof loadAddons === 'function') loadAddons(); // addons.json
    }

    // ---------------------------------------------------------------------
    // Panel object
    // ---------------------------------------------------------------------
    var SettingsPanel = {
        isOpen: function () { return state.open; },

        open: function () {
            if (state.open) return;
            _closeOtherRails();
            state.open = true;
            var panel = document.getElementById('settingsPanel');
            var btn = document.getElementById('settingsBtn');
            if (panel) panel.classList.remove('collapsed');
            if (btn) btn.classList.add('active');
            _relocateIntoSettings();
            _loadSettingsData();
        },

        close: function () {
            if (!state.open) return;
            state.open = false;
            var panel = document.getElementById('settingsPanel');
            var btn = document.getElementById('settingsBtn');
            if (panel) panel.classList.add('collapsed');
            if (btn) btn.classList.remove('active');
            _relocateToInputArea();
        },

        toggle: function () { if (state.open) SettingsPanel.close(); else SettingsPanel.open(); },
    };

    window.SettingsPanel = SettingsPanel;
    window.toggleSettingsPanel = function () { SettingsPanel.toggle(); };
    // Former popup API - still used by the Escape handler (app.js) and the close button.
    window.openSettings = function () { SettingsPanel.open(); };
    window.closeSettings = function () { SettingsPanel.close(); };

    // ---------------------------------------------------------------------
    // Mutual exclusion: opening Files / Training / Downloads closes Settings.
    // Runs BEFORE the wrapped toggle so the other rail relocates #headerActions last.
    // ---------------------------------------------------------------------
    function _wrapOtherToggle(name, isOpenFn) {
        var orig = window[name];
        if (typeof orig !== 'function') return;
        window[name] = function () {
            if (state.open && !isOpenFn()) SettingsPanel.close();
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

    // ---------------------------------------------------------------------
    // Resize handle (mirrors downloads-panel.js)
    // ---------------------------------------------------------------------
    (function initResize() {
        var MIN = 320, MAX_RATIO = 0.7;
        var panel = document.getElementById('settingsPanel');
        var handle = document.getElementById('settingsResizeHandle');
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
            panel.style.setProperty('--settings-panel-width', w + 'px');
            localStorage.setItem('settingsPanelWidth', String(w));
        });
        document.addEventListener('mouseup', function () {
            if (!resizing) return;
            resizing = false; handle.classList.remove('active');
            document.body.classList.remove('resizing-panel');
        });
        setTimeout(function () {
            var saved = localStorage.getItem('settingsPanelWidth');
            if (Number(saved) >= MIN) panel.style.setProperty('--settings-panel-width', Number(saved) + 'px');
        }, 100);
    })();

    // The panel <aside> must be a DIRECT child of <body> so it is one of the flex rails
    // next to .main (same self-heal as downloads-panel.js).
    (function _ensurePanelMounted() {
        var panel = document.getElementById('settingsPanel');
        if (panel && panel.parentNode !== document.body) document.body.appendChild(panel);
    })();
})();
