/**
 * chat-display.js - reading preferences for the chat body (2026-12-08).
 *
 * WHAT IT OWNS: three client-side choices in Settings > Runtime > Chat Display -
 *   * text size     -> --md-text    (css/13-markdown.css typesets every answer with it)
 *   * reading width -> --chat-measure (how many characters a line may run)
 *   * code theme    -> SchemaManager (the same five palettes the file preview uses)
 *
 * WHY localStorage: these are per-browser reading habits, not runtime behaviour of the
 * backend - nothing about a turn depends on them, so they do not belong in settings.json.
 * SchemaManager already persists its own palette under `coolems_syntax_schema`, so the code
 * theme is written there through the same API the preview pane uses.
 *
 * APPLIED ON LOAD: the file runs as a classic script before the first message is painted, so
 * a stored preference never flashes the default size first.
 */

const CHAT_DISPLAY_KEY = 'coolems_chat_display';
// (2026-12-09 user request) measure default is 0 = full width: a stored profile is only ever
// written when the user picks something in Settings, so a fresh browser must open on the full
// pane width the chat always had, not on the 82ch column of the 2026-12-08 pass.
const CHAT_DISPLAY_DEFAULT = { text: 15, measure: 0 };

/** Stored preferences, falling back to the defaults for anything missing or malformed. */
function chatDisplayPrefs() {
    let stored = {};
    try { stored = JSON.parse(localStorage.getItem(CHAT_DISPLAY_KEY) || '{}') || {}; } catch (e) { stored = {}; }
    const text = Number(stored.text);
    const measure = Number(stored.measure);
    return {
        text: [14, 15, 16, 17].indexOf(text) >= 0 ? text : CHAT_DISPLAY_DEFAULT.text,
        measure: [0, 72, 82, 96].indexOf(measure) >= 0 ? measure : CHAT_DISPLAY_DEFAULT.measure
    };
}

/** Push the preferences onto :root. measure 0 = full width (the cap becomes 100%). */
function chatDisplayApply(prefs) {
    const root = document.documentElement;
    if (!root) return;
    root.style.setProperty('--md-text', prefs.text + 'px');
    root.style.setProperty('--chat-measure', prefs.measure ? prefs.measure + 'ch' : '100%');
}

/** Fill the three selects of the settings group (called when the Runtime tab is loaded). */
function chatDisplayFill() {
    const prefs = chatDisplayPrefs();
    const size = document.getElementById('chatTextSize');
    const measure = document.getElementById('chatMeasure');
    const theme = document.getElementById('chatCodeTheme');
    if (size) size.value = String(prefs.text);
    if (measure) measure.value = String(prefs.measure);
    // window.SchemaManager holds the INSTANCE; the bare name is the class (syntax/schema_manager.js
    // declares `class SchemaManager` at script top level, which shadows the global property).
    const schemas = window.SchemaManager;
    if (theme && schemas && typeof schemas.getSchemaInfo === 'function') {
        theme.innerHTML = schemas.getSchemaInfo()
            .map((s) => '<option value="' + s.id + '">' + s.name + '</option>').join('');
        theme.value = schemas.currentSchema;
    }
}

/** Read the controls, apply them and remember them. */
function chatDisplaySave() {
    const size = document.getElementById('chatTextSize');
    const measure = document.getElementById('chatMeasure');
    const theme = document.getElementById('chatCodeTheme');
    const prefs = {
        text: size ? Number(size.value) : CHAT_DISPLAY_DEFAULT.text,
        measure: measure ? Number(measure.value) : CHAT_DISPLAY_DEFAULT.measure
    };
    chatDisplayApply(prefs);
    try { localStorage.setItem(CHAT_DISPLAY_KEY, JSON.stringify(prefs)); } catch (e) { /* private mode */ }
    const schemas = window.SchemaManager;
    if (theme && schemas && theme.value !== schemas.currentSchema) {
        // setSchema() persists the palette AND notifies the listener registered below, which
        // recolours the code blocks already on screen.
        schemas.setSchema(theme.value);
    }
}

/** Back to the defaults (text size, measure and the theme the settings default to). */
function chatDisplayReset() {
    chatDisplayApply(CHAT_DISPLAY_DEFAULT);
    try { localStorage.removeItem(CHAT_DISPLAY_KEY); } catch (e) { /* private mode */ }
    const schemas = window.SchemaManager;
    if (schemas && typeof schemas.setSchema === 'function') schemas.setSchema('monokai');
    chatDisplayFill();
}

// A palette change must be visible in the conversation straight away: re-highlight every code
// block from its own data-raw. Registered lazily, because SchemaManager may not exist yet when
// this file is parsed (the syntax scripts load after the chat ones).
function chatDisplayBindTheme() {
    const schemas = window.SchemaManager;
    if (!schemas || typeof schemas.addListener !== 'function') return;
    schemas.addListener(function () {
        if (typeof mdCodeRecolor === 'function') mdCodeRecolor(document);
    });
}

chatDisplayApply(chatDisplayPrefs());
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', chatDisplayBindTheme);
else chatDisplayBindTheme();
