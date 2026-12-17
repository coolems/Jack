/* Servers tab - local_servers (one list for llama/strata/basalt/...) + deepseek/openai CRUD + probe. */
(function () {
  'use strict';
  const U = window.ServerUI;
  let kind = 'local_servers';
  let data = { entries: [], path: '' };
  let health = [];          // index-aligned with data.entries (local_servers only)
  const HEALTH_EVERY_MS = 10000;

  function isLocal() { return kind === 'local_servers'; }

  function headers() {
    if (isLocal()) {
      return '<tr><th>Name</th><th>Health</th><th>Host</th><th>Port</th><th>Description</th><th>Concurrency</th>' +
        '<th>API key</th><th></th></tr>';
    }
    return '<tr><th>Name</th><th>Base URL</th><th>API key</th><th>Concurrency</th><th></th></tr>';
  }

  function healthTag(e, i) {
    if (!e || !e.host || !e.port) {
      return '<span class="tag warn" title="host/port missing">no host</span>';
    }
    const h = health[i];
    if (!h) return '<span class="muted" title="probing…">…</span>';
    if (h.ok) {
      return '<span class="tag ok" title="' + U.esc(h.detail || 'healthy') + '">healthy</span>';
    }
    return '<span class="tag err" title="' + U.esc(h.detail || 'unreachable') + '">unhealthy</span>';
  }

  function actions(i) {
    return '<td class="actions"><button class="btn btn-sm" data-probe="' + i + '">Probe</button>' +
      '<button class="btn btn-sm" data-edit="' + i + '">Edit</button>' +
      '<button class="btn btn-sm btn-danger" data-del="' + i + '">Delete</button></td>';
  }

  function rowHtml(e, i) {
    const conc = (e.concurrency === undefined || e.concurrency === null) ? '<span class="muted">auto</span>' : U.esc(e.concurrency);
    if (!isLocal()) {
      const k = String(e.api_key || '');
      return '<tr><td>' + U.esc(e.name || '') + '</td><td class="mono">' + U.esc(e.base_url || '') + '</td>' +
        '<td class="mono-key">' + (k ? U.esc(U.mask(k, 4)) : '<span class="tag warn">no API key — set one</span>') + '</td><td>' + conc + '</td>' + actions(i) + '</tr>';
    }
    return '<tr><td>' + U.esc(e.name || '') + '</td><td>' + healthTag(e, i) + '</td>' +
      '<td>' + U.esc(e.host || '') + '</td>' +
      '<td>' + U.esc(e.port) + '</td><td>' + U.esc(e.description || '') + '</td>' +
      '<td>' + conc + '</td>' +
      '<td class="mono-key">' + U.esc(e.api_key ? U.mask(String(e.api_key), 4) : '—') + '</td>' + actions(i) + '</tr>';
  }

  function formHtml(e) {
    e = e || {};
    let html = '<div class="field"><label>Name</label><input type="text" id="sv-name" value="' + U.esc(e.name || '') + '"></div>';
    if (isLocal()) {
      html += '<div class="grid-2"><div class="field"><label>Host</label><input type="text" id="sv-host" value="' + U.esc(e.host || '127.0.0.1') + '"></div>' +
        '<div class="field"><label>Port</label><input type="number" id="sv-port" value="' + U.esc(e.port || 5000) + '"></div></div>' +
        '<div class="field"><label>Description (info only — e.g. llama / strata / basalt)</label>' +
        '<input type="text" id="sv-desc" value="' + U.esc(e.description || '') + '"></div>' +
        '<div class="field"><label>API key (optional, Bearer)</label><input type="text" id="sv-key" class="mono-key" value="' +
        U.esc(e.api_key || '') + '"></div>';
    } else {
      html += '<div class="field"><label>Base URL</label><input type="text" id="sv-base" value="' +
        U.esc(e.base_url || (kind === 'openai' ? 'https://api.openai.com/v1' : 'https://api.deepseek.com')) + '"></div>';
      html += '<div class="field"><label>API key</label><input type="text" id="sv-key" class="mono-key" value="' + U.esc(e.api_key || '') + '"></div>';
    }
    html += '<div class="grid-2"><div class="field"><label>Concurrency (blank = auto)</label><input type="number" id="sv-conc" min="1" value="' +
      U.esc(e.concurrency === undefined || e.concurrency === null ? '' : e.concurrency) + '"></div>' +
      '<div class="field"><label>ctx_per_slot (blank = auto)</label><input type="number" id="sv-ctx" min="1" value="' +
      U.esc(e.ctx_per_slot === undefined || e.ctx_per_slot === null ? '' : e.ctx_per_slot) + '"></div></div>';
    return html;
  }

  function readForm() {
    const body = { name: U.val('sv-name') };
    if (isLocal()) {
      body.host = U.val('sv-host');
      const p = U.val('sv-port');
      body.port = p ? parseInt(p, 10) : null;
      body.description = U.val('sv-desc');
      body.api_key = U.val('sv-key');
    } else {
      body.base_url = U.val('sv-base');
      body.api_key = U.val('sv-key');
    }
    const c = U.val('sv-conc'); body.concurrency = c ? parseInt(c, 10) : null;
    const x = U.val('sv-ctx'); body.ctx_per_slot = x ? parseInt(x, 10) : null;
    return body;
  }

  function openAdd() {
    U.openModal({
      title: 'Add ' + kind + ' entry',
      bodyHtml: formHtml({}),
      okText: 'Add',
      onOk: async function () {
        await U.api('/api/servers/' + kind, { method: 'POST', body: readForm() });
        U.toast('Server added', 'ok');
        await reload();
      },
    });
  }

  function openEdit(i, entry) {
    U.openModal({
      title: 'Edit ' + kind + ' — ' + (entry.name || ('#' + i)),
      bodyHtml: formHtml(entry),
      okText: 'Save',
      onOk: async function () {
        const body = readForm();
        if (body.concurrency === null) delete body.concurrency;
        if (body.ctx_per_slot === null) delete body.ctx_per_slot;
        await U.api('/api/servers/' + kind + '/' + i, { method: 'PUT', body: body });
        U.toast('Server saved', 'ok');
        await reload();
      },
    });
  }

  async function remove(i, entry) {
    if (!window.confirm('Delete "' + (entry.name || '#' + i) + '" from ' + kind + '?')) return;
    try {
      await U.api('/api/servers/' + kind + '/' + i, { method: 'DELETE' });
      U.toast('Server deleted', 'ok');
      await reload();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  async function probe(entry) {
    try {
      U.toast('Probing ' + (entry.name || '') + '…', '');
      const r = await U.api('/api/servers/' + kind + '/probe', { method: 'POST', body: entry });
      const p = r.probe || {};
      U.toast((p.ok ? 'OK: ' : 'FAIL: ') + (p.detail || '') +
        (p.model ? ' — model: ' + p.model : '') + (p.slots ? ' — slots: ' + p.slots : ''),
        p.ok ? 'ok' : 'err');
    } catch (e) { U.toast(e.message, 'err'); }
  }

  // Fleet health panel (moved here from the Providers tab): the fleet snapshot comes
  // from /api/providers and covers all backends, so it is not tied to the local kind.
  function renderFleet(fleet) {
    const body = document.getElementById('fleet-body');
    if (!fleet.length) {
      body.innerHTML = '<tr><td colspan="8" class="muted">Fleet not initialised yet (relay not started).</td></tr>';
      return;
    }
    body.innerHTML = fleet.map(function (f) {
      const h = f.healthy === true ? '<span class="tag ok">yes</span>' :
        (f.healthy === false ? '<span class="tag err">no</span>' : '<span class="tag">?</span>');
      return '<tr><td>' + U.esc(f.kind) + '</td><td class="mono">' + U.esc(f.url) + '</td>' +
        '<td>' + U.esc(f.model || '') + '</td><td>' + h + '</td>' +
        '<td>' + U.esc(f.slots === null || f.slots === undefined ? '—' : f.slots) + '</td>' +
        '<td>' + U.esc(f.ctx_per_slot === null || f.ctx_per_slot === undefined ? '—' : f.ctx_per_slot) + '</td>' +
        '<td>' + U.esc(f.busy) + '</td><td>' + U.esc(f.last_error || '') + '</td></tr>';
    }).join('');
  }

  async function reloadFleet() {
    const p = await U.api('/api/providers');
    renderFleet(p.fleet || []);
  }

  function render() {
    document.getElementById('servers-title').textContent = kind;
    document.getElementById('servers-path').textContent = 'file: ' + (data.path || '');
    document.getElementById('servers-head').innerHTML = headers();
    const body = document.getElementById('servers-body');
    if (!data.entries.length) {
      const cols = isLocal() ? 8 : 5;
      body.innerHTML = '<tr><td colspan="' + cols + '" class="muted">No entries — click “Add server”.</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map(rowHtml).join('');
    body.querySelectorAll('[data-probe]').forEach(function (b) {
      b.addEventListener('click', function () { probe(data.entries[parseInt(b.dataset.probe, 10)]); });
    });
    body.querySelectorAll('[data-edit]').forEach(function (b) {
      b.addEventListener('click', function () {
        const i = parseInt(b.dataset.edit, 10); openEdit(i, data.entries[i]);
      });
    });
    body.querySelectorAll('[data-del]').forEach(function (b) {
      b.addEventListener('click', function () {
        const i = parseInt(b.dataset.del, 10); remove(i, data.entries[i]);
      });
    });
  }

  // Health poll: every 10 s while this tab is open, LOCAL servers only (deepseek/openai
  // are never contacted). Stops by itself when the user leaves the Servers tab.
  let pollBusy = false;

  async function pollHealth() {
    if (!isLocal() || U.state.tab !== 'servers' || pollBusy) return;
    pollBusy = true;
    try {
      const r = await U.api('/api/servers/local_servers/health');
      if (!isLocal() || U.state.tab !== 'servers') return;
      health = r.results || [];
      render();
    } catch (e) {
      /* keep the last known health; next tick retries */
    } finally {
      pollBusy = false;
    }
  }

  async function reload() {
    data = await U.api('/api/servers/' + kind);
    health = [];
    render();
    if (isLocal()) pollHealth();
    reloadFleet().catch(function () { /* keep last snapshot */ });
  }

  function setKind(k) {
    kind = k;
    document.querySelectorAll('#servers-subtabs .subtab').forEach(function (b) {
      b.classList.toggle('active', b.dataset.kind === kind);
    });
    reload().catch(function (e) { U.toast(e.message, 'err'); });
  }

  function init() {
    document.querySelectorAll('#servers-subtabs .subtab').forEach(function (b) {
      b.addEventListener('click', function () { setKind(b.dataset.kind); });
    });
    document.getElementById('servers-add').addEventListener('click', openAdd);
    document.getElementById('fleet-refresh').addEventListener('click', function () {
      reloadFleet().then(function () { U.toast('Refreshed', ''); })
        .catch(function (e) { U.toast(e.message, 'err'); });
    });
    U.reloaders.servers = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
    setInterval(pollHealth, HEALTH_EVERY_MS);
  }

  window.ServersTab = { init: init, reload: reload };
})();
