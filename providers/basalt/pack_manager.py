"""Console for the resumable .basalt pack download (start / watch / stop / clean).

The worker (pack_downloader.py) is spawned fully detached - no console, no job
object - so it keeps running when this console, the batch file that launched it,
or any UI closes. Watch mode only reads the part files, it never touches the
worker.

usage:
  python pack_manager.py run    URL DESTDIR NAME   start the worker if needed, then watch
  python pack_manager.py status URL DESTDIR NAME   print one status line and exit
  python pack_manager.py stop   URL DESTDIR NAME   terminate the worker (resume later)
  python pack_manager.py clean  URL DESTDIR NAME   delete the .parts folder

exit codes:
  0  pack complete      3  worker gone, pack incomplete
  4  bad usage          5  final file present but wrong size
  clean refuses (3) while a worker is still running
"""
import json
import os
import shutil
import subprocess
import sys
import time

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
STALL_SECONDS = 150
MIB = 1 << 20
GIB = 1 << 30
LINE_WIDTH = 118


def find_worker(name):
    """Process id of a running pack_downloader.py for this file, else None."""
    query = (
        "Get-CimInstance Win32_Process | Where-Object "
        "{{ $_.Name -eq 'python.exe' -and $_.CommandLine -like '*pack_downloader.py*{0}*' }} "
        "| Select-Object -First 1 -ExpandProperty ProcessId"
    ).format(name)
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NoLogo", "-Command", query],
            capture_output=True, text=True, timeout=60,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return int(out) if out.isdigit() else None


def alive(pid):
    """True/False for a known pid, None when there is no pid to check."""
    if not pid:
        return None
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        fields = [field.strip().strip('"') for field in line.split('","')]
        if len(fields) > 1 and fields[1] == str(pid):
            return True
    return False


def part_bytes(parts_dir):
    total = 0
    try:
        with os.scandir(parts_dir) as entries:
            for entry in entries:
                try:
                    total += entry.stat().st_size
                except OSError:
                    pass
    except OSError:
        return 0
    return total


def part_count(parts_dir):
    try:
        return len(os.listdir(parts_dir))
    except OSError:
        return 0


def expected_size(state_path):
    try:
        with open(state_path, encoding="utf-8") as fh:
            return int(json.load(fh).get("size") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def eta_text(seconds):
    if seconds <= 0 or seconds > 30 * 86400:
        return "?"
    seconds = int(seconds)
    if seconds >= 3600:
        return "%dh %02dm" % (seconds // 3600, seconds % 3600 // 60)
    return "%dm %02ds" % (seconds // 60, seconds % 60)


def spawn(worker, url, dest, log_path):
    """Start the worker with no console and no inherited handles; returns Popen.

    CREATE_BREAKAWAY_FROM_JOB keeps the worker out of any kill-on-close job the
    launching process may sit in (the Jack UI process tree, for example); it is
    skipped when the job does not allow breakaway.
    """
    os.makedirs(dest, exist_ok=True)
    args = [sys.executable, "-u", worker, url, dest]
    options = dict(
        cwd=dest,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        close_fds=True,
    )
    with open(log_path, "ab") as log:
        options["stdout"] = log
        try:
            return subprocess.Popen(
                args,
                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB,
                **options,
            )
        except OSError:
            return subprocess.Popen(
                args,
                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                **options,
            )


def free_gib(path):
    """Free space of the volume holding path, 0.0 when it cannot be read."""
    try:
        return shutil.disk_usage(path).free / GIB
    except OSError:
        return 0.0


def render(done, target, rate, pid, parts_spawned):
    """One padded status line: bytes, %, speed, eta, part files, worker."""
    if target:
        pct = done * 100.0 / target
        eta = eta_text(max(0, target - done) / rate if rate > 0 else 0)
        head = "%7.2f / %6.2f GiB %5.1f%% %6.2f MB/s eta %-9s" % (
            done / GIB, target / GIB, pct, rate, eta,
        )
    else:
        head = "%7.2f /  ?.?? GiB   ?.?%% %6.2f MB/s eta ?         " % (
            done / GIB, rate,
        )
    who = ("pid %d" % pid) if pid else "pid ?"
    return "%s  parts %d  %s" % (head, parts_spawned, who)


def do_status(url, dest, name):
    parts_dir = os.path.join(dest, name + ".parts")
    state_path = os.path.join(dest, name + ".state.json")
    final = os.path.join(dest, name)
    done = part_bytes(parts_dir)
    target = expected_size(state_path)
    pid = find_worker(name)
    if os.path.exists(final):
        size = os.path.getsize(final)
        head = "[ok] complete: %s (%.2f GiB)" % (final, size / GIB)
        tail = "size check %s" % ("PASS" if size == target or not target else "FAIL")
        print("%s  %s" % (head, tail))
        return 0
    if os.path.exists(final + ".joining"):
        print("[..] joining parts into the final file")
        return 3
    print("[..] %.2f / %.2f GiB  %.0f%%  worker %s"
          % (done / GIB, target / GIB,
             done * 100.0 / target if target else 0,
             ("pid %d" % pid) if pid else "not running"))
    print("     dest %s  free %.1f GiB" % (dest, free_gib(dest)))
    return 3


def do_run(url, dest, name, worker, log_path):
    parts_dir = os.path.join(dest, name + ".parts")
    state_path = os.path.join(dest, name + ".state.json")
    final = os.path.join(dest, name)

    pid = find_worker(name)
    if pid:
        print("[i] worker already running, pid %d - watching it, not touching it" % pid)
    elif os.path.exists(final) and os.path.getsize(final) == expected_size(state_path):
        print("[ok] pack already complete: %s" % final)
        return 0
    else:
        print("[i] free space on %s: %.1f GiB" % (dest, free_gib(dest)))
        print("[i] starting worker (detached; log: %s)" % log_path)
        spawn(worker, url, dest, log_path)
        time.sleep(3)
        pid = find_worker(name)
        if not pid:
            print("[x] worker did not start - check the log above")
            return 3
        print("[i] worker pid %d" % pid)

    target = expected_size(state_path)
    previous, previous_at = part_bytes(parts_dir), time.time()
    rate, last_growth, peak = 0.0, time.time(), 0.0
    try:
        while True:
            time.sleep(1.0)
            now_at = time.time()
            done = part_bytes(parts_dir)
            spawned_parts = part_count(parts_dir)
            if not target:
                target = expected_size(state_path)
            interval = now_at - previous_at
            instant = (done - previous) / interval / MIB if interval > 0 else 0.0
            rate = max(0.0, instant if rate == 0 else rate * 0.7 + instant * 0.3)
            peak = max(peak, rate)
            if done != previous:
                last_growth = now_at
            previous, previous_at = done, now_at

            if os.path.exists(final):
                size = os.path.getsize(final)
                print("\r" + " " * LINE_WIDTH + "\r", end="")
                if not target or size == target:
                    print("[ok] joined: %s (%.2f GiB)" % (final, size / GIB))
                    print("[i] average %.2f MB/s, peak %.2f MB/s" % (rate, peak))
                    return 0
                print("[x] final file is %d bytes, expected %d" % (size, target))
                return 5

            joining = os.path.exists(final + ".joining")
            label = "joining" if joining else "downloading"
            line = "%s  %s" % (label, render(done, target, rate, pid or 0, spawned_parts))
            if now_at - last_growth > STALL_SECONDS:
                line += "  (no data for %ds)" % int(now_at - last_growth)
            print(line.ljust(LINE_WIDTH)[:LINE_WIDTH], end="\r", flush=True)

            if alive(pid) is False and not os.path.exists(final + ".joining"):
                print("\r" + " " * LINE_WIDTH + "\r", end="")
                print("[!] worker pid %d is gone - pack incomplete at %.2f / %.2f GiB"
                      % (pid, done / GIB, target / GIB))
                print("    run this batch again to resume from the same bytes")
                return 3
    except KeyboardInterrupt:
        print("\r" + " " * LINE_WIDTH + "\r", end="")
        print("[i] watch stopped - the worker keeps downloading")
        return 0


def do_stop(url, dest, name):
    pid = find_worker(name)
    if not pid:
        print("[i] no worker running for %s" % name)
        return 0
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    time.sleep(1)
    print("[ok] worker pid %d stopped; run again to resume" % pid)
    return 0


def do_clean(url, dest, name):
    """Delete the .parts folder; refused while a worker still holds those files open."""
    parts_dir = os.path.join(dest, name + ".parts")
    if not os.path.isdir(parts_dir):
        print("[i] nothing to clean: %s" % parts_dir)
        return 0
    pid = find_worker(name)
    if pid:
        print("[x] worker pid %d is running and holds part files open - refused" % pid)
        print("    stop it first, then clean:  %s stop" % os.path.basename(sys.argv[0]))
        return 3
    freed = part_bytes(parts_dir) / GIB
    subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", parts_dir], capture_output=True)
    if os.path.isdir(parts_dir):
        print("[x] %s still holds %d part file(s) - something else has them open"
              % (parts_dir, part_count(parts_dir)))
        return 3
    print("[ok] removed %s (%.2f GiB freed)" % (parts_dir, freed))
    return 0


def main(argv):
    if len(argv) < 5:
        print(__doc__.strip())
        return 4
    action, url, dest, name = argv[1], argv[2], argv[3], argv[4]
    here = os.path.dirname(os.path.abspath(__file__))
    worker = os.path.join(here, "pack_downloader.py")
    log_path = os.path.join(dest, "download.log")
    if action in ("run", "status") and not os.path.isfile(worker):
        print("[x] missing worker: %s" % worker)
        return 4
    if action == "run":
        return do_run(url, dest, name, worker, log_path)
    if action == "status":
        return do_status(url, dest, name)
    if action == "stop":
        return do_stop(url, dest, name)
    if action == "clean":
        return do_clean(url, dest, name)
    print(__doc__.strip())
    return 4


if __name__ == "__main__":
    sys.exit(main(sys.argv))
