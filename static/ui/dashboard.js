/* Dashboard tab - status cards, relay controls, first-run setup summary. */
(function () {
  'use strict';
  const U = window.ServerUI;

  function card(label, value, sub, goto) {
    return '<div class="card' + (goto ? ' clickable' : '') + '"' +
      (goto ? ' data-goto="' + U.esc(goto) + '" title="Open ' + U.esc(goto) + '"' : '') + '>' +
      '<div class="label">' + U.esc(label) + '</div>' +
      '<div class="value">' + U.esc(value) + '</div>' +
      (sub ? '<div class="sub">' + U.esc(sub) + '</div>' : '') + '</div>';
  }

  function render(s) {
    const c = s.counts || {};
    const running = Array.isArray(c.servers_running) ? c.servers_running : [];
    document.getElementById('dash-cards').innerHTML =
      card('Backend', s.backend, 'SERVER_BACKEND — click to open Providers', 'providers') +
      card('WS Server', (s.relay && s.relay.state) || '?', 'WS port ' + ((s.relay && s.relay.ws_port) || '?')) +
      card('Clients API keys', c.api_keys || 0, 'click to open Clients API Keys', 'apikeys') +
      card('Profiles', c.profiles || 0, 'click to open Profiles', 'profiles') +
      card('Servers', running.length + ' running',
        (running.length ? running.join(' · ') : 'no server running') + ' — click to open Servers',
        'servers');

    const r = s.relay || {};
    const started = r.started_at ? new Date(r.started_at * 1000).toLocaleString() : '—';
    document.getElementById('dash-relay-body').innerHTML =
      '<div class="k">State</div><div class="v">' + U.esc(r.state || '—') +
        (r.error ? ' — <span class="tag err">' + U.esc(r.error) + '</span>' : '') + '</div>' +
      '<div class="k">Listening</div><div class="v">' + U.esc((r.ws_host || '') + ':' + (r.ws_port || '')) + '</div>' +
      '<div class="k">Mode</div><div class="v">' + (r.use_web_server ? 'web relay: ' + U.esc(r.use_web_server) : 'direct WebSocket (TLS)') + '</div>' +
      '<div class="k">Started</div><div class="v">' + U.esc(started) + '</div>' +
      '<div class="k">Log mode</div><div class="v">' + U.esc(s.log_mode) + '</div>';

    const su = s.setup || {};
    const el = document.getElementById('dash-setup-body');
    if (su.needs_setup) {
      el.innerHTML = '<span class="tag warn">setup needed</span> ' +
        U.esc((su.reasons || []).join(', ')) +
        ' — open the <b>Setup</b> tab to run the first-run wizard.';
    } else {
      el.innerHTML = '<span class="tag ok">setup complete</span>';
    }
  }

  function renderWebRelay(w) {
    const addr = document.getElementById('dash-wr-address');
    if (document.activeElement !== addr) addr.value = w.address || '';
    const pin = document.getElementById('dash-wr-pin');
    if (document.activeElement !== pin) pin.value = w.cert_pin || '';
    document.getElementById('dash-wr-verify').checked = !!w.verify_ssl;
    document.getElementById('dash-relay-upload').innerHTML =
      'Web relay: the relay code (<span class="mono">web_server_relay/index.php</span>' +
      (w.relay_code_dir ? ' — folder <span class="mono">' + U.esc(w.relay_code_dir) + '</span>' : '') +
      ') must be uploaded to your public web server, with ALLOWED_BRAIN_IPS and BRAIN_KEY set there. ' +
      'Enter below the address this SERVER connects to as the brain; leave it empty for direct mode ' +
      '(this SERVER then listens itself on its own TLS WebSocket port).';
    document.getElementById('dash-wr-hint').innerHTML =
      'Active mode: ' + (w.active_mode === 'web_relay'
        ? '<span class="tag ok">web relay: ' + U.esc(w.address) + '</span>'
        : '<span class="tag">direct mode: ' + U.esc((w.direct_host || '') + ':' + (w.direct_port || '')) + '</span>') +
      ' — saved to ' + U.esc(w.config_path || 'config/config.py');
  }

  async function reload() {
    const s = await U.refreshStatus();
    render(s);
    const w = await U.api('/api/web-relay');
    renderWebRelay(w);
  }

  async function saveWebRelay() {
    const w = await U.api('/api/web-relay', {
      method: 'POST',
      body: {
        address: U.val('dash-wr-address'),
        verify_ssl: U.checked('dash-wr-verify'),
        cert_pin: U.val('dash-wr-pin'),
      },
    });
    renderWebRelay(w);
    U.toast('Relay address saved' + (w.restart_required ? ' — restart the relay to apply' : ''), 'ok');
    await reload();
  }

  // Reboot the runtime (provider + WS server) after a confirmation - use when it is stuck.
  async function restartRuntime() {
    U.openModal({
      title: 'Restart WS Server',
      bodyHtml: '<div class="field"><label>what happens</label><div class="help">' +
        'Stops the current provider and WebSocket server (even if they look stuck) and starts them ' +
        'again. Connected clients are disconnected for a few seconds.</div></div>',
      okText: 'Restart',
      onOk: async function () {
        const r = await U.api('/api/runtime/restart', { method: 'POST' });
        if (r && r.ok === false) U.toast(r.detail || 'restart failed', 'err');
        else U.toast('WS Server restarting…', 'ok');
        await reload();
      },
    });
  }

  // Shut everything down completely after a confirmation.
  async function stopRuntime() {
    U.openModal({
      title: 'Stop WS Server',
      bodyHtml: '<div class="field"><label>what happens</label><div class="help">' +
        'Stops the provider and the WebSocket server completely: no model stays loaded and clients ' +
        'cannot connect. Press Restart to bring them back.</div></div>',
      okText: 'Stop',
      onOk: async function () {
        await U.api('/api/runtime/stop', { method: 'POST' });
        U.toast('WS Server stopped', 'ok');
        await reload();
      },
    });
  }

  function init() {
    document.getElementById('dash-restart').addEventListener('click', function () {
      restartRuntime().catch(function (e) { U.toast(e.message, 'err'); });
    });
    document.getElementById('dash-stop').addEventListener('click', function () {
      stopRuntime().catch(function (e) { U.toast(e.message, 'err'); });
    });
    document.getElementById('dash-wr-save').addEventListener('click', function () {
      saveWebRelay().catch(function (e) { U.toast(e.message, 'err'); });
    });
    document.getElementById('dash-goto-setup').addEventListener('click', function () {
      U.tab('setup');
    });
    // Event delegation: render() replaces #dash-cards innerHTML on every refresh,
    // so listeners must live on the container, not on the cards themselves.
    document.getElementById('dash-cards').addEventListener('click', function (e) {
      const el = e.target.closest('.card[data-goto]');
      if (el) U.tab(el.dataset.goto);
    });
    U.reloaders.dashboard = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
  }

  window.DashboardTab = { init: init, reload: reload };
})();
