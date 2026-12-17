/**
 * bridge-transport.js - transport shim for the COOLEMS desktop shell (CLIENT_UPDATE).
 *
 * The page is served from memory on https://coolems.local (shell/webview2_host.py);
 * there is NO HTTP server. This shim is the first script in <head> and replaces the
 * browser transports with the pywebview bridge (window.pywebview.api.* -> shell/bridge.py):
 *
 *   window.fetch      same-origin /api|/ws calls -> bridge fetch(req); the answer comes
 *                     back as a real Response (status + headers + bytes).
 *                     Everything else falls through to the native fetch.
 *   window.WebSocket  ws(s)://<page host>/... -> bridge ws_open/ws_send/ws_close;
 *                     events are the standard open/message/error/close events.
 *   window.open       same-origin URL -> in-app viewer overlay (image / PDF preview);
 *                     external URL -> system browser (bridge open_external).
 *   window.CoolemsDesktop   logsSnapshot/logsClear/openExternal/isReady + bridgeCall.
 *
 * The pywebview API object is injected at NavigationCompleted (finish.js dispatches the
 * 'pywebviewready' event), so calls made earlier are queued and flushed on that event.
 * Python pushes websocket frames and log records into window.__coolemsNative._deliver.
 */
(function () {
  'use strict';
  if (window.__coolemsBridgeInstalled) return;
  window.__coolemsBridgeInstalled = true;

  // ------------------------------------------------------------------ plain-browser guard
  // The bridge only exists inside the desktop shell (pywebview injects window.pywebview at
  // NavigationCompleted; the page is served from memory on https://coolems.local). In a
  // PLAIN BROWSER - the Raspberry Pi / Linux starter (client_pi.py) serves the same UI over
  // real HTTP on localhost or a LAN IP - there is no pywebview object ever, so installing
  // the shim would queue every fetch/WS call forever and the UI would hang on "connecting".
  // Detection is SYNCHRONOUS and protocol-based (no timing race): the desktop shell always
  // loads its page over https, while client_pi.py always serves http. On http we simply do
  // not touch window.fetch / window.WebSocket - the browser's native transports talk to the
  // uvicorn server directly, which is exactly what the Pi deployment needs.
  var IS_DESKTOP_SHELL = location.protocol === 'https:' || location.hostname === 'coolems.local';
  if (!IS_DESKTOP_SHELL && !window.pywebview) {
    window.__coolemsBridgeSkipped = true;
    console.log('[COOLEMS] Plain-browser mode: pywebview bridge skipped, using native fetch/WebSocket.');
    return;
  }

  var nativeFetch = window.fetch ? window.fetch.bind(window) : null;
  var NativeWebSocket = window.WebSocket;
  var nativeOpen = window.open ? window.open.bind(window) : null;

  // ------------------------------------------------------------------ bridge calls

  var pendingCalls = [];

  function apiReady() {
    return !!(window.pywebview && window.pywebview.api);
  }

  function call(name, args) {
    args = args || [];
    if (apiReady()) {
      try {
        return Promise.resolve(window.pywebview.api[name].apply(null, args));
      } catch (e) {
        return Promise.reject(e);
      }
    }
    return new Promise(function (resolve, reject) {
      pendingCalls.push({ name: name, args: args, resolve: resolve, reject: reject });
    });
  }

  function flushCalls() {
    var q = pendingCalls;
    pendingCalls = [];
    for (var i = 0; i < q.length; i++) {
      (function (item) {
        try {
          Promise.resolve(window.pywebview.api[item.name].apply(null, item.args))
            .then(item.resolve, item.reject);
        } catch (e) {
          item.reject(e);
        }
      })(q[i]);
    }
  }

  function onPywebviewReady() {
    if (!apiReady()) return;
    flushCalls();
    try { window.pywebview.api.page_ready(); } catch (e) { /* ignore */ }
  }

  window.addEventListener('pywebviewready', onPywebviewReady);
  // The event may already have fired if this script was evaluated late.
  if (apiReady()) onPywebviewReady();

  // ------------------------------------------------------------------ helpers

  function b64ToBytes(b64) {
    var bin = atob(b64 || '');
    var out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToB64(u8) {
    var s = '';
    for (var i = 0; i < u8.length; i += 0x8000) {
      s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    }
    return btoa(s);
  }

  function abortError() {
    try { return new DOMException('The operation was aborted.', 'AbortError'); }
    catch (e) { var err = new Error('The operation was aborted.'); err.name = 'AbortError'; return err; }
  }

  function sameOriginApi(url) {
    if (!url || url.origin !== location.origin) return false;
    var p = url.pathname || '';
    return p.indexOf('/api/') === 0 || p.indexOf('/ws/') === 0;
  }

  // ------------------------------------------------------------------ fetch

  window.fetch = function (input, init) {
    var req;
    try {
      req = new Request(input, init);
    } catch (e) {
      return Promise.reject(e);
    }
    var url;
    try { url = new URL(req.url, document.baseURI); } catch (e) { url = null; }

    if (!sameOriginApi(url)) {
      // Not an API call on our origin: the browser handles it natively
      return nativeFetch ? nativeFetch(input, init) : Promise.reject(new TypeError('Failed to fetch'));
    }

    var signal = req.signal || (init && init.signal) || null;
    if (signal && signal.aborted) return Promise.reject(abortError());

    var headers = {};
    try { req.headers.forEach(function (value, name) { headers[name] = value; }); } catch (e) {}

    var bodyPromise;
    if (req.method === 'GET' || req.method === 'HEAD') {
      bodyPromise = Promise.resolve(null);
    } else {
      bodyPromise = req.arrayBuffer().then(function (buf) {
        return bytesToB64(new Uint8Array(buf));
      });
    }

    return new Promise(function (resolve, reject) {
      var settled = false;
      function fail(err) {
        if (settled) return;
        settled = true;
        reject(err);
      }
      if (signal) {
        try {
          signal.addEventListener('abort', function () { fail(abortError()); });
        } catch (e) {}
      }

      bodyPromise.then(function (bodyB64) {
        return call('fetch', [{
          method: req.method,
          path: url.pathname + url.search,
          headers: headers,
          body_b64: bodyB64
        }]);
      }).then(function (res) {
        if (settled) return;
        settled = true;
        if (!res || typeof res.status !== 'number') {
          reject(new TypeError('Failed to fetch'));
          return;
        }
        var h = new Headers();
        (res.headers || []).forEach(function (kv) {
          try { h.append(kv[0], kv[1]); } catch (e) {}
        });
        var status = res.status | 0;
        var noBody = status === 204 || status === 205 || status === 304 ||
                     req.method === 'HEAD' || !res.body_b64;
        try {
          resolve(new Response(noBody ? null : b64ToBytes(res.body_b64),
                               { status: status, headers: h }));
        } catch (e) {
          reject(e);
        }
      }).catch(function (err) {
        fail(err instanceof Error ? err : new TypeError('Failed to fetch'));
      });
    });
  };

  // ------------------------------------------------------------------ WebSocket

  var wsSeq = 0;
  var wsSockets = new Map();           // id -> BridgeWebSocket

  function BridgeWebSocket(url) {
    if (!(this instanceof BridgeWebSocket)) {
      throw new TypeError("Failed to construct 'WebSocket': Please use the 'new' operator.");
    }
    var u;
    try { u = new URL(String(url), document.baseURI); }
    catch (e) { throw new SyntaxError("Failed to construct 'WebSocket': Invalid URL"); }

    this.url = u.href;
    this.readyState = 0;               // CONNECTING
    this.binaryType = 'blob';
    this.protocol = '';
    this.extensions = '';
    this.bufferedAmount = 0;
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
    this._listeners = {};
    this._id = 'ws' + (++wsSeq);
    this._path = u.pathname + u.search;

    wsSockets.set(this._id, this);
    var id = this._id;
    call('ws_open', [id, this._path]).catch(function () {
      onWsEvent({ id: id, kind: 'close', code: 1006, reason: 'bridge error' });
    });
  }

  BridgeWebSocket.CONNECTING = 0;
  BridgeWebSocket.OPEN = 1;
  BridgeWebSocket.CLOSING = 2;
  BridgeWebSocket.CLOSED = 3;
  BridgeWebSocket.prototype.CONNECTING = 0;
  BridgeWebSocket.prototype.OPEN = 1;
  BridgeWebSocket.prototype.CLOSING = 2;
  BridgeWebSocket.prototype.CLOSED = 3;

  BridgeWebSocket.prototype.addEventListener = function (type, fn) {
    if (typeof fn !== 'function') return;
    (this._listeners[type] = this._listeners[type] || []).push(fn);
  };

  BridgeWebSocket.prototype.removeEventListener = function (type, fn) {
    var list = this._listeners[type];
    if (!list) return;
    var i = list.indexOf(fn);
    if (i >= 0) list.splice(i, 1);
  };

  BridgeWebSocket.prototype._fire = function (type, ev) {
    var handler = this['on' + type];
    if (typeof handler === 'function') {
      try { handler.call(this, ev); }
      catch (e) { setTimeout(function () { throw e; }, 0); }
    }
    var list = this._listeners[type] || [];
    for (var i = 0; i < list.length; i++) {
      try { list[i].call(this, ev); } catch (e) { console.error(e); }
    }
  };

  BridgeWebSocket.prototype.send = function (data) {
    if (this.readyState === 0) {
      throw new DOMException("Failed to execute 'send' on 'WebSocket': Still in CONNECTING state.", 'InvalidStateError');
    }
    if (this.readyState !== 1) return;   // CLOSING / CLOSED: silently discarded (spec)
    call('ws_send', [this._id, typeof data === 'string' ? data : String(data)]);
  };

  BridgeWebSocket.prototype.close = function (code, reason) {
    if (this.readyState >= 2) return;
    this.readyState = 2;               // CLOSING
    call('ws_close', [this._id, code || 1000, reason || '']);
  };

  function onWsEvent(ev) {
    var ws = wsSockets.get(ev.id);
    if (!ws) return;
    if (ev.kind === 'open') {
      if (ws.readyState !== 0) return;
      ws.readyState = 1;
      ws._fire('open', new Event('open'));
    } else if (ev.kind === 'message') {
      if (ws.readyState !== 1) return;
      ws._fire('message', new MessageEvent('message', { data: ev.data }));
    } else if (ev.kind === 'close') {
      wsSockets.delete(ev.id);
      var wasOpen = ws.readyState === 1;
      ws.readyState = 3;
      if (!wasOpen) {
        try { ws._fire('error', new Event('error')); } catch (e) {}
      }
      var code = ev.code || 1000;
      var clean = code === 1000 || code === 1001;
      var closeEv;
      try {
        closeEv = new CloseEvent('close', { code: code, reason: ev.reason || '', wasClean: clean });
      } catch (e) {
        closeEv = { code: code, reason: ev.reason || '', wasClean: clean };
      }
      ws._fire('close', closeEv);
    }
  }

  // Only same-host sockets use the bridge; a foreign ws:// URL keeps the native object.
  window.WebSocket = function (url, protocols) {
    if (protocols) throw new SyntaxError('WebSocket subprotocols are not supported by the desktop bridge');
    var u;
    try { u = new URL(String(url), document.baseURI); } catch (e) { u = null; }
    if (u && u.host === location.host) return new BridgeWebSocket(url);
    return new NativeWebSocket(url);
  };
  window.WebSocket.prototype = BridgeWebSocket.prototype;
  window.WebSocket.CONNECTING = 0;
  window.WebSocket.OPEN = 1;
  window.WebSocket.CLOSING = 2;
  window.WebSocket.CLOSED = 3;

  // ------------------------------------------------------------------ window.open

  function openInAppViewer(href) {
    var old = document.getElementById('__coolemsViewer');
    if (old) old.parentNode.removeChild(old);

    var wrap = document.createElement('div');
    wrap.id = '__coolemsViewer';
    wrap.style.cssText = 'position:fixed;inset:0;z-index:2147483000;background:#0b0d10;' +
      'display:flex;flex-direction:column;';

    var bar = document.createElement('div');
    bar.style.cssText = 'display:flex;justify-content:flex-end;align-items:center;gap:8px;' +
      'padding:6px 10px;background:#14161a;border-bottom:1px solid #2a2d33;';
    var title = document.createElement('span');
    title.textContent = 'Preview';
    title.style.cssText = 'flex:1;color:#9aa0a6;font-size:12px;font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
    var closeBtn = document.createElement('button');
    closeBtn.textContent = 'Close';
    closeBtn.style.cssText = 'padding:5px 14px;background:#23262c;color:#e6e6e6;border:1px solid #3a3e45;' +
      'border-radius:6px;cursor:pointer;font-size:13px;';
    bar.appendChild(title);
    bar.appendChild(closeBtn);

    var frame = document.createElement('iframe');
    frame.src = href;
    frame.style.cssText = 'flex:1;width:100%;border:0;background:#ffffff;';

    wrap.appendChild(bar);
    wrap.appendChild(frame);
    document.body.appendChild(wrap);

    function onKey(e) { if (e.key === 'Escape') closeBtn.click(); }
    function close() {
      document.removeEventListener('keydown', onKey);
      if (wrap.parentNode) wrap.parentNode.removeChild(wrap);
    }
    closeBtn.onclick = close;
    document.addEventListener('keydown', onKey);
  }

  window.open = function (url) {
    if (!url) return null;
    var u;
    try { u = new URL(String(url), document.baseURI); } catch (e) { return null; }
    if (u.origin === location.origin) {
      openInAppViewer(u.href);
      return null;
    }
    if (u.protocol === 'http:' || u.protocol === 'https:') {
      call('open_external', [u.href]).catch(function () {});
      return null;
    }
    return nativeOpen ? nativeOpen.apply(window, arguments) : null;
  };

  // ------------------------------------------------------------------ Python -> JS push

  function emitLogs(records) {
    try {
      window.dispatchEvent(new CustomEvent('coolems-logs', { detail: records }));
    } catch (e) {}
  }

  window.__coolemsNative = {
    _deliver: function (payload) {
      if (!payload) return;
      if (payload.ws) {
        for (var i = 0; i < payload.ws.length; i++) onWsEvent(payload.ws[i]);
      }
      if (payload.logs && payload.logs.length) emitLogs(payload.logs);
    },
    isReady: function () { return apiReady(); }
  };

  // ------------------------------------------------------------------ public API for the page

  window.CoolemsDesktop = {
    origin: location.origin,
    isReady: function () { return apiReady(); },
    bridgeCall: function (name, args) { return call(name, args); },
    logsSnapshot: function (sinceSeq) {
      return call('logs_snapshot', [sinceSeq | 0]).then(function (res) {
        if (res && res.records && res.records.length) emitLogs(res.records);
        return res;
      });
    },
    logsClear: function () { return call('logs_clear', []); },
    openExternal: function (url) { return call('open_external', [String(url)]); }
  };
})();
