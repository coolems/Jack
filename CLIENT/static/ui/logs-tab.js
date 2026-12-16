/**
 * logs-tab.js - Settings > Client Logs tab (CLIENT_UPDATE desktop shell).
 *
 * Data source: app/ui_log_buffer.py (UiLogBuffer ring buffer) -> shell/bridge.py poll
 * (200 ms) -> signal logBatch -> bridge-transport.js window event 'coolems-logs' whose
 * detail is [{seq, ts, level, logger, msg}, ...].
 *
 * The tab keeps a bounded local list, filters client-side (level + text search) and only
 * paints while its pane is active. Follow = stick to the newest line; Pause = keep
 * receiving without painting (resume renders what arrived meanwhile).
 */
(function () {
  'use strict';

  var MAX_ENTRIES = 4000;
  var MAX_RENDER = 1500;

  var LEVEL_RANK = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };
  var LEVEL_THRESHOLD = { ALL: 0, DEBUG: 10, INFO: 20, WARN: 30, ERR: 40 };
  var LEVEL_SHORT = { WARNING: 'WARN', CRITICAL: 'CRIT', DEBUG: 'DEBUG', INFO: 'INFO', ERROR: 'ERROR' };

  var entries = [];
  var lastSeq = 0;            // highest seq received - dedupes snapshot resyncs
  var levelFilter = 'ALL';
  var searchText = '';
  var follow = true;
  var paused = false;
  var observer = null;

  function $(id) { return document.getElementById(id); }

  function paneActive() {
    var pane = $('settingsPaneLogs');
    return !!(pane && pane.classList.contains('active'));
  }

  function matches(entry) {
    if ((LEVEL_RANK[entry.level] || 20) < (LEVEL_THRESHOLD[levelFilter] || 0)) return false;
    if (searchText) {
      var hay = (entry.ts + ' ' + entry.level + ' ' + entry.logger + ' ' + entry.msg).toLowerCase();
      if (hay.indexOf(searchText) === -1) return false;
    }
    return true;
  }

  function buildRow(entry) {
    var row = document.createElement('div');
    var lvl = String(entry.level || 'INFO').toUpperCase();
    row.className = 'log-row log-lvl-' + lvl.toLowerCase();

    var ts = document.createElement('span');
    ts.className = 'log-ts';
    ts.textContent = entry.ts || '';
    row.appendChild(ts);

    var lv = document.createElement('span');
    lv.className = 'log-lvl';
    lv.textContent = LEVEL_SHORT[lvl] || lvl;
    row.appendChild(lv);

    var lg = document.createElement('span');
    lg.className = 'log-logger';
    lg.textContent = entry.logger || '';
    row.appendChild(lg);

    var msg = document.createElement('span');
    msg.className = 'log-msg';
    msg.textContent = entry.msg == null ? '' : String(entry.msg);
    row.appendChild(msg);
    return row;
  }

  function updateCount() {
    var el = $('logCount');
    if (!el) return;
    var shown = 0;
    for (var i = 0; i < entries.length; i++) if (matches(entries[i])) shown++;
    el.textContent = shown + ' shown / ' + entries.length + ' buffered' + (paused ? ' - PAUSED' : '');
  }

  function scrollToEnd() {
    var view = $('logView');
    if (view) view.scrollTop = view.scrollHeight;
  }

  function renderAll() {
    var view = $('logView');
    if (!view) return;
    var frag = document.createDocumentFragment();
    var start = Math.max(0, entries.length - MAX_RENDER * 4);
    for (var i = start; i < entries.length; i++) {
      if (matches(entries[i])) frag.appendChild(buildRow(entries[i]));
    }
    view.textContent = '';
    view.appendChild(frag);
    // Keep the DOM bounded even when everything matches.
    while (view.childElementCount > MAX_RENDER) view.removeChild(view.firstChild);
    updateCount();
    if (follow) scrollToEnd();
  }

  function appendEntries(list) {
    var view = $('logView');
    if (!view) return;
    var frag;
    for (var i = 0; i < list.length; i++) {
      var e = list[i];
      entries.push(e);
      if (!matches(e)) continue;
      if (!frag) frag = document.createDocumentFragment();
      frag.appendChild(buildRow(e));
    }
    if (entries.length > MAX_ENTRIES) entries.splice(0, entries.length - MAX_ENTRIES);
    if (frag) {
      view.appendChild(frag);
      while (view.childElementCount > MAX_RENDER) view.removeChild(view.firstChild);
    }
    updateCount();
    if (follow) scrollToEnd();
  }

  function onBatch(batch) {
    if (!Array.isArray(batch) || !batch.length) return;
    var fresh = [];
    for (var i = 0; i < batch.length; i++) {
      var e = batch[i];
      if (!e || typeof e.seq !== 'number' || e.seq <= lastSeq) continue;   // resync overlap
      lastSeq = e.seq;
      fresh.push(e);
    }
    if (!fresh.length) return;
    if (paused || !paneActive()) {
      for (var j = 0; j < fresh.length; j++) entries.push(fresh[j]);
      if (entries.length > MAX_ENTRIES) entries.splice(0, entries.length - MAX_ENTRIES);
      return;
    }
    appendEntries(fresh);
  }

  function onPaneChanged() {
    if (paneActive()) renderAll();
  }

  window.ClientLogs = {
    setLevel: function (value) { levelFilter = value || 'ALL'; renderAll(); },
    setSearch: function (value) { searchText = String(value || '').trim().toLowerCase(); renderAll(); },
    setFollow: function (value) { follow = !!value; if (follow) scrollToEnd(); },
    togglePause: function () {
      paused = !paused;
      var btn = $('logPauseBtn');
      if (btn) btn.textContent = paused ? 'Resume' : 'Pause';
      if (!paused) renderAll();
      updateCount();
    },
    clear: function () {
      entries = [];
      var view = $('logView');
      if (view) view.textContent = '';
      updateCount();
      try {
        if (window.CoolemsDesktop && window.CoolemsDesktop.logsClear) window.CoolemsDesktop.logsClear();
      } catch (e) {}
    },
    copy: function () {
      var lines = [];
      for (var i = 0; i < entries.length; i++) {
        var e = entries[i];
        if (!matches(e)) continue;
        lines.push((e.ts || '') + ' ' + (e.level || '') + ' ' + (e.logger || '') + ' - ' + (e.msg || ''));
      }
      var text = lines.join('\n');
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text);
        } else {
          var ta = document.createElement('textarea');
          ta.value = text;
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
        }
        if (typeof window.showNotification === 'function') {
          window.showNotification('Copied ' + lines.length + ' log line(s)', 'success');
        }
      } catch (e) {
        if (typeof window.showNotification === 'function') window.showNotification('Copy failed', 'error');
      }
    }
  };

  window.addEventListener('coolems-logs', function (ev) { onBatch(ev.detail); });

  document.addEventListener('DOMContentLoaded', function () {
    var pane = $('settingsPaneLogs');
    if (pane && typeof MutationObserver === 'function') {
      observer = new MutationObserver(onPaneChanged);
      observer.observe(pane, { attributes: true, attributeFilter: ['class'] });
    }
    updateCount();
    if (paneActive()) renderAll();
    // The bridge's first snapshot can arrive while this script is still loading: ask for
    // everything after the last seq we hold now that the listener is in place.
    try {
      if (window.CoolemsDesktop && window.CoolemsDesktop.logsSnapshot) {
        window.CoolemsDesktop.logsSnapshot(lastSeq);
      }
    } catch (e) {}
  });
})();
