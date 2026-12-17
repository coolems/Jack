/* Clients API Keys tab - config/.api_keys.json CRUD. */
(function () {
  'use strict';
  const U = window.ServerUI;
  let data = { entries: [], roles: [] };

  function formHtml(entry, roles, isEdit) {
    entry = entry || {};
    const role = entry.role || (roles[0] || 'user');
    const opts = roles.map(function (r) {
      return '<option value="' + U.esc(r) + '"' + (r === role ? ' selected' : '') + '>' + U.esc(r) + '</option>';
    }).join('');
    return '' +
      '<div class="field"><label>Email</label><input type="text" id="ak-email" value="' + U.esc(entry.email || '') + '"></div>' +
      '<div class="grid-2">' +
      '<div class="field" title="Roles are defined in the Profiles tab - add or edit roles there."><label>Role (profile)</label>' +
      '<select id="ak-role">' + opts + '</select>' +
      '<div class="help">Roles are defined in the Profiles tab — add or edit roles there.</div></div>' +
      '<div class="field"><label>Max connections</label><input type="number" id="ak-maxc" min="1" value="' + U.esc(entry.max_connections || 1) + '"></div></div>' +
      '<div class="field"><label>Key</label>' +
      '<div class="row"><input type="text" id="ak-key" style="flex:1" class="mono-key" value="' + U.esc(entry.key || '') + '">' +
      '<button class="btn" id="ak-gen" type="button">Generate</button></div>' +
      '<div class="help">' + (isEdit ? 'Change the key only when rotating credentials.' : 'Leave empty to auto-generate a new key.') + '</div></div>' +
      '<label class="check"><input type="checkbox" id="ak-active"' + (entry.is_active === false ? '' : ' checked') + '> Active</label>';
  }

  function readForm() {
    return {
      email: U.val('ak-email'),
      role: U.val('ak-role'),
      key: U.val('ak-key'),
      is_active: U.checked('ak-active'),
      max_connections: parseInt(U.val('ak-maxc') || '1', 10) || 1,
    };
  }

  function wireForm() {
    const gen = document.getElementById('ak-gen');
    if (gen) gen.addEventListener('click', async function () {
      try {
        const r = await U.api('/api/api-keys/generate', { method: 'POST' });
        document.getElementById('ak-key').value = r.key;
      } catch (e) { U.toast(e.message, 'err'); }
    });
  }

  function openAdd() {
    U.openModal({
      title: 'Add API key',
      bodyHtml: formHtml({ is_active: true, max_connections: 10 }, data.roles, false),
      okText: 'Add',
      onOk: async function () {
        await U.api('/api/api-keys', { method: 'POST', body: readForm() });
        U.toast('API key added', 'ok');
        await reload();
      },
    });
    wireForm();
  }

  function openEdit(index, entry) {
    U.openModal({
      title: 'Edit API key — ' + (entry.email || entry.role || ('#' + index)),
      bodyHtml: formHtml(entry, data.roles, true),
      okText: 'Save',
      onOk: async function () {
        await U.api('/api/api-keys/' + index, { method: 'PUT', body: readForm() });
        U.toast('API key saved', 'ok');
        await reload();
      },
    });
    wireForm();
  }

  async function remove(index, entry) {
    if (!window.confirm('Delete API key for ' + (entry.email || '#' + index) + '?')) return;
    try {
      await U.api('/api/api-keys/' + index, { method: 'DELETE' });
      U.toast('API key deleted', 'ok');
      await reload();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  function render() {
    document.getElementById('apikeys-path').textContent = 'file: ' + (data.path || '');
    const body = document.getElementById('apikeys-body');
    if (!data.entries.length) {
      body.innerHTML = '<tr><td colspan="7" class="muted">No API keys yet — click “Add API key”.</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map(function (e, i) {
      const key = String(e.key || '');
      return '<tr>' +
        '<td>' + U.esc(e.email || '') + '</td>' +
        '<td>' + U.esc(e.role || '') + '</td>' +
        '<td><span class="mono-key" id="ak-key-cell-' + i + '">' + U.esc(U.mask(key, 6)) + '</span> ' +
        '<button class="btn btn-sm" data-show="' + i + '">show</button></td>' +
        '<td>' + (e.is_active === false ? '<span class="tag warn">off</span>' : '<span class="tag ok">on</span>') + '</td>' +
        '<td>' + U.esc(e.max_connections) + '</td>' +
        '<td>' + U.esc(e.last_used || '—') + '</td>' +
        '<td class="actions">' +
        '<button class="btn btn-sm" data-edit="' + i + '">Edit</button>' +
        '<button class="btn btn-sm btn-danger" data-del="' + i + '">Delete</button></td></tr>';
    }).join('');

    body.querySelectorAll('[data-show]').forEach(function (b) {
      b.addEventListener('click', function () {
        const i = b.dataset.show;
        const cell = document.getElementById('ak-key-cell-' + i);
        const full = String(data.entries[i].key || '');
        const shown = cell.dataset.shown === '1';
        cell.textContent = shown ? U.mask(full, 6) : full;
        cell.dataset.shown = shown ? '0' : '1';
        b.textContent = shown ? 'show' : 'hide';
      });
    });
    body.querySelectorAll('[data-edit]').forEach(function (b) {
      b.addEventListener('click', function () { openEdit(parseInt(b.dataset.edit, 10), data.entries[parseInt(b.dataset.edit, 10)]); });
    });
    body.querySelectorAll('[data-del]').forEach(function (b) {
      b.addEventListener('click', function () { remove(parseInt(b.dataset.del, 10), data.entries[parseInt(b.dataset.del, 10)]); });
    });
  }

  async function reload() {
    data = await U.api('/api/api-keys');
    render();
  }

  function init() {
    document.getElementById('apikeys-add').addEventListener('click', openAdd);
    U.reloaders.apikeys = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
  }

  window.ApiKeysTab = { init: init, reload: reload };
})();
