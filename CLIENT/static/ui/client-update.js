/**
 * client-update.js - banner that tells the user the SERVER has a different CLIENT version.
 *
 * The SERVER hashes its own CLIENT folder at startup; this copy presents the stamp it was
 * shipped with (client_version.txt) on every auth frame and the SERVER's verdict is cached
 * at GET /api/client/update/status:
 *       { update_required, client_hash (this copy), server_hash, checked }
 *
 * "Update now" POSTs /api/client/update/start: the CLIENT stops live work, writes
 * pending.json and hands over to the frozen updater (client_updater), which pulls the
 * SERVER-owned files and restarts the CLIENT. This page then waits and reloads once the
 * new CLIENT answers again (update_required false). "Later" hides the banner for this
 * page session and this server hash.
 */

(function () {
    'use strict';

    const POLL_MS = 10000;
    const POLL_UPDATING_MS = 2000;
    const UPDATE_TIMEOUT_MS = 10 * 60 * 1000;
    let _bannerEl = null;
    let _textEl = null;
    let _updateBtn = null;
    let _laterBtn = null;
    let _dismissedHash = null;   // server_hash the user chose "Later" for
    let _updating = false;
    let _updatingSince = 0;
    let _pollTimer = null;

    // ===== DOM =================================================================

    function buildBanner() {
        if (_bannerEl || document.getElementById('clientUpdateBanner')) return;
        const el = document.createElement('div');
        el.id = 'clientUpdateBanner';
        el.className = 'client-update-banner';
        el.setAttribute('role', 'status');
        el.style.display = 'none';

        const text = document.createElement('span');
        text.className = 'client-update-banner__text';
        el.appendChild(text);

        const update = document.createElement('button');
        update.type = 'button';
        update.className = 'client-update-banner__btn';
        update.textContent = 'Update now';
        update.addEventListener('click', startUpdate);
        el.appendChild(update);

        const later = document.createElement('button');
        later.type = 'button';
        later.className = 'client-update-banner__btn';
        later.textContent = 'Later';
        later.addEventListener('click', () => {
            const st = window.ClientUpdate ? window.ClientUpdate.lastStatus : null;
            _dismissedHash = (st && st.server_hash) || '';
            el.style.display = 'none';
        });
        el.appendChild(later);

        document.body.appendChild(el);
        _bannerEl = el;
        _textEl = text;
        _updateBtn = update;
        _laterBtn = later;
    }

    function render(st) {
        buildBanner();
        const el = _bannerEl;
        if (!el) return;
        if (!st || !st.update_required) {
            el.style.display = 'none';
            return;
        }
        const serverHash = st.server_hash || '';
        if (_dismissedHash !== null && _dismissedHash === serverHash) {
            el.style.display = 'none';
            return;
        }
        _textEl.textContent = 'Client update available — the SERVER runs a newer CLIENT version.';
        el.title = 'This copy: ' + (st.client_hash || 'unknown') + '\nSERVER: ' + (serverHash || 'unknown');
        el.style.display = '';
    }

    // ===== START UPDATE ==========================================================

    async function startUpdate() {
        if (_updating) return;
        _updating = true;
        _updatingSince = Date.now();
        if (_textEl) _textEl.textContent = 'Updating the client — it will restart automatically...';
        if (_updateBtn) _updateBtn.disabled = true;
        if (_laterBtn) _laterBtn.disabled = true;
        try {
            const res = await fetch('/api/client/update/start', { method: 'POST' });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) {
                // Own handlers answer {"status":"error","message":...}; FastAPI request
                // validation answers {"detail": <string> | [{msg: ...}, ...]}.
                const detail = Array.isArray(body.detail)
                    ? body.detail.map(d => d && d.msg).filter(Boolean).join('; ')
                    : body.detail;
                const reason = body.message || (typeof detail === 'string' ? detail : '');
                failUpdate('Update could not start: ' + (reason || ('HTTP ' + res.status)));
            }
        } catch (e) {
            failUpdate('Update could not start: the CLIENT is not answering.');
        }
    }

    function failUpdate(message) {
        _updating = false;
        _updatingSince = 0;
        if (_textEl) _textEl.textContent = message;
        if (_updateBtn) _updateBtn.disabled = false;
        if (_laterBtn) _laterBtn.disabled = false;
    }

    // ===== STATUS ================================================================

    async function refresh() {
        try {
            const res = await fetch('/api/client/update/status');
            const st = await res.json();
            if (window.ClientUpdate) window.ClientUpdate.lastStatus = st;
            if (_updating) {
                // The CLIENT restarted on the updated code: the verdict is clean now.
                if (st && st.update_required === false) window.location.reload();
                // The update never came back: re-enable the buttons so the user
                // can retry (pending.json makes the next start re-run it).
                else if (Date.now() - _updatingSince > UPDATE_TIMEOUT_MS) {
                    failUpdate('Update did not finish — try again.');
                }
                return st;
            }
            render(st);
            return st;
        } catch (e) {
            return null;   // backend still booting / restarting - the next poll retries
        }
    }

    async function poll() {
        await refresh();
        _pollTimer = setTimeout(poll, _updating ? POLL_UPDATING_MS : POLL_MS);
    }

    function initClientUpdate() {
        poll();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initClientUpdate);
    } else {
        initClientUpdate();
    }

    // Exposed for other UI modules / debugging.
    window.ClientUpdate = { refresh: refresh, startUpdate: startUpdate, lastStatus: null };
})();
