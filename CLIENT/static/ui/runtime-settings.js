/**
 * runtime-settings.js - Settings > Runtime tab.
 *
 * First setting: PYTHON DIALOG BEHAVIOR for the python_exec approval dialog.
 *   manual (default) -> the dialog waits until the user decides (no timeout).
 *   auto             -> after N seconds it approves itself and runs; N = 0 approves the
 *                       request instantly and the dialog is never shown.
 *
 * Second setting: IMAGE GENERATOR for generate_image().
 *   Model line: auto (default) -> classify by probed GPU VRAM (high / mid / low);
 *               high | mid | low -> pin that model line (falls back to the auto tier if
 *               the card can't afford it).
 *   Default resolution: image_gen_width x image_gen_height pixels (defaults 600x400) -
 *   used whenever no explicit size is requested; read LIVE by generate_image() on every
 *   call. The worker snaps values down to multiples of 32 and clamps them to the tier's
 *   max_pixels budget, so oversized values degrade gracefully instead of breaking.
 *
 * Third setting: QUESTION DIALOG COLOR for the ask_user_question card.
 *   A palette of ready-made tints plus a free colour picker; saved as
 *   'question_dialog_color' (#rrggbb) and applied live as the CSS variables
 *   --question-accent / --question-accent-soft, so the pick recolours the question cards
 *   already on screen without any restart.
 *
 * Interface Refresh button: reloads the page from the client files on disk
 * (window.location.reload) so edited HTML / CSS / JS is picked up without restarting
 * the desktop app.
 *
 * Values live in settings.json via GET/POST /api/settings (keys: python_exec_auto_approve,
 * python_exec_auto_approve_seconds, image_gen_tier, image_gen_width, image_gen_height,
 * question_dialog_color) and are read LIVE by websocket.js / generate_image() on every
 * use - so a save applies immediately without any restart.
 */

// Live view of the saved values; websocket.js reads this when rendering an approval card.
// (2026-10-05 first-run fix) The defaults below are only a PLACEHOLDER for the first moments
// after page load - refreshRuntimeSettingsFromApi() replaces them with the real settings.json
// values, and websocket.js awaits that sync (ensureRuntimeSettingsLoaded) BEFORE deciding
// whether to start an auto-approve countdown. Before this fix COOLEMS.runtimeSettings stayed
// 'manual' until the user opened Settings > Runtime, so on a fresh page load the FIRST
// python_exec dialog showed "no time limit" even when settings.json said "auto after 5s".
// approvals[kind] (2026-07-18 unified consent dialog): per-kind auto-approve settings,
// fully detached per category - each kind has its own mode+seconds.
// (2026-11-07) 'desktop' added: the Computer Use gate (tools/computer_use/*) asks for
// permission to READ or DRIVE an application on this machine. Manual by default - the
// safest kind, since it moves the user's real pointer/keyboard.
// 'question' is deliberately NOT in this list: ask_user_question is not a permission
// gate, and an auto-answered question would invent an answer the user never gave. The
// backend pins it to manual (config.CONSENT_NEVER_AUTO_KINDS), so there is no row for it
// here and no key is ever posted for it.
const CONSENT_KINDS = ['python', 'url', 'file', 'network', 'subprocess', 'import', 'desktop'];

// --- Question dialog colour ---------------------------------------------------------
// The tint of the ask_user_question card. settings.json key 'question_dialog_color';
// applied live as --question-accent (+ a derived soft tint), so a pick recolours every
// card already on screen. Mirrors config.QUESTION_DIALOG_COLOR_DEFAULT.
const QUESTION_COLOR_DEFAULT = '#22c55e';
// Ready-made tints shown as a palette in Settings > Runtime. Greens first (the default
// family), then the other card colours so a user can match a card to their own taste.
const QUESTION_COLOR_PALETTE = [
    '#22c55e', '#16a34a', '#2ecc71', '#4ade80', '#0d9488', '#3b82f6',
    '#f59e0b', '#ef4444', '#a855f7', '#eab308', '#64748b', '#e6edf3'
];
const QUESTION_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

/** '#rrggbb' (lowercased) when *value* is a hex colour, else the default. */
function _coerceQuestionDialogColor(value) {
    const raw = String(value || '').trim();
    return QUESTION_COLOR_RE.test(raw) ? raw.toLowerCase() : QUESTION_COLOR_DEFAULT;
}

/** Paint every question card with *hex*: the accent plus a soft tint for rings/fills. */
function applyQuestionDialogColor(hex) {
    const color = _coerceQuestionDialogColor(hex);
    const root = document.documentElement;
    if (!root) return color;
    root.style.setProperty('--question-accent', color);
    const r = parseInt(color.slice(1, 3), 16), g = parseInt(color.slice(3, 5), 16), b = parseInt(color.slice(5, 7), 16);
    root.style.setProperty('--question-accent-soft', 'rgba(' + r + ', ' + g + ', ' + b + ', 0.28)');
    return color;
}

/** Fill the palette swatches once; the active one follows the current colour. */
function renderQuestionColorPalette(activeColor) {
    const row = document.getElementById('questionColorPalette');
    if (!row) return;
    row.innerHTML = '';
    QUESTION_COLOR_PALETTE.forEach(function (hex) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'color-swatch' + (hex.toLowerCase() === _coerceQuestionDialogColor(activeColor) ? ' active' : '');
        btn.style.background = hex;
        btn.dataset.color = hex;
        btn.title = hex;
        btn.addEventListener('click', function () {
            const picker = document.getElementById('questionDialogColor');
            if (picker) picker.value = hex;
            void saveRuntimeSettings();
        });
        row.appendChild(btn);
    });
    _markQuestionColorSwatch(activeColor);
}

/** Highlight the palette swatch matching *hex* (none is active for a custom picker value). */
function _markQuestionColorSwatch(hex) {
    const row = document.getElementById('questionColorPalette');
    if (!row) return;
    const color = _coerceQuestionDialogColor(hex);
    row.querySelectorAll('.color-swatch').forEach(function (btn) {
        btn.classList.toggle('active', String(btn.dataset.color).toLowerCase() === color);
    });
}

/** Reset the question-card tint to the built-in green and save it. */
async function resetQuestionDialogColor() {
    const picker = document.getElementById('questionDialogColor');
    if (picker) picker.value = QUESTION_COLOR_DEFAULT;
    await saveRuntimeSettings();
}

COOLEMS.runtimeSettings = { mode: 'manual', seconds: 5, imageGenTier: 'auto', imageGenWidth: 600, imageGenHeight: 400, questionDialogColor: QUESTION_COLOR_DEFAULT, approvals: { python: { mode: 'manual', seconds: 5 }, url: { mode: 'manual', seconds: 5 }, file: { mode: 'manual', seconds: 5 }, network: { mode: 'manual', seconds: 5 }, subprocess: { mode: 'manual', seconds: 5 }, import: { mode: 'manual', seconds: 5 }, desktop: { mode: 'manual', seconds: 5 } } };
COOLEMS._runtimeSettingsLoaded = false;   // true once a /api/settings sync succeeded this page session
let _runtimeRefreshInFlight = null;       // in-flight promise guard (no duplicate concurrent fetches)

/**
 * Sync COOLEMS.runtimeSettings from GET /api/settings and, when the Runtime tab is open,
 * fill its controls. Returns true on a successful backend read, false otherwise - on
 * failure the LAST KNOWN GOOD values are kept (never reset to defaults mid-session).
 */
async function refreshRuntimeSettingsFromApi() {
    let data = null;
    try {
        const r = await fetch('/api/settings');
        if (!r.ok) { _ensureDefaultRadioSelection(); return false; }
        data = await r.json();
    } catch (e) {
        console.error('[RUNTIME SETTINGS] Failed to load:', e);
        _ensureDefaultRadioSelection(); // (2026-11-23) never leave every radio unselected
        return false;
    }

    // python_exec dialog behavior (manual | auto + delay in seconds).
    const mode = (data && data.python_exec_auto_approve === 'auto') ? 'auto' : 'manual';
    let seconds = 5;
    if (data && Number.isFinite(parseInt(data.python_exec_auto_approve_seconds, 10))) {
        seconds = parseInt(data.python_exec_auto_approve_seconds, 10);
    }

    // (2026-07-18 unified consent dialog) per-kind auto-approve pairs - fully detached.
    const approvals = {};
    CONSENT_KINDS.forEach(function (kind) {  // (2026-10-24) subprocess; (2026-11-07) desktop
        let m = 'manual';
        let s = 5;
        if (kind === 'python') {   // historical key names
            m = mode;
            s = seconds;
        } else {
            const mk = kind + '_consent_auto_approve';
            const sk = kind + '_consent_auto_approve_seconds';
            if (data && data[mk] === 'auto') m = 'auto';
            if (data && Number.isFinite(parseInt(data[sk], 10))) s = parseInt(data[sk], 10);
        }
        approvals[kind] = { mode: m, seconds: Math.min(3600, Math.max(0, s)) };
    });

    // Image Generator values (tier + default resolution).
    const tier = (data && ['auto', 'high', 'mid', 'low'].indexOf(data.image_gen_tier) !== -1)
        ? data.image_gen_tier : 'auto';
    let imgWidth = _coerceImageGenSize(data && data.image_gen_width, 600);
    let imgHeight = _coerceImageGenSize(data && data.image_gen_height, 400);

    // Question-card tint: paint it as soon as it is known - the card may already be on
    // screen, and a fresh page must show the saved colour before anyone opens Settings.
    const questionColor = _coerceQuestionDialogColor(data && data.question_dialog_color);
    applyQuestionDialogColor(questionColor);

    COOLEMS.runtimeSettings = { mode: mode, seconds: seconds, imageGenTier: tier, imageGenWidth: imgWidth, imageGenHeight: imgHeight, questionDialogColor: questionColor, approvals: approvals };
    COOLEMS._runtimeSettingsLoaded = true;

    // Fill the Runtime tab controls when they are in the DOM (openSettings path).
    const manualRadio = document.getElementById('pyExecManual');
    const autoRadio = document.getElementById('pyExecAuto');
    if (manualRadio && autoRadio) {
        manualRadio.checked = (mode === 'manual');
        autoRadio.checked = (mode === 'auto');

        const secInput = document.getElementById('pyExecAutoSeconds');
        if (secInput) secInput.value = String(seconds);

        // (2026-07-18) fill the per-kind consent rows (url / file / network / subprocess / desktop).
        CONSENT_KINDS.filter(function (kind) { return kind !== 'python'; }).forEach(function (kind) {
            const a = approvals[kind];
            const manualEl = document.getElementById(kind + 'ConsentManual');
            const autoEl = document.getElementById(kind + 'ConsentAuto');
            if (manualEl && autoEl) {
                manualEl.checked = (a.mode === 'manual');
                autoEl.checked = (a.mode === 'auto');
                const secInput = document.getElementById(kind + 'ConsentSeconds');
                if (secInput) secInput.value = String(a.seconds);
                toggleConsentSecondsGroup(kind, a.mode === 'auto');
            }
        });

        setImageGenTierRadio(tier);

        const widthInput = document.getElementById('imgGenWidth');
        const heightInput = document.getElementById('imgGenHeight');
        if (widthInput) widthInput.value = String(imgWidth);
        if (heightInput) heightInput.value = String(imgHeight);

        // Question tint: picker + hex readout + palette highlight.
        const colorInput = document.getElementById('questionDialogColor');
        if (colorInput) colorInput.value = questionColor;
        const hexOut = document.getElementById('questionDialogColorHex');
        if (hexOut) hexOut.textContent = questionColor;
        renderQuestionColorPalette(questionColor);

        toggleRuntimeSecondsGroup(mode === 'auto');
    }

    return true;
}

/**
 * (2026-10-05 first-run fix) Await ONE successful /api/settings sync before the caller reads
 * COOLEMS.runtimeSettings. websocket.js calls this right before rendering a python_exec
 * approval card, so the SAVED auto-approve setting is honored even on the very first dialog
 * of a fresh page load - without the user ever opening Settings > Runtime. Concurrent
 * callers share one in-flight fetch; after success it resolves immediately (no re-fetch).
 */
function ensureRuntimeSettingsLoaded() {
    if (COOLEMS._runtimeSettingsLoaded) return Promise.resolve(true);
    if (!_runtimeRefreshInFlight) {
        _runtimeRefreshInFlight = refreshRuntimeSettingsFromApi().finally(() => {
            _runtimeRefreshInFlight = null;   // cleared on settle -> a failed sync is retried next time
        });
    }
    return _runtimeRefreshInFlight;
}

// (2026-11-23) Guarantee a consistent default selection in the Runtime tab: if NO radio of a
// group is checked (e.g. a failed /api/settings sync before any fill), check the FIRST option
// of that group - so the UI never shows an all-unselected row. Groups with a valid saved
// selection are left untouched (refreshRuntimeSettingsFromApi fills those from settings.json).
function _ensureDefaultRadioSelection() {
    const groups = [
        ['pyExecManual', 'pyExecAuto'],
        ['urlConsentManual', 'urlConsentAuto'],
        ['fileConsentManual', 'fileConsentAuto'],
        ['networkConsentManual', 'networkConsentAuto'],
        ['subprocessConsentManual', 'subprocessConsentAuto'],
        ['importConsentManual', 'importConsentAuto'],
        ['desktopConsentManual', 'desktopConsentAuto'],
        ['imgTierAuto', 'imgTierHigh', 'imgTierMid', 'imgTierLow']
    ];
    groups.forEach(function (ids) {
        const els = ids.map(function (id) { return document.getElementById(id); }).filter(Boolean);
        if (!els.length) return;
        if (!els.some(function (el) { return el.checked; })) els[0].checked = true;
    });
}

/** Fill the Runtime tab UI from a /api/settings response (called on every openSettings). */
async function loadRuntimeSettings() {
    await refreshRuntimeSettingsFromApi(); // openSettings path: always take the freshest values from the backend
    // (2026-12-08) the Chat Display group (text size / reading width / code theme) is stored in
    // localStorage, not in settings.json, so it fills itself from the client-side preference.
    if (typeof chatDisplayFill === 'function') chatDisplayFill();
}

/**
 * (2026-12-16) Reload the interface from the client files on disk (Settings > Runtime >
 * Interface Refresh). The desktop shell is a WebView2 window on https://coolems.local with
 * no browser reload keys: the page HTML and /static/* are read fresh on every request
 * (cache-control: no-cache), so a plain page reload picks up edited HTML / CSS / JS
 * without restarting the app. The button is disabled first so a double click cannot queue
 * a second reload.
 */
function refreshClientUI() {
    const btn = document.getElementById('uiRefreshBtn');
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Refreshing...';
    }
    window.location.reload();
}

// (2026-10-03) Check the ONE image-tier radio matching *tier* and uncheck the rest, so the
// UI can never show two tiers selected at once. Returns nothing; safe if pane not in DOM.
function setImageGenTierRadio(tier) {
    ['imgTierAuto', 'imgTierHigh', 'imgTierMid', 'imgTierLow'].forEach(function (id) {
        const el = document.getElementById(id);
        if (el) el.checked = (el.value === tier);
    });
}

// (2026-10-03) Coerce a default-resolution value to an int in 32..4096, else *fallback*.
function _coerceImageGenSize(value, fallback) {
    const v = parseInt(value, 10);
    if (!Number.isFinite(v)) return fallback;
    return Math.min(4096, Math.max(32, v));
}

function toggleRuntimeSecondsGroup(show) {
    const group = document.getElementById('pyExecAutoSecondsGroup');
    if (group) group.style.display = show ? 'flex' : 'none';
}

// (2026-07-18 unified consent dialog) per-kind rows: show/hide the seconds input for one kind.
function toggleConsentSecondsGroup(kind, show) {
    const group = document.getElementById(kind + 'ConsentSecondsGroup');
    if (group) group.style.display = show ? 'flex' : 'none';
}

// Read every per-kind consent setting from the Runtime tab controls (python uses its
// historical radio/seconds ids). Returns approvals[kind] = {mode, seconds}.
function readApprovalsFromControls() {
    const out = {};
    // python: legacy control names.
    const pyAuto = document.getElementById('pyExecAuto');
    const pySec = document.getElementById('pyExecAutoSeconds');
    let pyMode = (pyAuto && pyAuto.checked) ? 'auto' : 'manual';
    let pySeconds = pySec ? parseInt(pySec.value, 10) : NaN;
    if (!Number.isFinite(pySeconds)) pySeconds = 5;
    out.python = { mode: pyMode, seconds: Math.min(3600, Math.max(0, pySeconds)) };
    CONSENT_KINDS.filter(function (kind) { return kind !== 'python'; }).forEach(function (kind) {  // desktop row added 2026-11-07
        const autoEl = document.getElementById(kind + 'ConsentAuto');
        const secInput = document.getElementById(kind + 'ConsentSeconds');
        let s = secInput ? parseInt(secInput.value, 10) : NaN;
        if (!Number.isFinite(s)) s = 5;
        out[kind] = { mode: (autoEl && autoEl.checked) ? 'auto' : 'manual', seconds: Math.min(3600, Math.max(0, s)) };
    });
    return out;
}

/** Save the current Runtime tab selection to settings.json. Called on any radio/seconds change. */
async function saveRuntimeSettings() {
    const manualRadio = document.getElementById('pyExecManual');
    const autoRadio = document.getElementById('pyExecAuto');
    if (!manualRadio || !autoRadio) return;

    const mode = (autoRadio.checked) ? 'auto' : 'manual';
    toggleRuntimeSecondsGroup(mode === 'auto');

    // (2026-10-03) Read the selected image-gen tier radio ('auto' when none is checked).
    let imageGenTier = 'auto';
    ['imgTierAuto', 'imgTierHigh', 'imgTierMid', 'imgTierLow'].forEach(function (id) {
        const el = document.getElementById(id);
        if (el && el.checked) imageGenTier = el.value;
    });

    // Clamp the seconds value to 0..3600 before sending (0 = instant auto-allow, no dialog).
    const secInput = document.getElementById('pyExecAutoSeconds');
    let seconds = secInput ? parseInt(secInput.value, 10) : NaN;
    if (!Number.isFinite(seconds)) seconds = 5;
    seconds = Math.min(3600, Math.max(0, seconds));
    if (secInput && String(seconds) !== secInput.value.trim()) secInput.value = String(seconds);

    // (2026-07-18 unified consent dialog) per-kind pairs for all 4 kinds (read from controls).
    const approvalsNow = readApprovalsFromControls();

    // (2026-11-24 fix) show/hide EACH kind's seconds input when its radio changes -
    // previously only the python group was toggled, so selecting "Auto-approve after"
    // on URL / File Access / Network never revealed their seconds field.
    CONSENT_KINDS.filter(function (kind) { return kind !== 'python'; }).forEach(function (kind) {  // desktop row added 2026-11-07
        toggleConsentSecondsGroup(kind, approvalsNow[kind].mode === 'auto');
    });

    // (2026-10-03) Read the default resolution inputs, clamped to 32..4096 px.
    let imgWidth = _coerceImageGenSize(document.getElementById('imgGenWidth') && document.getElementById('imgGenWidth').value, 600);
    let imgHeight = _coerceImageGenSize(document.getElementById('imgGenHeight') && document.getElementById('imgGenHeight').value, 400);
    const widthInput = document.getElementById('imgGenWidth');
    const heightInput = document.getElementById('imgGenHeight');
    if (widthInput) widthInput.value = String(imgWidth);
    if (heightInput) heightInput.value = String(imgHeight);

    // Question tint: read the picker/palette value, apply it live BEFORE the save so the
    // cards on screen change instantly, and never post a malformed hex. With no picker in
    // the DOM, the LAST KNOWN GOOD colour is re-posted - a save must never reset a saved
    // tint to the default.
    const colorInput = document.getElementById('questionDialogColor');
    const questionColor = applyQuestionDialogColor(
        colorInput ? colorInput.value : (COOLEMS.runtimeSettings.questionDialogColor || QUESTION_COLOR_DEFAULT));
    if (colorInput && colorInput.value.toLowerCase() !== questionColor) colorInput.value = questionColor;
    const hexOut = document.getElementById('questionDialogColorHex');
    if (hexOut) hexOut.textContent = questionColor;
    _markQuestionColorSwatch(questionColor);

    try {
        const response = await fetch('/api/settings', {
            method: 'POST',
            // No manual auth headers needed: the global fetch override in api-key.js
            // injects X-API-Key / X-User-Email for every /api/ request automatically.
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(Object.assign({
                python_exec_auto_approve: mode,
                python_exec_auto_approve_seconds: seconds,
                image_gen_tier: imageGenTier,
                image_gen_width: imgWidth,
                image_gen_height: imgHeight,
                question_dialog_color: questionColor
            }, {
                    url_consent_auto_approve: approvalsNow.url.mode,
                    url_consent_auto_approve_seconds: approvalsNow.url.seconds,
                    file_consent_auto_approve: approvalsNow.file.mode,
                    file_consent_auto_approve_seconds: approvalsNow.file.seconds,
                    network_consent_auto_approve: approvalsNow.network.mode,
                    network_consent_auto_approve_seconds: approvalsNow.network.seconds,
                    // (2026-11-23) subprocess (External Program) consent was read from the controls
                    // but never sent - its selection was silently dropped on every save.
                    subprocess_consent_auto_approve: approvalsNow.subprocess.mode,
                    subprocess_consent_auto_approve_seconds: approvalsNow.subprocess.seconds,
                    // (2026-12-09) import (Restricted import) consent - same detached pair.
                    import_consent_auto_approve: approvalsNow.import.mode,
                    import_consent_auto_approve_seconds: approvalsNow.import.seconds,
                    // (2026-11-07) desktop (Computer Use) consent - same detached pair.
                    desktop_consent_auto_approve: approvalsNow.desktop.mode,
                    desktop_consent_auto_approve_seconds: approvalsNow.desktop.seconds
            }))
        });

        // Silent by design: the Runtime tab shows no save feedback in the UI.
        if (response.ok) {
            COOLEMS.runtimeSettings = { mode: mode, seconds: seconds, imageGenTier: imageGenTier, imageGenWidth: imgWidth, imageGenHeight: imgHeight, questionDialogColor: questionColor, approvals: readApprovalsFromControls() };
        } else {
            const errData = await response.json().catch(() => ({}));
            console.error('[RUNTIME SETTINGS] Save rejected:', errData.detail || 'Unknown error');
            // The backend refused the value: repaint with the last known good colour so the
            // cards on screen never keep a tint settings.json did not accept.
            applyQuestionDialogColor(COOLEMS.runtimeSettings.questionDialogColor || QUESTION_COLOR_DEFAULT);
            _markQuestionColorSwatch(COOLEMS.runtimeSettings.questionDialogColor || QUESTION_COLOR_DEFAULT);
        }
    } catch (e) {
        console.error('[RUNTIME SETTINGS] Failed to save:', e);
        applyQuestionDialogColor(COOLEMS.runtimeSettings.questionDialogColor || QUESTION_COLOR_DEFAULT);
    }
}

// Paint the question cards at page load, before anyone opens Settings: the default green
// first (so a card rendered in the first seconds is never amber), then the saved colour
// from the one /api/settings sync.
document.addEventListener('DOMContentLoaded', function () {
    applyQuestionDialogColor(COOLEMS.runtimeSettings.questionDialogColor || QUESTION_COLOR_DEFAULT);
    renderQuestionColorPalette(COOLEMS.runtimeSettings.questionDialogColor || QUESTION_COLOR_DEFAULT);
    void ensureRuntimeSettingsLoaded().catch(() => { /* keep the default tint */ });
});
