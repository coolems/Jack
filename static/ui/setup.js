/* Setup tab - first-run wizard: hardware, per-provider model pickers, downloads, credentials, license. */
(function () {
  'use strict';
  const U = window.ServerUI;

  let statusData = null;
  let pollTimer = null;
  let formVisible = false;

  function stepIcon(st) {
    if (st === 'done') return '✓';
    if (st === 'error') return '✗';
    if (st === 'running') return '…';
    return '○';
  }

  function renderJob(job) {
    if (!job) return '';
    const lines = job.steps.map(function (s) {
      let bar = '';
      if (s.status === 'running' && s.progress && s.progress.total > 0) {
        const pct = Math.min(100, Math.round(100 * s.progress.done / s.progress.total));
        bar = '<div class="progress"><div style="width:' + pct + '%"></div></div>' +
          '<div class="setup-note">' + U.esc(s.progress.label || '') + ' — ' +
          U.fmtBytes(s.progress.done) + ' / ' + U.fmtBytes(s.progress.total) + ' (' + pct + '%)</div>';
      }
      return '<div class="wizard-step ' + U.esc(s.status) + '">' +
        '<div class="st">' + stepIcon(s.status) + '</div>' +
        '<div style="flex:1"><b>' + U.esc(s.title) + '</b>' +
        (s.message ? '<div class="setup-note">' + U.esc(s.message) + '</div>' : '') +
        bar + '</div></div>';
    }).join('');
    let out = '<div class="panel"><div class="panel-head"><h2>Setup progress</h2>' +
      '<span class="tag ' + (job.state === 'done' ? 'ok' : job.state === 'error' ? 'err' : 'warn') + '">' +
      U.esc(job.state) + '</span></div>' + lines;
    if (job.state === 'error' && job.error) {
      out += '<div class="setup-note" style="color:var(--err)">' + U.esc(job.error) + '</div>';
    }
    if (job.state === 'done' && job.result) {
      let models = '';
      (job.result.models || []).forEach(function (m) {
        models += '<div class="k">' + U.esc(m.provider) + ' · ' + U.esc(m.model) + '</div>' +
          '<div class="v mono">' + U.esc(m.path || '') + '</div>';
      });
      out += '<div class="panel" style="margin-top:10px"><div class="panel-head"><h2>Your admin credentials</h2></div>' +
        '<div class="kv"><div class="k">Email</div><div class="v">' + U.esc(job.result.email || '') + '</div>' +
        '<div class="k">API key</div><div class="v"><div class="secret-box">' + U.esc(job.result.api_key || '') + '</div></div>' +
        (models || '<div class="k">Models</div><div class="v">none downloaded</div>') + '</div>' +
        '<div class="setup-note">Saved to config/.api_keys.json. You can rotate it in the Clients API Keys tab.</div></div>';
    }
    out += '</div>';
    return out;
  }

  let hwData = null;
  let modelsData = null;

  function fmtGb(mb) { return (Number(mb || 0) / 1024).toFixed(1) + ' GB'; }

  // License status + button to get the license confirmation again (the one-time link
  // e-mail can be lost). The button re-runs the license check against coolems.com.
  function licenseHtml(st) {
    const lic = (st && st.license) || {};
    if (!lic.choice) return '';
    const isCompany = lic.choice === 'company';
    const who = isCompany ? (lic.company || '') : (lic.email || '');
    const stateTag = lic.confirmed ? '<span class="tag ok">confirmed</span>'
      : '<span class="tag warn">not confirmed yet</span>';
    const label = isCompany ? 'Check license now' : 'Send confirmation e-mail again';
    const hint = isCompany
      ? 'Re-checks the company license with coolems.com now.'
      : 'Lost the confirmation e-mail? Ask coolems.com to send it again' +
        (lic.email ? ' to ' + U.esc(lic.email) : '') + '.';
    return '<div class="panel"><div class="panel-head"><h2>License</h2>' + stateTag + '</div>' +
      '<div class="kv"><div class="k">Use</div><div class="v">' +
      (isCompany ? 'Company / commercial' : 'Private (individual)') + '</div>' +
      '<div class="k">' + (isCompany ? 'Company' : 'E-mail') + '</div><div class="v">' +
      U.esc(who || '—') + '</div></div>' +
      '<div class="hint">' + hint + '</div>' +
      '<div class="row"><button class="btn" id="lic-resend">' + U.esc(label) + '</button>' +
      '<span class="setup-note" id="lic-resend-note"></span></div></div>';
  }

  async function resendLicense() {
    const btn = document.getElementById('lic-resend');
    const note = document.getElementById('lic-resend-note');
    if (btn) btn.disabled = true;
    if (note) note.textContent = 'Contacting coolems.com…';
    try {
      const r = await U.api('/api/setup/license/resend', { method: 'POST' });
      U.toast(r.message || 'Done', 'ok');
      if (note) note.textContent = r.message || '';
      await reload();
    } catch (e) {
      U.toast(e.message, 'err');
      if (note) note.textContent = e.message;
      if (btn) btn.disabled = false;
    }
  }

  function hardwareHtml(hw, st) {
    hw = hw || {};
    const gpus = hw.gpus || [];
    let html = '<div class="panel"><div class="panel-head"><h2>Hardware</h2>' +
      '<span class="muted">live · refreshed every 5 s</span></div>';
    if (!gpus.length) {
      html += '<div class="setup-note">No NVIDIA GPU detected — CPU mode. ' +
        (hw.cpu ? U.esc(hw.cpu.name || '') + ' · ' + (hw.cpu.logical_cores || '?') + ' threads' : '') + '</div>';
    } else {
      html += '<table class="table"><thead><tr><th>#</th><th>GPU</th><th>Arch</th><th>VRAM</th>' +
        '<th>Used</th><th>Load</th><th>Free</th></tr></thead><tbody>';
      gpus.forEach(function (g) {
        const used = Number(g.used_mb || 0);
        const vram = Number(g.vram_mb || 0);
        const pct = vram > 0 ? Math.round(100 * used / vram) : 0;
        html += '<tr><td>' + U.esc(g.index) + '</td><td>' + U.esc(g.name) + '</td>' +
          '<td>' + U.esc(g.arch === 'blackwell' ? 'Blackwell' : 'other') + '</td>' +
          '<td>' + U.esc(fmtGb(vram)) + '</td>' +
          '<td>' + U.esc(fmtGb(used)) + ' (' + pct + '%)' +
          '<div class="progress"><div style="width:' + pct + '%"></div></div></td>' +
          '<td>' + U.esc(Math.round(Number(g.util_pct || 0)) + '%') + '</td>' +
          '<td>' + U.esc(fmtGb(vram - used)) + '</td></tr>';
      });
      html += '</tbody></table>';
    }
    const ram = hw.ram || {};
    const ramPct = ram.total_mb ? Math.round(100 * ram.used_mb / ram.total_mb) : 0;
    html += '<div class="kv" style="margin-top:8px">' +
      '<div class="k">RAM</div><div class="v">' + U.esc(fmtGb(ram.used_mb)) + ' used / ' +
      U.esc(fmtGb(ram.total_mb)) + ' total (' + ramPct + '%)' +
      '<div class="progress"><div style="width:' + ramPct + '%"></div></div></div>' +
      '<div class="k">CPU</div><div class="v">' + U.esc((hw.cpu && hw.cpu.name) || 'unknown') +
      ' · ' + U.esc((hw.cpu && hw.cpu.logical_cores) || '?') + ' logical cores</div>' +
      '<div class="k">OS</div><div class="v">' + U.esc(hw.os || '') + '</div>' +
      '<div class="k">Tier ' + U.esc((st && st.tier && st.tier.id) || '') + '</div><div class="v">' +
      U.esc((st && st.tier && st.tier.note) || '') + '</div>' +
      '</div></div>';
    return html;
  }

  // One dropdown per provider kind (best model first). A checkbox in front selects the
  // group; every checked provider's model is downloaded by the wizard.
  function modelsHtml(m) {
    if (!m) return '';
    const groups = m.choices || [];
    const rec = m.recommended || {};
    let html = '<div class="panel"><div class="panel-head"><h2>Models</h2>' +
      '<span class="muted">providers for this machine: ' + U.esc((m.providers || []).join(', ')) + '</span></div>';
    if (rec.label) {
      html += '<div class="setup-note">Best model for this machine (chosen on every server start): <b>' +
        U.esc(rec.label) + '</b>' + (rec.provider ? ' · provider ' + U.esc(rec.provider) : '') +
        (rec.reason ? ' — ' + U.esc(rec.reason) : '') + '</div>';
    }
    groups.forEach(function (g) {
      const opts = (g.models || []).map(function (r) {
        return '<option value="' + U.esc(r.value) + '"' +
          (r.value === g.default ? ' selected' : '') +
          ' data-size="' + U.esc(r.size) + '" data-fits="' + (r.fits ? '1' : '0') +
          '" data-vram="' + (r.in_vram ? '1' : '0') + '" data-url="' + U.esc(r.url || '') + '"' +
          ' data-path="' + U.esc(r.path || '') + '" data-filename="' + U.esc(r.filename || '') + '">' +
          U.esc(r.label + (r.recommended ? '  ★ best' : '') + ' — ' + r.size) + '</option>';
      }).join('');
      html += '<div class="model-choice">' +
        '<label class="check"><input type="checkbox" data-model-check="' + U.esc(g.provider) + '"' +
        (g.recommended ? ' checked' : '') + '> <b>' + U.esc(g.title) + '</b>' +
        (g.recommended ? ' <span class="tag ok">auto choice</span>' : '') + '</label>' +
        '<select data-model-select="' + U.esc(g.provider) + '">' + opts + '</select>' +
        '<label class="check"><input type="checkbox" data-model-custom="' + U.esc(g.provider) + '"> ' +
        'Custom model — download from a link instead</label>' +
        '<input type="url" class="hidden" spellcheck="false" data-model-url="' + U.esc(g.provider) + '"' +
        ' placeholder="https://…/model.gguf">' +
        '<label class="check"><input type="checkbox" data-model-skip="' + U.esc(g.provider) + '"> ' +
        'Skip download — I already have the model file (I will copy it there myself)</label>' +
        '<div class="setup-note" data-model-detail="' + U.esc(g.provider) + '"></div>' +
        '</div>';
    });
    if (!groups.length) {
      html += '<div class="setup-note">No provider is available for this machine yet.</div>';
    }
    html += '<div class="field-inline" style="margin-top:8px">' +
      '<label class="check"><input type="checkbox" id="setup-dl-mmproj" checked> Vision projector (mmproj, GGUF providers)</label></div>' +
      ocrHtml(m.ocr) +
      '<div class="setup-note">Checked providers are all downloaded (each with its own dropdown model). ' +
      'Downloads resume where they stopped if interrupted.</div></div>';
    return html;
  }

  // OCR model: checkbox + dropdown (the model in use today is the default) + custom links
  // (model + vision projector).
  function ocrHtml(ocr) {
    const choices = (ocr && ocr.choices) || [];
    const def = (ocr && ocr.default) || '';
    if (!choices.length) return '';
    const opts = choices.map(function (c) {
      return '<option value="' + U.esc(c.value) + '"' + (c.value === def ? ' selected' : '') +
        ' data-size="' + U.esc(c.size || '') + '" data-url="' + U.esc(c.url || '') + '">' +
        U.esc(c.label + ' — ' + (c.size || '')) + '</option>';
    }).join('');
    // The custom link fields are prefilled with the links of the default OCR model in use
    // today, so the user sees where that model comes from and can edit them if needed.
    const defChoice = choices.filter(function (c) { return c.value === def; })[0] || choices[0];
    const durls = (defChoice && defChoice.download_urls) || {};
    return '<div class="model-choice">' +
      '<label class="check"><input type="checkbox" id="setup-dl-ocr" checked> <b>OCR model</b>' +
      ' <span class="tag ok">default</span></label>' +
      '<select id="setup-ocr-select">' + opts + '</select>' +
      '<label class="check"><input type="checkbox" id="setup-ocr-custom"> Custom OCR model — download from links instead</label>' +
      '<input type="url" id="setup-ocr-custom-model" class="hidden" spellcheck="false" value="' + U.esc(durls.model || '') + '" placeholder="https://…/ocr-model.gguf (model)">' +
      '<input type="url" id="setup-ocr-custom-mmproj" class="hidden" spellcheck="false" value="' + U.esc(durls.mmproj || '') + '" placeholder="https://…/mmproj-ocr.gguf (vision projector)">' +
      '<label class="check"><input type="checkbox" id="setup-ocr-skip"> Skip download — I already have the OCR model (I will copy it there myself)</label>' +
      '<div class="setup-note" id="setup-ocr-detail"></div></div>';
  }

  function paintOcr() {
    const sel = document.getElementById('setup-ocr-select');
    const custom = document.getElementById('setup-ocr-custom');
    const skip = document.getElementById('setup-ocr-skip');
    const box = document.getElementById('setup-ocr-detail');
    if (!sel || !box) return;
    const on = !!(custom && custom.checked);
    const skipped = !!(skip && skip.checked);
    sel.disabled = on || skipped;
    const mUrl = document.getElementById('setup-ocr-custom-model');
    const pUrl = document.getElementById('setup-ocr-custom-mmproj');
    if (mUrl) mUrl.classList.toggle('hidden', !on);
    if (pUrl) pUrl.classList.toggle('hidden', !on);
    if (on) {
      const cb = document.getElementById('setup-dl-ocr');
      if (cb) cb.checked = true;
      if (skip) { skip.checked = false; skip.disabled = true; }
      box.innerHTML = 'Custom OCR: both links are downloaded into the OCR folder and set as ' +
        '<b>ocr_model</b> in profiles.json. The links are prefilled with the current default ' +
        'OCR model — edit them to download another model.';
      return;
    }
    if (skip) skip.disabled = false;
    const opt = sel.options[sel.selectedIndex];
    if (!opt) { box.innerHTML = ''; return; }
    if (skipped) {
      const folder = (modelsData && modelsData.ocr && modelsData.ocr.folder) || '';
      box.innerHTML = 'Download skipped — copy the OCR model files into <span class="mono">' +
        U.esc(folder) + '</span>; the wizard will only set <b>ocr_model</b> in profiles.json.';
      return;
    }
    const url = opt.getAttribute('data-url') || '';
    box.innerHTML = 'Size ' + U.esc(opt.getAttribute('data-size')) +
      ' · model + vision projector are downloaded and set as <b>ocr_model</b> in profiles.json' +
      (url ? ' · <a href="' + U.esc(url) + '" target="_blank" rel="noopener">model page</a>' : '');
  }

  function paintChoiceDetail(provider) {
    const sel = document.querySelector('[data-model-select="' + provider + '"]');
    const box = document.querySelector('[data-model-detail="' + provider + '"]');
    if (!sel || !box) return;
    const opt = sel.options[sel.selectedIndex];
    if (!opt) { box.innerHTML = ''; return; }
    const skipCb = document.querySelector('[data-model-skip="' + provider + '"]');
    if (skipCb && skipCb.checked) {
      box.innerHTML = 'Download skipped — copy <b>' + U.esc(opt.getAttribute('data-filename') || opt.value) +
        '</b> into <span class="mono">' + U.esc(opt.getAttribute('data-path') || '') +
        '</span>. The wizard will only configure the provider and the profiles.';
      return;
    }
    const fits = opt.getAttribute('data-fits') === '1';
    const inVram = opt.getAttribute('data-vram') === '1';
    const fitTag = inVram ? '<span class="tag ok">VRAM</span>'
      : (fits ? '<span class="tag warn">RAM spill</span>' : '<span class="tag">does not fit</span>');
    const url = opt.getAttribute('data-url') || '';
    box.innerHTML = 'Size ' + U.esc(opt.getAttribute('data-size')) + ' · ' + fitTag +
      (url ? ' · <a href="' + U.esc(url) + '" target="_blank" rel="noopener">model page</a>' : '');
  }

  function paintHardware() {
    const box = document.getElementById('setup-hw');
    if (!box) return;
    box.innerHTML = hardwareHtml(hwData || {}, statusData);
  }

  function paintCustomToggle(provider) {
    const cb = document.querySelector('[data-model-custom="' + provider + '"]');
    const sel = document.querySelector('[data-model-select="' + provider + '"]');
    const url = document.querySelector('[data-model-url="' + provider + '"]');
    const box = document.querySelector('[data-model-detail="' + provider + '"]');
    const skip = document.querySelector('[data-model-skip="' + provider + '"]');
    const on = !!(cb && cb.checked);
    const skipped = !!(skip && skip.checked);
    if (skip) skip.disabled = on;
    if (url) url.classList.toggle('hidden', !on);
    if (on) {
      if (sel) sel.disabled = true;
      if (skip) skip.checked = false;
      const group = document.querySelector('[data-model-check="' + provider + '"]');
      if (group) group.checked = true;
      if (box) box.innerHTML = 'Custom ' + U.esc(provider) + ' model: the link is downloaded into the ' +
        U.esc(provider) + ' provider folder and wired as its model.';
    } else if (skipped) {
      if (sel) sel.disabled = true;
      const group = document.querySelector('[data-model-check="' + provider + '"]');
      if (group) group.checked = true;
      paintChoiceDetail(provider);
    } else {
      if (sel) sel.disabled = false;
      paintChoiceDetail(provider);
    }
  }

  function paintModels() {
    const box = document.getElementById('setup-models');
    if (!box) return;
    box.innerHTML = modelsHtml(modelsData);
    box.querySelectorAll('[data-model-select]').forEach(function (sel) {
      const provider = sel.getAttribute('data-model-select');
      sel.addEventListener('change', function () { paintChoiceDetail(provider); });
    });
    box.querySelectorAll('[data-model-custom]').forEach(function (cb) {
      const provider = cb.getAttribute('data-model-custom');
      cb.addEventListener('change', function () { paintCustomToggle(provider); });
    });
    box.querySelectorAll('[data-model-skip]').forEach(function (cb) {
      const provider = cb.getAttribute('data-model-skip');
      cb.addEventListener('change', function () { paintCustomToggle(provider); });
    });
    box.querySelectorAll('[data-model-select]').forEach(function (sel) {
      paintCustomToggle(sel.getAttribute('data-model-select'));
    });
    const ocrCustom = document.getElementById('setup-ocr-custom');
    const ocrSel = document.getElementById('setup-ocr-select');
    const ocrSkip = document.getElementById('setup-ocr-skip');
    if (ocrCustom) ocrCustom.addEventListener('change', paintOcr);
    if (ocrSel) ocrSel.addEventListener('change', paintOcr);
    if (ocrSkip) ocrSkip.addEventListener('change', paintOcr);
    paintOcr();
  }

  function selectedModels() {
    const out = [];
    let missing = '';
    document.querySelectorAll('[data-model-check]').forEach(function (cb) {
      if (!cb.checked) return;
      const provider = cb.getAttribute('data-model-check');
      const custom = document.querySelector('[data-model-custom="' + provider + '"]');
      const skip = document.querySelector('[data-model-skip="' + provider + '"]');
      const skipped = !!(skip && skip.checked);
      if (custom && custom.checked) {
        const url = (document.querySelector('[data-model-url="' + provider + '"]') || {}).value || '';
        if (!url.trim()) { missing = provider; return; }
        out.push({ provider: provider, model: '', custom_url: url.trim(), skip: false });
        return;
      }
      const sel = document.querySelector('[data-model-select="' + provider + '"]');
      if (sel && sel.value) out.push({ provider: provider, model: sel.value, skip: skipped });
    });
    if (missing) {
      U.toast('Paste a download link for the custom ' + missing + ' model (or uncheck it).', 'err');
      return null;
    }
    return out;
  }

  async function refreshHardware() {
    try {
      const r = await U.api('/api/setup/hardware');
      hwData = r.hardware || {};
      paintHardware();
    } catch (e) { /* silent - live panel */ }
  }

  async function refreshModels() {
    try { modelsData = await U.api('/api/setup/models'); paintModels(); } catch (e) { /* silent */ }
  }

  function renderForm(st) {
    return '<div id="setup-hw"></div><div id="setup-models"></div>' +
      '<div class="panel"><div class="panel-head"><h2>Credentials &amp; license</h2></div>' +
      '<div class="grid-2">' +
      '<div class="field"><label>Admin email</label><input type="text" id="setup-email" value="admin@localhost"></div>' +
      '<div class="field"><label>License</label><select id="setup-license">' +
      '<option value="private">Private (individual) — free</option>' +
      '<option value="company">Company / commercial</option></select></div></div>' +
      '<div class="field"><label>License email (private confirmation)</label><input type="text" id="setup-license-email">' +
      '<div class="hint">Use a valid e-mail address — it is used for license confirmation.</div></div>' +
      '<div id="setup-company-box" class="hidden"><div class="grid-2">' +
      '<div class="field"><label>Company name</label><input type="text" id="setup-company"></div>' +
      '<div class="field"><label>Users / seats</label><input type="number" id="setup-users" min="1" value="1"></div></div>' +
      '<div class="field"><label>Request text (optional)</label><textarea id="setup-request" rows="2"></textarea></div></div>' +
      '</div>' +
      '<div class="row" style="margin-top:8px"><button class="btn btn-primary" id="setup-start">Start setup</button>' +
      '<span class="setup-note">An admin API key is generated and saved to config/.api_keys.json.</span></div>';
  }

  function hideCompany() {
    const sel = document.getElementById('setup-license');
    const box = document.getElementById('setup-company-box');
    if (sel && box) box.classList.toggle('hidden', sel.value !== 'company');
  }

  function wireForm() {
    const sel = document.getElementById('setup-license');
    if (sel) sel.addEventListener('change', hideCompany);
    const btn = document.getElementById('setup-start');
    if (btn) btn.addEventListener('click', startSetup);
    const lr = document.getElementById('lic-resend');
    if (lr) lr.addEventListener('click', resendLicense);
  }

  async function startSetup() {
    const models = selectedModels();
    if (models === null) return;
    if (!models.length && !window.confirm(
      'No model is checked — start setup without downloading any model?')) {
      return;
    }
    const ocrOn = U.checked('setup-dl-ocr');
    const ocrCustom = ocrOn && U.checked('setup-ocr-custom');
    const ocrModelUrl = (U.val('setup-ocr-custom-model') || '').trim();
    const ocrMmprojUrl = (U.val('setup-ocr-custom-mmproj') || '').trim();
    if (ocrCustom && (!ocrModelUrl || !ocrMmprojUrl)) {
      U.toast('Paste both custom OCR links (model + vision projector) or uncheck Custom.', 'err');
      return;
    }
    const body = {
      models: models,
      download_mmproj: U.checked('setup-dl-mmproj'),
      download_ocr: ocrOn,
      ocr_skip: ocrOn && U.checked('setup-ocr-skip'),
      ocr_model: ocrOn && !ocrCustom ? (U.val('setup-ocr-select') || '') : '',
      ocr_custom_model_url: ocrCustom ? ocrModelUrl : '',
      ocr_custom_mmproj_url: ocrCustom ? ocrMmprojUrl : '',
      email: U.val('setup-email') || 'admin@localhost',
      license_choice: U.val('setup-license') || 'private',
      license_email: U.val('setup-license-email') || '',
      company: U.val('setup-company') || '',
      users_requested: parseInt(U.val('setup-users') || '0', 10) || 0,
      request_text: U.val('setup-request') || '',
    };
    try {
      const r = await U.api('/api/setup/start', { method: 'POST', body: body });
      statusData.job = r.job;
      render();
      startPolling();
    } catch (e) {
      U.toast(e.message, 'err');
    }
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(async function () {
      try {
        const r = await U.api('/api/setup/job');
        const prev = statusData.job;
        statusData.job = r.job;
        if (r.job && r.job.state !== 'running') {
          clearInterval(pollTimer); pollTimer = null;
          if (r.job.state === 'done' && (!prev || prev.state === 'running')) {
            U.toast('Setup complete', 'ok');
            try { await U.api('/api/runtime/start', { method: 'POST' }); } catch (e) { /* shown in dashboard */ }
          }
          reload();
        } else {
          render();
        }
      } catch (e) {
        clearInterval(pollTimer); pollTimer = null;
        U.toast(e.message, 'err');
      }
    }, 800);
  }

  function render() {
    const st = statusData || {};
    const root = document.getElementById('setup-root');
    const job = st.job;

    if (job && job.state === 'running') { root.innerHTML = renderJob(job); return; }

    let html = '';
    if (job && (job.state === 'done' || job.state === 'error')) html += renderJob(job);

    if (st.needs_setup) {
      html += renderForm(st);
    } else if (!formVisible) {
      const chk = st.checks || {};
      html += '<div class="panel"><div class="panel-head"><h2>Setup is complete</h2>' +
        '<button class="btn" id="setup-again">Run setup again</button></div>' +
        '<div class="kv"><div class="k">API key</div><div class="v">' + (chk.api_key ? '✓ configured' : '✗ missing') + '</div>' +
        '<div class="k">llama.cpp binary</div><div class="v">' + (chk.llama_binary ? '✓ installed' : 'not installed') + '</div>' +
        '<div class="k">Basalt engine</div><div class="v">' + (chk.basalt_binary ? '✓ installed' : 'not installed') + '</div>' +
        '<div class="k">Models on disk</div><div class="v">' + U.esc((chk.models || []).join(', ') || 'none') + '</div>' +
        '<div class="k">' + ((chk.models_dirs || []).length > 1 ? 'Models dirs' : 'Models dir') + '</div>' +
        '<div class="v">' + U.esc((chk.models_dirs || [chk.models_root || '']).join(', ')) + '</div></div></div>';
    } else {
      html += renderForm(st);
    }
    html += licenseHtml(st);
    root.innerHTML = html;
    paintHardware();
    paintModels();
    wireForm();
    const again = document.getElementById('setup-again');
    if (again) again.addEventListener('click', function () { formVisible = true; render(); });
  }

  async function reload() {
    try {
      statusData = await U.api('/api/setup/status');
    } catch (e) {
      document.getElementById('setup-root').innerHTML =
        '<div class="panel">Setup status failed: ' + U.esc(e.message) + '</div>';
      return;
    }
    if (statusData.needs_setup || formVisible) {
      await Promise.all([refreshHardware(), refreshModels()]);
    }
    render();
    if (statusData.job && statusData.job.state === 'running') startPolling();
  }

  function init() {
    U.reloaders.setup = function () { reload(); refreshHardware(); };
    setInterval(refreshHardware, 5000);
  }

  window.SetupTab = { init: init, reload: reload };
})();
