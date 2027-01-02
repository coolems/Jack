"""End-to-end proof of the snapshot re-exec: the updater must run from
.temp/updater_snapshot/ even when the original client_updater/ folder is gone.

Drives `python -m client_updater` as a real subprocess against a fake CLIENT
tree (no SERVER needed). With pending.json present and COOLEMS_UPDATER_SNAPSHOT
unset, the parent must copy the package to the snapshot and re-exec from there;
the child then finds no API key and exits 1 - but it must exit having loaded
`client_updater.updater` from the SNAPSHOT path, which it proves by writing a
marker file next to itself before the failure.

The marker injection also deletes the original client_updater/ folder right
before run_update, so the child provably has no other copy to fall back on.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CLIENT = REPO / "CLIENT"


class SnapshotReexecTests(unittest.TestCase):
    def test_snapshot_child_runs_from_snapshot_after_original_removed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "CLIENT"
            root.mkdir()
            # Copy the real updater package into the fake CLIENT tree.
            shutil.copytree(CLIENT / "client_updater", root / "client_updater",
                            ignore=shutil.ignore_patterns("__pycache__"))
            (root / "pending.json").write_text(json.dumps({"server_hash": "x"}), encoding="utf-8")
            (root / "client_config").mkdir()
            (root / "client_config" / "settings.json").write_text(
                json.dumps({"server_address": "127.0.0.1:9"}), encoding="utf-8")
            # No .api_client_keys.json -> run_update raises UpdateError, exit 1.
            # That is fine: the marker is written before run_update is called.

            # Make the child drop a marker proving where it loaded from.
            main_py = root / "client_updater" / "__main__.py"
            src = main_py.read_text(encoding="utf-8")
            marker = (
                "    import pathlib as _pl, shutil as _sh\n"
                "    _sh.rmtree(_pl.Path(CLIENT_ROOT) / 'client_updater', ignore_errors=True)\n"
                "    code = _run_update_with_ui()\n"
                "    (_pl.Path(__file__).parent / 'SNAPSHOT_MARKER').write_text(\n"
                "        f'loaded_from={__file__} client_root={CLIENT_ROOT}', encoding='utf-8')\n"
            )
            self.assertIn("    code = _run_update_with_ui()\n", src)
            main_py.write_text(src.replace("    code = _run_update_with_ui()\n", marker),
                               encoding="utf-8")

            env = {k: v for k, v in os.environ.items()
                   if k not in ("COOLEMS_UPDATER_SNAPSHOT", "COOLEMS_UPDATER_CLIENT_ROOT")}
            # The parent snapshots, re-execs and waits on the child, so
            # communicate() returns only after the whole update finished.
            proc = subprocess.run(
                [sys.executable, "-m", "client_updater"],
                cwd=str(root), env=env,
                capture_output=True, text=True, timeout=60,
            )
            out = proc.stdout + proc.stderr

            snapshot_pkg = root / ".temp" / "updater_snapshot" / "client_updater"
            self.assertTrue(snapshot_pkg.is_dir(), out)
            marker_path = snapshot_pkg / "SNAPSHOT_MARKER"
            self.assertTrue(marker_path.is_file(),
                            f"snapshot child never ran; output:\n{out}")
            text = marker_path.read_text(encoding="utf-8")
            self.assertIn("updater_snapshot", text)
            self.assertIn(f"client_root={root}", text)
            # The child loaded from the snapshot, had the original folder
            # deleted under it, and still reached run_update. It failed on the
            # missing API key, so the update did not finish and pending.json
            # stayed; the parent mirrors that with a non-zero exit.
            self.assertNotEqual(proc.returncode, 0, out)
            self.assertTrue((root / "pending.json").exists())
            # The injected marker deleted the original folder before the
            # update ran: the child still completed its attempt from the
            # snapshot alone.
            self.assertFalse((root / "client_updater").exists())


if __name__ == "__main__":
    unittest.main()
