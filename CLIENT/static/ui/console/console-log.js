/*
 * console-log.js - terminal rendering for the Console panel + console dock (2026-12-17).
 *
 * Stateless helpers shared by static/ui/console-panel.js: the history API call, the
 * change signature, and the terminal HTML of the scrollback (a prompt line
 * "<directory>> command" followed by the command's raw output, verbatim - nothing added).
 * Both the rail panel body and the dock body are rendered with the same markup, so they
 * look and behave the same. Loaded BEFORE console-panel.js.
 */

(function () {
    'use strict';

    if (typeof window.COQ !== 'object') window.COQ = {};
    if (window.COQ.consoleLog === true) return; // idempotent
    window.COQ.consoleLog = true;

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    async function json(path, opts) {
        var resp = await fetch('/api/console' + path, opts);
        var body = null;
        try { body = await resp.json(); } catch (e) { /* non-json */ }
        if (!resp.ok) {
            var detail = (body && body.detail) ? body.detail : ('HTTP ' + resp.status);
            throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
        }
        return body;
    }

    // Changes whenever a rebuild / output patch of the scrollback is needed.
    function signature(entries) {
        return entries.map(function (e) {
            return e.id + ':' + (e.status || '') + ':' + String(e.output || '').length;
        }).join('|');
    }

    // Directories are shown by their LAST 7 chars only (a tiny dock prompt cannot fit
    // a full path); the full value stays in the element's title (hover).
    function shortPath(p, n) {
        var s = String(p == null ? '' : p);
        n = n || 7;
        return s.length > n ? '\u2026' + s.slice(-n) : s;
    }

    // Hover-only facts: the visible text stays exactly what the command printed.
    function statusTitle(e) {
        var parts = [];
        if (e.status === 'running') parts.push('running');
        if (e.status === 'timeout') parts.push('timed out - stopped');
        if (e.status === 'stopped') parts.push('stopped');
        if (e.exit_code !== null && e.exit_code !== undefined) parts.push('exit code ' + e.exit_code);
        return parts.join(' \u00b7 ');
    }

    function renderEntry(e) {
        var status = String(e.status || '');
        var out = e.output || '';
        return '<div class="con-entry" data-id="' + esc(e.id) + '" data-status="' + esc(status) + '"' +
                ' title="' + esc(statusTitle(e)) + '">' +
            '<div class="con-prompt"><span class="con-cwd" title="' + esc(e.working_root || '') + '">' +
                esc(shortPath(e.working_root || '')) + '&gt;</span>' +
                '<span class="con-cmd">' + esc(e.command || '') + '</span>' +
                (status === 'running'
                    ? '<button class="con-stop" onclick="ConsolePanel.stopCommand(' + esc(e.id) + ')"' +
                      ' title="Stop (Ctrl+C)">\u25a0</button>'
                    : '') +
                '</div>' +
            (out ? '<pre class="con-out">' + esc(out) + '</pre>' : '') +
            (status === 'timeout' || status === 'stopped' ? '<div class="con-int">^C</div>' : '') +
            (status === 'running' ? '<span class="con-caret"></span>' : '') +
            '</div>';
    }

    // The workspace folder is printed as the FIRST line of the scrollback, like a
    // terminal banner ("Working root : <last 7 chars>", full path on hover via title),
    // so it scrolls with the output instead of taking a row of its own.
    var ROOT_LABEL = 'Working root : ';

    function _entryNodes(body) {
        return body.querySelectorAll(':scope > .con-entry');
    }

    // True when the DOM must be rebuilt instead of patching output text in place.
    function needsRebuild(body, entries, rootText) {
        var rootEl = body.querySelector(':scope > .con-root');
        var rootNow = rootEl ? (rootEl.dataset.path || null) : null;
        if (rootNow !== (rootText || null)) return true;
        if (body.querySelector('.console-empty')) return true;
        var nodes = _entryNodes(body);
        if (nodes.length !== entries.length) return true;
        for (var i = 0; i < entries.length; i++) {
            var node = nodes[i], e = entries[i];
            if (node.dataset.id !== String(e.id)) return true;
            if (node.dataset.status !== String(e.status || '')) return true;
            if (e.output && e.output.length && !node.querySelector('pre.con-out')) return true;
        }
        return false;
    }

    function patchOutputs(body, entries) {
        var nodes = _entryNodes(body);
        for (var i = 0; i < entries.length; i++) {
            var pre = nodes[i].querySelector('pre.con-out');
            if (!pre) continue;
            var out = entries[i].output || '';
            if (pre.textContent !== out) pre.textContent = out;
        }
    }

    function renderInto(body, entries, convId, emptyText, force, rootText) {
        if (!convId) {
            body.innerHTML = '<div class="console-empty">Open a workspace to use the console.</div>';
            return;
        }
        var rootHtml = rootText
            ? '<div class="con-root" data-path="' + esc(rootText) + '" title="' + esc(rootText) + '">' +
              esc(ROOT_LABEL + shortPath(rootText)) + '</div>'
            : '';
        if (!entries.length) {
            body.innerHTML = rootHtml + '<div class="console-empty">' + esc(emptyText) + '</div>';
            return;
        }
        if (!force && !needsRebuild(body, entries, rootText)) {
            patchOutputs(body, entries);
            return;
        }
        body.innerHTML = rootHtml + entries.map(renderEntry).join('');
    }

    // Render the scrollback into every target log (panel body + dock body).
    function renderLogs(entries, convId, targets, force, rootText) {
        for (var i = 0; i < targets.length; i++) {
            var target = targets[i];
            var body = document.getElementById(target.id);
            if (!body) continue;
            // Stick to the newest line only when the user has not scrolled up.
            var stick = (body.scrollHeight - body.scrollTop - body.clientHeight) < 48;
            renderInto(body, entries, convId, target.empty, force, rootText);
            if (stick) body.scrollTop = body.scrollHeight;
        }
    }

    window.ConsoleLog = {
        esc: esc,
        json: json,
        signature: signature,
        shortPath: shortPath,
        statusTitle: statusTitle,
        renderEntry: renderEntry,
        needsRebuild: needsRebuild,
        patchOutputs: patchOutputs,
        renderInto: renderInto,
        renderLogs: renderLogs,
    };
})();
