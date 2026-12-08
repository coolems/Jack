/**
 * syntax/script.js - script / data / shell / diff highlighters (2026-12-08).
 *
 * WHY: the registry only knew python, java, cpp, html and text. `.js`, `.ts`, `.json`,
 * `.yaml`, `.sh`, `.bat` and `.diff` were mapped to the HTML highlighter or to plain text, so
 * the chat code blocks and the preview pane showed those files without colours - even though
 * they are the most common fence tags in the stored answers (js, json, bash, bat, diff).
 *
 * SHAPE: one scanner (SimpleHighlighter) driven by a small config, plus four thin subclasses
 * that only declare their extension list and vocabulary. Each line becomes inline-styled
 * spans through BaseHighlighter.wrapToken(), so every colour schema in schema_manager.js
 * applies unchanged and the emitted HTML matches the other highlighters (one <div> per line
 * from BaseHighlighter.highlight()).
 *
 * LIMIT: the scanner is line-based, like the rest of this folder - a block comment or a
 * template literal that spans lines restarts on the next line.
 */

class SimpleHighlighter extends BaseHighlighter {
    constructor(name, extensions, cfg) {
        super();
        this.name = name;
        this.extensions = extensions;
        const conf = Object.assign({
            keywords: [],
            lineComments: [],
            blockComment: null,
            strings: ['"', "'"],
            operators: '',
            varRegex: null,
            keyColor: 'attribute'
        }, cfg || {});
        conf.keywords = new Set(conf.keywords);
        this.cfg = conf;
    }

    highlightLine(line, schema) {
        const cfg = this.cfg;
        const src = String(line == null ? '' : line);
        const n = src.length;
        let out = '';
        let i = 0;

        while (i < n) {
            const ch = src[i];

            if (this._startsComment(src, i)) {
                out += this.wrapToken(this.escapeHtml(src.slice(i)), 'comment', schema);
                break;
            }

            if (cfg.blockComment && src.startsWith(cfg.blockComment[0], i)) {
                const close = src.indexOf(cfg.blockComment[1], i + cfg.blockComment[0].length);
                const stop = close < 0 ? n : close + cfg.blockComment[1].length;
                out += this.wrapToken(this.escapeHtml(src.slice(i, stop)), 'comment', schema);
                i = stop;
                continue;
            }

            if (cfg.strings.indexOf(ch) >= 0) {
                const stop = this._stringEnd(src, i, ch);
                let after = stop;
                while (after < n && src[after] === ' ') after++;
                const type = (src[after] === ':' && cfg.keyColor) ? cfg.keyColor : 'string';
                out += this.wrapToken(this.escapeHtml(src.slice(i, stop)), type, schema);
                i = stop;
                continue;
            }

            if (cfg.varRegex) {
                cfg.varRegex.lastIndex = i;
                const m = cfg.varRegex.exec(src);
                if (m && m.index === i) {
                    out += this.wrapToken(this.escapeHtml(m[0]), 'annotation', schema);
                    i += m[0].length;
                    continue;
                }
            }

            if (ch >= '0' && ch <= '9') {
                let j = i + 1;
                while (j < n && /[0-9a-fA-FxX._]/.test(src[j])) j++;
                out += this.wrapToken(this.escapeHtml(src.slice(i, j)), 'number', schema);
                i = j;
                continue;
            }

            if (/[A-Za-z_$]/.test(ch)) {
                let j = i + 1;
                while (j < n && /[A-Za-z0-9_$]/.test(src[j])) j++;
                const word = src.slice(i, j);
                out += this.wrapToken(this.escapeHtml(word), this._wordType(src, word, j), schema);
                i = j;
                continue;
            }

            if (cfg.operators.indexOf(ch) >= 0) {
                out += this.wrapToken(this.escapeHtml(ch), 'operator', schema);
                i++;
                continue;
            }

            out += this.escapeHtml(ch);
            i++;
        }
        return out;
    }

    /** keyword, or a call/path, or a type-looking Capitalized name, or a plain variable. */
    _wordType(src, word, end) {
        if (this.cfg.keywords.has(word)) return 'keyword';
        let j = end;
        while (j < src.length && src[j] === ' ') j++;
        if (src[j] === '(') return 'function';
        if (/^[A-Z]/.test(word)) return 'class';
        return 'variable';
    }

    _startsComment(src, i) {
        for (const marker of this.cfg.lineComments) {
            if (src.startsWith(marker, i)) return true;
        }
        return false;
    }

    /** Index just past the closing quote (or the end of the line when it never closes). */
    _stringEnd(src, start, quote) {
        let i = start + 1;
        while (i < src.length) {
            const ch = src[i];
            if (ch === '\\') { i += 2; continue; }
            i++;
            if (ch === quote) break;
        }
        return Math.min(i, src.length);
    }
}

/** JavaScript / TypeScript / JSON (JSON keys read as attributes). */
class ScriptHighlighter extends SimpleHighlighter {
    constructor() {
        super('script', ['js', 'mjs', 'cjs', 'jsx', 'ts', 'tsx', 'typescript', 'json', 'jsonc', 'json5'], {
            keywords: [
                'function', 'const', 'let', 'var', 'if', 'else', 'for', 'while', 'do', 'return',
                'class', 'extends', 'super', 'this', 'new', 'delete', 'typeof', 'instanceof',
                'in', 'of', 'switch', 'case', 'break', 'continue', 'try', 'catch', 'finally',
                'throw', 'import', 'export', 'default', 'async', 'await', 'static', 'get', 'set',
                'yield', 'from', 'as', 'null', 'undefined', 'true', 'false', 'void', 'interface',
                'type', 'enum', 'implements', 'public', 'private', 'protected', 'readonly',
                'declare', 'namespace', 'abstract', 'satisfies'
            ],
            lineComments: ['//'],
            blockComment: ['/*', '*/'],
            strings: ['"', "'", '`'],
            operators: '+-*/%=<>!&|^~?:'
        });
    }
}

/** sh / bash / zsh / cmd / bat / PowerShell. */
class ShellHighlighter extends SimpleHighlighter {
    constructor() {
        super('shell', ['sh', 'bash', 'zsh', 'fish', 'bat', 'cmd', 'batch', 'ps1', 'powershell'], {
            keywords: [
                'if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'until', 'do', 'done',
                'case', 'esac', 'function', 'return', 'export', 'local', 'readonly', 'source',
                'alias', 'unset', 'shift', 'trap', 'set', 'echo', 'printf', 'cd', 'rm', 'cp',
                'mv', 'mkdir', 'rmdir', 'cat', 'grep', 'sed', 'awk', 'curl', 'wget', 'sudo',
                'apt', 'pip', 'npm', 'node', 'git', 'chmod', 'chown', 'exit', 'break',
                'continue', 'pause', 'rem', 'setlocal', 'endlocal', 'goto', 'call', 'start',
                'del', 'copy', 'move', 'type', 'cls', 'pushd', 'popd', 'where', 'findstr'
            ],
            lineComments: ['#', '::', 'REM ', 'rem '],
            strings: ['"', "'"],
            varRegex: /\$[A-Za-z_][A-Za-z0-9_]*|\$\{[^}]*\}|\$[0-9@*#?$!-]|%[A-Za-z_][A-Za-z0-9_]*%|%%?[0-9]/g,
            operators: '+-*/%=<>!&|^~?:@'
        });
    }
}

/** yaml / toml / ini - key: value documents. */
class DataHighlighter extends SimpleHighlighter {
    constructor() {
        super('data', ['yaml', 'yml', 'toml', 'ini', 'conf', 'cfg', 'env', 'properties'], {
            keywords: ['true', 'false', 'null', 'yes', 'no', 'on', 'off'],
            lineComments: ['#', ';'],
            strings: ['"', "'"]
        });
    }
}

/** Unified diff / patch: the prefix of each line IS the token. */
class DiffHighlighter extends SimpleHighlighter {
    constructor() {
        super('diff', ['diff', 'patch'], {});
    }

    highlightLine(line, schema) {
        const src = String(line == null ? '' : line);
        const text = this.escapeHtml(src);
        if (/^(diff |index |--- |\+\+\+ )/.test(src)) return this.wrapToken(text, 'comment', schema);
        if (/^@@/.test(src)) return this.wrapToken(text, 'type', schema);
        if (/^\+/.test(src)) return this.wrapToken(text, 'string', schema);
        if (/^-/.test(src)) return this.wrapToken(text, 'keyword', schema);
        return this.wrapToken(text, 'text', schema);
    }
}

/** CSS - the HTML highlighter already ships a CSS tokenizer (highlightCSS) but never reaches
 *  it, because its line dispatcher always answers 'html'. This subclass is that tokenizer on
 *  its own, so .css/.scss fences and stylesheet files stop rendering as markup. */
class CssHighlighter extends HtmlHighlighter {
    constructor() {
        super();
        this.name = 'css';
        this.extensions = ['css', 'scss', 'sass', 'less'];
    }

    highlightLine(line, schema) {
        return this.highlightCSS(String(line == null ? '' : line), schema);
    }
}

if (typeof window !== 'undefined') {
    window.SimpleHighlighter = SimpleHighlighter;
    window.ScriptHighlighter = ScriptHighlighter;
    window.ShellHighlighter = ShellHighlighter;
    window.DataHighlighter = DataHighlighter;
    window.DiffHighlighter = DiffHighlighter;
    window.CssHighlighter = CssHighlighter;
}
