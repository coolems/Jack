/**
 * tests/js/markdown.test.js - the chat markdown renderer, checked end to end.
 *
 * Runs the REAL client files (markdown-table.js, markdown-blocks.js, markdown-code.js and
 * message.js) inside node, with a two-method DOM shim - just enough for escapeHtml()'s
 * textContent -> innerHTML round trip. No browser, no jsdom dependency.
 *
 *   node tests/js/markdown.test.js        (exit code 0 = all good)
 *
 * The cases cover every construct the renderer claims to own plus the regressions that made
 * the old renderer unsafe: HTML in the source, `javascript:` links, links nesting inside
 * links, snake_case turning italic, and a bullet list being eaten by the emphasis rule.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

// ===== minimal DOM shim =====
function escapeText(text) {
    return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

class FakeElement {
    constructor(tag) {
        this.tagName = String(tag || 'div').toUpperCase();
        this.textContent = '';
        this.style = {};
        this.dataset = {};
        this.children = [];
        this.classes = new Set();
        const classes = this.classes;
        this.classList = {
            add: (c) => classes.add(c),
            remove: (c) => classes.delete(c),
            toggle: (c) => (classes.has(c) ? (classes.delete(c), false) : (classes.add(c), true)),
            contains: (c) => classes.has(c)
        };
    }
    get innerHTML() { return escapeText(this.textContent); }
    set innerHTML(value) { this._html = value; }
    appendChild(child) { this.children.push(child); return child; }
    insertBefore() {}
    setAttribute() {}
    addEventListener() {}
    querySelectorAll() { return []; }
    querySelector() { return null; }
}

globalThis.window = globalThis;
globalThis.document = {
    createElement: (tag) => new FakeElement(tag),
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => []
};
globalThis.COOLEMS = { isStreaming: false, currentConversation: 'test' };
// app.js owns these two (document-based). The renderer only needs the same output.
globalThis.escapeHtml = (text) => escapeText(text);
globalThis.escapeAttr = (value) => escapeText(String(value == null ? '' : value)).replace(/"/g, '&quot;');

const UI = path.resolve(__dirname, '..', '..', 'CLIENT', 'static', 'ui');
for (const file of ['markdown-table.js', 'markdown-blocks.js', 'markdown-code.js', 'message.js']) {
    vm.runInThisContext(fs.readFileSync(path.join(UI, file), 'utf8'), { filename: file });
}

const md = (text, streaming) => globalThis.parseMarkdown(text, streaming);

// ===== tiny assert harness =====
let failures = 0;
let checks = 0;

function ok(name, condition, detail) {
    checks++;
    if (condition) return;
    failures++;
    console.error('FAIL  ' + name + (detail ? '\n      ' + detail : ''));
}

function has(name, html, ...needles) {
    const missing = needles.filter((n) => html.indexOf(n) === -1);
    ok(name, missing.length === 0, 'missing ' + JSON.stringify(missing) + ' in:\n      ' + html);
}

function hasNot(name, html, ...needles) {
    const present = needles.filter((n) => html.indexOf(n) !== -1);
    ok(name, present.length === 0, 'unexpected ' + JSON.stringify(present) + ' in:\n      ' + html);
}

// ===== headings =====
let html = md('## Cache layer\n\nWraps `Redis`.');
has('h2 + paragraph + inline code', html, '<h2 class="md-h md-h2">Cache layer</h2>', '<p class="md-p">Wraps <code class="md-icode">Redis</code>.</p>');
hasNot('markdown heading source is gone', html, '## Cache');

html = md('# Title **bold**');
has('h1 keeps inline emphasis', html, '<h1 class="md-h md-h1">Title <strong>bold</strong></h1>');

html = md('#### Small');
has('h4 level', html, '<h4 class="md-h md-h4">Small</h4>');

html = md('#hashtag not a heading');
hasNot('no space after # is not a heading', html, '<h1');

// ===== lists =====
html = md('- alpha\n- beta');
has('unordered list', html, '<ul class="md-ul">', '<li class="md-li">alpha</li>', '<li class="md-li">beta</li>');
hasNot('bullet source is gone', html, '- alpha');

html = md('1. one\n2. two');
has('ordered list', html, '<ol class="md-ol">', '<li class="md-li">one</li>');

html = md('3. three\n4. four');
has('ordered list keeps its start number', html, '<ol class="md-ol" start="3">');

html = md('- parent\n  - child\n  - child two\n- parent two');
has('nested list', html, '<li class="md-li">parent', '<ul class="md-ul"><li class="md-li">child</li>');
const nested = md('- a\n  - b\n- c');
ok('nested list is balanced', (nested.match(/<ul/g) || []).length === (nested.match(/<\/ul>/g) || []).length, nested);

html = md('- [ ] todo\n- [x] done');
has('task list', html, 'class="md-li md-li-task"', 'md-task-on');

html = md('* star item\n* star item two');
has('asterisk bullets render as a list', html, '<ul class="md-ul">');
hasNot('asterisk bullets are not emphasis', html, '<em>');

html = md('- **Bold** item');
has('emphasis inside a list item', html, '<li class="md-li"><strong>Bold</strong> item</li>');

// ===== quote / rule =====
html = md('> quoted **line**\n> second');
has('blockquote', html, '<blockquote class="md-quote">', '<strong>line</strong>', '<br>second');

html = md('text\n\n---\n\nmore');
has('thematic break', html, '<hr class="md-hr">');

html = md('a\n\n* * *\n\nb');
has('spaced rule', html, '<hr class="md-hr">');

// ===== inline =====
html = md('See [the docs](https://example.com/a?b=1&c=2) now.');
has('inline link', html, '<a class="chat-link" href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">the docs</a>');

html = md('[click](javascript:alert(1))');
hasNot('javascript: link is refused', html, 'href="javascript');
has('refused link keeps its source', html, '[click](javascript:alert(1))');

html = md('Go to https://example.com/x.');
has('bare url autolink', html, '<a class="chat-link" href="https://example.com/x"');
has('autolink keeps trailing punctuation out', html, '</a>.');

html = md('[https://a.example](https://a.example)');
ok('a link does not nest inside itself', (html.match(/<a /g) || []).length === 1, html);

html = md('[see `cache.py`](https://x.example/cache.py)');
has('inline code inside a link label survives', html, '<a class="chat-link" href="https://x.example/cache.py" target="_blank" rel="noopener noreferrer">see <code class="md-icode">cache.py</code></a>');
hasNot('no placeholder digits leak into a link label', html, '>3<');

html = md('[**PR #184 — "Add adapter"**](https://x.example/pull/184)');
has('a link label keeps its emphasis', html, '<a class="chat-link" href="https://x.example/pull/184" target="_blank" rel="noopener noreferrer"><strong>PR #184 — "Add adapter"</strong></a>');

html = md('then open **http://127.0.0.1:8080/** and submit');
has('bold around a bare url keeps its closing stars out of the href', html, 'href="http://127.0.0.1:8080/"', '<strong><a class="chat-link" href="http://127.0.0.1:8080/"');
hasNot('the closing stars are not part of the url', html, '8080/**"');

html = md('~~old~~ and ***both***');
has('strikethrough', html, '<del>old</del>');
has('triple emphasis', html, '<strong><em>both</em></strong>');

html = md('call `some_func()` and `a < b`');
has('inline code escapes its content', html, '<code class="md-icode">a &lt; b</code>');

html = md('the snake_case_name stays plain');
hasNot('snake_case is not italic', html, '<em>');

html = md('2 * 3 * 4');
hasNot('a lone asterisk is not emphasis', html, '<em>');

html = md('**bold\nacross lines**');
has('bold may span a soft break', html, '<strong>bold<br>across lines</strong>');

html = md('<script>alert(1)</script>');
hasNot('html in an answer stays text', html, '<script>');
has('html is escaped', html, '&lt;script&gt;');

// ===== fenced code =====
html = md('```\nplain <b>code</b>\n```');
has('untagged fence gets the chrome', html, 'class="md-code"', 'md-code-head', 'md-code-copy');
has('code is escaped', html, 'plain &lt;b&gt;code&lt;/b&gt;');

html = md('```python\nprint("hi")\n```');
has('tagged fence carries its language', html, 'data-lang="python"', '>Python</span>');

html = md('```js title="x.js"\nconst a = 1;\n```');
has('fence info with attributes reads as the tag', html, 'data-lang="js"', '>JavaScript</span>');

html = md('text\n```\nopen fence');
hasNot('a closed-only fence is not opened by default', html, 'class="md-code"');
html = md('text\n```\nopen fence', true);
has('an open fence renders while streaming', html, 'class="md-code"');

const copyRaw = md('```py\nx = "<1>"\n```');
has('raw source travels in data-raw', copyRaw, 'data-raw="x = &quot;&lt;1&gt;&quot;"');

// ===== tables =====
html = md('| A | B |\n|:--|--:|\n| **x** | [y](https://y.example) |');
has('table', html, '<table class="md-table">', '<th class="md-left">A</th>', '<td class="md-right">');
has('table cells take inline markdown', html, '<strong>x</strong>', 'href="https://y.example"');

// ===== whole document =====
html = md([
    '## Plan',
    '',
    'Text with `code`, **bold** and a [link](https://x.example).',
    '',
    '1. first',
    '2. second',
    '',
    '> note',
    '',
    '```python',
    'x = 1',
    '```'
].join('\n'));
has('mixed document renders every block',
    html, '<h2', '<p class="md-p">', '<ol class="md-ol">', '<blockquote class="md-quote">', 'data-lang="python"');

// ===== fuzz: nothing throws, nothing stays raw =====
const corpus = [
    '', '   ', '\n\n', '#', '## ', '- ', '1. ', '>', '```', '``', '|', '~~', '**', '[[x]](y)',
    '- a\n\n- b', '1) a\n2) b', '> - nested list\n> - second', 'a\r\nb', '```py\r\nx=1\r\n```'
];
for (const sample of corpus) {
    try {
        const out = md(sample);
        ok('fuzz: output is a string for ' + JSON.stringify(sample), typeof out === 'string');
    } catch (e) {
        ok('fuzz: no throw for ' + JSON.stringify(sample), false, String(e && e.stack || e));
    }
}

// ===== helpers =====
ok('mdTimeLabel ignores a missing stamp', globalThis.mdTimeLabel(0) === '');
ok('mdTimeLabel prints HH:MM today', /^\d{2}:\d{2}$/.test(globalThis.mdTimeLabel(Date.now() / 1000)));

const longBody = new FakeElement('div');
longBody.parentNode = new FakeElement('div');
globalThis.mdApplyCollapse(longBody, 5000);
ok('a long answer is clipped', longBody.classList.contains('md-clipped'));
const shortBody = new FakeElement('div');
shortBody.parentNode = new FakeElement('div');
globalThis.mdApplyCollapse(shortBody, 120);
ok('a short answer is not clipped', !shortBody.classList.contains('md-clipped'));

console.log((failures ? 'FAILED ' : 'ok ') + (checks - failures) + '/' + checks + ' checks');
if (failures) process.exit(1);
