"""pack_prewarm.py - feed a .basalt pack to the engine with big sequential reads.

The engine's own loader (basalt.exe 0.7.x, no flag changes it) reads the pack in
small requests, so the load runs at the drive's small-request rate. On this box the
same file measures ~350 MB/s read as one stream of small blocks and 0.8-3.0 GB/s as
several parallel multi-MiB streams (own --bench numbers move with the drive's state,
so re-run it before trusting a figure). This helper reads the pack in --block-mib
blocks from --threads streams and stays only --ahead-mib in front of the engine's own
cumulative read counter, so the engine's small reads are served from the OS file
cache instead of from the drive.

Stops on: pack fully read, engine process gone, engine stopped reading, --max-minutes.

    python pack_prewarm.py --pack MODEL.basalt
    python pack_prewarm.py --pack MODEL.basalt --bench

Windows only (GetProcessIoCounters, Toolhelp32, GlobalMemoryStatusEx).
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time

MiB = 1024 * 1024
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.c_void_p]
k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.c_void_p]
k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE = 0xFFFFFFFFFFFFFFFF
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_QUERY_INFORMATION = 0x0400
O_BINARY = getattr(os, "O_BINARY", 0)


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260)]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


_MEM = MEMORYSTATUSEX()
_MEM.dwLength = ctypes.sizeof(MEMORYSTATUSEX)


def free_ram_mib() -> int:
    if not k32.GlobalMemoryStatusEx(ctypes.byref(_MEM)):
        return 0
    return int(_MEM.ullAvailPhys // MiB)


def pids_by_name(name: str) -> list[int]:
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (None, INVALID_HANDLE, -1):
        return []
    out: list[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == name.lower():
                out.append(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def process_read_bytes(pid: int) -> int:
    for access in (PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_QUERY_INFORMATION):
        handle = k32.OpenProcess(access, False, pid)
        if not handle:
            continue
        try:
            counters = IO_COUNTERS()
            if k32.GetProcessIoCounters(handle, ctypes.byref(counters)):
                return int(counters.ReadTransferCount)
        finally:
            k32.CloseHandle(handle)
    return 0


def engine_read_map(name: str) -> dict[int, int] | None:
    """Bytes read so far by each process with this image name, keyed by pid; None when none runs."""
    pids = pids_by_name(name)
    if not pids:
        return None
    return {pid: process_read_bytes(pid) for pid in pids}


def read_block(path: str, offset: int, length: int) -> int:
    fd = os.open(path, os.O_RDONLY | O_BINARY)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        got = 0
        while got < length:
            chunk = os.read(fd, length - got)
            if not chunk:
                break
            got += len(chunk)
        return got
    finally:
        os.close(fd)


def read_slice(path: str, offset: int, length: int, block: int, threads: int) -> int:
    """Read `length` bytes from `offset` as `threads` parallel streams of `block` bytes."""
    parts = max(1, min(threads, max(1, length // block)))
    per = (length // parts) // block * block or block
    results = [0] * parts
    errors: list[BaseException] = []

    def work(i: int) -> None:
        start = offset + i * per
        want = min(per, max(0, offset + length - start))
        try:
            results[i] = read_block(path, start, want)
        except OSError as exc:                      # re-raised by the caller
            errors.append(exc)

    crew = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(parts)]
    for t in crew:
        t.start()
    for t in crew:
        t.join()
    if errors:
        raise errors[0]
    return sum(results)


class Recorder:
    """stdout when no --log, else the log file only (the bat starts this minimised)."""

    def __init__(self, path: str | None):
        self.file = open(path, "a", encoding="utf-8", buffering=1) if path else None
        self.started = time.time()

    def say(self, message: str) -> None:
        line = time.strftime("%H:%M:%S", time.localtime()) + " " + message
        if self.file:
            self.file.write(line + "\n")
        else:
            print(line, flush=True)

    def close(self) -> None:
        if self.file:
            self.file.close()


def prewarm(args: argparse.Namespace) -> int:
    size = os.path.getsize(args.pack)
    block = max(MiB, args.block_mib * MiB)
    threads = max(1, args.threads)
    ahead = max(block, args.ahead_mib * MiB)
    rec = Recorder(args.log)
    rec.say("prewarm start pack=%s %.2f GiB block=%d MiB threads=%d ahead=%d MiB floor=%d MiB engine=%s"
            % (args.pack, size / (1024 * MiB), args.block_mib, threads, args.ahead_mib,
               args.min_free_mib, args.engine))
    pos = 0
    engine_bytes = 0
    engine_base: dict[int, int] | None = None
    engine_seen_at: float | None = None
    engine_touch = time.time()
    report = 0.0
    status = "pack fully warmed"
    try:
        while True:
            now = time.time()
            if now - rec.started > args.max_minutes * 60:
                status = "max-minutes reached at %d MiB" % (pos // MiB)
                break
            if pos >= size:
                break
            seen = engine_read_map(args.engine)
            if seen is None:
                if engine_seen_at is None:
                    if now - rec.started > args.grace_s:
                        status = "no %s process appeared within %ds" % (args.engine, args.grace_s)
                        break
                elif now - engine_touch > args.gone_s:
                    status = "engine process gone at %d MiB" % (pos // MiB)
                    break
            else:
                engine_seen_at = engine_seen_at or now
                if engine_base is None:
                    # A process's read counter is cumulative for its whole life, and this image
                    # name also matches an engine another model left running (that one showed
                    # 96 GiB here and froze the pacing at a negative lead). Pace on the growth
                    # each process shows from its first sighting, never on the absolute value.
                    engine_base = dict(seen)
                    rec.say("prewarm engine counters: %d process(es), %d MiB read before the warm-up"
                            % (len(seen), sum(seen.values()) // MiB))
                grew = 0
                for pid, total in seen.items():
                    grew += max(0, total - engine_base.setdefault(pid, total))
                if grew > engine_bytes:
                    engine_bytes = grew
                    engine_touch = now
            lead = pos - engine_bytes
            if lead >= ahead:
                if now - engine_touch > args.idle_s:
                    status = "engine stopped reading %.0fs ago at %d MiB" % (args.idle_s, pos // MiB)
                    break
                time.sleep(0.2)
                continue
            if free_ram_mib() < args.min_free_mib:
                time.sleep(1.0)
                continue
            want = min(block * threads, ahead - max(0, lead), size - pos)
            want = min(max(block, want // block * block), size - pos)
            began = time.time()
            try:
                got = read_slice(args.pack, pos, want, block, threads)
            except OSError as exc:
                status = "read error at %d MiB: %s" % (pos // MiB, exc)
                break
            if got <= 0:
                status = "read returned nothing at %d MiB" % (pos // MiB)
                break
            pos += got
            if now - report >= args.report_s:
                report = now
                rate = got / max(1e-6, time.time() - began) / MiB
                rec.say("pos=%d MiB engine=%d MiB lead=%d MiB read=%d MB/s ram_free=%d MiB"
                        % (pos // MiB, engine_bytes // MiB, lead // MiB, int(rate), free_ram_mib()))
    except KeyboardInterrupt:
        status = "interrupted at %d MiB" % (pos // MiB)
    overall = pos / max(1e-6, time.time() - rec.started) / MiB
    rec.say("prewarm stop: %s, %d MiB of %d MiB in %.1fs (%.0f MB/s)"
            % (status, pos // MiB, size // MiB, time.time() - rec.started, overall))
    rec.close()
    return 0 if pos >= size else 1


def bench(args: argparse.Namespace) -> int:
    size = os.path.getsize(args.pack)
    total = max(16, args.bench_mib) * MiB
    cases = [("4 KiB x1", 4096, 1), ("64 KiB x1", 64 * 1024, 1), ("1 MiB x1", MiB, 1),
             ("%d MiB x%d" % (args.block_mib, args.threads), args.block_mib * MiB, args.threads)]
    if size < total * len(cases) + 128 * MiB:
        total = max(16 * MiB, (size - 128 * MiB) // len(cases) // MiB * MiB)
    base = max(0, size - total * len(cases) - 64 * MiB)
    print("pack   %s  %.2f GiB" % (args.pack, size / (1024 * MiB)))
    print("%d MiB per row from %.2f GiB up, one pass each: no row reuses another row's pages"
          % (total // MiB, base / (1024 * MiB)))
    small = 0.0
    rate = 0.0
    for i, (label, block, threads) in enumerate(cases):
        began = time.time()
        got = read_slice(args.pack, base + i * total, total, block, threads)
        seconds = max(1e-6, time.time() - began)
        rate = got / seconds / MiB
        small = small or rate
        print("%-12s %8.1f MB/s   %6.1f MiB in %6.2f s" % (label, rate, got / MiB, seconds))
    if small:
        print("big blocks against the 4 KiB row: %.1fx" % (rate / small))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Warm the OS file cache for a .basalt pack with big reads.")
    ap.add_argument("--pack", required=True, help="the .basalt file the engine is loading")
    ap.add_argument("--engine", default="basalt.exe", help="image name whose reads pace the warm-up")
    ap.add_argument("--block-mib", type=int, default=8, help="read size in MiB (default 8)")
    ap.add_argument("--threads", type=int, default=4, help="parallel read streams (default 4)")
    ap.add_argument("--ahead-mib", type=int, default=1536, help="how far ahead of the engine to stay (default 1536)")
    ap.add_argument("--min-free-mib", type=int, default=4096, help="pause below this much free RAM (default 4096)")
    ap.add_argument("--grace-s", type=int, default=60, help="wait this long for the engine process (default 60)")
    ap.add_argument("--idle-s", type=int, default=30, help="stop after this long without engine reads (default 30)")
    ap.add_argument("--gone-s", type=int, default=5, help="stop this long after the engine disappeared (default 5)")
    ap.add_argument("--max-minutes", type=int, default=30, help="hard stop (default 30)")
    ap.add_argument("--report-s", type=int, default=2, help="progress line period in seconds (default 2)")
    ap.add_argument("--log", help="append the progress lines to this file instead of stdout")
    ap.add_argument("--bench", action="store_true", help="measure this pack's read rate by block size and exit")
    ap.add_argument("--bench-mib", type=int, default=512, help="bytes per row in --bench (default 512 MiB)")
    args = ap.parse_args(argv)
    if not os.path.exists(args.pack):
        print("pack not found: %s" % args.pack, file=sys.stderr)
        return 2
    return bench(args) if args.bench else prewarm(args)


if __name__ == "__main__":
    sys.exit(main())
