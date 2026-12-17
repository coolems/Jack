/* Allowed tools tab - config/allowed_tools_*.json CRUD (per-profile tool allowlist sets). */
(function () {
  'use strict';
  const U = window.ServerUI;
  let data = { entries: [], templates: [], available: [], dir: '' };

  function lines(arr) { return (arr || []).join('\n'); }
  function splitLines(text) {
    return String(text || '').split(/[\s,]+/).map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
  }

  function availableNames() {
    return (data.available || []).map(function (t) { return t.name; });
  }

  function availableHtml() {
    const groups = {};
    const order = [];
    (data.available || []).forEach(function (t) {
      const cat = t.category || 'other';
      if (!groups[cat]) { groups[cat] = []; order.push(cat); }
      groups[cat].push(t.name);
    });
    return order.map(function (cat) {
      const names = groups[cat].map(function (n) { return '<code class="tool-name">' + U.esc(n) + '</code>'; }).join(' ');
      return '<div class="tool-cat"><div class="tool-cat-name">' + U.esc(cat) + ' (' + groups[cat].length + ')</div>' +
        '<div class="tool-cat-list">' + names + '</div></div>';
    }).join('') || '<div class="muted">No tools found (CLIENT/tools/builtin not readable).</div>';
  }

  function templateOptions() {
    let html = '<option value="">— empty (admin: ALL tools) —</option>';
    (data.templates || []).forEach(function (t, i) {
      html += '<option value="' + i + '">' + U.esc(t.title) + ' (' + (t.tools || []).length + ' tools)</option>';
    });
    return html;
  }

  function refListHtml() {
    return '<div class="field"><label>Available tools on this system (' + availableNames().length + ')</label>' +
      '<div class="tool-ref mono">' + U.esc(availableNames().join(', ')) + '</div></div>';
  }

  function formHtml(entry, isEdit) {
    entry = entry || {};
    return '' +
      '<div class="grid-2">' +
      '<div class="field"><label>Set name</label><input type="text" id="al-name" placeholder="e.g. team_a" value="' +
      U.esc(isEdit ? (entry.filename || '') : '') + '"' + (isEdit ? ' disabled' : '') + '></div>' +
      (isEdit ? '' : '<div class="field"><label>Start from template</label><select id="al-template">' +
        templateOptions() + '</select></div>') +
      '</div>' +
      '<div class="field"><label>Description</label><input type="text" id="al-desc" value="' +
      U.esc(entry.description || '') + '"></div>' +
      '<div class="field"><label>Allowed tools (one per line)</label>' +
      '<textarea id="al-tools" rows="10" class="mono">' + U.esc(lines(entry.tools)) + '</textarea></div>' +
      '<div class="hint">The file is saved as <b>config/allowed_tools_&lt;name&gt;.json</b>. ' +
      'Leave the list empty to allow ALL tools (admin clean set).</div>' +
      refListHtml();
  }

  function wireForm(isEdit) {
    if (isEdit) return;
    const sel = document.getElementById('al-template');
    const ta = document.getElementById('al-tools');
    const desc = document.getElementById('al-desc');
    if (!sel || !ta) return;
    sel.addEventListener('change', function () {
      const t = (data.templates || [])[parseInt(sel.value, 10)];
      if (!t) { return; }
      ta.value = lines(t.tools);
      if (desc && !desc.value.trim()) desc.value = t.description || '';
    });
  }

  function readForm() {
    return {
      description: U.val('al-desc'),
      tools: splitLines(U.val('al-tools')),
    };
  }

  async function reload() {
    data = await U.api('/api/allowed-tools');
    render();
  }

  function openAdd() {
    U.openModal({
      title: 'Add allowed-tools set',
      bodyHtml: formHtml({}, false),
      okText: 'Add',
      onOk: async function () {
        const body = readForm();
        body.name = U.val('al-name');
        if (!body.name) throw new Error('set name is required');
        const res = await U.api('/api/allowed-tools', { method: 'POST', body: body });
        U.toast('Set created: ' + res.filename, 'ok');
        await reload();
      },
    });
    wireForm(false);
  }

  function openEdit(entry) {
    U.openModal({
      title: 'Edit allowed-tools set — ' + entry.filename,
      bodyHtml: formHtml(entry, true),
      okText: 'Save',
      onOk: async function () {
        const body = readForm();
        await U.api('/api/allowed-tools/' + encodeURIComponent(entry.filename), { method: 'PUT', body: body });
        U.toast('Set saved', 'ok');
        await reload();
      },
    });
    wireForm(true);
  }

  async function remove(entry) {
    if (!window.confirm('Delete allowed-tools set "' + entry.filename + '"?')) return;
    try {
      await U.api('/api/allowed-tools/' + encodeURIComponent(entry.filename), { method: 'DELETE' });
      U.toast('Set deleted', 'ok');
      await reload();
    } catch (e) { U.toast(e.message, 'err'); }
  }

  function render() {
    document.getElementById('al-path').textContent = 'folder: ' + (data.dir || '');
    const avail = document.getElementById('al-available');
    if (avail) avail.innerHTML = availableHtml();
    const cnt = document.getElementById('al-avail-count');
    if (cnt) cnt.textContent = '(' + availableNames().length + ' tools)';

    const body = document.getElementById('al-body');
    if (!data.entries.length) {
      body.innerHTML = '<tr><td colspan="4" class="muted">No allowed-tools sets yet — click “Add allowed-tools set”.</td></tr>';
      return;
    }
    body.innerHTML = data.entries.map(function (e, i) {
      const tools = e.count === 0
        ? '<span class="tag ok">ALL tools</span>'
        : U.esc(e.count + ' tool(s)') + ' <span class="muted">' + U.esc(e.tools.slice(0, 6).join(', ')) +
          (e.count > 6 ? ', …' : '') + '</span>';
      return '<tr>' +
        '<td><b>' + U.esc(e.filename) + '</b></td>' +
        '<td>' + U.esc(e.description || '') + '</td>' +
        '<td>' + tools + '</td>' +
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
    document.getElementById('al-add').addEventListener('click', openAdd);
    U.reloaders.allowedtools = function () { reload().catch(function (e) { U.toast(e.message, 'err'); }); };
  }

  window.AllowedToolsTab = { init: init, reload: reload };
})();
