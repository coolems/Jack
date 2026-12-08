/**
 * markdown-table.js - GFM table blocks for the chat markdown renderer.
 * (2026-11-28) Until this module an answer that contained a markdown table showed the raw
 * source in the bubble: `| Axis | ... |` and the `|---|` rule printed literally, one row per
 * <br> line, because parseMarkdown() only knew code, bold, italic, links and paragraphs.
 *
 * WHERE IT RUNS: parseMarkdown() calls mdExtractTables() at the very end - after the escaping
 * and the inline rules, right before the <p>/<br> wrapping. That order matters:
 *   - cell text is already escaped and already carries <strong>/<em>/<a>, so a cell never
 *     needs its own inline pass and the rules cannot drift apart;
 *   - code spans inside cells are still \x00N\x00 placeholders, whose content (a `|` in a
 *     snippet) therefore never reaches the row splitter, and they are restored afterwards;
 *   - the table is swapped for a \x02N\x02 sentinel that the paragraph pass leaves unwrapped,
 *     so no <p><table> nesting and no <br> inside the table.
 * The emitted HTML has no newlines: the live answer strip uses white-space: pre-wrap, where
 * source newlines between tags would show up as gaps.
 *
 * KNOWN LIMIT: rows are split on the raw `|` of the finished text, so a cell must not contain
 * an unescaped pipe inside an inline span that crosses a cell boundary (`**a | b**`). Inline
 * code is safe because it is a placeholder by then; anything else uses `\|`, as in GFM.
 */

const MD_TABLE_MARK = '\x02';
// GFM delimiter row: dash cells, optionally colon-aligned, optional outer pipes. One dash is
// enough (marked/github accept `-|-`; requiring three dropped real tables in the wild), and a
// bare `---` rule can never match because a table needs at least two header cells.
const MD_TABLE_DELIM_ROW = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

/**
 * Split one table line into trimmed cell strings. One leading and one trailing pipe are
 * dropped (they are table syntax, not cells) and `\|` is an escaped literal pipe.
 */
function mdSplitRow(line) {
    let s = String(line).trim();
    if (s.charAt(0) === '|') s = s.slice(1);
    if (s.charAt(s.length - 1) === '|' && s.charAt(s.length - 2) !== '\\') s = s.slice(0, -1);
    const cells = [];
    let cur = '';
    for (let i = 0; i < s.length; i++) {
        const ch = s.charAt(i);
        if (ch === '\\' && s.charAt(i + 1) === '|') { cur += '|'; i++; continue; }
        if (ch === '|') { cells.push(cur.trim()); cur = ''; continue; }
        cur += ch;
    }
    cells.push(cur.trim());
    return cells;
}

/**
 * Alignment of every column, or null when the line is not a delimiter row.
 * 'left' / 'center' / 'right' / '' (no colon: browser default).
 */
function mdTableAligns(line) {
    if (!MD_TABLE_DELIM_ROW.test(line)) return null;
    const aligns = [];
    for (const cell of mdSplitRow(line)) {
        if (!/^:?-+:?$/.test(cell)) return null;
        const left = cell.charAt(0) === ':';
        const right = cell.charAt(cell.length - 1) === ':';
        aligns.push(left && right ? 'center' : right ? 'right' : left ? 'left' : '');
    }
    return aligns;
}

/** One <table> for a header row, its alignments and its body rows. `cell` renders one cell's
 *  text (message.js passes the inline markdown pass, so a cell can carry bold/em/a link). */
function mdBuildTable(header, aligns, rows, cell) {
    const render = (typeof cell === 'function') ? cell : (s) => s;
    const n = header.length;
    const open = (tag, i) => '<' + tag + (aligns[i] ? ' class="md-' + aligns[i] + '"' : '') + '>';
    let html = '<div class="md-table-wrap"><table class="md-table"><thead><tr>';
    for (let i = 0; i < n; i++) html += open('th', i) + render(header[i]) + '</th>';
    html += '</tr></thead>';
    if (rows.length) {
        html += '<tbody>';
        for (const row of rows) {
            html += '<tr>';
            for (let i = 0; i < n; i++) html += open('td', i) + render(row[i] || '') + '</td>';
            html += '</tr>';
        }
        html += '</tbody>';
    }
    return html + '</table></div>';
}

/**
 * Replace every GFM table block of `text` with a \x02N\x02 sentinel.
 * Returns null when there is no table (the caller then keeps its text untouched), else
 * `{text, tables}` where tables[N] is the HTML of sentinel N.
 *
 * A block counts as a table only when a row with at least 2 cells is followed by a delimiter
 * row of the SAME width - that keeps prose such as "a | b" or a lone `---` rule out of it.
 * `cell` (optional) renders one cell's inline markdown - see mdBuildTable().
 */
function mdExtractTables(text, cell) {
    const lines = String(text).split('\n');
    const tables = [];
    const out = [];
    let i = 0;
    while (i < lines.length) {
        const headCells = (lines[i].indexOf('|') !== -1 && i + 1 < lines.length)
            ? mdSplitRow(lines[i]) : null;
        const aligns = headCells ? mdTableAligns(lines[i + 1]) : null;
        if (aligns && headCells.length >= 2 && aligns.length === headCells.length) {
            const rows = [];
            let j = i + 2;
            while (j < lines.length && lines[j].trim() !== '' && lines[j].indexOf('|') !== -1) {
                const cells = mdSplitRow(lines[j]);
                while (cells.length < headCells.length) cells.push('');
                rows.push(cells);
                j++;
            }
            // The sentinel must be a paragraph of its own: a blank line before it (unless the
            // previous line already is one) and one after. The join() below drops the outer
            // blanks, so a table at the start or end of the answer adds no stray newline -
            // the answer strip inherits white-space: pre-wrap from .cycle-ai-seg, where a
            // leading "\n\n" would show as empty lines above the table.
            if (out.length && out[out.length - 1].trim() !== '') out.push('');
            out.push(MD_TABLE_MARK + tables.length + MD_TABLE_MARK);
            out.push('');
            tables.push(mdBuildTable(headCells, aligns, rows, cell));
            i = j;
            continue;
        }
        out.push(lines[i]);
        i++;
    }
    if (!tables.length) return null;
    return { text: out.join('\n').trim(), tables };
}
