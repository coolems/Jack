/**
 * markdown-code.js - fenced code blocks for the chat renderer (2026-12-08).
 *
 * WHY: parseMarkdown() rendered every fence as a bare <pre><code> - no language label, no
 * colours, no way to copy one block, and the background came from a global `pre` rule
 * (#1e1e1e) that ignored the theme. The app already ships five colour schemas and a syntax
 * registry for the file preview; this module is the bridge between them and the chat.
 *
 * WHAT IT EMITS (placeholder-restored into the message HTML):
 *   <div class="md-code" data-lang="python" data-raw="...">
 *     <div class="md-code-head"><span class="md-code-lang">Python</span><button ...>Copy</button></div>
 *     <pre class="md-code-pre"><code>...</code></pre>
 *   </div>
 *
 * HIGHLIGHT RULES:
 *   - a block is highlighted only once it is SETTLED (never per live repaint, which runs
 *     every 120 ms on the whole growing answer);
 *   - the result is cached per (tag, source) so scrolling/reloading a long answer costs
 *     nothing, and the cache is bounded so a long session cannot grow it forever;
 *   - an unknown tag keeps the same chrome and falls back to the plain escaped source.
 */

const MD_CODE_SPEC = {
    py: { label: 'Python', file: 'x.py' },
    python: { label: 'Python', file: 'x.py' },
    python3: { label: 'Python', file: 'x.py' },
    py3: { label: 'Python', file: 'x.py' },
    js: { label: 'JavaScript', file: 'x.js' },
    javascript: { label: 'JavaScript', file: 'x.js' },
    mjs: { label: 'JavaScript', file: 'x.js' },
    cjs: { label: 'JavaScript', file: 'x.js' },
    jsx: { label: 'JavaScript', file: 'x.js' },
    ts: { label: 'TypeScript', file: 'x.ts' },
    typescript: { label: 'TypeScript', file: 'x.ts' },
    tsx: { label: 'TypeScript', file: 'x.ts' },
    json: { label: 'JSON', file: 'x.json' },
    jsonc: { label: 'JSON', file: 'x.json' },
    html: { label: 'HTML', file: 'x.html' },
    htm: { label: 'HTML', file: 'x.html' },
    xml: { label: 'XML', file: 'x.html' },
    svg: { label: 'SVG', file: 'x.html' },
    css: { label: 'CSS', file: 'x.css' },
    scss: { label: 'SCSS', file: 'x.css' },
    less: { label: 'LESS', file: 'x.css' },
    bash: { label: 'Bash', file: 'x.sh' },
    sh: { label: 'Shell', file: 'x.sh' },
    shell: { label: 'Shell', file: 'x.sh' },
    zsh: { label: 'Shell', file: 'x.sh' },
    console: { label: 'Console', file: 'x.sh' },
    ps1: { label: 'PowerShell', file: 'x.ps1' },
    powershell: { label: 'PowerShell', file: 'x.ps1' },
    bat: { label: 'Batch', file: 'x.bat' },
    cmd: { label: 'Batch', file: 'x.bat' },
    batch: { label: 'Batch', file: 'x.bat' },
    c: { label: 'C', file: 'x.c' },
    h: { label: 'C', file: 'x.h' },
    cpp: { label: 'C++', file: 'x.cpp' },
    'c++': { label: 'C++', file: 'x.cpp' },
    cc: { label: 'C++', file: 'x.cpp' },
    hpp: { label: 'C++', file: 'x.hpp' },
    cs: { label: 'C#', file: 'x.cs' },
    java: { label: 'Java', file: 'x.java' },
    kt: { label: 'Kotlin', file: 'x.kt' },
    go: { label: 'Go', file: 'x.go' },
    rs: { label: 'Rust', file: 'x.rs' },
    php: { label: 'PHP', file: 'x.php' },
    rb: { label: 'Ruby', file: 'x.rb' },
    sql: { label: 'SQL', file: 'x.sql' },
    yaml: { label: 'YAML', file: 'x.yaml' },
    yml: { label: 'YAML', file: 'x.yaml' },
    toml: { label: 'TOML', file: 'x.toml' },
    ini: { label: 'INI', file: 'x.ini' },
    diff: { label: 'Diff', file: 'x.diff' },
    patch: { label: 'Diff', file: 'x.diff' },
    md: { label: 'Markdown', file: 'x.md' },
    markdown: { label: 'Markdown', file: 'x.md' },
    text: { label: 'Text', file: 'x.txt' },
    txt: { label: 'Text', file: 'x.txt' },
    plaintext: { label: 'Text', file: 'x.txt' },
    gitignore: { label: 'Git Ignore', file: 'x.gitignore' },
    dockerfile: { label: 'Dockerfile', file: 'x.dockerfile' },
    makefile: { label: 'Makefile', file: 'x.makefile' }
};

const MD_CODE_CACHE_MAX = 120;
const MD_CODE_CACHE_BYTES = 20000;
const mdCodeCache = new Map();

/** Full HTML-escape + quote-escape, for values that arrive UNESCAPED (fence info, raw code). */
function mdCodeAttr(value) {
    return String(value == null ? '' : value)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/** Plain text of a code block -> HTML (entities only, quotes are legal inside <code>). */
function mdCodeEscape(code) {
    return String(code == null ? '' : code)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/** "```python title=x" / "```{js}" / "``` .PY " -> 'python' / 'js' / 'py'. */
function mdCodeTag(info) {
    const raw = String(info == null ? '' : info).trim();
    if (!raw) return '';
    const first = raw.replace(/[{}."']/g, ' ').trim().split(/[\s,=]+/)[0];
    return String(first || '').toLowerCase();
}

/** Highlighted HTML + the schema background, or null when no highlighter knows the tag. */
function mdCodeHighlight(source, tag) {
    if (typeof window === 'undefined') return null;
    const registry = window.SyntaxRegistry;
    const schemas = window.SchemaManager;
    if (!registry || typeof registry.highlight !== 'function' || !schemas) return null;
    const spec = MD_CODE_SPEC[tag];
    if (!spec) return null;
    const cacheable = source.length <= MD_CODE_CACHE_BYTES;
    const key = tag + '\u0000' + source;
    if (cacheable && mdCodeCache.has(key)) return mdCodeCache.get(key);
    const schema = (typeof schemas.getCurrentSchema === 'function') ? schemas.getCurrentSchema() : null;
    if (!schema) return null;
    let html = '';
    try { html = registry.highlight(source, spec.file, schema); } catch (e) { return null; }
    if (!html) return null;
    const result = { html, bg: schema.background || '' };
    if (cacheable) {
        if (mdCodeCache.size >= MD_CODE_CACHE_MAX) mdCodeCache.delete(mdCodeCache.keys().next().value);
        mdCodeCache.set(key, result);
    }
    return result;
}

/**
 * One fenced block. `info` is the raw fence tag (`python`, `js title=a`, `` for untagged),
 * `streaming` marks the fence that is still open while an answer is being delivered - it
 * keeps the plain source so a half-written block is not re-tokenized on every repaint.
 */
function mdCodeHtml(code, info, streaming) {
    const source = String(code == null ? '' : code).replace(/\n$/, '');
    const tag = mdCodeTag(info);
    const spec = MD_CODE_SPEC[tag];
    const label = spec ? spec.label : (tag ? tag.toUpperCase() : '');
    const highlighted = streaming ? null : mdCodeHighlight(source, tag);
    const body = highlighted ? highlighted.html : mdCodeEscape(source);
    const style = highlighted && highlighted.bg ? ' style="--md-code-bg:' + mdCodeAttr(highlighted.bg) + '"' : '';
    return '<div class="md-code"' + (tag ? ' data-lang="' + mdCodeAttr(tag) + '"' : '') + style
        + ' data-raw="' + mdCodeAttr(source) + '">'
        + '<div class="md-code-head">'
        + '<span class="md-code-lang">' + mdCodeAttr(label) + '</span>'
        + '<button type="button" class="md-code-copy" onclick="mdCopyCode(this)" title="Copy this block">Copy</button>'
        + '</div>'
        + '<pre class="md-code-pre"><code>' + body + '</code></pre>'
        + '</div>';
}

/** Drop the highlight cache - the colour schema changed, so every cached string is stale. */
function mdCodeClearCache() {
    mdCodeCache.clear();
}

/**
 * Re-highlight every code block already on screen from its own data-raw (2026-12-08).
 * Called when the user switches the code palette in Settings > Runtime: existing answers must
 * change colour without reloading the workspace.
 */
function mdCodeRecolor(root) {
    if (typeof document === 'undefined') return;
    mdCodeClearCache();
    const scope = root || document;
    for (const wrap of Array.from(scope.querySelectorAll('.md-code'))) {
        const raw = wrap.getAttribute('data-raw') || '';
        const hit = mdCodeHighlight(raw, wrap.getAttribute('data-lang') || '');
        if (!hit) continue;
        const code = wrap.querySelector('.md-code-pre code');
        if (code) code.innerHTML = hit.html;
        if (hit.bg) wrap.style.setProperty('--md-code-bg', hit.bg);
    }
}

/** Copy chip of one code block: the source travels in data-raw, so rendered spans and the
 *  "Copied" state can never change what reaches the clipboard. */
function mdCopyCode(btn) {
    const wrap = btn && btn.closest ? btn.closest('.md-code') : null;
    const raw = wrap ? (wrap.dataset.raw || '') : '';
    if (!raw || typeof copyTextToClipboard !== 'function') return;
    const done = () => {
        btn.textContent = 'Copied';
        btn.classList.add('copied');
        setTimeout(() => { btn.textContent = 'Copy'; btn.classList.remove('copied'); }, 1600);
    };
    copyTextToClipboard(raw).then(done).catch(() => {});
}
