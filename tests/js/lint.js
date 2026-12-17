/**
 * tests/js/lint.js - static check for the browser bundle (CLIENT/static/ui).
 *
 *   node tests/js/lint.js        (exit code 0 = clean, 1 = findings)
 *
 * Zero dependencies on purpose: those files ship as-is (classic scripts and ES modules
 * loaded straight from index.html, no bundler and no transpile step), so a checker that
 * needs `npm install` would never actually be run. Syntax is validated by node's own
 * loader - `node --check <file>` compiles without executing and decides script-vs-module
 * itself, so both kinds of bundle file are covered by the same call. `debugger`
 * statements are reported separately because they ship a pause to the user.
 *
 * Only findings with no false positives are reported here - a noisy lint gets disabled.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const TARGETS = ['CLIENT/static/ui'];
const SKIP_DIRS = new Set(['node_modules', 'venv', '.git', '.temp', '__pycache__']);
const EXTENSIONS = ['.js', '.mjs'];

const findings = [];

function report(rel, message) {
    findings.push(rel + ': ' + message);
}

function walk(dir, files) {
    let entries;
    try {
        entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch (err) {
        report(path.relative(ROOT, dir).split(path.sep).join('/'),
            'unreadable directory: ' + (err && err.message ? err.message : String(err)));
        return;
    }
    for (const entry of entries) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
            if (!SKIP_DIRS.has(entry.name)) walk(full, files);
        } else if (EXTENSIONS.includes(path.extname(entry.name))) {
            files.push(full);
        }
    }
}

function checkSyntax(file, rel) {
    const proc = spawnSync(process.execPath, ['--check', file], { encoding: 'utf8' });
    if (proc.status === 0) return true;
    const lines = String(proc.stderr || '').replace(/\r/g, '').split('\n').filter(Boolean);
    // stderr shape: "<abs path>:<line>", blank lines, "SyntaxError: <detail>", frames, version.
    const at = lines[0] && lines[0].match(/:(\d+)$/);
    const detail = lines.find((line) => /^\w*Error:/.test(line)) || lines[lines.length - 1] || 'unknown error';
    report(rel, 'syntax error' + (at ? ' line ' + at[1] : '') + ': '
        + detail.replace(/^\w*Error:\s*/, ''));
    return false;
}

function checkDebugger(file, rel) {
    let source;
    try {
        source = fs.readFileSync(file, 'utf8');
    } catch (err) {
        report(rel, 'unreadable: ' + (err && err.message ? err.message : String(err)));
        return;
    }
    const lines = source.split('\n');
    for (let i = 0; i < lines.length; i++) {
        if (/^\s*debugger\s*;?\s*$/.test(lines[i])) {
            report(rel, 'debugger statement at line ' + (i + 1));
        }
    }
}

const files = [];
for (const target of TARGETS) {
    const dir = path.join(ROOT, target);
    if (!fs.existsSync(dir)) {
        report(target, 'missing lint target directory');
        continue;
    }
    walk(dir, files);
}

const checked = files.sort().map((full) => ({
    full,
    rel: path.relative(ROOT, full).split(path.sep).join('/'),
}));

for (const file of checked) {
    if (checkSyntax(file.full, file.rel)) checkDebugger(file.full, file.rel);
}

if (findings.length) {
    for (const finding of findings) console.error(finding);
    console.error('FAILED ' + findings.length + ' finding(s) in ' + checked.length + ' file(s)');
    process.exit(1);
}
console.log('ok ' + checked.length + ' file(s) checked');
