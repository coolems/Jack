/**
 * tests/js/cycle-block-settle.test.js - a final answer that never streamed must still be shown.
 *
 * Regression (2027-01-02): a vision refusal ends the turn with a notice built by the client
 * (no streaming happened), so the turn block had no speech text and settled as an EMPTY block -
 * the user saw "you stopped" with no message. CycleBlock.settle() now paints finalText into the
 * AI strip when the block has no AI text, and leaves a streamed answer untouched.
 *
 *   node tests/js/cycle-block-settle.test.js        (exit code 0 = all good)
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const UI = path.resolve(__dirname, '..', '..', 'CLIENT', 'static', 'ui');

// ===== tiny DOM shim: only what CycleBlock.settle / CycleShell.appendStream touch =====
function makeEl(tag) {
    const el = {
        tagName: String(tag || 'div').toUpperCase(),
        children: [],
        dataset: {},
        style: {},
        textContent: '',
        innerHTML: '',
        parentNode: null,
        _classes: new Set(),
    };
    Object.defineProperty(el, 'className', {
        get() { return Array.from(el._classes).join(' '); },
        set(v) { el._classes = new Set(String(v || '').split(/\s+/).filter(Boolean)); },
    });
    el.classList = {
        add(...c) { c.forEach(x => el._classes.add(x)); },
        remove(...c) { c.forEach(x => el._classes.delete(x)); },
        contains(c) { return el._classes.has(c); },
        toggle(c, force) {
            const on = force === undefined ? !el._classes.has(c) : !!force;
            if (on) el._classes.add(c); else el._classes.delete(c);
            return on;
        },
    };
    el.appendChild = (c) => { el.children.push(c); c.parentNode = el; return c; };
    el.insertBefore = (c, ref) => {
        const i = el.children.indexOf(ref);
        if (i < 0) el.children.push(c); else el.children.splice(i, 0, c);
        c.parentNode = el;
        return c;
    };
    el.querySelector = () => null;
    el.querySelectorAll = () => [];
    el.addEventListener = () => {};
    el.remove = () => {};
    return el;
}

globalThis.window = globalThis;
globalThis.document = {
    createElement: (t) => makeEl(t),
    getElementById: () => null,
    querySelectorAll: () => [],
};

vm.runInThisContext(fs.readFileSync(path.join(UI, 'cycle-shell.js'), 'utf8'), { filename: 'cycle-shell.js' });
vm.runInThisContext(fs.readFileSync(path.join(UI, 'cycle-block.js'), 'utf8'), { filename: 'cycle-block.js' });

// ===== assert harness =====
let failures = 0;
let checks = 0;
function ok(name, cond, detail) {
    checks++;
    if (cond) return;
    failures++;
    console.error('FAIL  ' + name + (detail ? '\n      ' + detail : ''));
}

/** A block as _makeBlock() builds it, minus the innerHTML-parsed shells. */
function freshBlock(turnId) {
    return {
        convId: 'conv1', turnId: turnId, open: true, settled: false, startedAt: Date.now(),
        counts: { turns: 0, tools: 0, tools_ok: 0, consents: 0, grants: 0, steers: 0, notices: 0 },
        generated: 0, speed: 0, genLiveEst: 0, _genPaintAt: 0,
        rows: [], consents: {}, steerRows: {}, questionRows: {}, questionCards: {},
        toolNoOf: {}, toolEls: {}, imageRows: {}, aiSeg: {},
        lastCallId: '', lastEl_: null, lastTimer: null, lastToolClosed: false,
        finalText: '', turnTimer: null,
        node: makeEl('div'), timerEl: makeEl('span'), summaryEl: makeEl('span'),
        bodyEl: makeEl('div'), liveEl: makeEl('div'), lastEl: makeEl('div'),
        aiEl: makeEl('div'),
    };
}

const NOTICE = "I can't see the attached image (a.jpg).\n\nVision is not available for model 'm': " +
    'the vision projector is not enabled on the server - restart with the vision encoder.';

// 1) A turn that never streamed: settle() must paint finalText into the AI strip.
{
    const block = freshBlock('turn-vision');
    block.aiEl.dataset.visible = '0';
    block.aiEl.dataset.empty = '1';
    CycleBlock.settle(block, NOTICE, false);

    ok('strip becomes visible', block.aiEl.dataset.visible === '1', block.aiEl.dataset.visible);
    ok('strip is no longer empty', block.aiEl.dataset.empty === '0', block.aiEl.dataset.empty);
    const seg = block.aiSeg && block.aiSeg['1'];
    ok('answer segment exists (step 1)', !!seg);
    const raw = seg && seg.answerEl ? seg.answerEl.dataset.raw : '';
    ok('answer text is the final notice', raw === NOTICE, JSON.stringify(raw));
    ok('segment is marked final', !!(seg && seg.answerEl && seg.answerEl.dataset.final === '1'));
    ok('segment is shown', !!(seg && seg.wrapEl && seg.wrapEl.dataset.visible === '1'));
}

// 2) A turn that DID stream: settle() must not append the final text again.
{
    const block = freshBlock('turn-streamed');
    block.counts.turns = 1;
    CycleShell.appendStream(block, 'answer', 'streamed answer', 1, false);
    const before = block.aiSeg['1'].answerEl.dataset.raw;
    CycleBlock.settle(block, 'streamed answer', false);
    const after = block.aiSeg['1'].answerEl.dataset.raw;
    ok('streamed text is not duplicated', after === before, JSON.stringify(after));
    ok('no extra segment is created', Object.keys(block.aiSeg).length === 1,
        JSON.stringify(Object.keys(block.aiSeg)));
}

console.log((failures ? 'FAILED ' : 'ok ') + (checks - failures) + '/' + checks + ' checks');
if (failures) process.exit(1);
