"""generate_image - embedded PROGRESS_TQDM_SOURCE used by the model-cache prep script."""




# ---------------------------------------------------------------------------
# Live model-download progress (2026-09-21). PROGRESS_TQDM_SOURCE is embedded in the
# prep script below, which runs INSIDE THE TOOL VENV. It defines a tqdm-compatible
# class that huggingface_hub's snapshot_download uses for its per-file bars: instead of
# redrawing terminal bars it prints one compact JSON line to stdout every ~0.5 s:
#     {"type": "file", "filename": "...", "size": N, "downloaded": N,
#      "speed_bps": F, "eta_sec": F}
# ensure_model_cached() streams those lines and merges them into the runtime's
# .setup_progress.json (stage 'model') - the same file the venv/pip stages write.
# The MODEL_READY/MODEL_NOT_READY contract is unchanged: progress lines are extra
# stdout that only feeds the UI; a tracking failure can never break the download.
# ---------------------------------------------------------------------------

PROGRESS_TQDM_SOURCE = r'''import sys as _sys, json as _json, time as _time


class ProgressTqdm:
        """tqdm-compatible progress bar that PRINTS JSON lines instead of redrawing bars.
        huggingface_hub 1.x (against the hf source) builds FIVE kinds of bars from this
        class during snapshot_download:
          * per-file download bars - desc is the file name (http path) or '<name>:
            reconstructing file' / '<name>: downloading bytes' (xet path; both route to ONE
            instance because we expose update_transfer). These carry the real file names and
            are what the UI 'Current' line shows.
          * "Fetching N files" counter, "Downloading bytes" network aggregate and
            "Reconstructing ..." on-disk aggregate (snapshot level - no file name).
        """

        _lock = None  # class-level lock shared by hf_thread_map worker threads (tqdm API)
        _bars = {}    # id(self) -> bar: registry so any open bar can compute the aggregate

        @classmethod
        def get_lock(cls):
            if cls._lock is None:
                import threading as _threading
                cls._lock = _threading.Lock()
            return cls._lock

        @classmethod
        def set_lock(cls, lock):
            cls._lock = lock

        # -- bar classification (by description) ------------------------------------
        @staticmethod
        def _classify(desc):
            d = str(desc or "").strip()
            if d.lower().startswith("[dry-run]"):  # snapshot_download's dry-run prefix
                d = d[len("[dry-run]"):].strip()
            for suf in (": reconstructing file", ": downloading bytes"):  # xet direct-mode reporter bars
                if d.lower().endswith(suf):
                    d = d[: -len(suf)].strip()
            low = d.lower()
            if low.startswith("fetching") and "file" in low:
                return "count"
            if low == "downloading bytes":
                return "total"
            if low.startswith("reconstruct") or low in ("download complete", "reconstruction complete"):
                return "phase"
            if "/" in d or "." in d:  # looks like a file name / URL tail (per-file bar)
                return "file"
            return "phase"

        @staticmethod
        def _clean_name(desc):
            """File name for the UI: strip hf's truncation markers and xet suffixes."""
            d = str(desc or "").strip()
            if d.lower().startswith("[dry-run]"):
                d = d[len("[dry-run]"):].strip()
            for suf in (": reconstructing file", ": downloading bytes"):
                if d.lower().endswith(suf):
                    d = d[: -len(suf)].strip()
            d = d.replace("(…)", "").replace("(...)", "")  # hf truncates long names to 40 chars
            return d[:300]

        def __init__(self, desc=None, total=None, unit=None, initial=0, **kwargs):
            self.desc = str(desc or "")[:300]
            self._kind = self._classify(self.desc)
            try:
                self._total = int(total) if total else 0
            except (TypeError, ValueError):
                self._total = 0
            try:
                self._n = max(0, int(initial)) if initial else 0
            except (TypeError, ValueError):
                self._n = 0
            self._t_start = None    # first byte update - anchor for the speed average
            self._last_emit = 0.0   # throttle anchor (~0.5 s)
            self._dirty = False     # n/total changed since the last emit
            self._closed = False
            # Network bytes received for this file (xet 'downloading bytes' side of the
            # bar). hf 1.33 shares ONE bar between transfer and reconstruction and calls
            # update_transfer() continuously while update() (bytes assembled on disk) may
            # not move until the file is finished - see _live.
            self._transfer = 0
            try:
                ProgressTqdm._bars[id(self)] = self
            except Exception:
                pass

        @property
        def total(self):
            return self._total

        @total.setter
        def total(self, value):
            try:
                v = int(value) if value else 0
            except (TypeError, ValueError):
                v = 0
            if v > self._total:     # monotonic - hf only ever grows it
                self._total = v
                self._dirty = True

        @property
        def n(self):
            return self._n

        @n.setter
        def n(self, value):
            try:
                v = int(value) if value else 0
            except (TypeError, ValueError):
                v = 0
            self._n = max(0, v)
            self._dirty = True

        # -- emit --------------------------------------------------------------------
        @property
        def _live(self):
            """Live byte count for THIS file: reconstruction or network, whichever is ahead.

            Verified against huggingface_hub 1.33 + hf_xet (real 253 MB download): the xet
            path calls update_transfer() ~every 0.1 s with network bytes, but calls
            update() only at the very END (67 MB, then 186 MB, then close). Reporting only
            `n` therefore froze the UI for the entire file - minutes of "4.6 GB / 4.6 GB"
            while the network was clearly busy. The transfer counter is the only live
            signal during an xet download, so the row reports max(n, transfer), capped at
            the file size. When the file completes, `n` reaches total and wins anyway.
            """
            n = int(self._n)
            transfer = int(getattr(self, "_transfer", 0) or 0)
            live = n if n >= transfer else transfer
            total = int(self._total or 0)
            return min(live, total) if total > 0 else live

        def _speed_bps(self, now):
            """Bytes/second average since the first update - stable, no burst spikes."""
            if self._t_start is None or now <= self._t_start:
                return 0.0
            return max(0.0, float(self._live)) / max(now - self._t_start, 1e-6)

        @staticmethod
        def _aggregate():
            """Running totals over ALL open per-file bars (done ones included)."""
            done = size = 0
            try:
                for b in list(ProgressTqdm._bars.values()):
                    if getattr(b, "_kind", None) != "file":
                        continue
                    t = int(getattr(b, "_total", 0) or 0)
                    n = int(getattr(b, "_live", 0) or 0)
                    size += t
                    done += n
            except Exception:
                pass
            return done, size

        def _emit(self):
            try:
                now = _time.time()
                payload = {"type": self._kind}
                if self._kind == "count":
                    payload["done"] = self._n
                    payload["total"] = self._total
                elif self._kind == "file":
                    speed = self._speed_bps(now)
                    agg_done, agg_size = self._aggregate()
                    live = self._live
                    payload["filename"] = self._clean_name(self.desc)
                    payload["size"] = self._total
                    payload["downloaded"] = live
                    if speed > 0:
                        payload["speed_bps"] = round(speed, 1)
                        if self._total > live:
                            payload["eta_sec"] = round(min((self._total - live) / max(speed, 1.0), 86400.0), 1)
                    payload["agg_done"] = agg_done
                    payload["agg_size"] = agg_size
                else:  # total / phase aggregates (snapshot level)
                    speed = self._speed_bps(now)
                    payload["downloaded"] = self._n
                    payload["size"] = self._total
                    if self._kind == "phase":
                        payload["label"] = self.desc
                    if speed > 0:
                        payload["speed_bps"] = round(speed, 1)
                # done=True ONLY for per-file bars - on close OR when a file bar reached its own
                # total (xet bars stay open, so the 100% event is their only completion signal).
                # Count/total/phase bars must NEVER carry it: hf closes the 'Fetching N files'
                # counter at run end and int(True) == 1 would clobber files_done to 1. A count
                # close event keeps its real done=N (the number of finished files).
                if self._kind == "file" and (self._closed or (self._total > 0 and self._n >= self._total)):
                    payload["done"] = True
                _sys.stdout.write(_json.dumps(payload) + "\n")
                _sys.stdout.flush()
            except Exception:
                pass

        def _maybe_emit(self, force=False):
            """Throttled emit: at most ~2 JSON lines/second per bar while it is active."""
            now = _time.time()
            if not force:
                if (now - self._last_emit) < 0.5:
                    return
                if not self._dirty:
                    return
            self._last_emit = now
            self._dirty = False
            self._emit()

        def update(self, n=1):
            try:
                now = _time.time()
                added = int(n) if n else 0
                self.n += added    # property setter clamps and marks dirty
                if added > 0 and self._t_start is None:
                    self._t_start = now
                done = (self._total > 0 and self._n >= self._total) or self._closed
                # A finished file must be marked done EVEN IF hf never closes its bar (the xet
                # reporter leaves aggregated bars open - verified in the hf source). Emit once.
                if done:
                    if not self._dirty and not self._closed and getattr(self, "_done_emitted", False):
                        return
                    self._done_emitted = True
                    self._maybe_emit(force=True)
                    return
                self._maybe_emit()
            except Exception:
                pass  # progress must never break the download

        def update_transfer(self, n=1):
            """Network bytes received for this file (the xet path's ONLY live signal).

            huggingface_hub 1.33 shares one bar between the transfer and reconstruction
            reporters: update_transfer() fires every ~0.1 s while the file streams,
            update() (bytes assembled) can stay at 0 until the download is over. Ignoring
            this method - which the previous shim did - meant a 5 GB shard produced NO
            event for its whole download and the UI showed the previous finished file for
            minutes. The counter feeds _live and drives the same throttled emit.
            """
            try:
                added = int(n) if n else 0
                if added > 0:
                    self._transfer = int(getattr(self, "_transfer", 0) or 0) + added
                    if self._t_start is None:
                        self._t_start = _time.time()
                    self._dirty = True
                    self._maybe_emit()
            except Exception:
                pass  # progress must never break the download

        def close(self):
            try:
                if self._closed:
                    return
                self._closed = True
                # A closed file bar means the file is complete: report it at its full size
                # even when the live counters lagged (xet reconstruction may under-report).
                if self._total > 0 and self._n < self._total:
                    self._n = self._total
                self._emit()       # final state (done=True) - the UI marks this file finished
            except Exception:
                pass
            finally:
                try:
                    ProgressTqdm._bars.pop(id(self), None)  # keep the aggregate registry bounded
                except Exception:
                    pass

        # -- tqdm API surface used by huggingface_hub ---------------------------------
        def refresh(self, *args, **kwargs):
            try:
                if not self._closed and self._dirty:
                    self._maybe_emit(force=True)  # hf calls this right after total growth
            except Exception:
                pass

        def set_description(self, desc=None, refresh=True):
            try:
                if desc is not None and str(desc).strip():
                    self.desc = str(desc)[:300]
                    old_kind = self._kind
                    self._kind = self._classify(self.desc)  # 'Reconstruction complete' reclassifies
                    if self._kind != "file" and old_kind == "file":
                        pass  # a file bar was never relabeled in hf; keep its name for the UI
                    else:
                        self._last_emit = _time.time()
                        self._emit()   # completion labels reach the UI live (2-3 calls per run)
            except Exception:
                pass

        def set_description_str(self, desc=None, refresh=True):
            self.set_description(desc)

        # Defensive no-ops for the xet reporter surface (direct-download mode only).
        # NOTE: update_transfer is NOT a no-op - it is the only live signal on the xet
        # path and is defined above with the emit logic.
        def set_postfix_str(self, postfix=None, refresh=False):
            pass

        def set_transfer_postfix_str(self, postfix=None, refresh=False):
            pass

        @property
        def format_dict(self):
            return {}

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            try:
                self.close()
            except Exception:
                pass
            return False


def _progress_tqdm(full_path=None):
        """Factory huggingface_hub passes as tqdm_class (it calls it once per bar).

        *full_path* is the repo-relative path of the file being downloaded. hf's xet bar
        is described with the BASENAME only, so when the full path is known the bar's
        description is upgraded to it - the UI then names 'vae/config.json' instead of a
        bare 'config.json' that exists in three components of the same repo, and the
        server-side merge matches the manifest row exactly instead of guessing by suffix.
        """
        if not full_path:
            return ProgressTqdm
        full_path = str(full_path)
        base = full_path.rsplit("/", 1)[-1]

        class _NamedProgressTqdm(ProgressTqdm):
            def __init__(self, *args, **kwargs):
                desc = kwargs.get("desc")
                if desc is None and args:
                    desc = args[0]
                d = str(desc or "")
                # Only upgrade a BARE basename: some hf paths already pass the repo path
                # (then replacing would produce 'vae/vae/...').
                if base and base in d and full_path not in d:
                    d = d.replace(base, full_path, 1)
                    if args:
                        args = (d,) + tuple(args[1:])
                    else:
                        kwargs["desc"] = d
                super().__init__(*args, **kwargs)

        return _NamedProgressTqdm



'''
