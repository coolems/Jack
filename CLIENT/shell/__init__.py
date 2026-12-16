"""COOLEMS CLIENT desktop shell (CLIENT_UPDATE).

There is no HTML server and no browser: the FastAPI app is called in-process
(shell/app_host.py), the page is served from memory on the synthesized https origin
https://coolems.local by the WebView2 handler (shell/webview2_host.py), and the JS
transport shim (static/ui/bridge-transport.js) talks to shell/bridge.py.
"""
