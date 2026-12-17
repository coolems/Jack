/* Profiles tab - config/profiles.json CRUD (role permissions). */
(function () {
  'use strict';
  const U = window.ServerUI;
  let data = { entries: [] };
  let libSets = [];
  let toolSets = [];

  async function loadLibSets() {
    try {
      const d = await U.api('/api/blocked-libs');
      libSets = (d.entries || []).map(function (e) { return e.filename; });
    } catch (e) { libSets = []; }
  }

  async function loadToolSets() {
    try {
      const d = await U.api('/api/allowed-tools');
      toolSets = (d.entries || []).map(function (e) { return e.filename; });
    } catch (e) { toolSets = []; }
  }

  function toolsOptions(current) {
    current = current || '';
    let html = '<option value="">(none — no tools)</option>';
    const seen = {};
    toolSets.forEach(function (f) {
      seen[f] = true;
      html += '<option value="' + U.esc(f) + '"' + (f === current ? ' selected' : '') + '>' + U.esc(f) + '</option>';
    });
    if (current && !seen[current]) {
      html += '<option value="' + U.esc(current) + '" selected>' + U.esc(current) + ' (not found)</option>';
    }
    return html;
  }

  function libsOptions(current) {
    current = current || '';
    let html = '<option value="">(none — built-in default blocklist)</option>';
    const seen = {};
    libSets.forEach(function (f) {
      seen[f] = true;
      html += '<option value="' + U.esc(f) + '"' + (f === current ? ' selected' : '') + '>' + U.esc(f) + '</option>';
    });
    if (current && !seen[current]) {
      html += '<option value="' + U.esc(current) + '" selected>' + U.esc(current) + ' (not found)</option>';
    }
    return html;
  }

  function lines(arr) { return (arr || []).join('\n'); }
  function splitLines(text) {
    return String(text || '').split(/\r?\n/).map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
  }

  function formHtml(entry, isEdit) {
    entry = entry || {};
    const allModels = entry.allowed_models === null || entry.allowed_models === undefined;
    return '' +
      '<div class="grid-2">' +
      '<div class="field"><label>Role name</label><input type="text" id="pf-name" value="' + U.esc(entry.name || '') + '"' + (isEdit ? ' disabled' : '') + '></div>' +
      '<div class="field"><label>max_parallel_slots</label><input type="number" id="pf-slots" min="1" value="' + U.esc(entry.max_parallel_slots || 1) + '"></div></div>' +
      '<div class="field"><label>Description</label><input type="text" id="pf-desc" value="' + U.esc(entry.description || '') + '"></div>' +
      '<label class="check"><input type="checkbox" id="pf-all-models"' + (allModels ? ' checked' : '') + '> Allow all models (allowed_models = null)</label>' +
      '<div class="field"><label>Allowed models (one .gguf filename per line)</label>' +
      '<textarea id="pf-models" rows="3">' + U.esc(allModels ? '' : lines(entry.allowed_models)) + '</textarea></div>' +
      '<div class="grid-2">' +
      '<div class="field"><label>OCR model folder</label><input type="text" id="pf-ocr" value="' + U.esc(entry.ocr_model || '') + '"></div>' +
      '<div class="field"><label>python_exec_blocked_libs</label><select id="pf-libs">' + libsOptions(entry.python_exec_blocked_libs || '') + '</select></div></div>' +
      '<div class="field"><label>allowed_tools (allowed-tools set file)</label><select id="pf-tools">' +
      toolsOptions(typeof entry.allowed_tools === 'string' ? entry.allowed_tools : '') + '</select></div>' +
      '<div class="grid-2">' +
      '<div class="field"><label>max_rate_limit (msg/s)</label><input type="number" id="pf-rate" min="0" value="' + U.esc(entry.max_rate_limit !== undefined ? entry.max_rate_limit : 30) + '"></div>' +
      '<div class="field"><label>max_connections</label><input type="number" id="pf-conns" min="1" value="' + U.esc(entry.max_connections || 1) + '"></div></div>' +
      '<label class="check"><input type="checkbox" id="pf-balance"' + (entry.show_provider_balance ? ' checked' : '') + '> show_provider_balance</label>';
  }

  function wireForm() {
    const all = document.getElementById('pf-all-models');
    const ta = document.getElementById('pf-models');
    if (all && ta) {
      const sync = function () { ta.disabled = all.checked; };
      all.addEventListener('change', sync);
      sync();
    }
  }

  function readForm() {
    const all = U.checked('pf-all-models');
    return {
      description: U.val('pf-desc'),
      allowed_models: all ? null : splitLines(U.val('pf-models')),
      max_parallel_slots: parseInt(U.val('pf-slots') || '1', 10) || 1,
      ocr_model: U.val('pf-ocr') || null,
      allowed_tools: U.val('pf-tools'),
      python_exec_blocked_libs: U.val('pf-libs'),
      max_rate_limit: parseInt(U.val('pf-rate') || '0', 10) || 0,
      max_connections: parseInt(U.val('pf-conns') || '1', 10) || 1,
      show_provider_balance: U.checked('pf-balance'),
    };
  }

  async function openAdd() {
    await Promise.all([loadLibSets(), loadToolSets()]);
    U.openModal({
      title: 'Add profile',
      bodyHtml: formHtml({}, false),
      okText: 'Add',
      onOk: async function () {
        const body = readForm();
        body.name = U.val('pf-name');
        if (!body.name) throw new Error('role name is required');
        await U.api('/api/profiles', { method: 'POST', body: body });
        U.toast('Profile added', 'ok');
        await reload();
      },
    });
    wireForm();
  }

  async function openEdit(entry) {
    await Promise.all([loadLibSets(), loadToolSets()]);
    U.openModal({
      title: 'Edit profile — ' + entry.name,
      bodyHtml: formHtml(entry, true),
      okText: 'Save',
      onOk: async function () {
        await U.api('/api/profiles/' + encodeURIComponent(entry.name), { method: 'PUT', body: readForm() });
        U.toast('Profile saved', 'ok');
        await reload();
      },
    });
    wireForm();
  }

  async function remove(entry) {
    if (!window.confirm('Delete profile "' + entry.name + '"?')) return;
    try {
      await U.api('/api/profiles/' + encodeURIComponent(entry.name), { method: 'DELETE' });
      U.toast('Profile deleted', 'ok');
      await reload();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  function render() {
    document.getElementById('profiles-path').textContent = 'file: ' + (data.path || '');
    const body = document.getElementById('profiles-body');
    if (!data.entries.length) {
      body.innerHTML = '<tr><td colspan="8" class="muted">No profiles yet — click “Add profile”.</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map(function (p, i) {
      const models = p.allowed_models === null || p.allowed_models === undefined
        ? '<span class="tag ok">all</span>'
        : U.esc(p.allowed_models.length + ' model(s)');
      const tv = p.allowed_tools;
      const tools = typeof tv === 'string'
        ? (tv ? U.esc(tv) : '<span class="tag">none</span>')
        : U.esc((tv || []).length);
      return '<tr>' +
        '<td><b>' + U.esc(p.name) + '</b></td>' +
        '<td>' + U.esc(p.description || '') + '</td>' +
        '<td>' + models + '</td>' +
        '<td>' + U.esc(p.max_parallel_slots) + '</td>' +
        '<td>' + U.esc(tools) + '</td>' +
        '<td>' + U.esc(p.max_rate_limit) + '</td>' +
        '<td>' + U.esc(p.max_connections) + '</td>' +
        '<td class="actions"><button class="btn btn-sm" data-edit="' + i + '">Edit</button>' +
        '<button class="btn btn-sm btn-danger" data-del="' + i + '">Delete</button></td></tr>';
    }).join('');
    body.querySelectorAll('[data-edit]').forEach(function (b) {
      b.addEventListener('click', function () { openEdit(data.entries[parseInt(b.dataset.edit, 10)]); });
    });
    body.querySelectorAll('[data-del]').forEach(function (b) {
      b.addEventListener('click', function () { remove(data.entries[parseInt(b.dataset.del, 10)]); });
    });
  }

  async function reload() {
    data = await U.api('/api/profiles');
    render();
  }

  function init() {
    document.getElementById('profiles-add').addEventListener('click', openAdd);
    U.reloaders.profiles = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
  }

  window.ProfilesTab = { init: init, reload: reload };
})();
