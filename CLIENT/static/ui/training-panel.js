/*
 * training-panel.js - server-side model training panel (2026-11-28).
 *
 * The panel is a right-side rail (sibling of the Files panel) that drives the SERVER
 * training API through same-origin /api/training/* (proxied by CLIENT/app/routers/training).
 * Only one of Files / Training is open at a time because both relocate the shared
 * #headerActions group into their own tools slot.
 *
 * Loads AFTER files-panel.js so it can reuse its global relocateHeaderActionsToInputArea()
 * and wrap window.toggleFilesPanel() for mutual exclusion.
 */

(function () {
    'use strict';

    if (typeof window.COQ !== 'object') window.COQ = {};
    if (typeof window.COQ.training === 'object') return; // idempotent
    window.COQ.training = true;

    var state = {
        open: false,
        gpuTimer: null,
        jobsTimer: null,
        presets: [],
        jobs: [],
        methods: [],
        selectedJobId: '',
    };

    // ---------------------------------------------------------------------
    // Header-actions relocation (mirrors files-panel.js)
    // ---------------------------------------------------------------------
    function _getHeaderActions() { return document.getElementById('headerActions'); }
    function _getTrainingTools() { return document.getElementById('trainingPanelTools'); }
    function _getInputSideBar() { return document.getElementById('inputSideBar'); }

    function _relocateIntoTraining() {
        var actions = _getHeaderActions();
        var tools = _getTrainingTools();
        if (!actions || !tools) return;
        actions.classList.remove('in-files-panel');
        actions.classList.add('in-training-panel');
        tools.appendChild(actions);
        var slot = _getInputSideBar();
        if (slot) slot.classList.add('is-empty');
    }

    function _relocateToInputArea() {
        var actions = _getHeaderActions();
        var slot = _getInputSideBar();
        if (!actions || !slot) return;
        actions.classList.remove('in-training-panel');
        slot.appendChild(actions);
        slot.classList.remove('is-empty');
    }

    // ---------------------------------------------------------------------
    // Small helpers
    // ---------------------------------------------------------------------
    function _fmtSize(bytes) {
        if (bytes == null || isNaN(bytes)) return '';
        var n = Number(bytes);
        if (n < 1024) return n + ' B';
        if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
        if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
        return (n / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
    }
    function _esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function _val(id) { var e = document.getElementById(id); return e ? e.value.trim() : ''; }

    async function _json(path, opts) {
        var resp = await fetch('/api/training' + path, opts);
        var body = null;
        try { body = await resp.json(); } catch (e) { /* non-json */ }
        if (!resp.ok) {
            var detail = (body && body.detail) ? body.detail : ('HTTP ' + resp.status);
            throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
        }
        return body;
    }

    function _notify(msg, kind) {
        if (typeof window.notify === 'function') { window.notify(msg, kind); }
        else { console.log('[training]', msg); }
    }

    // ---------------------------------------------------------------------
    // Body skeleton
    // ---------------------------------------------------------------------
    // ID, label, help, control, config key (if any), initial value.
    var trainFields = [
        ['tPreset', 'Preset', 'Choose a starting configuration, then adjust individual fields.', [], ''],
        ['tBaseModel', 'Base model', 'Use a Hugging Face repository or server-side model directory.', 'text', 'base_model', ''],
        ['tMethod', 'Method', 'How much of the model you touch. QLoRA = 4-bit base + adapter (lowest VRAM); LoRA = bf16 base + adapter; FFT = all weights trained (no adapter, needs a big card).', 'dynamic-select', 'method'],
        ['tEpochs', 'Epochs', 'Full passes over the dataset. Start with 1–3 to limit overfitting.', 'number', 'epochs', 2],
        ['tLr', 'Learning rate', 'Size of each update; 0.0002 is a typical LoRA starting point.', 'number', 'learning_rate', 0.0002],
        ['tBatch', 'Batch size', 'Examples per GPU step. Lower this if GPU memory runs out.', 'number', 'per_device_train_batch_size', 2],
        ['tAccum', 'Accumulation', 'Steps per update; multiply by batch size for the effective batch.', 'number', 'gradient_accumulation_steps', 4],
        ['tRank', 'Rank', 'Adapter capacity; 8–32 is a typical range.', 'number', 'r', 16],
        ['tAlpha', 'Alpha', 'Adapter scaling; start at rank or twice rank.', 'number', 'lora_alpha', 16],
        ['tSeq', 'Sequence length', 'Maximum tokens per example. Longer sequences need more memory.', 'number', 'max_seq_length', 2048],
        ['tSaveSteps', 'Save every (steps)', 'Checkpoint frequency. 0 disables checkpoints (save only at the end).', 'number', 'save_steps', 200],
        ['tKeepLast', 'Keep last checkpoints', 'How many recent checkpoints to retain on disk.', 'number', 'keep_last', 2],
        ['tResume', 'Resume from', 'Checkpoint to resume from: empty, "auto", or a path.', 'text', 'resume_from', ''],
        ['tDataset', 'Dataset (.jsonl)', 'Enter the dataset path on the server, relative to the training root or absolute.', 'text', 'dataset_path', '']
    ];
    function renderField(f) {
        var id = f[0];
        var control = Array.isArray(f[3]) ? '<select id="' + id + '">' + f[3].map(function (v) {
            return '<option value="' + v + '">' + v + '</option>';
        }).join('') + '</select>' : f[3] === 'dynamic-select' ? '<select id="' + id + '"></select>' :
            '<input id="' + id + '" type="' + f[3] + '"' +
            (f[3] === 'number' ? (id === 'tLr' ? ' min="0.00000001" step="any"' : ' min="1" step="1"') : '') +
            ' value="' + f[5] + '" required>';
        return '<div class="training-field" id="' + id + 'Row"><label for="' + id + '">' + f[1] + '</label>' + control +
            '<span class="hint">' + f[2] + '</span>' +
            (id === 'tMethod' ? '<div id="tMethodInfo"></div>' : '') + '</div>';
    }
    function _renderBody() {
        var body = document.getElementById('trainingBody');
        if (!body) return;
        body.innerHTML =
            '<div class="training-status-block" id="tStatus">' +
            '  <div class="training-status-row"><span class="label">GPU</span>' +
            '    <span class="value" id="tGpuLabel">…</span></div>' +
            '  <div class="gpu-bar"><div class="gpu-bar-fill" id="tGpuFill"></div></div>' +
            '  <div class="training-status-row"><span class="label">VRAM</span>' +
            '    <span class="value" id="tVramLabel">…</span></div>' +
            '  <div class="training-status-row"><span class="label">Runtime</span>' +
            '    <span id="tRuntimeBadge"></span></div>' +
            '  <div id="tRuntimeBox"></div>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Train</div>' +
            '<div class="training-form">' + trainFields.map(renderField).join('') + '</div>' +
            '  <div id="tVramGate"></div>' +
            '  <button class="training-btn primary" id="tStartBtn">Start training</button>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Jobs</div>' +
            '  <div class="training-jobs" id="tJobs"><div class="training-status-row">No jobs yet</div></div>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Upload training files</div>' +
            '  <div class="training-upload" id="tUpload">Drop a dataset or artifact here, or click to choose</div>' +
            '  <input type="file" id="tUploadInput" style="display:none">' +
            '  <div class="hint" id="tUploadHint"></div>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Datasets</div>' +
            '  <div class="training-files" id="tDatasets"><div class="hint">Loading…</div></div>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Romanian full-duplex speech (Haru)</div>' +
            '  <label>Uploaded window ZIP filename <input id="tHaruZip" placeholder="romanian-windows.zip"></label>' +
            '  <label>Speech epochs <input type="number" min="1" max="100" value="1" id="tHaruEpochs"></label>' +
            '  <button class="training-btn" id="tHaruStart">Train speech on server</button>' +
            '</div><div class="training-section">' +
            '  <div class="training-section-title">Teacher (generate dataset)</div>' +
            '  <div class="training-field"><label>Endpoint</label>' +
            '    <input type="text" id="tTeacherEndpoint" placeholder="http://127.0.0.1:8123/v1"></div>' +
            '  <div class="training-field"><label>Model id</label>' +
            '    <input type="text" id="tTeacherModel" placeholder="default"></div>' +
            '  <div class="training-field"><label>Topics (one per line)</label>' +
            '    <textarea id="tTeacherTopics" rows="3" placeholder="fracții&#10;adunare&#10;procente"></textarea></div>' +
            '  <div class="training-field-row">' +
            '    <div class="training-field"><label>Samples / topic</label><input type="number" id="tTeacherSamples" value="25" min="1"></div>' +
            '    <div class="training-field"><label>Output</label><input type="text" id="tTeacherOutput" value="datasets/generated.jsonl"></div>' +
            '  </div>' +
            '  <button class="training-btn" id="tGenerateBtn">Generate dataset</button>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Compare / Eval</div>' +
            '  <div class="training-field"><label>Prompt</label>' +
            '    <textarea id="tComparePrompt" rows="2" placeholder="Cât face 3/4 + 1/6?"></textarea></div>' +
            '  <div class="training-field-row">' +
            '    <div class="training-field"><label>Model A</label><input type="text" id="tCompareA" value="base"></div>' +
            '    <div class="training-field"><label>Endpoint A</label><input type="text" id="tCompareEndpointA" placeholder="http://127.0.0.1:8123/v1"></div>' +
            '  </div>' +
            '  <div class="training-field-row">' +
            '    <div class="training-field"><label>Model B</label><input type="text" id="tCompareB" value="trained"></div>' +
            '    <div class="training-field"><label>Endpoint B</label><input type="text" id="tCompareEndpointB" placeholder="http://127.0.0.1:8124/v1"></div>' +
            '  </div>' +
            '  <button class="training-btn" id="tCompareBtn">Run comparison</button>' +
            '  <div class="training-files" id="tCompareResult"></div>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Save / Export</div>' +
            '  <div class="training-field"><label>Trained job</label><select id="tExportJob"></select></div>' +
            '  <div class="training-field"><label>Output form</label>' +
            '    <select id="tExportMethod">' +
            '      <option value="adapter">LoRA adapter (small, reusable)</option>' +
            '      <option value="gguf" selected>Merged → GGUF (run in Jack / v_02)</option>' +
            '      <option value="merged">Merged bf16 (lossless master)</option>' +
            '    </select></div>' +
            '  <div class="training-field" id="tQuantRow"><label>Quant (GGUF only)</label>' +
            '    <select id="tQuant"><option value="q6_k">Q6_K</option><option value="q5_k_m">Q5_K_M</option>' +
            '      <option value="q4_k_m">Q4_K_M</option><option value="q8_0">Q8_0</option></select></div>' +
            '  <div class="hint">adapter ≈ 50–150 MB · merged bf16 ≈ 18 GB (9B) · GGUF Q6_K ≈ 9 GB. Q6_K is an export quant, not the training precision (training runs bf16).</div>' +
            '  <button class="training-btn" id="tExportBtn">Export</button>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Download results</div>' +
            '  <div class="training-field-row">' +
            '    <div class="training-field"><label>Folder</label>' +
            '      <input type="text" id="tFolder" placeholder="jobs/job_…"></div>' +
            '  </div>' +
            '  <button class="training-btn" id="tListBtn">List files</button>' +
            '  <div class="training-files" id="tFiles"></div>' +
            '</div>';
    }

    // ---------------------------------------------------------------------
    // Status polling
    // ---------------------------------------------------------------------
    async function _pollStatus() {
        if (!state.open) return;
        try {
            var health = await _json('/health');
            var gpu = health.gpu || {};
            _renderGpu(gpu);
            _renderRuntime(health.training);
        } catch (e) {
            _setGpuOffline();
        }
    }

    function _renderGpu(gpu) {
        var label = document.getElementById('tGpuLabel');
        var fill = document.getElementById('tGpuFill');
        var vram = document.getElementById('tVramLabel');
        if (gpu && gpu.available && gpu.gpus && gpu.gpus.length) {
            var g = gpu.gpus[0];
            var pct = gpu.total_mb ? Math.round(gpu.used_mb / gpu.total_mb * 100) : 0;
            if (label) label.textContent = g.name + ' · ' + gpu.util_percent + '% util' + (g.temp_c != null ? ' · ' + g.temp_c + '°C' : '');
            if (fill) fill.style.width = Math.min(100, pct) + '%';
            if (vram) vram.textContent = _fmtSize(gpu.used_mb * 1024 * 1024) + ' / ' + _fmtSize(gpu.total_mb * 1024 * 1024) + ' used';
        } else {
            if (label) label.textContent = 'No GPU detected';
            if (fill) fill.style.width = '0%';
            if (vram) vram.textContent = '—';
        }
    }

    function _setGpuOffline() {
        var label = document.getElementById('tGpuLabel');
        var vram = document.getElementById('tVramLabel');
        if (label) label.textContent = 'Training API offline';
        if (vram) vram.textContent = '—';
        var badge = document.getElementById('tRuntimeBadge');
        if (badge) badge.innerHTML = '<span class="training-badge err">offline</span>';
    }

    function _renderRuntime(tr) {
        var badge = document.getElementById('tRuntimeBadge');
        var box = document.getElementById('tRuntimeBox');
        if (!badge) return;
        if (!tr) { badge.innerHTML = '<span class="training-badge warn">unknown</span>'; if (box) box.innerHTML = ''; return; }
        var setup = tr.setup || {};
        if (tr.available) {
            badge.innerHTML = '<span class="training-badge ok">ready</span>';
            if (box) box.innerHTML = '';
            return;
        }
        if (setup.running) {
            badge.innerHTML = '<span class="training-badge warn">installing…</span>';
            _renderSetupProgress(tr, box);
            return;
        }
        if (setup.error) {
            badge.innerHTML = '<span class="training-badge err">install failed</span>';
            if (box) box.innerHTML = '<div class="training-job-error">' + _esc(setup.error) + '</div>' +
                '<button class="training-btn small" id="tRuntimeRetry">Retry install</button>';
            var retry = document.getElementById('tRuntimeRetry');
            if (retry) retry.onclick = _requestRuntimeSetup;
            return;
        }
        // Missing packages, nothing running: the server auto-starts the build on poll;
        // the button forces it immediately.
        badge.innerHTML = '<span class="training-badge warn">missing: ' + _esc((tr.missing || []).join(', ')) + '</span>';
        if (box) box.innerHTML =
            '<div class="hint">The server builds a dedicated training environment (venv + torch/unsloth/trl — several GB, one time). It starts automatically; you can force it now.</div>' +
            '<button class="training-btn small" id="tRuntimeInstall">Install training runtime</button>';
        var btn = document.getElementById('tRuntimeInstall');
        if (btn) btn.onclick = _requestRuntimeSetup;
    }

    function _renderSetupProgress(tr, box) {
        if (!box) return;
        var stages = tr.stages || {};
        var lines = [];
        var stageNames = { venv: 'Create venv', pip: 'Install packages', model: 'Model' };
        ['venv', 'pip', 'model'].forEach(function (name) {
            var st = stages[name];
            if (!st || (!st.status && !st.packages)) return;
            var head = stageNames[name] + ': ' + (st.status || '…');
            if (st.detail) head += ' — ' + st.detail;
            lines.push('<div class="training-setup-stage ' + _esc(st.status || '') + '">' + _esc(head) + '</div>');
            var pkgs = st.packages || {};
            Object.keys(pkgs).slice(0, 12).forEach(function (k) {
                var p = pkgs[k] || {};
                var pct = p.percent != null ? ' ' + p.percent + '%' : '';
                var size = p.size_bytes ? ' (' + _fmtSize(p.size_bytes) + ')' : '';
                lines.push('<div class="training-setup-pkg">' + _esc(p.name || k) +
                    ' · ' + _esc(p.status || '') + _esc(pct) + _esc(size) + '</div>');
            });
            var keys = Object.keys(pkgs);
            if (keys.length > 12) lines.push('<div class="training-setup-pkg">… ' + (keys.length - 12) + ' more</div>');
        });
        if (!lines.length) lines.push('<div class="hint">Starting install…</div>');
        box.innerHTML = lines.join('');
    }

    async function _requestRuntimeSetup() {
        try {
            await _json('/runtime_setup', { method: 'POST' });
            _notify('Training runtime install started on the server', 'success');
        } catch (e) { _notify('Install request failed: ' + e.message, 'error'); }
        _pollStatus();
    }

    // ---------------------------------------------------------------------
    // Methods (all shown; unavailable ones grayed out with the reason)
    // ---------------------------------------------------------------------
    async function _loadMethods() {
        try {
            var data = await _json('/methods');
            state.methods = data.methods || [];
        } catch (e) { /* keep last */ }
        var sel = document.getElementById('tMethod');
        if (!sel || !state.methods.length) return;
        var previous = sel.value || 'qlora';
        var groups = { weights: [], objective: [] };
        state.methods.forEach(function (m) { (groups[m.axis] || groups.weights).push(m); });
        var html = '';
        [['weights', 'How much of the model you touch'], ['objective', 'What objective you train on']].forEach(function (g) {
            if (!groups[g[0]].length) return;
            html += '<optgroup label="' + g[1] + '">' + groups[g[0]].map(function (m) {
                return '<option value="' + _esc(m.key) + '"' + (m.available ? '' : ' disabled') + '>' +
                    _esc(m.label) + (m.available ? '' : ' — not implemented') + '</option>';
            }).join('') + '</optgroup>';
        });
        sel.innerHTML = html;
        // Never land on a disabled option after a reload.
        var chosen = state.methods.find(function (m) { return m.key === previous && m.available; });
        sel.value = chosen ? previous : 'qlora';
        _renderMethodInfo();
        sel.onchange = _renderMethodInfo;
    }

    function _renderMethodInfo() {
        var sel = document.getElementById('tMethod');
        var box = document.getElementById('tMethodInfo');
        if (!box) return;
        var m = state.methods.find(function (x) { return x.key === (sel && sel.value); });
        if (!m) { box.innerHTML = ''; return; }
        if (!m.available) {
            box.innerHTML = '<div class="training-method-info unavailable"><b>' + _esc(m.label) + ' — not available on this server.</b><br>' +
                _esc(m.description) + '<br><span class="hint">Why: ' + _esc(m.reason || 'not implemented yet') + '</span></div>';
            return;
        }
        box.innerHTML = '<div class="training-method-info"><b>' + _esc(m.label) + '</b><br>' + _esc(m.description) +
            (m.info ? '<br><span class="hint">' + _esc(m.info) + '</span>' : '') + '</div>';
        _syncMethodFields();
    }

    function _syncMethodFields() {
        // LoRA-only knobs (rank/alpha) are irrelevant for FFT - disable them so the
        // form cannot send a meaningless adapter config, and re-enable for QLoRA/LoRA.
        var sel = document.getElementById('tMethod');
        var isFft = sel && sel.value === 'fft';
        ['tRank', 'tAlpha'].forEach(function (id) {
            var el = document.getElementById(id);
            var row = document.getElementById(id + 'Row');
            if (el) el.disabled = isFft;
            if (row) {
                row.style.opacity = isFft ? '0.5' : '';
                if (isFft) row.setAttribute('title', 'Not used by FFT (full model is trained, no adapter)');
                else row.removeAttribute('title');
            }
        });
    }

    // ---------------------------------------------------------------------
    // Presets + jobs
    // ---------------------------------------------------------------------
    async function _loadPresets() {
        try {
            var data = await _json('/presets');
            state.presets = data.presets || [];
            var sel = document.getElementById('tPreset');
            if (!sel) return;
            var firstLoad = !sel.options.length;
            var previous = sel.value;
            sel.innerHTML = '<option value="">Custom…</option>' + state.presets.map(function (p) {
                return '<option value="' + _esc(p.key) + '">' + _esc(p.name) + '</option>';
            }).join('');
            sel.value = firstLoad ? "quick-9b" : previous;
            if (firstLoad) _applyPreset();
            sel.onchange = _applyPreset;
        } catch (e) { /* presets optional */ }
    }

    function _applyPreset() {
        var sel = document.getElementById('tPreset');
        var key = sel ? sel.value : '';
        if (!key) return;
        var p = state.presets.find(function (x) { return x.key === key; });
        if (!p) return;
        trainFields.forEach(function (f) {
            if (p[f[4]] != null) document.getElementById(f[0]).value = p[f[4]];
        });
        _renderMethodInfo();
    }

    async function _loadDatasets() {
        try {
            var data = await _json('/datasets');
            var list = data.datasets || [];
            var box = document.getElementById('tDatasets');
            if (!box) return;
            if (!list.length) { box.innerHTML = '<div class="hint">No datasets yet — upload a .jsonl or use Teacher.</div>'; return; }
            box.innerHTML = list.map(function (d) {
                return '<div class="training-file-row"><span class="name">' + _esc(d.name) + '</span>' +
                    '<span class="size">' + d.rows + ' rows · ' + _fmtSize(d.size) + '</span>' +
                    '<button class="training-btn small" data-use="' + _esc(d.path) + '">Use</button></div>';
            }).join('');
            box.querySelectorAll('button[data-use]').forEach(function (b) {
                b.onclick = function () {
                    var inp = document.getElementById('tDataset');
                    if (inp) inp.value = b.getAttribute('data-use');
                    _notify('Dataset selected: ' + b.getAttribute('data-use'), 'success');
                };
            });
        } catch (e) { /* datasets optional */ }
    }

    async function _pollJobs() {
        if (!state.open) return;
        try {
            var data = await _json('/jobs');
            state.jobs = data.jobs || [];
            _renderJobs();
        } catch (e) { /* keep last */ }
    }

    function _renderJobs() {
        var box = document.getElementById('tJobs');
        if (!box) return;
        if (!state.jobs.length) {
            box.innerHTML = '<div class="training-status-row">No jobs yet</div>';
        } else {
            box.innerHTML = state.jobs.map(function (j) {
                var st = j.state || 'unknown';
                var err = j.error ? '<div class="training-job-error">' + _esc(j.error) + '</div>' : '';
                var actions = '';
                if (st === 'running' || st === 'queued') {
                    actions += '<button class="training-btn small" data-stop="' + _esc(j.job_id) + '">Stop</button>';
                } else {
                    actions += '<button class="training-btn small danger" data-del="' + _esc(j.job_id) + '">Delete</button>';
                }
                actions += '<button class="training-btn small" data-log="' + _esc(j.job_id) + '">Log</button>';
                return '<div class="training-job" data-job="' + _esc(j.job_id) + '">' +
                    '<div class="training-job-top"><span class="training-job-id">' + _esc(j.job_id) + '</span>' +
                    '<span class="training-job-state ' + _esc(st) + '">' + _esc(st) + '</span></div>' +
                    '<div class="training-job-actions">' + actions + '</div>' + err + '</div>';
            }).join('');
        }
        box.querySelectorAll('button[data-stop]').forEach(function (b) {
            b.onclick = function () { _stopJob(b.getAttribute('data-stop')); };
        });
        box.querySelectorAll('button[data-del]').forEach(function (b) {
            b.onclick = function () { _deleteJob(b.getAttribute('data-del')); };
        });
        box.querySelectorAll('button[data-log]').forEach(function (b) {
            b.onclick = function () { _showLog(b.getAttribute('data-log'), b); };
        });
        _refreshExportJobs();
    }

    function _refreshExportJobs() {
        var sel = document.getElementById('tExportJob');
        if (!sel) return;
        var previous = sel.value;
        var done = state.jobs.filter(function (j) { return j.kind === 'train' && j.state === 'done'; });
        sel.innerHTML = done.length
            ? done.map(function (j) { return '<option value="' + _esc(j.job_id) + '">' + _esc(j.job_id) + '</option>'; }).join('')
            : '<option value="">(no completed jobs)</option>';
        if (done.some(function (j) { return j.job_id === previous; })) sel.value = previous;
        state.selectedJobId = sel.value;
    }

    // ---------------------------------------------------------------------
    // Actions
    // ---------------------------------------------------------------------
    async function _startJob() {
        var base = _val('tBaseModel');
        var dataset = _val('tDataset');
        if (!base) { _notify('Base model is required', 'warning'); return; }
        if (!dataset) { _notify('Dataset path is required', 'warning'); return; }
        var preset = state.presets.find(function (p) { return p.key === _val('tPreset'); });
        var config = Object.assign({}, preset || {});
        delete config.key;
        delete config.name;
        for (var f of trainFields) {
            if (!f[4]) continue;
            var el = document.getElementById(f[0]);
            if (!el.reportValidity()) return;
            config[f[4]] = f[3] === 'number' ? Number(el.value) : el.value.trim();
        }
        config.load_in_4bit = config.method === 'qlora';
        var methodDef = state.methods.find(function (m) { return m.key === config.method; });
        if (methodDef && !methodDef.available) {
            _notify(methodDef.label + ' is not implemented on this server: ' + (methodDef.reason || ''), 'warning');
            return;
        }

        // VRAM start gate: check free VRAM before launching, warn if too tight.
        try {
            var gate = await _json('/gpu_check', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ config: config }),
            });
            var gateEl = document.getElementById('tVramGate');
            if (gateEl) {
                gateEl.innerHTML = gate.ok
                    ? '<span class="training-badge ok">VRAM ok · need ~' + gate.need_gb + ' GB, free ~' + gate.free_gb + ' GB</span>'
                    : '<span class="training-badge warn">' + _esc(gate.message) + '</span>';
            }
            if (gate.available && !gate.ok) {
                var proceed = confirm(gate.message + '\n\nStart anyway?');
                if (!proceed) { if (btn) { btn.disabled = false; btn.textContent = 'Start training'; } return; }
            }
        } catch (e) { /* gate is advisory only */ }

        var btn = document.getElementById('tStartBtn');
        if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
        try {
            var res = await _json('/jobs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kind: 'train', config: config }),
            });
            _notify('Training job started: ' + res.job_id, 'success');
            _pollJobs();
        } catch (e) {
            _notify('Failed to start: ' + e.message, 'error');
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = 'Start training'; }
        }
    }

    async function _stopJob(id) {
        try { await _json('/jobs/' + encodeURIComponent(id) + '/stop', { method: 'POST' }); }
        catch (e) { _notify('Stop failed: ' + e.message, 'error'); }
        _pollJobs();
    }

    async function _deleteJob(id) {
        try { await _json('/jobs/' + encodeURIComponent(id), { method: 'DELETE' }); }
        catch (e) { _notify('Delete failed: ' + e.message, 'error'); }
        _pollJobs();
    }

    async function _showLog(id, btn) {
        var box = btn.closest('.training-job');
        if (!box) return;
        var existing = box.querySelector('.training-job-log');
        if (existing) { existing.remove(); return; }
        try {
            var data = await _json('/jobs/' + encodeURIComponent(id) + '/events?after=0&limit=200');
            var log = (data.events || []).map(function (e) {
                return e.message || e.type || JSON.stringify(e);
            }).join('\n');
            var div = document.createElement('div');
            div.className = 'training-job-log';
            div.textContent = log || '(no events)';
            box.appendChild(div);
        } catch (e) { _notify('Log failed: ' + e.message, 'error'); }
    }

    async function _exportJob() {
        var id = _val('tExportJob') || state.selectedJobId;
        if (!id) { _notify('No completed job to export', 'warning'); return; }
        var baseModel = '', trainMethod = '';
        try {
            var job = await _json('/jobs/' + encodeURIComponent(id));
            baseModel = (job.config && job.config.base_model) || '';
            trainMethod = (job.config && job.config.method) || '';
        } catch (e) { /* ignore */ }
        if (!baseModel) { _notify('Could not read base_model of the trained job', 'error'); return; }
        var isFft = trainMethod === 'fft';
        var config = {
            base_model: baseModel,
            method: _val('tExportMethod') || 'gguf',
            quant: _val('tQuant') || 'q6_k',
        };
        if (isFft) {
            config.full_model_dir = 'jobs/' + id + '/model';
        } else {
            config.adapter_dir = 'jobs/' + id + '/adapter';
        }
        try {
            var res = await _json('/jobs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kind: 'export', config: config }),
            });
            _notify('Export job started: ' + res.job_id, 'success');
            _pollJobs();
        } catch (e) { _notify('Export failed: ' + e.message, 'error'); }
    }

    async function _startGenerate() {
        var endpoint = _val('tTeacherEndpoint');
        var topics = _val('tTeacherTopics').split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
        if (!endpoint) { _notify('Teacher endpoint is required', 'warning'); return; }
        if (!topics.length) { _notify('Add at least one topic', 'warning'); return; }
        var config = {
            teacher_endpoint: endpoint,
            teacher_model: _val('tTeacherModel'),
            topics: topics,
            samples_per_topic: Number(_val('tTeacherSamples') || 25),
            output_file: _val('tTeacherOutput') || 'datasets/generated.jsonl',
            grade: '1-8',
        };
        var btn = document.getElementById('tGenerateBtn');
        if (btn) { btn.disabled = true; btn.textContent = 'Generating…'; }
        try {
            var res = await _json('/jobs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kind: 'generate', config: config }),
            });
            _notify('Generation job started: ' + res.job_id, 'success');
            _pollJobs();
        } catch (e) {
            _notify('Generate failed: ' + e.message, 'error');
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = 'Generate dataset'; }
        }
    }

    async function _startCompare() {
        var prompt = _val('tComparePrompt');
        if (!prompt) { _notify('Prompt is required', 'warning'); return; }
        var models = [
            { name: _val('tCompareA') || 'A', endpoint: _val('tCompareEndpointA') },
            { name: _val('tCompareB') || 'B', endpoint: _val('tCompareEndpointB') },
        ].filter(function (m) { return m.endpoint; });
        if (models.length < 2) { _notify('Set endpoints for both models', 'warning'); return; }
        var config = { models: models, prompt: prompt, max_tokens: 256, temperature: 0.7, seed: 42 };
        var btn = document.getElementById('tCompareBtn');
        if (btn) { btn.disabled = true; btn.textContent = 'Comparing…'; }
        try {
            var res = await _json('/jobs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kind: 'compare', config: config }),
            });
            _notify('Compare job started: ' + res.job_id, 'success');
            state.selectedJobId = res.job_id;
            _pollJobs();
            _pollCompareResult(res.job_id);
        } catch (e) {
            _notify('Compare failed: ' + e.message, 'error');
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = 'Run comparison'; }
        }
    }

    async function _pollCompareResult(jobId) {
        if (!jobId) return;
        var box = document.getElementById('tCompareResult');
        for (var attempt = 0; attempt < 40; attempt++) {
            await new Promise(function (r) { setTimeout(r, 1500); });
            try {
                var res = await _json('/jobs/' + encodeURIComponent(jobId) + '/result');
                var results = (res && res.results) || null;
                if (!results) continue;
                _renderCompare(results);
                return;
            } catch (e) { /* not ready yet */ }
        }
        if (box) box.innerHTML = '<div class="hint">Timed out waiting for results.</div>';
    }

    function _renderCompare(results) {
        var box = document.getElementById('tCompareResult');
        if (!box) return;
        var summary = results.summary || {};
        var models = results.models || [];
        var html = models.map(function (m) {
            var s = summary[m.name] || {};
            var e = (m.entries && m.entries[0]) || {};
            var badge = e.error
                ? '<span class="training-badge err">' + _esc(e.error) + '</span>'
                : '<span class="training-badge ok">' + (e.scores && e.scores.ro_only ? 'RO-only ✓' : '') + '</span>';
            return '<div class="training-job"><div class="training-job-top"><span class="training-job-id">' + _esc(m.name) + '</span>' + badge + '</div>' +
                '<div class="training-job-log">' + _esc((e.text || '(no answer)').slice(0, 400)) + '</div>' +
                '<div class="hint">correct: ' + (s.correct != null ? s.correct : '?') +
                ' · RO-only: ' + (s.ro_only != null ? s.ro_only : '?') +
                ' · steps: ' + (s.shows_steps != null ? s.shows_steps : '?') + '</div></div>';
        }).join('');
        box.innerHTML = html || '<div class="hint">No results</div>';
    }

    async function _upload(file) {
        if (!file) return;
        var fd = new FormData();
        fd.append('file', file);
        var hint = document.getElementById('tUploadHint');
        if (hint) hint.textContent = 'Uploading ' + file.name + '…';
        try {
            var res = await fetch('/api/training/upload', { method: 'POST', body: fd });
            var body = await res.json();
            if (!res.ok) throw new Error(body.detail || ('HTTP ' + res.status));
            if (hint) hint.textContent = 'Uploaded → ' + (body.path || body.filename);
            if (/\.jsonl$/i.test(file.name)) document.getElementById('tDataset').value = body.path;
            _notify('Uploaded ' + (body.filename || file.name), 'success');
        } catch (e) {
            if (hint) hint.textContent = '';
            _notify('Upload failed: ' + e.message, 'error');
        }
    }

    async function _listFiles() {
        var folder = _val('tFolder') || '';
        var box = document.getElementById('tFiles');
        try {
            var data = await _json('/files?folder=' + encodeURIComponent(folder));
            var files = data.files || [];
            if (!files.length) { box.innerHTML = '<div class="hint">No files</div>'; return; }
            box.innerHTML = files.map(function (f) {
                return '<div class="training-file-row"><span class="name">' + _esc(f.name) + '</span>' +
                    '<span class="size">' + _fmtSize(f.size) + '</span>' +
                    '<button class="training-btn small" data-dl="' + _esc(folder) + '|' + _esc(f.name) + '">Download</button></div>';
            }).join('');
            box.querySelectorAll('button[data-dl]').forEach(function (b) {
                b.onclick = function () {
                    var parts = b.getAttribute('data-dl').split('|');
                    window.location.href = '/api/training/download?folder=' + encodeURIComponent(parts[0]) + '&filename=' + encodeURIComponent(parts[1]);
                };
            });
        } catch (e) { box.innerHTML = '<div class="hint">' + _esc(e.message) + '</div>'; }
    }

    // ---------------------------------------------------------------------
    // Panel lifecycle
    // ---------------------------------------------------------------------
    function _startPolling() {
        _stopPolling();
        state.gpuTimer = setInterval(_pollStatus, 2500);
        state.jobsTimer = setInterval(_pollJobs, 3000);
        _pollStatus();
        _pollJobs();
    }
    function _stopPolling() {
        if (state.gpuTimer) { clearInterval(state.gpuTimer); state.gpuTimer = null; }
        if (state.jobsTimer) { clearInterval(state.jobsTimer); state.jobsTimer = null; }
    }

    var TrainingPanel = {
        isOpen: function () { return state.open; },

        open: function () {
            if (state.open) return;
            // Close the Files panel first (restores headerActions to the input slot).
            if (typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen) {
                try { if (typeof window.toggleFilesPanel === 'function') window.toggleFilesPanel(); }
                catch (e) { /* ignore */ }
            }
            state.open = true;
            var panel = document.getElementById('trainingPanel');
            var btn = document.getElementById('trainingToggleBtn');
            if (panel) panel.classList.remove('collapsed');
            if (btn) btn.classList.add('active');
            _relocateIntoTraining();
            if (!state.presets.length) _loadPresets();
            _loadMethods();
            _loadDatasets();
            _startPolling();
        },

        close: function () {
            if (!state.open) return;
            state.open = false;
            var panel = document.getElementById('trainingPanel');
            var btn = document.getElementById('trainingToggleBtn');
            if (panel) panel.classList.add('collapsed');
            if (btn) btn.classList.remove('active');
            _relocateToInputArea();
            _stopPolling();
        },

        toggle: function () { if (state.open) TrainingPanel.close(); else TrainingPanel.open(); },

        expand: function (btn) {
            var full = document.getElementById('trainingPanel').classList.toggle('training-full');
            btn.setAttribute('aria-pressed', String(full));
        },
        refresh: function () { _pollStatus(); _pollJobs(); _loadPresets(); _loadMethods(); _loadDatasets(); },
    };

    window.TrainingPanel = TrainingPanel;
    window.toggleTrainingPanel = function () { TrainingPanel.toggle(); };

    // Mutual exclusion: opening Files closes Training.
    var _origToggleFiles = window.toggleFilesPanel;
    if (_origToggleFiles) {
        window.toggleFilesPanel = function () {
            if (state.open && !(typeof COOLEMS !== 'undefined' && COOLEMS.filesPanelOpen)) TrainingPanel.close();
            _origToggleFiles();
        };
    }

    // ---------------------------------------------------------------------
    // Resize handle
    // ---------------------------------------------------------------------
    (function initResize() {
        var MIN = 300, MAX_RATIO = 0.7;
        var panel = document.getElementById('trainingPanel');
        var handle = document.getElementById('trainingResizeHandle');
        if (!panel || !handle) return;
        var resizing = false, startX = 0, startW = 0;
        handle.addEventListener('mousedown', function (e) {
            e.preventDefault(); e.stopPropagation();
            resizing = true; startX = e.clientX; startW = panel.offsetWidth;
            handle.classList.add('active');
            document.body.classList.add('resizing-panel');
        });
        document.addEventListener('mousemove', function (e) {
            if (!resizing) return;
            var w = Math.max(MIN, Math.min(startW + (startX - e.clientX), window.innerWidth * MAX_RATIO));
            panel.style.setProperty('--training-panel-width', w + 'px');
            localStorage.setItem('trainingPanelWidth', String(w));
        });
        document.addEventListener('mouseup', function () {
            if (!resizing) return;
            resizing = false; handle.classList.remove('active');
            document.body.classList.remove('resizing-panel');
        });
        setTimeout(function () {
            var saved = localStorage.getItem('trainingPanelWidth');
            if (Number(saved) >= MIN) panel.style.setProperty('--training-panel-width', Number(saved) + 'px');
        }, 100);
    })();

    // ---------------------------------------------------------------------
    // Wire the body once the DOM is ready
    // ---------------------------------------------------------------------
    function _init() {
        _renderBody();
        var start = document.getElementById('tStartBtn');
        if (start) start.onclick = _startJob;
        var exp = document.getElementById('tExportBtn');
        if (exp) exp.onclick = _exportJob;
        document.getElementById('tHaruStart').onclick = async function () {
            this.disabled = true;
            try {
                const result = await _json('/jobs', {method: 'POST', headers: {'Content-Type':'application/json'},
                    body: JSON.stringify({kind:'haru', config:{dataset:_val('tHaruZip'), epochs:Number(_val('tHaruEpochs'))}})});
                _notify('Speech training job: ' + result.job_id, 'success'); _pollJobs();
            } catch (e) { _notify(e.message, 'error'); } finally { this.disabled = false; }
        };
        var gen = document.getElementById('tGenerateBtn');
        if (gen) gen.onclick = _startGenerate;
        var cmp = document.getElementById('tCompareBtn');
        if (cmp) cmp.onclick = _startCompare;
        var list = document.getElementById('tListBtn');
        if (list) list.onclick = _listFiles;

        // Show/hide the quant picker based on export method.
        var exportMethod = document.getElementById('tExportMethod');
        if (exportMethod) {
            exportMethod.onchange = function () {
                var row = document.getElementById('tQuantRow');
                if (row) row.style.display = (exportMethod.value === 'gguf') ? '' : 'none';
            };
        }

        var uploadZone = document.getElementById('tUpload');
        var uploadInput = document.getElementById('tUploadInput');
        if (uploadZone && uploadInput) {
            uploadZone.onclick = function () { uploadInput.click(); };
            uploadInput.onchange = function () { _upload(uploadInput.files[0]); uploadInput.value = ''; };
            uploadZone.addEventListener('dragover', function (e) { e.preventDefault(); uploadZone.classList.add('drag'); });
            uploadZone.addEventListener('dragleave', function () { uploadZone.classList.remove('drag'); });
            uploadZone.addEventListener('drop', function (e) { e.preventDefault(); uploadZone.classList.remove('drag'); _upload(e.dataTransfer.files[0]); });
        }

    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', _init);
    } else {
        _init();
    }
})();
