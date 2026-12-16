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
        jobNameDirty: false,
        openLogId: '',
        logData: null,
        pollTick: 0,
        tree: { children: {}, expanded: { '': true }, error: '', selected: {}, dragPaths: null },
        treeUploadFolder: 'uploads',
        visionMedia: { folders: [], videos: [] },
        visionResultJob: '',
        visionDefaultsDone: false,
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
        actions.classList.remove('in-files-panel', 'in-downloads-panel', 'in-settings-panel', 'in-console-panel');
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
        // Before #consoleMini (the console dock) - the icons stay above the console.
        slot.insertBefore(actions, document.getElementById('consoleMini'));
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
        // message.js defines showNotification(message, type); degrade to console when absent.
        if (typeof window.showNotification === 'function') {
            try { window.showNotification(msg, kind || 'info'); } catch (e) { /* ignore */ }
        } else {
            console.log('[training]', msg);
        }
    }

    // ---------------------------------------------------------------------
    // File transfer helper
    // ---------------------------------------------------------------------
    // DOM-issued requests (<img>/<video>/<a href>) cannot send X-API-Key, so the CLIENT
    // auth middleware answers them 401. Every training file is therefore read with the
    // normal header-authenticated fetch() and shown/saved through a blob URL.
    async function _fetchBlobUrl(folder, filename, mime) {
        var url = '/api/training/download?folder=' + encodeURIComponent(folder) +
            '&filename=' + encodeURIComponent(filename);
        var resp = await fetch(url);
        if (!resp.ok) {
            var detail = '';
            try { detail = (await resp.json()).detail || ''; } catch (e) { /* non-json */ }
            throw new Error(detail || ('HTTP ' + resp.status));
        }
        var buf = await resp.arrayBuffer();
        return URL.createObjectURL(new Blob([buf], { type: mime || 'application/octet-stream' }));
    }

    function _revokeBlobUrls(box) {
        (box._blobUrls || []).forEach(function (u) {
            try { URL.revokeObjectURL(u); } catch (e) { /* ignore */ }
        });
        box._blobUrls = [];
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
            '  <div class="training-field"><label for="tJobName">Job name</label>' +
            '    <input type="text" id="tJobName" placeholder="train-qwen3.5-9b">' +
            '    <span class="hint">Folder: jobs/&lt;date&gt;_&lt;job name&gt;_&lt;id&gt;. Pre-filled from the model; edit it freely.</span></div>' +
            '<div class="training-form">' + trainFields.map(renderField).join('') + '</div>' +
            '  <div id="tVramGate"></div>' +
            '  <button class="training-btn primary" id="tStartBtn">Start training</button>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Training folder</div>' +
            '  <div class="hint">Right-click a folder (or ai_training) for: new folder, upload here, rename, delete. Click files to select, then drag them onto a folder to move them. Drop files from your computer onto a folder row to upload them there. Everything lives under .temp/ai_training.</div>' +
            '  <div class="training-tree" id="tTree"><div class="hint">Loading…</div></div>' +
            '  <div class="hint training-tree-selhint" id="tTreeSelHint"></div>' +
            '  <input type="file" id="tTreeUploadInput" multiple style="display:none">' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Jobs</div>' +
            '  <div class="training-jobs" id="tJobs"><div class="training-status-row">No jobs yet</div></div>' +
            '  <div class="training-job-logbox" id="tJobLog"></div>' +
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
            '  <div class="training-section-title">Vision — train: find a person</div>' +
            '  <div class="hint">A pretrained detector (YOLO11n) finds person boxes; our small network learns to answer "is this the man?" from your photos. Put photos in a folder of the Training folder tree first.</div>' +
            '  <div class="training-field"><label for="tVisionRef">Reference photos folder (the person to find)</label><select id="tVisionRef"></select></div>' +
            '  <div class="training-field"><label for="tVisionNeg">Other people folder (photos of OTHER men — required unless the video has other people)</label><select id="tVisionNeg"></select></div>' +
            '  <div class="training-field"><label for="tVisionNegVideo">Video for extra other-person crops (optional)</label><select id="tVisionNegVideo"></select></div>' +
            '  <div class="training-field-row">' +
            '    <div class="training-field"><label for="tVisionEpochs">Epochs</label><input type="number" id="tVisionEpochs" value="30" min="1"></div>' +
            '    <div class="training-field"><label for="tVisionThreshold">Threshold</label><input type="number" id="tVisionThreshold" value="0.7" step="0.05" min="0.05" max="0.99"></div>' +
            '  </div>' +
            '  <div class="training-field"><label for="tVisionLabel">Name shown on the box</label><input type="text" id="tVisionLabel" placeholder="target"></div>' +
            '  <div class="training-field"><label for="tVisionName">Job name</label><input type="text" id="tVisionName" placeholder="vision-train-…"></div>' +
            '  <button class="training-btn primary" id="tVisionTrainBtn">Train person recogniser</button>' +
            '</div>' +

            '<div class="training-section">' +
            '  <div class="training-section-title">Vision — run on video</div>' +
            '  <div class="training-field"><label for="tVisionJob">Trained model (finished vision_train job)</label><select id="tVisionJob"></select></div>' +
            '  <div class="training-field"><label for="tVisionVideo">Video file</label><select id="tVisionVideo"></select></div>' +
            '  <div class="training-field-row">' +
            '    <div class="training-field"><label for="tVisionStride">Stride (detect every Nth frame)</label><input type="number" id="tVisionStride" value="2" min="1"></div>' +
            '    <div class="training-field"><label for="tVisionRunThreshold">Threshold (blank = model)</label><input type="number" id="tVisionRunThreshold" step="0.05" min="0.05" max="0.99" placeholder="default"></div>' +
            '    <div class="training-field"><label for="tVisionRunName">Job name</label><input type="text" id="tVisionRunName" placeholder="vision-run-…"></div>' +
            '  </div>' +
            '  <button class="training-btn primary" id="tVisionRunBtn">Run on video</button>' +
            '  <div class="training-vision-result" id="tVisionResult"></div>' +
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
            '      <input type="text" id="tFolder" placeholder="jobs/20261216_math-sft_a1b2c3d4"></div>' +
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
        _refreshJobName(false);
    }

    function _modelShortName(base) {
        var s = String(base || '').replace(/\\/g, '/').replace(/\/+$/, '');
        return s.split('/').pop() || 'job';
    }
    function _defaultJobName() {
        return 'train-' + _modelShortName(_val('tBaseModel'));
    }
    function _refreshJobName(force) {
        var el = document.getElementById('tJobName');
        if (!el || (!force && state.jobNameDirty)) return;
        el.value = _defaultJobName();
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
            await _refreshLog();
            state.pollTick = (state.pollTick || 0) + 1;
            if (state.pollTick % 3 === 0 && !state.tree.dragPaths) await _refreshTree();
        } catch (e) { /* keep last */ }
    }

    // ---------------------------------------------------------------------
    // Job history formatting + readable log
    // ---------------------------------------------------------------------
    function _fmtTime(ts) {
        if (!ts) return '';
        var d = new Date(Number(ts) * 1000);
        if (isNaN(d.getTime())) return '';
        function p(n) { return (n < 10 ? '0' : '') + n; }
        return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
    }

    function _fmtDuration(s) {
        if (s === null || s === undefined || isNaN(Number(s))) return '';
        s = Math.max(0, Math.round(Number(s)));
        if (s < 60) return s + 's';
        var m = Math.floor(s / 60), sec = s % 60;
        if (m < 60) return m + 'm ' + (sec < 10 ? '0' : '') + sec + 's';
        var h = Math.floor(m / 60); m = m % 60;
        return h + 'h ' + (m < 10 ? '0' : '') + m + 'm';
    }

    function _fmtEvent(e) {
        var t = _fmtTime(e.ts);
        var type = e.type || '';
        var label = '';
        if (type === 'error') label = '[ERROR] ';
        else if (type === 'stopped') label = '[stopped] ';
        else if (type === 'result') label = '[result] ';
        else if (type === 'queued') label = '[queued] ';
        var msg = e.message;
        if (!msg && type === 'result') {
            if (e.produced !== undefined) {
                msg = 'Generated ' + e.produced + '/' + (e.total || e.produced) +
                    (e.skipped ? ' (skipped ' + e.skipped + ')' : '');
            } else if (e.results && e.results.summary) {
                msg = Object.keys(e.results.summary).map(function (k) {
                    var s = e.results.summary[k] || {};
                    return k + ': ' + (s.total || 0) + ' prompts, correct ' + (s.correct || 0);
                }).join(' | ');
            }
        }
        if (!msg) msg = type || JSON.stringify(e);
        msg = String(msg);
        if (msg.length > 300) msg = msg.slice(0, 300) + '…';
        return (t ? t + '  ' : '') + label + msg;
    }

    function _jobMeta(j) {
        return [j.kind, j.method, j.subject || j.base_model].filter(Boolean).join(' · ');
    }

    function _jobWhen(j) {
        var st = j.state || 'unknown';
        var parts = [];
        if (j.started_at || j.created_at) parts.push('Started ' + _fmtTime(j.started_at || j.created_at));
        var dur = _fmtDuration(j.duration_s);
        if (dur) parts.push((st === 'running' ? 'running ' : 'took ') + dur);
        if (j.exit_code !== null && j.exit_code !== undefined) parts.push('exit ' + j.exit_code);
        return parts.join(' · ');
    }

    function _progressText(p) {
        if (!p) return '';
        var pct = (p.percent !== null && p.percent !== undefined) ? ' (' + p.percent + '%)' : '';
        if (p.step !== null && p.step !== undefined) {
            return 'Step ' + p.step + (p.total_steps ? '/' + p.total_steps : '') + pct;
        }
        if (p.produced !== undefined) {
            return 'Generated ' + p.produced + (p.total ? '/' + p.total : '') +
                (p.skipped ? ' · skipped ' + p.skipped : '') + pct;
        }
        if (p.model_index !== undefined) {
            return 'Model ' + p.model_index + (p.models ? '/' + p.models : '') +
                ' · prompt ' + (p.prompt_index !== undefined ? p.prompt_index : '?') +
                (p.prompts ? '/' + p.prompts : '') + pct;
        }
        return '';
    }

    function _progressBar(p) {
        var pct = (p && p.percent !== null && p.percent !== undefined) ? Number(p.percent) : NaN;
        if (isNaN(pct)) return '';
        var w = Math.max(0, Math.min(100, pct));
        return '<div class="training-job-bar"><div class="training-job-bar-fill" style="width:' + w + '%"></div></div>';
    }

    function _renderJobs() {
        var box = document.getElementById('tJobs');
        if (!box) return;
        if (!state.jobs.length) {
            box.innerHTML = '<div class="training-status-row">No jobs yet</div>';
        } else {
            box.innerHTML = state.jobs.map(function (j) {
                var st = j.state || 'unknown';
                var meta = _jobMeta(j);
                var when = _jobWhen(j);
                var prog = _progressText(j.progress);
                var errText = j.error ? String(j.error) : '';
                var lastMsg = (j.last_event && j.last_event.message) ? String(j.last_event.message) : '';
                // a failed job's last event IS the error text - do not print it twice
                var last = (lastMsg && lastMsg !== errText) ? _esc(lastMsg.slice(0, 200)) : '';
                var err = errText ? '<div class="training-job-error">' + _esc(errText) + '</div>' : '';
                var actions = '';
                if (st === 'running' || st === 'queued') {
                    actions += '<button class="training-btn small" data-stop="' + _esc(j.job_id) + '">Stop</button>';
                } else {
                    actions += '<button class="training-btn small danger" data-del="' + _esc(j.job_id) + '">Delete</button>';
                }
                if ((j.kind === 'vision_train' || j.kind === 'vision_run') && st === 'done') {
                    actions += '<button class="training-btn small" data-vision="' + _esc(j.job_id) + '">Result</button>';
                }
                actions += '<button class="training-btn small" data-log="' + _esc(j.job_id) + '">' +
                    (state.openLogId === j.job_id ? 'Close log' : 'Log') + '</button>';
                return '<div class="training-job" data-job="' + _esc(j.job_id) + '">' +
                    '<div class="training-job-top"><span class="training-job-id">' + _esc(j.job_id) + '</span>' +
                    (j.job_name ? '<span class="hint">' + _esc(j.job_name) + '</span>' : '') +
                    '<span class="training-job-state ' + _esc(st) + '">' + _esc(st) + '</span></div>' +
                    (meta ? '<div class="training-job-meta">' + _esc(meta) + '</div>' : '') +
                    (when ? '<div class="training-job-meta">' + _esc(when) + '</div>' : '') +
                    (prog ? '<div class="training-job-meta">' + _esc(prog) + '</div>' + _progressBar(j.progress) : '') +
                    (last ? '<div class="training-job-last">' + last + '</div>' : '') +
                    err +
                    '<div class="training-job-actions">' + actions + '</div></div>';
            }).join('');
        }
        box.querySelectorAll('button[data-stop]').forEach(function (b) {
            b.onclick = function () { _stopJob(b.getAttribute('data-stop')); };
        });
        box.querySelectorAll('button[data-del]').forEach(function (b) {
            b.onclick = function () { _deleteJob(b.getAttribute('data-del')); };
        });
        box.querySelectorAll('button[data-log]').forEach(function (b) {
            b.onclick = function () { _showLog(b.getAttribute('data-log')); };
        });
        box.querySelectorAll('button[data-vision]').forEach(function (b) {
            b.onclick = function () { _showVisionResult(b.getAttribute('data-vision')); };
        });
        _renderLogBox();
        _refreshExportJobs();
        _renderVisionOptions();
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
        var jobName = _val('tJobName');
        if (jobName) config.job_name = jobName;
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

    async function _showLog(id) {
        if (state.openLogId === id) { _closeLog(); return; }
        state.openLogId = id;
        state.logData = null;
        _renderJobs();
        try {
            state.logData = await _json('/jobs/' + encodeURIComponent(id) + '/log');
        } catch (e) {
            _notify('Log failed: ' + e.message, 'error');
            state.openLogId = '';
        }
        _renderLogBox();
    }

    function _closeLog() {
        state.openLogId = '';
        state.logData = null;
        _renderLogBox();
        _renderJobs();
    }

    async function _refreshLog() {
        var id = state.openLogId;
        if (!id) return;
        var job = state.jobs.find(function (j) { return j.job_id === id; });
        // Only poll the log of a live job; a finished job's log does not change.
        if (!job || (job.state !== 'running' && job.state !== 'queued')) return;
        try {
            var data = await _json('/jobs/' + encodeURIComponent(id) + '/log');
            if (state.openLogId === id) state.logData = data;
        } catch (e) { /* keep last */ }
    }

    function _renderLogBox() {
        var el = document.getElementById('tJobLog');
        if (!el) return;
        var d = state.logData;
        if (!state.openLogId || !d || d.job_id !== state.openLogId) {
            if (el.innerHTML) el.innerHTML = '';
            return;
        }
        var events = d.events || [];
        var total = d.total_events || events.length;
        var logEl = el.querySelector('pre.training-job-log[data-main]');
        var atBottom = true;
        if (logEl) atBottom = (logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight) < 24;
        if (!logEl) {
            el.innerHTML = '<div class="training-log-head">' +
                '<span class="training-job-id">' + _esc(d.job_id) + '</span>' +
                '<span class="hint">' + total + ' events' +
                (total > events.length ? ' · last ' + events.length : '') + '</span>' +
                '<button class="training-btn small" data-log-close="1">Close</button></div>' +
                '<pre class="training-job-log" data-main="1"></pre>' +
                '<div class="training-log-worker" data-worker="1"></div>';
            logEl = el.querySelector('pre.training-job-log[data-main]');
            var closeBtn = el.querySelector('button[data-log-close]');
            if (closeBtn) closeBtn.onclick = function () { _closeLog(); };
        }
        logEl.textContent = events.map(_fmtEvent).join('\n') || '(no events)';
        if (atBottom) logEl.scrollTop = logEl.scrollHeight;
        var workerBox = el.querySelector('[data-worker]');
        var wlog = (d.worker_log || '').trim().slice(-4000);
        if (workerBox && workerBox.getAttribute('data-sig') !== String(wlog.length) + ':' + wlog.slice(-64)) {
            workerBox.setAttribute('data-sig', String(wlog.length) + ':' + wlog.slice(-64));
            workerBox.innerHTML = wlog
                ? '<div class="training-log-sub">Worker output (last lines)</div>' +
                  '<pre class="training-job-log">' + _esc(wlog) + '</pre>'
                : '';
        }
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

    async function _upload(file, folder) {
        if (!file) return;
        var fd = new FormData();
        fd.append('file', file);
        fd.append('folder', folder || 'uploads');
        var hint = document.getElementById('tUploadHint');
        if (hint) hint.textContent = 'Uploading ' + file.name + '…';
        try {
            var res = await fetch('/api/training/upload', { method: 'POST', body: fd });
            var body = await res.json();
            if (!res.ok) throw new Error(body.detail || ('HTTP ' + res.status));
            if (hint) hint.textContent = 'Uploaded → ' + (body.path || body.filename);
            if (/\.jsonl$/i.test(file.name)) document.getElementById('tDataset').value = body.path;
            _notify('Uploaded ' + (body.filename || file.name) + ' → ' + (body.path || folder || 'uploads'), 'success');
            _refreshTree();
            _loadVisionOptions();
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
                    _downloadPath((parts[0] ? parts[0] + '/' : '') + parts[1]);
                };
            });
        } catch (e) { box.innerHTML = '<div class="hint">' + _esc(e.message) + '</div>'; }
    }

    // ---------------------------------------------------------------------
    // Training folder tree (whole .temp/ai_training)
    // ---------------------------------------------------------------------
    function _pathSplit(path) {
        var i = String(path || '').lastIndexOf('/');
        return i < 0 ? ['', path] : [path.slice(0, i), path.slice(i + 1)];
    }

    async function _treeToggle(path) {
        if (state.tree.expanded[path]) { state.tree.expanded[path] = false; _renderTree(); return; }
        try {
            var data = await _json('/tree?path=' + encodeURIComponent(path || ''));
            state.tree.children[data.path || ''] = data.entries || [];
            state.tree.expanded[path] = true;
        } catch (e) { _notify('Folder listing failed: ' + e.message, 'error'); }
        _renderTree();
    }

    async function _refreshTree() {
        var open = Object.keys(state.tree.expanded).filter(function (p) { return state.tree.expanded[p]; });
        try {
            state.tree.error = '';
            for (var i = 0; i < open.length; i++) {
                var data = await _json('/tree?path=' + encodeURIComponent(open[i]));
                state.tree.children[data.path || ''] = data.entries || [];
            }
        } catch (e) { state.tree.error = e.message || String(e); }
        _treePruneSelection();
        _renderTree();
    }

    // Rows are plain display rows; actions live in the right-click menu, selection + drag
    // move files between folders.
    function _treeRow(e, depth) {
        var pad = 'padding-left:' + (depth * 12 + (e.kind === 'dir' ? 4 : 18)) + 'px';
        var editable = _treeEditable(e.path);
        var attrs = ' data-tree-path="' + _esc(e.path) + '" data-tree-kind="' + e.kind +
            '" data-tree-name="' + _esc(e.name) + '"' + (editable ? ' draggable="true"' : '');
        var cls = state.tree.selected[e.path] ? ' selected' : '';
        if (e.kind === 'dir') {
            var open = !!state.tree.expanded[e.path];
            return '<div class="training-tree-row dir' + cls + '" style="' + pad + '"' + attrs + '>' +
                '<button class="training-tree-toggle" data-tree-toggle="' + _esc(e.path) + '">' + (open ? '▾' : '▸') + '</button>' +
                '<span class="name" data-tree-toggle="' + _esc(e.path) + '">' + _esc(e.name) + '</span>' +
                '</div>' + (open ? _treeRows(e.path, depth + 1) : '');
        }
        return '<div class="training-tree-row file' + cls + '" style="' + pad + '"' + attrs + '>' +
            '<span class="name">' + _esc(e.name) + '</span>' +
            '<span class="size">' + _fmtSize(e.size) + '</span></div>';
    }

    function _treeRows(path, depth) {
        var entries = state.tree.children[path];
        if (!entries) return '';
        return entries.map(function (e) { return _treeRow(e, depth); }).join('');
    }

    function _renderTree() {
        var box = document.getElementById('tTree');
        if (!box) return;
        if (!state.tree.children['']) {
            box.innerHTML = state.tree.error
                ? '<div class="hint">Tree unavailable: ' + _esc(state.tree.error) + '</div>'
                : '<div class="hint">Loading…</div>';
            return;
        }
        var rootOpen = state.tree.expanded[''] !== false;
        var html = '<div class="training-tree-row dir root" style="padding-left:4px"' +
            ' data-tree-path="" data-tree-kind="dir" data-tree-name="ai_training">' +
            '<button class="training-tree-toggle" data-tree-toggle="">' + (rootOpen ? '▾' : '▸') + '</button>' +
            '<span class="name" data-tree-toggle="">ai_training</span>' +
            '<span class="training-tree-rootpath">.temp/</span></div>';
        if (rootOpen) {
            html += _treeRows('', 1) ||
                '<div class="hint training-tree-empty">Empty — right-click ai_training to create a folder</div>';
        }
        var scrollTop = box.scrollTop;
        box.innerHTML = html;
        box.scrollTop = scrollTop;
        box.querySelectorAll('[data-tree-toggle]').forEach(function (el) {
            el.onclick = function (ev) {
                if (ev && ev.stopPropagation) ev.stopPropagation();
                _treeToggle(el.getAttribute('data-tree-toggle'));
            };
        });
        _treeUpdateSelHint();
    }

    // --- tree rules (mirror utils/training/storage.py) -------------------
    function _treeProtected(path) {
        var top = String(path || '').split('/')[0];
        return top === 'jobs' || top === 'venv' || top === 'cache';
    }
    function _treeEditable(path) {
        if (!path || _treeProtected(path)) return false;
        var parts = String(path).split('/');
        return !(parts.length === 1 && (parts[0] === 'datasets' || parts[0] === 'uploads'));
    }
    function _treeUploadable(path) { return !!path && !_treeProtected(path); }

    // --- selection + drag & drop move ------------------------------------
    var TREE_DRAG_TYPE = 'application/x-training-paths';

    function _treeSelectedPaths() {
        return Object.keys(state.tree.selected).filter(function (p) { return state.tree.selected[p]; });
    }

    function _treeUpdateSelHint() {
        var hint = document.getElementById('tTreeSelHint');
        if (!hint) return;
        var n = _treeSelectedPaths().length;
        hint.textContent = n
            ? n + ' selected — drag onto a folder to move ' + (n === 1 ? 'it' : 'them') + ' · Esc clears'
            : '';
    }

    function _treeSelectToggle(path, rowEl) {
        if (!_treeEditable(path)) return;
        if (state.tree.selected[path]) delete state.tree.selected[path];
        else state.tree.selected[path] = true;
        if (rowEl && rowEl.classList) rowEl.classList.toggle('selected', !!state.tree.selected[path]);
        _treeUpdateSelHint();
    }

    function _treePruneSelection() {
        var sel = state.tree.selected;
        Object.keys(sel).forEach(function (p) {
            var entries = state.tree.children[_pathSplit(p)[0]];
            if (!entries) return;                       // parent folder not loaded -> keep
            if (!entries.some(function (e) { return e.path === p; })) delete sel[p];
        });
    }

    function _treeFindRow(box, path) {
        var rows = box.querySelectorAll('.training-tree-row');
        for (var i = 0; i < rows.length; i++) {
            if ((rows[i].getAttribute('data-tree-path') || '') === path) return rows[i];
        }
        return null;
    }

    function _treeIsInternalDrag(ev) {
        var dt = ev && ev.dataTransfer;
        if (!dt || !dt.types) return false;
        return Array.prototype.slice.call(dt.types).indexOf(TREE_DRAG_TYPE) !== -1;
    }

    function _treeDragPaths() {
        return (state.tree.dragPaths || []).filter(function (p) { return _treeEditable(p); });
    }

    // Files dragged in from the OS (Explorer): dataTransfer carries the 'Files' type.
    function _treeIsFileDrag(ev) {
        var dt = ev && ev.dataTransfer;
        if (!dt || !dt.types) return false;
        for (var i = 0; i < dt.types.length; i++) {
            if (dt.types[i] === 'Files') return true;
        }
        return false;
    }

    // External file drags use the tree's own drop-target highlight; the full-screen
    // "drop for the prompt" overlay is hidden while the pointer is over the tree so the
    // folder rows stay readable (app.js adds it again on dragenter outside the tree).
    function _treeHideDragOverlay() {
        var ov = document.getElementById('dragOverlay');
        if (ov) ov.classList.remove('active');
        var iw = document.getElementById('inputWrapper');
        if (iw) iw.classList.remove('drag-over');
    }

    // Paths that actually need moving into dest (skips self, own subtree, same parent).
    function _treeMovableTo(paths, dest) {
        return paths.filter(function (p) {
            if (p === dest || dest.indexOf(p + '/') === 0) return false;
            return _pathSplit(p)[0] !== dest;
        });
    }

    function _treeDropRow(ev, box) {
        var t = ev.target;
        var row = t && t.closest ? t.closest('.training-tree-row') : null;
        if (!row || !box.contains(row) || row.getAttribute('data-tree-kind') !== 'dir') return null;
        if (_treeProtected(row.getAttribute('data-tree-path') || '')) return null;
        return row;
    }

    function _treeClearDropHighlight() {
        var box = document.getElementById('tTree');
        if (!box) return;
        box.querySelectorAll('.training-tree-row.drop-target').forEach(function (r) { r.classList.remove('drop-target'); });
    }

    function _treeOnDragStart(ev, box) {
        var row = ev.target && ev.target.closest ? ev.target.closest('.training-tree-row') : null;
        if (!row) return;
        var path = row.getAttribute('data-tree-path') || '';
        if (!path || !_treeEditable(path)) { ev.preventDefault(); return; }
        var paths = state.tree.selected[path] ? _treeSelectedPaths() : [path];
        paths = paths.filter(function (p) { return _treeEditable(p); });
        if (!paths.length) { ev.preventDefault(); return; }
        state.tree.dragPaths = paths;
        try {
            ev.dataTransfer.setData(TREE_DRAG_TYPE, JSON.stringify(paths));
            ev.dataTransfer.setData('text/plain', paths.join('\n'));
            ev.dataTransfer.effectAllowed = 'move';
        } catch (e) { /* dataTransfer unavailable */ }
        paths.forEach(function (p) { var r = _treeFindRow(box, p); if (r) r.classList.add('dragging'); });
        _closeTreeMenu();
    }

    function _treeOnDragOver(ev, box) {
        if (_treeIsInternalDrag(ev)) {
            var row = _treeDropRow(ev, box);
            var dest = row ? (row.getAttribute('data-tree-path') || '') : '';
            if (!row || !_treeMovableTo(_treeDragPaths(), dest).length) { _treeClearDropHighlight(); return; }
            ev.preventDefault();
            ev.stopPropagation();
            try { ev.dataTransfer.dropEffect = 'move'; } catch (e) { /* ignore */ }
            if (!row.classList.contains('drop-target')) {
                _treeClearDropHighlight();
                row.classList.add('drop-target');
            }
            return;
        }
        if (!_treeIsFileDrag(ev)) return;
        // OS files: only folder rows that accept uploads (not jobs/venv/cache, not the
        // ai_training root itself) highlight as a drop target.
        ev.preventDefault();
        _treeHideDragOverlay();
        var frow = _treeDropRow(ev, box);
        var fdest = frow ? (frow.getAttribute('data-tree-path') || '') : '';
        if (!frow || !_treeUploadable(fdest)) { _treeClearDropHighlight(); return; }
        if (!frow.classList.contains('drop-target')) {
            _treeClearDropHighlight();
            frow.classList.add('drop-target');
        }
    }

    function _treeOnDrop(ev, box) {
        if (_treeIsInternalDrag(ev)) {
            ev.preventDefault();
            ev.stopPropagation();
            var row = _treeDropRow(ev, box);
            var dest = row ? (row.getAttribute('data-tree-path') || '') : '';
            var moving = row ? _treeMovableTo(_treeDragPaths(), dest) : [];
            _treeOnDragEnd(box);
            if (moving.length) _treeMoveMany(moving, dest);
            return;
        }
        if (!_treeIsFileDrag(ev)) return;
        var files = ev.dataTransfer ? ev.dataTransfer.files : null;
        if (!files || !files.length) return;
        ev.preventDefault();
        // No stopPropagation: app.js's document drop handler resets the drag overlay and
        // then skips the prompt uploader because the target is inside #trainingPanel.
        var frow = _treeDropRow(ev, box);
        var fdest = frow ? (frow.getAttribute('data-tree-path') || '') : '';
        _treeClearDropHighlight();
        _treeHideDragOverlay();
        if (!frow || !_treeUploadable(fdest)) {
            _notify('Drop files on a folder row to upload them into that folder', 'warning');
            return;
        }
        _treeUploadFiles(files, fdest);
    }

    function _treeOnDragEnd(box) {
        state.tree.dragPaths = null;
        if (box) box.querySelectorAll('.training-tree-row.dragging').forEach(function (r) { r.classList.remove('dragging'); });
        _treeClearDropHighlight();
    }

    async function _treeMoveMany(paths, dest) {
        var destLabel = dest || 'ai_training';
        try {
            var res = await _json('/tree/move_many', { method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: paths, dest_folder: dest }) });
            var moved = res.moved || [];
            moved.forEach(function (m) { _treeDrop(m.path); });
            if (moved.length) {
                state.tree.expanded[dest] = true;
                _notify('Moved ' + moved.length + (moved.length === 1 ? ' item' : ' items') + ' → ' + destLabel, 'success');
            }
            var failed = res.failed || [];
            if (failed.length) _notify('Not moved: ' + failed[0].path + ' — ' + failed[0].error, 'error');
            await _refreshTree();
            _loadVisionOptions();
        } catch (e) {
            _notify('Move failed: ' + e.message, 'error');
        }
    }

    // Files dropped from the OS onto a tree folder row: one upload per file into that
    // folder (same /api/training/upload endpoint the upload picker uses).
    async function _treeUploadFiles(files, folder) {
        var list = Array.prototype.slice.call(files || []).filter(function (f) { return f && f.name; });
        if (!list.length) return;
        var dest = folder || 'uploads';
        _notify('Uploading ' + list.length + (list.length === 1 ? ' file' : ' files') + ' → ' + dest + '…', 'info');
        var ok = [], failed = [];
        for (var i = 0; i < list.length; i++) {
            var fd = new FormData();
            fd.append('file', list[i]);
            fd.append('folder', dest);
            try {
                var res = await fetch('/api/training/upload', { method: 'POST', body: fd });
                var body = null;
                try { body = await res.json(); } catch (e) { /* non-json */ }
                if (!res.ok) throw new Error((body && body.detail) || ('HTTP ' + res.status));
                ok.push(list[i].name);
            } catch (e) {
                failed.push(list[i].name + ': ' + e.message);
            }
        }
        if (ok.length) {
            _notify('Uploaded ' + ok.length + (ok.length === 1 ? ' file' : ' files') + ' → ' + dest, 'success');
            await _refreshTree();
            _loadVisionOptions();
        }
        if (failed.length) _notify('Upload failed — ' + failed[0], 'error');
    }

    function _closeTreeMenu() {
        var menu = document.getElementById('tTreeMenu');
        if (menu) menu.remove();
    }

    function _openTreeMenu(ev, row) {
        ev.preventDefault();
        _closeTreeMenu();
        var path = row.getAttribute('data-tree-path') || '';
        var kind = row.getAttribute('data-tree-kind') || 'dir';
        var name = row.getAttribute('data-tree-name') || 'ai_training';
        var editable = _treeEditable(path);
        var items = [];
        if (kind === 'dir') {
            if (!_treeProtected(path)) items.push({ label: 'New folder…', run: function () { _treeMkdir(path); } });
            if (_treeUploadable(path)) items.push({ label: 'Upload here…', run: function () { _treePickUpload(path); } });
            if (editable) {
                items.push({ label: 'Rename…', run: function () { _treeRename(path, name); } });
                items.push({ label: 'Move to…', run: function () { _treeMove(path); } });
                items.push({ label: 'Delete', danger: true, run: function () { _treeDelete(path); } });
            }
            items.push({ label: 'Refresh', run: function () { _refreshTree(); _loadVisionOptions(); } });
        } else {
            items.push({ label: 'Download', run: function () { _downloadPath(path); } });
            if (/\.jsonl$/i.test(name)) {
                items.push({ label: 'Use as dataset', run: function () {
                    var inp = document.getElementById('tDataset');
                    if (inp) inp.value = path;
                    _notify('Dataset selected: ' + path, 'success');
                } });
            }
            if (editable) {
                items.push({ label: 'Rename…', run: function () { _treeRename(path, name); } });
                items.push({ label: 'Move to…', run: function () { _treeMove(path); } });
                items.push({ label: 'Delete', danger: true, run: function () { _treeDelete(path); } });
            }
        }
        var menu = document.createElement('div');
        menu.id = 'tTreeMenu';
        menu.className = 'training-tree-menu';
        items.forEach(function (it) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'training-tree-menu-item' + (it.danger ? ' danger' : '');
            b.textContent = it.label;
            b.onclick = function () { _closeTreeMenu(); it.run(); };
            menu.appendChild(b);
        });
        document.body.appendChild(menu);
        var rect = menu.getBoundingClientRect();
        var x = Math.min(ev.clientX, Math.max(4, window.innerWidth - rect.width - 4));
        var y = Math.min(ev.clientY, Math.max(4, window.innerHeight - rect.height - 4));
        menu.style.left = Math.max(4, x) + 'px';
        menu.style.top = Math.max(4, y) + 'px';
    }

    function _treePickUpload(folder) {
        state.treeUploadFolder = folder || 'uploads';
        var inp = document.getElementById('tTreeUploadInput');
        if (inp) inp.click();
    }

    function _treeRemap(oldPath, newPath) {
        if (!oldPath || !newPath || oldPath === newPath) return;
        function moved(p) { return p === oldPath || p.indexOf(oldPath + '/') === 0; }
        var children = {}, expanded = {};
        Object.keys(state.tree.children).forEach(function (p) {
            children[moved(p) ? newPath + p.slice(oldPath.length) : p] = state.tree.children[p];
        });
        Object.keys(state.tree.expanded).forEach(function (p) {
            expanded[moved(p) ? newPath + p.slice(oldPath.length) : p] = state.tree.expanded[p];
        });
        var selected = {};
        Object.keys(state.tree.selected).forEach(function (p) {
            selected[moved(p) ? newPath + p.slice(oldPath.length) : p] = state.tree.selected[p];
        });
        state.tree.children = children;
        state.tree.expanded = expanded;
        state.tree.selected = selected;
    }

    function _treeDrop(path) {
        function gone(p) { return p === path || p.indexOf(path + '/') === 0; }
        Object.keys(state.tree.children).forEach(function (p) { if (gone(p)) delete state.tree.children[p]; });
        Object.keys(state.tree.expanded).forEach(function (p) { if (gone(p)) delete state.tree.expanded[p]; });
        Object.keys(state.tree.selected).forEach(function (p) { if (gone(p)) delete state.tree.selected[p]; });
    }

    async function _downloadPath(path) {
        var parts = _pathSplit(path);
        try {
            var url = await _fetchBlobUrl(parts[0], parts[1]);
            var a = document.createElement('a');
            a.href = url;
            a.download = parts[1];
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
        } catch (e) {
            _notify('Download failed: ' + e.message, 'error');
        }
    }

    async function _treeMkdir(parent) {
        var name = window.prompt('New folder inside ' + (parent || '.temp/ai_training'), '');
        if (!name) return;
        var path = (parent ? parent + '/' : '') + name.trim();
        try {
            await _json('/folders', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: path }) });
            _notify('Folder created: ' + path, 'success');
            state.tree.expanded[parent || ''] = true;
            await _refreshTree();
            _loadVisionOptions();
        } catch (e) { _notify('Create folder failed: ' + e.message, 'error'); }
    }

    async function _treeRename(path, oldName) {
        var name = window.prompt('New name for ' + oldName + ' (same folder)', oldName);
        if (name == null) return;
        name = name.trim();
        if (!name || name === oldName) return;
        try {
            var res = await _json('/tree/rename', { method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: path, new_name: name }) });
            _treeRemap(res.path || path, res.new_path || name);
            _notify('Renamed to ' + (res.new_path || name), 'success');
            await _refreshTree();
            _loadVisionOptions();
        } catch (e) { _notify('Rename failed: ' + e.message, 'error'); }
    }

    async function _treeMove(path) {
        var parent = _pathSplit(path)[0];
        var dest = window.prompt('Move into folder (inside ai_training, e.g. uploads/people/target):', parent);
        if (dest == null) return;
        dest = dest.trim().replace(/^\/+|\/+$/g, '');
        if (dest === parent) return;
        try {
            var res = await _json('/tree/move', { method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: path, dest_folder: dest }) });
            _treeDrop(path);
            _notify('Moved to ' + (res.new_path || dest), 'success');
            await _refreshTree();
            _loadVisionOptions();
        } catch (e) { _notify('Move failed: ' + e.message, 'error'); }
    }

    async function _treeDelete(path) {
        if (!window.confirm('Delete ' + path + ' ?')) return;
        try {
            await _json('/tree?path=' + encodeURIComponent(path), { method: 'DELETE' });
            _treeDrop(path);
            _notify('Deleted ' + path, 'success');
            await _refreshTree();
            _loadVisionOptions();
        } catch (e) { _notify('Delete failed: ' + e.message, 'error'); }
    }

    // ---------------------------------------------------------------------
    // Vision — find a person (vision_train + vision_run)
    // ---------------------------------------------------------------------
    function _fillSelect(id, items, placeholder) {
        var sel = document.getElementById(id);
        if (!sel) return;
        var previous = sel.value;
        sel.innerHTML = items.map(function (it) {
            return '<option value="' + _esc(it.value) + '">' + _esc(it.label) + '</option>';
        }).join('') || ('<option value="">' + _esc(placeholder) + '</option>');
        if (items.some(function (it) { return it.value === previous; })) sel.value = previous;
    }

    async function _loadVisionOptions() {
        try { state.visionMedia = await _json('/tree_media'); } catch (e) { /* keep last */ }
        _renderVisionOptions();
    }

    function _renderVisionOptions() {
        var media = state.visionMedia || { folders: [], videos: [] };
        var folders = (media.folders || []).map(function (f) {
            var n = f.images === 1 ? '1 image' : f.images + ' images';
            return { value: f.path, label: f.path + ' (' + n + ')' };
        });
        _fillSelect('tVisionRef', folders, '(no folder with images yet — upload photos in Training folder)');
        _fillSelect('tVisionNeg', [{ value: '', label: '(none)' }].concat(folders), '(none)');
        if (!state.visionDefaultsDone && folders.length) {
            var refSel = document.getElementById('tVisionRef');
            var negSel = document.getElementById('tVisionNeg');
            if (refSel && negSel) {
                var refPath = refSel.value;
                var target = folders.find(function (f) {
                    return /^(target|reference|ref)$/.test(f.value.split('/').pop().toLowerCase());
                });
                if (target) { refSel.value = target.value; refPath = target.value; }
                if (!negSel.value) {
                    var neg = folders.find(function (f) {
                        return f.value !== refPath &&
                            /^(others?|negatives?)$/.test(f.value.split('/').pop().toLowerCase());
                    }) || folders.find(function (f) { return f.value !== refPath; });
                    if (neg) negSel.value = neg.value;
                }
                state.visionDefaultsDone = true;
            }
        }
        _fillSelect('tVisionVideo', (media.videos || []).map(function (v) {
            return { value: v.path, label: v.path + ' (' + _fmtSize(v.size) + ')' };
        }), '(no video uploaded yet)');
        _fillSelect('tVisionNegVideo', [{ value: '', label: '(none)' }].concat((media.videos || []).map(function (v) {
            return { value: v.path, label: v.path + ' (' + _fmtSize(v.size) + ')' };
        })), '(no video uploaded yet)');
        _fillSelect('tVisionJob', state.jobs.filter(function (j) {
            return j.kind === 'vision_train' && j.state === 'done';
        }).map(function (j) { return { value: j.job_id, label: j.job_id }; }),
            '(no finished vision_train job)');
        if (!state.visionResultJob) {
            var latest = state.jobs.find(function (j) {
                return (j.kind === 'vision_run' || j.kind === 'vision_train') && j.state === 'done';
            });
            if (latest) state.visionResultJob = latest.job_id;
        }
        _renderVisionResult();
    }

    function _showVisionResult(jobId) {
        state.visionResultJob = jobId;
        _renderVisionResult();
        var el = document.getElementById('tVisionResult');
        if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    }

    function _renderVisionResult() {
        var box = document.getElementById('tVisionResult');
        if (!box) return;
        var id = state.visionResultJob;
        var job = id ? state.jobs.find(function (j) { return j.job_id === id; }) : null;
        var sig = (job && (job.kind === 'vision_run' || job.kind === 'vision_train')) ? id + '|' + job.kind + '|' + job.state : '';
        if (box.getAttribute('data-sig') === sig) return;
        box.setAttribute('data-sig', sig);
        _revokeBlobUrls(box);
        box._loadSeq = (box._loadSeq || 0) + 1;
        if (!sig) { box.innerHTML = ''; return; }
        var seq = box._loadSeq;
        var folder = job.kind === 'vision_run' ? 'jobs/' + id + '/out' : 'jobs/' + id;
        var links = job.kind === 'vision_run'
            ? '<a href="#" data-vision-dl="annotated.mp4">Download annotated.mp4</a>' +
              '<a href="#" data-vision-dl="detections.json">detections.json</a>'
            : '<a href="#" data-vision-dl="report.json">report.json</a>';
        var video = job.kind === 'vision_run'
            ? '<video class="training-vision-video" controls preload="metadata" playsinline></video>'
            : '';
        box.innerHTML = '<div class="training-log-head"><span class="training-job-id">' + _esc(id) + '</span>' +
            '<span class="hint">' + _esc(job.kind) + ' · preview</span></div>' +
            video +
            '<img class="training-vision-preview" alt="vision preview">' +
            '<div class="training-vision-links">' + links + '</div>';

        box.querySelectorAll('a[data-vision-dl]').forEach(function (a) {
            a.onclick = function (ev) {
                ev.preventDefault();
                _downloadPath(folder + '/' + a.getAttribute('data-vision-dl'));
            };
        });

        // preview.jpg + annotated.mp4 come through the authenticated fetch as blob URLs
        var img = box.querySelector('img.training-vision-preview');
        if (img) {
            _fetchBlobUrl(folder, 'preview.jpg', 'image/jpeg').then(function (u) {
                if (box._loadSeq !== seq) { URL.revokeObjectURL(u); return; }
                box._blobUrls.push(u);
                img.src = u;
            }).catch(function (e) { img.alt = 'preview failed: ' + e.message; });
        }
        var vid = box.querySelector('video.training-vision-video');
        if (vid) {
            _fetchBlobUrl(folder, 'annotated.mp4', 'video/mp4').then(function (u) {
                if (box._loadSeq !== seq) { URL.revokeObjectURL(u); return; }
                box._blobUrls.push(u);
                vid.src = u;
            }).catch(function (e) {
                if (box._loadSeq === seq) {
                    vid.insertAdjacentHTML('afterend', '<div class="hint">video failed: ' + _esc(e.message) + '</div>');
                }
            });
        }
    }

    async function _startVisionTrain() {
        var ref = _val('tVisionRef');
        if (!ref) { _notify('Pick a reference photos folder first (create it in Training folder and upload photos)', 'warning'); return; }
        var neg = _val('tVisionNeg');
        if (neg && neg === ref) { _notify('Other people folder must be a different folder than the reference folder', 'warning'); return; }
        var config = {
            reference_dir: ref,
            epochs: Number(_val('tVisionEpochs') || 30),
            threshold: Number(_val('tVisionThreshold') || 0.7),
        };
        if (neg) config.negative_dir = neg;
        var negVideo = _val('tVisionNegVideo');
        if (!neg && !negVideo) {
            _notify('Pick an "Other people folder" (photos of OTHER men) or a video with other people — without negatives the job would stop with "No negatives".', 'warning');
            return;
        }
        if (negVideo) config.video_path = negVideo;
        var label = _val('tVisionLabel');
        if (label) config.label = label;
        var name = _val('tVisionName');
        if (name) config.job_name = name;
        var btn = document.getElementById('tVisionTrainBtn');
        if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
        try {
            var res = await _json('/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kind: 'vision_train', config: config }) });
            _notify('Vision training started: ' + res.job_id, 'success');
            _pollJobs();
        } catch (e) { _notify('Vision training failed to start: ' + e.message, 'error'); }
        finally { if (btn) { btn.disabled = false; btn.textContent = 'Train person recogniser'; } }
    }

    async function _startVisionRun() {
        var job = _val('tVisionJob');
        var video = _val('tVisionVideo');
        if (!job) { _notify('Train a person recogniser first (no finished vision_train job)', 'warning'); return; }
        if (!video) { _notify('Upload a video in Training folder first', 'warning'); return; }
        var config = { vision_job: job, video_path: video, stride: Number(_val('tVisionStride') || 2) };
        var runThreshold = _val('tVisionRunThreshold');
        if (runThreshold) config.threshold = Number(runThreshold);
        var name = _val('tVisionRunName');
        if (name) config.job_name = name;
        var btn = document.getElementById('tVisionRunBtn');
        if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
        try {
            var res = await _json('/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kind: 'vision_run', config: config }) });
            _notify('Vision run started: ' + res.job_id, 'success');
            _pollJobs();
        } catch (e) { _notify('Vision run failed to start: ' + e.message, 'error'); }
        finally { if (btn) { btn.disabled = false; btn.textContent = 'Run on video'; } }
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
            _refreshTree();
            _loadVisionOptions();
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
        var treeBox = document.getElementById('tTree');
        if (treeBox) {
            treeBox.addEventListener('contextmenu', function (ev) {
                var row = ev.target && ev.target.closest ? ev.target.closest('.training-tree-row') : null;
                if (!row) row = treeBox.querySelector('.training-tree-row.root');
                if (!row) return;
                _openTreeMenu(ev, row);
            });
            treeBox.addEventListener('scroll', _closeTreeMenu);
            treeBox.addEventListener('click', function (ev) {
                var row = ev.target && ev.target.closest ? ev.target.closest('.training-tree-row') : null;
                if (!row || row.getAttribute('data-tree-kind') !== 'file') return;
                _treeSelectToggle(row.getAttribute('data-tree-path') || '', row);
            });
            treeBox.addEventListener('dragstart', function (ev) { _treeOnDragStart(ev, treeBox); });
            treeBox.addEventListener('dragenter', function (ev) { if (_treeIsFileDrag(ev)) _treeHideDragOverlay(); });
            treeBox.addEventListener('dragover', function (ev) { _treeOnDragOver(ev, treeBox); });
            treeBox.addEventListener('drop', function (ev) { _treeOnDrop(ev, treeBox); });
            treeBox.addEventListener('dragend', function () { _treeOnDragEnd(treeBox); });
            treeBox.addEventListener('dragleave', function (ev) {
                if (ev.relatedTarget && treeBox.contains(ev.relatedTarget)) return;
                _treeClearDropHighlight();
            });
        }
        document.addEventListener('mousedown', function (ev) {
            var menu = document.getElementById('tTreeMenu');
            if (menu && !menu.contains(ev.target)) _closeTreeMenu();
        }, true);
        document.addEventListener('keydown', function (ev) {
            if (ev.key !== 'Escape') return;
            _closeTreeMenu();
            if (!_treeSelectedPaths().length) return;
            state.tree.selected = {};
            var box = document.getElementById('tTree');
            if (box) box.querySelectorAll('.training-tree-row.selected').forEach(function (r) { r.classList.remove('selected'); });
            _treeUpdateSelHint();
        });
        window.addEventListener('resize', _closeTreeMenu);
        var treeInput = document.getElementById('tTreeUploadInput');
        if (treeInput) treeInput.onchange = async function () {
            var files = Array.prototype.slice.call(treeInput.files || []);
            treeInput.value = '';
            for (var i = 0; i < files.length; i++) {
                await _upload(files[i], state.treeUploadFolder || 'uploads');
            }
        };
        var vTrain = document.getElementById('tVisionTrainBtn');
        if (vTrain) vTrain.onclick = _startVisionTrain;
        var vRun = document.getElementById('tVisionRunBtn');
        if (vRun) vRun.onclick = _startVisionRun;
        var start = document.getElementById('tStartBtn');
        if (start) start.onclick = _startJob;
        var exp = document.getElementById('tExportBtn');
        if (exp) exp.onclick = _exportJob;
        var jobNameEl = document.getElementById('tJobName');
        if (jobNameEl) {
            jobNameEl.addEventListener('input', function () {
                state.jobNameDirty = jobNameEl.value.trim() !== '';
            });
            _refreshJobName(true);
        }
        var baseModelEl = document.getElementById('tBaseModel');
        if (baseModelEl) baseModelEl.addEventListener('input', function () { _refreshJobName(false); });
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
