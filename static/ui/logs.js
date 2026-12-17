/* Logs tab - live ring-buffer stream with filters + log files + log mode. */
(function () {
  'use strict';
  const U = window.ServerUI;
  const MAX_LINES = 3000;
  const FILE_EVERY_MS = 2000;   // log-file tail refresh while the Logs tab is open
  const LEVELS = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };

  let sinceSeq = 0;
  let records = [];
  let paused = false;
  let timer = null;
  let fileTimer = null;
  let fileBusy = false;      // a file-tail request is in flight
  let fileHidden = false;    // Clear blanked the file view: stay blank until Load
  let loadedName = null;     // log file the user explicitly loaded (null = nothing loaded yet)

  function levelRank(lv) { return LEVELS[String(lv || '').toUpperCase()] || 0; }

  function visible(r) {
    const min = U.val('logs-level');
    if (min && levelRank(r.level) < levelRank(min)) return false;
    const text = U.val('logs-search').toLowerCase();
    if (text && !(String(r.msg || '') + ' ' + String(r.logger || '')).toLowerCase().includes(text)) return false;
    const lg = U.val('logs-logger').toLowerCase();
    if (lg && !String(r.logger || '').toLowerCase().includes(lg)) return false;
    return true;
  }

  function lineHtml(r) {
    const lv = String(r.level || 'INFO');
    return '<div class="log-line"><span class="ts">' + U.esc(r.ts || '') + '</span> ' +
      '<span class="lv-' + U.esc(lv) + '">' + U.esc(lv) + '</span> ' +
      '<span class="lg">' + U.esc(r.logger || '') + '</span> ' +
      U.esc(r.msg || '') + '</div>';
  }

  function renderAll() {
    const list = document.getElementById('logs-list');
    const rows = records.filter(visible);
    list.innerHTML = rows.map(lineHtml).join('');
    document.getElementById('logs-count').textContent =
      rows.length + ' shown / ' + records.length + ' in buffer';
    if (U.checked('logs-follow')) list.scrollTop = list.scrollHeight;
  }

  function appendRecords(newRecs) {
    if (paused) return;
    newRecs.forEach(function (r) { records.push(r); });
    if (records.length > MAX_LINES) records = records.slice(records.length - MAX_LINES);
    const list = document.getElementById('logs-list');
    const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
    const rows = newRecs.filter(visible);
    if (rows.length) list.insertAdjacentHTML('beforeend', rows.map(lineHtml).join(''));
    while (list.childElementCount > MAX_LINES) list.removeChild(list.firstChild);
    document.getElementById('logs-count').textContent =
      list.childElementCount + ' shown / ' + records.length + ' in buffer';
    if (U.checked('logs-follow') && atBottom) list.scrollTop = list.scrollHeight;
  }

  async function poll() {
    try {
      const r = await U.api('/api/logs?since_seq=' + sinceSeq);
      if (r.seq < sinceSeq) {   // buffer was cleared (Clear button / log mode change)
        sinceSeq = 0; records = []; document.getElementById('logs-list').innerHTML = '';
        return;
      }
      if (r.records && r.records.length) {
        sinceSeq = r.seq;
        appendRecords(r.records);
      } else if (r.seq > sinceSeq) {
        sinceSeq = r.seq;
      }
    } catch (e) { /* polling errors are silent (server may be restarting) */ }
  }

  function startPolling() {
    if (timer) clearInterval(timer);
    timer = setInterval(poll, 1000);
    poll();
  }

  async function loadFiles() {
    const sel = document.getElementById('logs-file');
    const prev = sel.value;
    try {
      const r = await U.api('/api/logs/files');
      const files = r.files || [];
      sel.innerHTML = files.map(function (f) {
        return '<option value="' + U.esc(f.name) + '">' + U.esc(f.name) + ' (' + U.fmtBytes(f.size) + ')</option>';
      }).join('');
      // keep the file the user picked instead of snapping back to the first entry
      if (prev && files.some(function (f) { return f.name === prev; })) sel.value = prev;
    } catch (e) { U.toast(e.message, 'err'); }
  }

  async function loadFileView(silent) {
    const name = U.val('logs-file');
    if (!name) return;
    const tail = U.val('logs-tail') || '300';
    try {
      const r = await U.api('/api/logs/file?name=' + encodeURIComponent(name) + '&tail=' + encodeURIComponent(tail));
      const view = document.getElementById('logs-file-view');
      const text = (r.lines || []).join('\n');
      if (view.textContent === text) return;
      const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 40;
      view.textContent = text;
      if (atBottom) view.scrollTop = view.scrollHeight;
    } catch (e) { if (!silent) U.toast(e.message, 'err'); }
  }

  // Live tail of the selected log file while the Logs tab is open (2 s).
  async function pollFile() {
    // only tail a file the user loaded with the Load button
    if (fileBusy || fileHidden || !loadedName || U.state.tab !== 'logs') return;
    fileBusy = true;
    try { await loadFileView(true); } finally { fileBusy = false; }
  }

  // Empty the selected log file on disk (truncate to 0 bytes) after a confirmation.
  function emptyLogFile() {
    const name = U.val('logs-file');
    if (!name) return;
    U.openModal({
      title: 'Empty log file',
      bodyHtml: '<div class="field"><label>file</label><div class="mono">logs/' + U.esc(name) + '</div></div>' +
        '<div class="help">Deletes the file content on disk (0 bytes). This cannot be undone.</div>',
      okText: 'Empty',
      onOk: async function () {
        const r = await U.api('/api/logs/file/empty', { method: 'POST', body: { name: name } });
        U.toast('Emptied logs/' + r.name, 'ok');
        fileHidden = false;
        loadedName = name;
        await loadFiles();
        await loadFileView();
      },
    });
  }

  async function loadMode() {
    try {
      const r = await U.api('/api/logs/mode');
      document.getElementById('logs-mode').value = r.mode;
    } catch (e) { /* ignore */ }
  }

  function init() {
    ['logs-level', 'logs-search', 'logs-logger'].forEach(function (id) {
      const el = document.getElementById(id);
      el.addEventListener('input', renderAll);
      el.addEventListener('change', renderAll);
    });
    document.getElementById('logs-pause').addEventListener('click', function () {
      paused = !paused;
      this.textContent = paused ? 'Resume' : 'Pause';
      if (!paused) poll();
    });
    document.getElementById('logs-clear').addEventListener('click', async function () {
      try {
        await U.api('/api/logs/clear', { method: 'POST' });
        records = []; sinceSeq = 0;
        document.getElementById('logs-list').innerHTML = '';
        renderAll();
        // also blank the log-file pane (the file on disk keeps its content)
        fileHidden = true;
        loadedName = null;
        document.getElementById('logs-file-view').textContent = '';
      } catch (e) { U.toast(e.message, 'err'); }
    });
    document.getElementById('logs-copy').addEventListener('click', async function () {
      const rows = records.filter(visible);
      const text = rows.map(function (r) {
        return (r.ts || '') + ' ' + (r.level || '') + ' ' + (r.logger || '') + ' ' + (r.msg || '');
      }).join('\n');
      try {
        await navigator.clipboard.writeText(text);
        U.toast('Copied ' + rows.length + ' line(s)', 'ok');
      } catch (e) {
        U.toast('Clipboard unavailable: ' + e.message, 'err');
      }
    });
    document.getElementById('logs-mode-apply').addEventListener('click', async function () {
      try {
        const r = await U.api('/api/logs/mode', { method: 'POST', body: { mode: U.val('logs-mode') } });
        U.toast('Log mode: ' + r.mode, 'ok');
        await U.refreshStatus();
      } catch (e) { U.toast(e.message, 'err'); }
    });
    document.getElementById('logs-file-load').addEventListener('click', function () {
      const name = U.val('logs-file');
      if (!name) return;
      fileHidden = false;
      loadedName = name;
      loadFileView();
    });
    // picking another file only clears the stale view - the new file loads on Load
    document.getElementById('logs-file').addEventListener('change', function () {
      if (loadedName && loadedName !== U.val('logs-file')) {
        loadedName = null;
        fileHidden = false;
        document.getElementById('logs-file-view').textContent = '';
      }
    });
    document.getElementById('logs-file-empty').addEventListener('click', emptyLogFile);

    loadFiles();
    loadMode();
    startPolling();
    if (fileTimer) clearInterval(fileTimer);
    fileTimer = setInterval(pollFile, FILE_EVERY_MS);

    U.reloaders.logs = async function () {
      await loadFiles();
      poll();
    };
  }

  window.LogsTab = { init: init };
})();
