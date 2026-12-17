"""Frozen CLIENT updater - never hashed, never sent, never wiped by an update.

Started as `python -m client_updater` (the one thing the OS start script runs).
No pending update -> launches desktop.py. Pending update (pending.json) ->
pulls every file the SERVER owns over the normal /ws/client WebSocket, wipes every
file the keep list from client_update_started does not protect (a legacy SERVER that
sends no keep list is handled via its client_files.txt), writes the new stamp and
launches the new client.

Stdlib only: no venv packages, no third-party imports. The module must keep
working forever, so it is deliberately small and never depends on updatable code.
"""
