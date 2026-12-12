/**
 * markdown-blocks.js - block-level markdown for the chat renderer (2026-12-08).
 *
 * WHY: parseMarkdown() (message.js) only knew fenced code, inline code, bold, italic, bare
 * URLs, GFM tables and paragraphs. Everything else printed its own source inside the bubble -
 * a heading showed "## Heading", a list showed "- item" / "1. step", a quote showed "> note"
 * and a rule showed "---" on its own line. That is ~39% of the stored answers walking around
 * as raw markdown.
 *
 * WHERE IT RUNS: message.js escapes the text first, then calls mdRenderBlocks(). This module
 * owns STRUCTURE (headings, lists, quotes, rules, paragraphs) and calls mdInline() on the
 * content of each leaf block. By that time code fences and tables are already \x00N\x00 /
 * \x02N\x02 placeholders, so their content can never be read as markdown, and a `|` table or a
 * "```" line inside a snippet cannot open a block.
 *
 * CONTRACT:
 *   - built for already-escaped text (& < > are entities; " is still a raw quote);
 *   - emitted HTML uses md-* classes ONLY (no bare element selectors), because the same output
 *     lands in the assistant bubble, the live stream and the loop-history speech rows;
 *   - nothing is trusted from the source: links and images pass a scheme whitelist and every
 *     attribute value goes through mdAttr(), which escapes the quotes the caller cannot.
 *
 * IMAGES (2026-12-14): a markdown image is THE way the AI presents a picture to the user -
 * no tool call, no side channel. An http(s) target is used as-is; a WORKSPACE-RELATIVE target
 * (the file the AI downloaded or generated, e.g. `.temp/images/car.jpg`) becomes a PENDING
 * <img> carrying data-path and NO src - message.js mdImages() mints the short-lived media
 * token and fills the src through the authenticated /api/download endpoint. Every other
 * target is dropped: a root-relative `/x.png` used to ride mdSafeUrl() straight into an <img>
 * src and hit the site's own /api/download route with no token (a 401 the user saw as a
 * broken image), and javascript:/data: stay refused as before.
 */

const MD_RE_HR = /^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$/;
const MD_RE_HEAD = /^ {0,3}(#{1,6})(?:[ \t]+(.*?)[ \t]*#*)?$/;
// The document is escaped before this module runs, so the `>` of a quote line arrives as
// `&gt;` - both spellings are accepted, nothing else changes.
const MD_RE_QUOTE = /^ {0,3}(?:&gt;|>)[ \t]?([\s\S]*)$/;
const MD_RE_ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+)([\s\S]*)$/;
const MD_RE_SENTINEL = /^\x02\d+\x02$/;
const MD_RE_HOLD = /^\x00\d+\x00$/;

/** Attribute value -> safe inside a double-quoted attribute. The source is already
 *  entity-escaped for & < >, so only quote characters still need work here. */
function mdAttr(value) {
    return String(value == null ? '' : value).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/** Only the schemes the chat actually needs. Anything else (javascript:, data:, ...) is
 *  dropped and the raw source text is kept instead of a link. */
function mdSafeUrl(raw) {
    const url = String(raw == null ? '' : raw).trim();
    if (!url) return '';
    if (/^https?:\/\//i.test(url)) return url;
    if (/^mailto:/i.test(url)) return url;
    return '';
}

/** A workspace-relative image target: no scheme, no drive letter, no leading '/', no
 *  traversal. Backslashes are normalised so a Windows-style path the model writes still
 *  resolves. An ABSOLUTE path (C:\... or /...) is refused - the download endpoint only
 *  ever serves files inside the active workspace. */
function mdWorkspaceImage(raw) {
    const url = String(raw == null ? '' : raw).trim().replace(/\\/g, '/');
    if (!url || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)) return '';
    if (url.startsWith('//') || url.startsWith('/')) return '';
    if (/^[a-zA-Z]:\//.test(url)) return '';
    if (url.split('/').some(seg => seg === '..')) return '';
    return url;
}

/**
 * The emphasis rules on their own, so a link LABEL can be rendered before it is wrapped in
 * the anchor: `[**PR #184**](url)` must keep its bold, and the label cannot be run through
 * the whole inline pass (that would nest an <a> inside an <a>).
 */
function mdEmphasis(text) {
    let s = String(text);
    s = s.replace(/~~(?=\S)([\s\S]*?\S)~~/g, '<del>$1</del>');
    s = s.replace(/\*\*\*(?=\S)([\s\S]*?\S)\*\*\*/g, '<strong><em>$1</em></strong>');
    s = s.replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/(?<![\w])__(?=\S)([\s\S]*?\S)__(?![\w])/g, '<strong>$1</strong>');
    // *italic* needs a non-space right after the opening and before the closing star; the
    // look-behind keeps a bullet-less `*` (or 2 * 3 * 4) out of it.
    s = s.replace(/(?<![\w*])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![\w*])/g, '<em>$1</em>');
    s = s.replace(/(?<![A-Za-z0-9_])_(?=[^\s_])([^_\n]*?[^\s_])_(?![A-Za-z0-9_])/g, '<em>$1</em>');
    return s;
}

/**
 * Inline markdown on ESCAPED text: ]( ) links, images, bare URLs, ~~strike~~, **bold**,
 * *italic*. Links, images and URLs are swapped for placeholders first, so the emphasis rules
 * can never reach into an href and a generated <a> can never be auto-linked twice.
 * `store` is the caller's placeholder sink (message.js passes its own, so the HTML survives
 * the rest of the pipeline); without one a local sink is used.
 */
function mdInline(text, store) {
    if (!text) return '';
    const local = [];
    const hold = (typeof store === 'function')
        ? store
        : (html) => { local.push(html); return '\x01' + (local.length - 1) + '\x01'; };
    let s = String(text);

    s = s.replace(/!\[([^\]]*)\]\(\s*([^\s)]+)(?:\s+"[^"]*")?\s*\)/g, (match, alt, src) => {
        const url = mdSafeUrl(src);
        if (url) {
            // A remote (http/https) image: the browser loads it directly, so it can fail
            // (404, hotlink block, offline). onerror degrades it to the same small file
            // tag the workspace lane uses (message.js messageImageError) instead of a
            // broken-image icon; the click handler still opens whatever loaded.
            return hold('<img class="md-img" src="' + mdAttr(url) + '" alt="' + mdAttr(alt)
                + '" loading="lazy" data-name="' + mdAttr(alt || 'image')
                + '" title="Click to open full size"'
                + ' onerror="if(window.messageImageError)messageImageError(this)">');
        }
        // A workspace file the AI wants to show: pending until mdImages() fills the src.
        const rel = mdWorkspaceImage(src);
        if (rel) {
            const name = alt || rel.split('/').pop() || 'image';
            return hold('<img class="md-img md-img-pending" data-path="' + mdAttr(rel)
                + '" alt="' + mdAttr(name) + '" data-name="' + mdAttr(name)
                + '" title="Click to open full size">');
        }
        return match;
    });

    s = s.replace(/\[([^\]]+)\]\(\s*([^\s)]+)(?:\s+"[^"]*")?\s*\)/g, (match, label, href) => {
        const url = mdSafeUrl(href);
        if (!url) return match;
        const external = /^https?:/i.test(url);
        return hold('<a class="chat-link" href="' + mdAttr(url) + '"'
            + (external ? ' target="_blank" rel="noopener noreferrer"' : '') + '>'
            + mdEmphasis(label) + '</a>');
    });

    // GFM autolink: trailing punctuation (? ! . , : * _ ~) belongs to the sentence, not to
    // the URL - without the `*`/`_` part, `**http://host/**` swallowed its own closing stars.
    s = s.replace(/(?<!["'=])(https?:\/\/[^\s<>"']+)/gi, (match, url) => {
        let clean = url, tail = '';
        const m = /[.,;:!?)\]*_~]+$/.exec(url);
        if (m) { tail = m[0]; clean = url.slice(0, tail.length * -1); }
        return hold('<a class="chat-link" href="' + mdAttr(clean)
            + '" target="_blank" rel="noopener noreferrer">' + clean + '</a>') + tail;
    });

    s = mdEmphasis(s);

    if (local.length) s = s.replace(/\x01(\d+)\x01/g, (m, i) => local[Number(i)]);
    return s;
}

/** A task-list checkbox: `- [ ] todo` / `- [x] done`. */
function mdTaskBox(text, inline) {
    const m = /^\[([ xX])\][ \t]+([\s\S]*)$/.exec(text);
    if (!m) return inline(text);
    const on = m[1] !== ' ';
    return '<span class="md-task' + (on ? ' md-task-on' : '') + '">' + (on ? '\u2713' : '')
        + '</span>' + inline(m[2]);
}

/** Does this line still belong to the list whose items start at `base` indentation? */
function mdListLineFits(line, base) {
    const m = MD_RE_ITEM.exec(line);
    if (m) return m[1].replace(/\t/g, '    ').length >= base;
    if (MD_RE_HEAD.test(line) || MD_RE_QUOTE.test(line) || MD_RE_HR.test(line)) return false;
    const indent = /^[ \t]*/.exec(line)[0].replace(/\t/g, '    ').length;
    return indent > base;
}

/** Collect the whole list starting at lines[i] (items, continuations and the blank lines of
 *  a loose list - but only when a later line still belongs to it). */
function mdCollectList(lines, i) {
    const base = MD_RE_ITEM.exec(lines[i])[1].replace(/\t/g, '    ').length;
    const out = [lines[i]];
    let j = i + 1;
    while (j < lines.length) {
        const raw = lines[j];
        if (raw.trim() === '') {
            let k = j + 1;
            while (k < lines.length && lines[k].trim() === '') k++;
            if (k < lines.length && mdListLineFits(lines[k], base)) { out.push(''); j++; continue; }
            break;
        }
        if (!mdListLineFits(raw, base)) break;
        out.push(raw);
        j++;
    }
    return { lines: out, next: j };
}

/**
 * One <ul>/<ol> tree from the collected lines. Indentation is a stack: a deeper item opens a
 * nested list inside the item above it, a shallower item closes lists until its level fits,
 * so the emitted <li> fences are always balanced (browsers otherwise re-nest them).
 */
function mdListHtml(lines, inline) {
    const stack = [];
    let html = '';
    const closeFrame = () => {
        const frame = stack.pop();
        if (frame.open) html += '</li>';
        html += '</' + frame.tag + '>';
    };
    for (const raw of lines) {
        if (raw.trim() === '') continue;
        const m = MD_RE_ITEM.exec(raw);
        if (!m) {
            if (stack.length) html += '<br>' + inline(raw.trim());
            continue;
        }
        const indent = m[1].replace(/\t/g, '    ').length;
        const ordered = /\d/.test(m[2]);
        const tag = ordered ? 'ol' : 'ul';
        while (stack.length && indent < stack[stack.length - 1].indent) closeFrame();
        const top = stack[stack.length - 1];
        if (top && indent === top.indent) {
            if (top.tag !== tag) closeFrame();
            else if (top.open) html += '</li>';
        }
        const now = stack[stack.length - 1];
        if (!now || indent > now.indent) {
            const start = ordered ? parseInt(m[2], 10) : 1;
            html += '<' + tag + ' class="md-' + tag + '"'
                + (ordered && start !== 1 ? ' start="' + start + '"' : '') + '>';
            stack.push({ indent, tag, open: false });
        }
        stack[stack.length - 1].open = true;
        const task = /^\[[ xX]\][ \t]+/.test(m[4]);
        html += '<li class="md-li' + (task ? ' md-li-task' : '') + '">' + mdTaskBox(m[4], inline);
    }
    while (stack.length) closeFrame();
    return html;
}

/** Body of one paragraph: inline rules, then a hard break for every source newline (GFM in
 *  comment fields does the same - answers are written one line per thought, and joining them
 *  would run separate statements together). */
function mdParagraph(parts, inline) {
    return '<p class="md-p">' + inline(parts.join('\n')).replace(/\n/g, '<br>') + '</p>';
}

/**
 * Block structure of an escaped markdown document.
 * `inline(text)` renders the leaf text of one block (message.js passes mdInline with its
 * placeholder sink). Code and table placeholders are emitted as their own block, never
 * wrapped in <p>.
 */
function mdBlocksFromLines(lines, inline) {
    const out = [];
    let para = [];
    const flush = () => { if (para.length) { out.push(mdParagraph(para, inline)); para = []; } };
    let i = 0;

    while (i < lines.length) {
        const line = lines[i];
        const trimmed = line.trim();

        if (trimmed === '') { flush(); i++; continue; }
        if (MD_RE_SENTINEL.test(trimmed) || MD_RE_HOLD.test(trimmed)) { flush(); out.push(trimmed); i++; continue; }

        const head = MD_RE_HEAD.exec(line);
        if (head) {
            flush();
            const level = head[1].length;
            out.push('<h' + level + ' class="md-h md-h' + level + '">' + inline(head[2] || '') + '</h' + level + '>');
            i++;
            continue;
        }
        if (MD_RE_HR.test(line)) { flush(); out.push('<hr class="md-hr">'); i++; continue; }

        if (MD_RE_QUOTE.test(line)) {
            flush();
            const inner = [];
            while (i < lines.length && MD_RE_QUOTE.test(lines[i])) {
                inner.push(MD_RE_QUOTE.exec(lines[i])[1]);
                i++;
            }
            out.push('<blockquote class="md-quote">' + mdBlocksFromLines(inner, inline) + '</blockquote>');
            continue;
        }

        if (MD_RE_ITEM.test(line)) {
            flush();
            const collected = mdCollectList(lines, i);
            out.push(mdListHtml(collected.lines, inline));
            i = collected.next;
            continue;
        }

        para.push(line);
        i++;
    }
    flush();
    return out.join('');
}

/** Entry point used by parseMarkdown(): renders one escaped document. */
function mdRenderBlocks(text, inline) {
    const render = (typeof inline === 'function') ? inline : (s) => mdInline(s);
    const body = String(text == null ? '' : text).replace(/\r\n?/g, '\n');
    if (!body.trim()) return '';
    return mdBlocksFromLines(body.split('\n'), render);
}
