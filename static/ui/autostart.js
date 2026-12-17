/* Auto start providers tab - provider_supervisor state + auto_start toggle per provider config. */
(function () {
  'use strict';
  const U = window.ServerUI;
  let data = { entries: [], delays: {} };
  let timer = null;

  function stateTag(e) {
    if (e.auto_start && !e.local) return '<span class="tag warn">not local</span>';
    if (!e.auto_start) return '<span class="tag">off</span>';
    const map = { running: 'ok', external: 'ok', starting: 'warn', restarting: 'err', pending: 'warn' };
    return '<span class="tag ' + (map[e.state] || '') + '">' + U.esc(e.state) + '</span>';
  }

  function render() {
    const body = document.getElementById('as-body');
    if (!data.entries.length) {
      body.innerHTML = '<tr><td colspan="9" class="muted">No provider configs found in the providers ' +
        'directory — create one in the Providers tab.</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map(function (e, i) {
      const next = (e.restart_in === null || e.restart_in === undefined) ? '' : (e.restart_in + ' s');
      const exit = e.last_exit ? ('code ' + e.last_exit.code) : '';
      return '<tr>' +
        '<td><input type="checkbox" data-auto="' + i + '"' + (e.auto_start ? ' checked' : '') + '></td>' +
        '<td><b>' + U.esc(e.name) + '</b> <span class="muted">' + U.esc(e.type || '') + '</span></td>' +
        '<td>' + (e.local ? 'yes' : '<span class="tag warn">no</span>') + '</td>' +
        '<td>' + stateTag(e) + '</td>' +
        '<td>' + U.esc(e.pid === null || e.pid === undefined ? '' : e.pid) + '</td>' +
        '<td>' + U.esc(e.restarts) +
          (e.attempts ? ' <span class="muted">(attempt ' + U.esc(e.attempts) + ')</span>' : '') + '</td>' +
        '<td>' + U.esc(next) + '</td>' +
        '<td>' + U.esc(exit) + (e.error ? ' <span class="muted">' + U.esc(e.error) + '</span>' : '') + '</td>' +
        '<td class="actions"><button class="btn btn-sm" data-out="' + i + '">Output</button></td>' +
        '</tr>';
    }).join('');

    body.querySelectorAll('[data-auto]').forEach(function (cb) {
      cb.addEventListener('change', function () { toggle(data.entries[parseInt(cb.dataset.auto, 10)], cb.checked, cb); });
    });
    body.querySelectorAll('[data-out]').forEach(function (b) {
      b.addEventListener('click', function () { showOutput(data.entries[parseInt(b.dataset.out, 10)]); });
    });
  }

  function showOutput(e) {
    const pre = document.getElementById('as-output');
    pre.classList.remove('hidden');
    pre.textContent = 'Log: ' + (e.log || '') + '\n\n' + (e.last_output || '(no output logged yet)');
  }

  async function toggle(entry, value, cb) {
    cb.disabled = true;
    try {
      await U.api('/api/provider-autostart/' + encodeURIComponent(entry.name),
        { method: 'POST', body: { auto_start: !!value } });
      U.toast(entry.name + ': auto start ' + (value ? 'on' : 'off'), 'ok');
      await reload();
    } catch (err) {
      cb.checked = !value;
      U.toast(err.message, 'err');
    } finally {
      cb.disabled = false;
    }
  }

  async function reload() {
    data = await U.api('/api/provider-autostart');
    render();
  }

  function init() {
    document.getElementById('as-refresh').addEventListener('click', function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); });
    U.reloaders.autostart = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
    timer = setInterval(function () {
      if (U.state.tab === 'autostart') reload().catch(function () {});
    }, 3000);
  }

  window.AutoStartTab = { init: init, reload: reload };
})();
