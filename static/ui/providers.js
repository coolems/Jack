/* Providers tab - SERVER_BACKEND switch, web relay, relay controls, provider configs. */
(function () {
  'use strict';
  const U = window.ServerUI;

  function kvHtml(pairs) {
    return pairs.map(function (p) {
      return '<div class="k">' + U.esc(p[0]) + '</div><div class="v">' + p[1] + '</div>';
    }).join('');
  }

  function renderProviders(p) {
    const sel = document.getElementById('prov-backend');
    sel.innerHTML = (p.options || []).map(function (o) {
      return '<option value="' + U.esc(o) + '"' + (o === p.backend ? ' selected' : '') + '>' + U.esc(o) + '</option>';
    }).join('');
    document.getElementById('prov-backend-hint').textContent =
      'Writes SERVER_BACKEND in ' + (p.config_path || 'config/config.py') + '. ' +
      'local = all local endpoints (llama + strata); deepseek / openai = one hosted API; ' +
      'dynamic = local + deepseek + openai as one fleet.';

    const r = p.relay || {};
    document.getElementById('prov-relay').innerHTML = kvHtml([
      ['State', U.esc(r.state || '') + (r.error ? ' — <span class="tag err">' + U.esc(r.error) + '</span>' : '')],
      ['Listening', U.esc((r.ws_host || '') + ':' + (r.ws_port || ''))],
      ['Backend', U.esc(r.backend || '')],
      ['Started', U.esc(r.started_at ? new Date(r.started_at * 1000).toLocaleString() : '—')],
    ]);
  }

  function renderWebRelay(w) {
    const addr = document.getElementById('wr-address');
    if (document.activeElement !== addr) addr.value = w.address || '';
    const pin = document.getElementById('wr-pin');
    if (document.activeElement !== pin) pin.value = w.cert_pin || '';
    document.getElementById('wr-verify').checked = !!w.verify_ssl;
    document.getElementById('wr-mode').innerHTML = w.active_mode === 'web_relay'
      ? '<span class="tag ok">web relay: ' + U.esc(w.address) + '</span>'
      : '<span class="tag">direct mode: ' + U.esc((w.direct_host || '') + ':' + (w.direct_port || '')) + '</span>';
    document.getElementById('wr-guide').innerHTML = (w.guide || []).map(function (line) {
      return '<div>' + U.esc(line) + '</div>';
    }).join('');
    document.getElementById('wr-hint').textContent =
      'Saved to ' + (w.config_path || 'config/config.py') +
      ' (USE_WEB_SERVER / WEB_RELAY_VERIFY_SSL_CERTS / WEB_RELAY_CERT_PIN_FINGERPRINT).';
  }

  // Providers directory field: shows the folder in use right now (providers_dir from
  // config/provider_dir.json, or the default SERVER/providers when it is empty).
  async function reloadDir() {
    try {
      const d = await U.api('/api/providers/dir');
      const el = document.getElementById('prov-dir');
      if (el && document.activeElement !== el) el.value = d.providers_dir || '';
    } catch (e) { /* keep last */ }
  }

  async function saveDir() {
    try {
      const r = await U.api('/api/providers/dir', { method: 'POST', body: { path: U.val('prov-dir') } });
      U.toast('Providers directory: ' + r.providers_dir, 'ok');
      await reload();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  async function reload() {
    const p = await U.api('/api/providers');
    renderProviders(p);
    await reloadPc();
    await reloadDir();
    const w = await U.api('/api/web-relay');
    renderWebRelay(w);
  }

  // ------------------------------------------------------------ provider configs

  let pcEntries = [];
  let pcDir = '';

  function pcRow(e) {
    const c = e.config || {};
    const st = e.status || {};
    const srv = c.server || {};
    const model = c.model || {};
    const dl = e.download;
    let dlHtml = U.esc(model.path || '—');
    if (model.download_url) dlHtml += '<div class="setup-note mono">' + U.esc(model.download_url) + '</div>';
    if (dl) {
      const pct = dl.total > 0 ? Math.min(100, Math.round(100 * dl.done / dl.total)) : null;
      dlHtml += '<div class="tag ' + (dl.state === 'done' ? 'ok' : dl.state === 'error' ? 'err' : 'warn') + '">' +
        U.esc(dl.state) + (pct !== null ? ' ' + pct + '%' : '') + '</div>' +
        (dl.error ? '<div class="setup-note" style="color:var(--err)">' + U.esc(dl.error) + '</div>' : '');
    }
    const proc = st.running
      ? '<span class="tag ok">running</span> pid ' + U.esc(st.pid)
      : (st.port_open ? '<span class="tag ok">port open</span>' : '<span class="tag">stopped</span>');
    const cfgTag = e.has_config ? 'ok' : 'warn';
    const netHtml = e.network_address
      ? '<div class="setup-note mono">network: ' + U.esc(e.network_address) + '</div>' : '';
    return '<tr><td>' + U.esc(e.name) + '</td><td>' + U.esc(c.type || '') + '</td>' +
      '<td class="mono">' + U.esc((srv.host || '') + ':' + (srv.port || '')) + netHtml + '</td>' +
      '<td>' + dlHtml + '</td>' +
      '<td><span class="tag ' + cfgTag + '">' + (e.has_config ? 'ready' : 'no config') + '</span></td>' +
      '<td>' + proc + '</td>' +
      '<td class="actions">' +
      '<button class="btn btn-sm" data-pc-edit="' + U.esc(e.name) + '">Config</button>' +
      '<button class="btn btn-sm" data-pc-dl="' + U.esc(e.name) + '">Download</button>' +
      '<button class="btn btn-sm" data-pc-start="' + U.esc(e.name) + '">Start</button>' +
      '<button class="btn btn-sm" data-pc-stop="' + U.esc(e.name) + '">Stop</button>' +
      '<button class="btn btn-sm" data-pc-log="' + U.esc(e.name) + '">Log</button></td></tr>';
  }

  async function reloadPc() {
    const r = await U.api('/api/provider-configs');
    pcEntries = r.entries || [];
    pcDir = r.providers_dir || '';
    const body = document.getElementById('pc-body');
    if (!pcEntries.length) {
      body.innerHTML = '<tr><td colspan="7" class="muted">No provider folders in ' + U.esc(pcDir) + '</td></tr>';
      return;
    }
    body.innerHTML = pcEntries.map(pcRow).join('');
    body.querySelectorAll('[data-pc-edit]').forEach(function (b) {
      b.addEventListener('click', function () { openPcEdit(b.dataset.pcEdit); });
    });
    body.querySelectorAll('[data-pc-dl]').forEach(function (b) {
      b.addEventListener('click', function () { openPcDownload(b.dataset.pcDl); });
    });
    body.querySelectorAll('[data-pc-start]').forEach(function (b) {
      b.addEventListener('click', function () { pcAction(b.dataset.pcStart, 'start'); });
    });
    body.querySelectorAll('[data-pc-stop]').forEach(function (b) {
      b.addEventListener('click', function () { pcAction(b.dataset.pcStop, 'stop'); });
    });
    body.querySelectorAll('[data-pc-log]').forEach(function (b) {
      b.addEventListener('click', function () { pcLog(b.dataset.pcLog); });
    });
    if (pcEntries.some(function (e) { return e.download && e.download.state === 'running'; })) {
      setTimeout(function () { reloadPc().catch(function () {}); }, 1500);
    }
  }

  function pcFind(name) {
    return pcEntries.filter(function (e) { return e.name === name; })[0];
  }

  const PC_TYPES = ['llama', 'strata', 'basalt', 'custom'];
  const PC_DEFAULT_PORTS = { llama: 5000, strata: 8081, basalt: 8082, custom: 8090 };

  function pcVisibilityOf(host) {
    const h = String(host || '').trim().toLowerCase();
    if (h === '0.0.0.0' || h === '::') return 'network';
    if (!h || h === '127.0.0.1' || h === 'localhost' || h === '::1') return 'local';
    return 'custom';
  }

  // provider.json form fields shared by the "Config" and "+ Add provider config" dialogs.
  function pcFormHtml(c) {
    const srv = c.server || {};
    const model = c.model || {};
    const launch = c.launch || {};
    const vis = pcVisibilityOf(srv.host);
    return '' +
      '<div class="grid-2"><div class="field"><label>type</label><select id="pc-type">' +
      PC_TYPES.map(function (t) {
        return '<option value="' + t + '"' + (t === (c.type || 'custom') ? ' selected' : '') + '>' + t + '</option>';
      }).join('') + '</select></div>' +
      '<div class="field"><label>description</label><input type="text" id="pc-desc" value="' + U.esc(c.description || '') + '"></div></div>' +
      '<div class="grid-2"><div class="field"><label>visibility</label><select id="pc-vis">' +
      '<option value="local"' + (vis === 'local' ? ' selected' : '') + '>local only (bind 127.0.0.1)</option>' +
      '<option value="network"' + (vis === 'network' ? ' selected' : '') + '>visible on network (bind 0.0.0.0)</option>' +
      '<option value="custom"' + (vis === 'custom' ? ' selected' : '') + '>custom host…</option>' +
      '</select></div>' +
      '<div class="field"><label>port</label><input type="number" id="pc-port" value="' + U.esc(srv.port || 5000) + '"></div></div>' +
      '<div class="field" id="pc-host-wrap"><label>host (custom)</label><input type="text" id="pc-host" value="' + U.esc(srv.host || '127.0.0.1') + '"></div>' +
      '<div class="field"><label>model.path (file path or folder)</label><input type="text" id="pc-mpath" value="' + U.esc(model.path || '') + '"></div>' +
      '<div class="field"><label>model.download_url</label><input type="text" id="pc-murl" class="mono" value="' + U.esc(model.download_url || '') + '"></div>' +
      '<div class="grid-2"><div class="field"><label>model.filename</label><input type="text" id="pc-mfile" value="' + U.esc(model.filename || '') + '"></div>' +
      '<div class="field"><label>model.ctx (basalt max-context)</label><input type="number" id="pc-mctx" value="' + U.esc(model.ctx || '') + '"></div></div>' +
      '<div class="field"><label>launch.command (custom only, e.g. bin\\tool.exe)</label><input type="text" id="pc-cmd" value="' + U.esc(launch.command || '') + '"></div>' +
      '<div class="field"><label>launch.args (space separated)</label><input type="text" id="pc-args" value="' + U.esc((launch.args || []).join(' ')) + '"></div>' +
      '<div class="field"><label>basalt run config (JSON — engine / model knobs used when type is basalt)</label>' +
      '<textarea id="pc-basalt" rows="10" class="mono">' + U.esc(JSON.stringify(c.basalt || {}, null, 2)) + '</textarea></div>' +
      '<label class="check"><input type="checkbox" id="pc-auto"' + (c.auto_start ? ' checked' : '') + '> auto_start</label>';
  }

  function pcFormHost() {
    const vis = U.val('pc-vis');
    if (vis === 'network') return '0.0.0.0';
    if (vis === 'local') return '127.0.0.1';
    return U.val('pc-host') || '127.0.0.1';
  }

  // show the host field only for a custom host
  function pcSyncVis() {
    const wrap = document.getElementById('pc-host-wrap');
    if (wrap) wrap.style.display = U.val('pc-vis') === 'custom' ? '' : 'none';
  }

  function pcBindVis() {
    ['pc-vis', 'pc-host', 'pc-port'].forEach(function (id) {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener('input', pcSyncVis);
      el.addEventListener('change', pcSyncVis);
    });
    pcSyncVis();
  }

  function pcFormBody() {
    let basalt = {};
    const rawBasalt = (U.val('pc-basalt') || '').trim();
    if (rawBasalt) {
      try { basalt = JSON.parse(rawBasalt); } catch (err) {
        throw new Error('basalt run config: invalid JSON — ' + err.message);
      }
    }
    return {
      type: U.val('pc-type'), description: U.val('pc-desc'), enabled: true,
      server: { host: pcFormHost(), port: parseInt(U.val('pc-port') || '5000', 10) },
      model: {
        path: U.val('pc-mpath'), download_url: U.val('pc-murl'), filename: U.val('pc-mfile'),
        ctx: U.val('pc-mctx') ? parseInt(U.val('pc-mctx'), 10) : null,
      },
      launch: { command: U.val('pc-cmd'), args: U.val('pc-args') ? U.val('pc-args').split(/\s+/) : [] },
      basalt: basalt,
      auto_start: U.checked('pc-auto'),
    };
  }

  function openPcEdit(name) {
    const e = pcFind(name) || { name: name, config: {} };
    U.openModal({
      title: 'Provider config — ' + name + ' (provider.json)',
      bodyHtml: pcFormHtml(e.config || {}),
      okText: 'Save',
      onOk: async function () {
        const body = pcFormBody();
        if (e.has_config) await U.api('/api/provider-configs/' + encodeURIComponent(name), { method: 'PUT', body: body });
        else await U.api('/api/provider-configs/' + encodeURIComponent(name), { method: 'POST', body: body });
        U.toast('provider.json saved', 'ok');
        await reloadPc();
      },
    });
    pcBindVis();
  }

  function openPcAdd() {
    const html = '<div class="field"><label>folder name (new provider)</label>' +
      '<input type="text" id="pcn-name" placeholder="myprovider"></div>' +
      pcFormHtml({ type: 'llama', server: { host: '127.0.0.1', port: PC_DEFAULT_PORTS.llama } }) +
      '<div class="help">Creates &lt;providers&gt;/&lt;name&gt;/provider.json. ' +
      'Fields left empty keep the starter defaults of the chosen type; model.path defaults to &lt;provider&gt;/models.</div>';
    U.openModal({
      title: 'Add provider config (provider.json)',
      bodyHtml: html,
      okText: 'Create',
      onOk: async function () {
        const name = U.val('pcn-name');
        if (!name) throw new Error('folder name is required');
        const f = pcFormBody();
        // Send only what is filled in: empty fields keep the server-side starter defaults.
        const payload = {
          type: f.type, description: f.description, enabled: true,
          server: f.server, auto_start: f.auto_start,
        };
        payload.model = {};
        if (f.model.path) payload.model.path = f.model.path;
        if (f.model.download_url) payload.model.download_url = f.model.download_url;
        if (f.model.filename) payload.model.filename = f.model.filename;
        if (f.model.ctx !== null) payload.model.ctx = f.model.ctx;
        payload.launch = {};
        if (f.launch.command) payload.launch.command = f.launch.command;
        if (f.launch.args.length) payload.launch.args = f.launch.args;
        if (Object.keys(f.basalt).length) payload.basalt = f.basalt;
        const r = await U.api('/api/provider-configs/' + encodeURIComponent(name), { method: 'POST', body: payload });
        U.toast('Provider config created' + (r.local_server_added
          ? ' — added to the Servers list (local_servers)' : ' — server type already in Servers list'), 'ok');
        await reloadPc();
      },
    });
    // keep the port at the type's default while choosing the type
    document.getElementById('pc-type').addEventListener('change', function () {
      document.getElementById('pc-port').value = PC_DEFAULT_PORTS[this.value] || 8090;
      pcSyncVis();
    });
    pcBindVis();
  }

  function openPcDownload(name) {
    const e = pcFind(name) || { config: {} };
    const model = e.config.model || {};
    const html = '' +
      '<div class="field"><label>Download URL</label><input type="text" id="pcd-url" class="mono" value="' + U.esc(model.download_url || '') + '"></div>' +
      '<div class="field"><label>Destination folder (model.path)</label><input type="text" id="pcd-path" value="' + U.esc(model.path || '') + '"></div>' +
      '<div class="field"><label>Filename (when the destination is a folder)</label><input type="text" id="pcd-file" value="' + U.esc(model.filename || '') + '"></div>' +
      '<div class="help">The model is saved inside the folder you give here and is started from that path.</div>';
    U.openModal({
      title: 'Download model — ' + name,
      bodyHtml: html,
      okText: 'Download',
      onOk: async function () {
        await U.api('/api/provider-configs/' + encodeURIComponent(name) + '/download', {
          method: 'POST',
          body: { url: U.val('pcd-url'), path: U.val('pcd-path'), filename: U.val('pcd-file') },
        });
        U.toast('Download started', 'ok');
        await reloadPc();
      },
    });
  }

  async function pcAction(name, action) {
    try {
      const r = await U.api('/api/provider-configs/' + encodeURIComponent(name) + '/' + action, { method: 'POST' });
      U.toast(name + ' ' + action + ': ' + (r.ok ? 'ok' : (r.detail || 'failed')), r.ok ? 'ok' : 'err');
      await reloadPc();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  let pcLogName = null;   // provider whose log is currently shown (null = hidden)

  async function pcLog(name) {
    const out = document.getElementById('pc-log');
    // second click on the same button hides the log window
    if (pcLogName === name && !out.classList.contains('hidden')) {
      out.classList.add('hidden');
      out.textContent = '';
      pcLogName = null;
      return;
    }
    try {
      const r = await U.api('/api/provider-configs/' + encodeURIComponent(name) + '/log?lines=150');
      out.classList.remove('hidden');
      out.textContent = r.text || '(no log yet)';
      pcLogName = name;
    } catch (e) { U.toast(e.message, 'err'); }
  }

  function init() {
    U.reloaders.providers = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
    document.getElementById('prov-apply').addEventListener('click', async function () {
      try {
        const r = await U.api('/api/providers/backend', { method: 'POST', body: { backend: U.val('prov-backend') } });
        U.toast('Backend set to ' + r.backend + (r.restart_required ? ' — restart the relay to apply' : ''), 'ok');
        await reload();
      } catch (e) { U.toast(e.message, 'err'); }
    });
    document.getElementById('wr-save').addEventListener('click', async function () {
      try {
        const w = await U.api('/api/web-relay', {
          method: 'POST',
          body: { address: U.val('wr-address'), verify_ssl: U.checked('wr-verify'), cert_pin: U.val('wr-pin') },
        });
        renderWebRelay(w);
        U.toast('Web relay saved' + (w.restart_required ? ' — restart the relay to apply' : ''), 'ok');
        await reload();
      } catch (e) { U.toast(e.message, 'err'); }
    });
    document.getElementById('prov-start').addEventListener('click', function () {
      U.api('/api/runtime/start', { method: 'POST' }).then(function () { U.toast('Relay starting…', ''); reload(); })
        .catch(function (e) { U.toast(e.message, 'err'); });
    });
    document.getElementById('prov-stop').addEventListener('click', function () {
      U.api('/api/runtime/stop', { method: 'POST' }).then(function () { U.toast('Relay stopped', ''); reload(); })
        .catch(function (e) { U.toast(e.message, 'err'); });
    });
    document.getElementById('prov-dir-save').addEventListener('click', function () {
      saveDir().catch(function (e) { U.toast(e.message, 'err'); });
    });
    document.getElementById('pc-add').addEventListener('click', openPcAdd);
    document.getElementById('pc-refresh').addEventListener('click', function () {
      reloadPc().then(function () { U.toast('Refreshed', ''); })
        .catch(function (e) { U.toast(e.message, 'err'); });
    });
  }

  window.ProvidersTab = { init: init, reload: reload };
})();
