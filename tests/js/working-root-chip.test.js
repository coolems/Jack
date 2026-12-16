/**
 * tests/js/working-root-chip.test.js - the working-root chip after the page-load restore.
 *
 * Runs the REAL CLIENT/static/ui/files/working-root-chip.js in node with a three-element DOM
 * shim and a stubbed fetch. The case it pins is the startup race that left the chip on '…'
 * ("No working folder set") in the live UI:
 *
 *   1. the workspace restore calls _activateWorkingRoot() -> currentWorkingRoot is set;
 *   2. COOLEMS.currentConversation only flips AFTER the history render, so the 1 s
 *      loadWorkingRoot() timer still sees "no workspace open";
 *   3. loadWorkingRoot() must keep the folder it already has instead of clearing it.
 *
 *   node tests/js/working-root-chip.test.js        (exit code 0 = all good)
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..', '..');
const CHIP_JS = path.join(ROOT, 'CLIENT', 'static', 'ui', 'files', 'working-root-chip.js');
const WORKING_ROOT = 'C:\\Transfer\\GitHub\\Jack';

// ===== tiny DOM shim: only the working-root chip elements exist =====
const els = {};
for (const id of ['workingRootChip', 'workingRootChipLabel', 'workingRootInput']) {
    els[id] = {
        id,
        textContent: '',
        title: '',
        dataset: {},
        value: '',
        classList: { add() {}, remove() {}, contains() { return false; } },
        addEventListener() {},
        focus() {},
        select() {}
    };
}
const label = els.workingRootChipLabel;

let activeConv = '';                       // COOLEMS.currentConversation (flips late on restore)
let fetchAnswer = { success: true, working_root: WORKING_ROOT };
let fetchCalls = 0;

globalThis.window = globalThis;
globalThis.document = {
    getElementById: (id) => els[id] || null,
    addEventListener: () => {}
};
globalThis.COOLEMS = { get currentConversation() { return activeConv; } };
globalThis.currentConvId = () => activeConv;
globalThis.fetch = async () => {
    fetchCalls++;
    return { json: async () => fetchAnswer };
};
globalThis.showNotification = () => {};
globalThis.expandedFolders = new Set();
globalThis.selectedItems = new Set();
globalThis.currentTreePath = '';
globalThis.loadTree = () => {};

vm.runInThisContext(fs.readFileSync(CHIP_JS, 'utf8'), { filename: 'working-root-chip.js' });
const run = (code) => vm.runInThisContext(code);

// ===== assert harness =====
let failures = 0;
let checks = 0;
function ok(name, condition, detail) {
    checks++;
    if (condition) return;
    failures++;
    console.error('FAIL  ' + name + (detail ? '\n      ' + detail : ''));
}

(async function main() {
    // 1) Nothing known yet, no workspace open -> the placeholder is correct.
    run('currentWorkingRoot = null;');
    await run('loadWorkingRoot()');
    ok('no folder known -> placeholder', label.textContent === '\u2026', JSON.stringify(label.textContent));
    ok('no folder known -> hover hint says so', els.workingRootChip.dataset.wrTip === 'Here you can change your Workspace working_root : No working folder set', els.workingRootChip.dataset.wrTip);
    ok('no native title tooltip (would double up the yellow one)', label.title === '' && els.workingRootChip.title === '', label.title + '|' + els.workingRootChip.title);

    // 2) THE RACE: the restore already activated the workspace folder, but
    //    COOLEMS.currentConversation has not flipped yet (still ''), so the 1 s
    //    loadWorkingRoot() timer takes the "no workspace open" branch.
    activeConv = '';
    run("currentWorkingRoot = '" + WORKING_ROOT.replace(/\\/g, '\\\\') + "'; updateWorkingRootChip();");
    ok('activated folder is shown (last 20 chars)', label.textContent === '...Transfer\\GitHub\\Jack', label.textContent);

    await run('loadWorkingRoot()');
    ok('loadWorkingRoot keeps the activated folder', label.textContent === '...Transfer\\GitHub\\Jack', label.textContent);
    ok('hover hint keeps the full path', els.workingRootChip.dataset.wrTip === 'Here you can change your Workspace working_root : ' + WORKING_ROOT, els.workingRootChip.dataset.wrTip);
    ok('no unscoped request was made without a workspace', fetchCalls === 0, 'fetch calls: ' + fetchCalls);

    // 3) With a workspace open it still refreshes from the server answer.
    activeConv = 'lsfxwpe';
    run("currentWorkingRoot = 'D:\\\\somewhere\\\\else';");
    fetchAnswer = { success: true, working_root: WORKING_ROOT };
    await run('loadWorkingRoot()');
    ok('active workspace refreshes the folder', label.textContent === '...Transfer\\GitHub\\Jack', label.textContent);

    // 4) A short folder is shown whole (no '...' prefix).
    fetchAnswer = { success: true, working_root: 'C:\\Work' };
    await run('loadWorkingRoot()');
    ok('short folder is shown whole', label.textContent === 'C:\\Work', label.textContent);

    console.log((failures ? 'FAILED ' : 'ok ') + (checks - failures) + '/' + checks + ' checks');
    if (failures) process.exit(1);
})().catch((e) => {
    console.error(e && e.stack || e);
    process.exit(1);
});
