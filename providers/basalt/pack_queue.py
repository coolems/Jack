"""Start the next pack download once the previous one is complete.

Runs detached like the download worker itself, so the queue survives a closed
console or a restarted Jack UI. It only watches: when the first pack's final
file is in place (and its worker is gone) it spawns the download worker for the
second pack through pack_manager, then exits.

usage:
  python pack_queue.py FIRST_URL FIRST_DEST FIRST_NAME NEXT_URL NEXT_DEST NEXT_NAME [LOG]

exit codes:
  0  next pack started (or it was already complete)
  1  the first pack stopped without completing - nothing started
  4  bad usage
"""
import importlib.util
import os
import sys
import time

POLL_SECONDS = 30
MAX_HOURS = 24


def load_manager(here):
    spec = importlib.util.spec_from_file_location("pack_manager", os.path.join(here, "pack_manager.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def say(text):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text), flush=True)


def main(argv):
    if len(argv) < 8:
        print(__doc__.strip())
        return 4
    first_url, first_dest, first_name = argv[1], argv[2], argv[3]
    next_url, next_dest, next_name = argv[4], argv[5], argv[6]
    log_path = argv[7] if len(argv) > 7 else os.path.join(next_dest, "queue.log")
    here = os.path.dirname(os.path.abspath(__file__))
    manager = load_manager(here)
    worker = os.path.join(here, "pack_downloader.py")

    first_final = os.path.join(first_dest, first_name)
    first_size = manager.expected_size(os.path.join(first_dest, first_name + ".state.json"))
    deadline = time.time() + MAX_HOURS * 3600
    say("waiting for %s to complete before starting %s" % (first_name, next_name))
    while time.time() < deadline:
        has_file = os.path.exists(first_final)
        complete = has_file and (not first_size or os.path.getsize(first_final) == first_size)
        running = manager.find_worker(first_name)
        if complete and not running and not os.path.exists(first_final + ".joining"):
            say("%s is complete - starting %s" % (first_name, next_name))
            if manager.find_worker(next_name):
                say("%s already has a worker running" % next_name)
                return 0
            next_final = os.path.join(next_dest, next_name)
            next_size = manager.expected_size(os.path.join(next_dest, next_name + ".state.json"))
            if os.path.exists(next_final) and next_size and os.path.getsize(next_final) == next_size:
                say("%s is already complete - nothing to start" % next_name)
                return 0
            say("free space on %s: %.1f GiB" % (next_dest, manager.free_gib(next_dest)))
            manager.spawn(worker, next_url, next_dest, log_path)
            time.sleep(3)
            pid = manager.find_worker(next_name)
            say("worker pid %s" % (pid or "did not start - see %s" % log_path))
            return 0 if pid else 1
        if not running and not has_file:
            say("%s has no worker and no final file - giving up" % first_name)
            return 1
        if not running and has_file and not complete:
            say("%s stopped incomplete - resume it, the queue did not start the next pack" % first_name)
            return 1
        time.sleep(POLL_SECONDS)
    say("gave up after %d hours" % MAX_HOURS)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
