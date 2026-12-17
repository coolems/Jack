/* COOLEMS SERVER UI - core helpers: API client, modal, toast, tab switching, status. */
(function () {
  'use strict';

  const S = {
    status: null,
    tab: 'dashboard',
    reloaders: {},          // tab name -> async function() (called on tab open)
  };

  // ------------------------------------------------------------------ API

  async function api(path, opts) {
    opts = opts || {};
    const init = { method: opts.method || 'GET', headers: {} };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      const d = data && (data.detail || data.message);
      throw new Error(typeof d === 'string' ? d : (d ? JSON.stringify(d) : ('HTTP ' + res.status)));
    }
    return data;
  }

  // ------------------------------------------------------------------ formatting

  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtBytes(n) {
    n = Number(n || 0);
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(1)) + ' ' + u[i];
  }

  function mask(s, keep) {
    s = String(s || '');
    if (!s) return '';
    keep = keep || 4;
    if (s.length <= keep * 2) return s;
    return s.slice(0, keep) + '…' + s.slice(-keep);
  }

  function val(id) {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  }

  function checked(id) {
    const el = document.getElementById(id);
    return !!(el && el.checked);
  }

  // ------------------------------------------------------------------ toast

  let toastTimer = null;
  function toast(msg, kind) {
    const t = document.getElementById('toast');
    t.textContent = msg;
    t.className = 'toast ' + (kind || '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.add('hidden'); }, kind === 'err' ? 6000 : 3000);
  }

  // ------------------------------------------------------------------ modal

  function closeModal() {
    document.getElementById('modal-backdrop').classList.add('hidden');
  }

  function openModal(opts) {
    document.getElementById('modal-title').textContent = opts.title || '';
    const body = document.getElementById('modal-body');
    body.innerHTML = opts.bodyHtml || '';
    const foot = document.getElementById('modal-foot');
    foot.innerHTML = '';
    const cancel = document.createElement('button');
    cancel.className = 'btn';
    cancel.textContent = opts.cancelText || 'Cancel';
    cancel.onclick = closeModal;
    foot.appendChild(cancel);
    const ok = document.createElement('button');
    ok.className = 'btn btn-primary';
    ok.textContent = opts.okText || 'Save';
    ok.onclick = async function () {
      try {
        ok.disabled = true;
        const r = await opts.onOk(ok);
        if (r !== false) closeModal();
      } catch (e) {
        toast(e.message || String(e), 'err');
      } finally {
        ok.disabled = false;
      }
    };
    foot.appendChild(ok);
    document.getElementById('modal-backdrop').classList.remove('hidden');
    return { okButton: ok, body: body };
  }

  // ------------------------------------------------------------------ tabs

  function tab(name) {
    S.tab = name;
    document.querySelectorAll('.nav-item').forEach(function (b) {
      b.classList.toggle('active', b.dataset.tab === name);
    });
    document.querySelectorAll('.tab-pane').forEach(function (p) {
      p.classList.toggle('active', p.id === 'tab-' + name);
    });
    const titles = { dashboard: 'Dashboard', setup: 'Setup', apikeys: 'Clients API Keys',
      profiles: 'Profiles', blockedlibs: 'Blocked libs (python_exec)',
      allowedtools: 'Allowed tools', servers: 'Servers',
      providers: 'Providers', autostart: 'Auto start providers', logs: 'Logs' };
    document.getElementById('tab-title').textContent = titles[name] || name;
    const fn = S.reloaders[name];
    if (fn) { try { fn(); } catch (e) { toast(e.message, 'err'); } }
  }

  // ------------------------------------------------------------------ global status

  function setRelayPill(relay) {
    const pill = document.getElementById('relay-pill');
    const txt = document.getElementById('relay-pill-text');
    const st = (relay && relay.state) || 'stopped';
    pill.className = 'pill ' + st;
    const labels = { stopped: 'ws server: stopped', starting: 'ws server: starting…',
      running: 'ws server: running', stopping: 'ws server: stopping…', error: 'ws server: error' };
    txt.textContent = labels[st] || ('ws server: ' + st);
  }

  async function refreshStatus() {
    const s = await api('/api/status');
    S.status = s;
    setRelayPill(s.relay);
    document.getElementById('top-backend').textContent = 'backend: ' + s.backend;
    document.getElementById('top-platform').textContent = s.platform + ' · ' + s.ui_mode;
    const badge = document.getElementById('setup-badge');
    if (badge) badge.classList.toggle('hidden', !(s.setup && s.setup.needs_setup));
    return s;
  }

  function init() {
    document.querySelectorAll('.nav-item').forEach(function (b) {
      b.addEventListener('click', function () { tab(b.dataset.tab); });
    });
    document.getElementById('modal-close').addEventListener('click', closeModal);
    document.getElementById('modal-backdrop').addEventListener('mousedown', function (e) {
      if (e.target.id === 'modal-backdrop') closeModal();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeModal();
    });
    if (window.DashboardTab) DashboardTab.init();
    if (window.SetupTab) SetupTab.init();
    if (window.ApiKeysTab) ApiKeysTab.init();
    if (window.ProfilesTab) ProfilesTab.init();
    if (window.BlockedLibsTab) BlockedLibsTab.init();
    if (window.AllowedToolsTab) AllowedToolsTab.init();
    if (window.ServersTab) ServersTab.init();
    if (window.ProvidersTab) ProvidersTab.init();
    if (window.AutoStartTab) AutoStartTab.init();
    if (window.LogsTab) LogsTab.init();

    tab('dashboard');
    refreshStatus().catch(function (e) { toast(e.message, 'err'); });
    setInterval(function () { refreshStatus().catch(function () {}); }, 5000);
  }

  window.ServerUI = {
    init: init, api: api, esc: esc, fmtBytes: fmtBytes, mask: mask, val: val,
    checked: checked, toast: toast, openModal: openModal, closeModal: closeModal,
    tab: tab, refreshStatus: refreshStatus, setRelayPill: setRelayPill, state: S,
    reloaders: S.reloaders,
  };
})();
