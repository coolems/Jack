/* Blocked libs tab - config/blocked_libs_*.json CRUD (python_exec blocked modules sets). */
(function () {
  'use strict';
  const U = window.ServerUI;
  let data = { entries: [], templates: [], dir: '' };

  function lines(arr) { return (arr || []).join('\n'); }
  function splitLines(text) {
    return String(text || '').split(/[\s,]+/).map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
  }

  function templateOptions() {
    let html = '<option value="">— empty (admin: no restrictions) —</option>';
    (data.templates || []).forEach(function (t, i) {
      html += '<option value="' + i + '">' + U.esc(t.title) + ' (' + (t.modules || []).length + ' modules)</option>';
    });
    return html;
  }

  function formHtml(entry, isEdit) {
    entry = entry || {};
    return '' +
      '<div class="grid-2">' +
      '<div class="field"><label>Set name</label><input type="text" id="bl-name" placeholder="e.g. team_a" value="' +
      U.esc(isEdit ? (entry.filename || '') : '') + '"' + (isEdit ? ' disabled' : '') + '></div>' +
      (isEdit ? '' : '<div class="field"><label>Start from template</label><select id="bl-template">' +
        templateOptions() + '</select></div>') +
      '</div>' +
      '<div class="field"><label>Description</label><input type="text" id="bl-desc" value="' +
      U.esc(entry.description || '') + '"></div>' +
      '<div class="field"><label>Blocked modules (one per line)</label>' +
      '<textarea id="bl-modules" rows="10" class="mono">' + U.esc(lines(entry.modules)) + '</textarea></div>' +
      '<div class="hint">The file is saved as <b>config/blocked_libs_&lt;name&gt;.json</b>. ' +
      'Leave the list empty for NO restrictions (admin clean set).</div>';
  }

  function wireForm(isEdit) {
    if (isEdit) return;
    const sel = document.getElementById('bl-template');
    const ta = document.getElementById('bl-modules');
    const desc = document.getElementById('bl-desc');
    if (!sel || !ta) return;
    sel.addEventListener('change', function () {
      const t = (data.templates || [])[parseInt(sel.value, 10)];
      if (!t) { return; }
      ta.value = lines(t.modules);
      if (desc && !desc.value.trim()) desc.value = t.description || '';
    });
  }

  function readForm() {
    return {
      description: U.val('bl-desc'),
      modules: splitLines(U.val('bl-modules')),
    };
  }

  async function reload() {
    data = await U.api('/api/blocked-libs');
    render();
  }

  function openAdd() {
    U.openModal({
      title: 'Add blocked-libs set',
      bodyHtml: formHtml({}, false),
      okText: 'Add',
      onOk: async function () {
        const body = readForm();
        body.name = U.val('bl-name');
        if (!body.name) throw new Error('set name is required');
        const res = await U.api('/api/blocked-libs', { method: 'POST', body: body });
        U.toast('Set created: ' + res.filename, 'ok');
        await reload();
      },
    });
    wireForm(false);
  }

  function openEdit(entry) {
    U.openModal({
      title: 'Edit blocked-libs set — ' + entry.filename,
      bodyHtml: formHtml(entry, true),
      okText: 'Save',
      onOk: async function () {
        const body = readForm();
        await U.api('/api/blocked-libs/' + encodeURIComponent(entry.filename), { method: 'PUT', body: body });
        U.toast('Set saved', 'ok');
        await reload();
      },
    });
    wireForm(true);
  }

  async function remove(entry) {
    if (!window.confirm('Delete blocked-libs set "' + entry.filename + '"?')) return;
    try {
      await U.api('/api/blocked-libs/' + encodeURIComponent(entry.filename), { method: 'DELETE' });
      U.toast('Set deleted', 'ok');
      await reload();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  function render() {
    document.getElementById('bl-path').textContent = 'folder: ' + (data.dir || '');
    const body = document.getElementById('bl-body');
    if (!data.entries.length) {
      body.innerHTML = '<tr><td colspan="4" class="muted">No blocked-libs sets yet — click “Add blocked-libs set”.</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map(function (e, i) {
      const mods = e.count === 0
        ? '<span class="tag ok">none — no restrictions</span>'
        : U.esc(e.count + ' module(s)') + ' <span class="muted">' + U.esc(e.modules.slice(0, 6).join(', ')) +
          (e.count > 6 ? ', …' : '') + '</span>';
      return '<tr>' +
        '<td><b>' + U.esc(e.filename) + '</b></td>' +
        '<td>' + U.esc(e.description || '') + '</td>' +
        '<td>' + mods + '</td>' +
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

  function init() {
    document.getElementById('bl-add').addEventListener('click', openAdd);
    U.reloaders.blockedlibs = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
  }

  window.BlockedLibsTab = { init: init, reload: reload };
})();
