"""COOLEMS SERVER desktop shell (adapted from the CLIENT shell).

There is no HTML server and no browser on Windows: the FastAPI app is called in-process
(shell/app_host.py), the page is served from memory on the synthesized https origin
https://coolems.local by the WebView2 handler (shell/webview2_host.py), and the JS
transport shim (static/ui/bridge-transport.js) talks to shell/bridge.py.

On Linux the same FastAPI app is served over HTTP by uvicorn (desktop.py) and the page
uses plain fetch() - bridge-transport.js installs itself only when pywebview exists.
"""
