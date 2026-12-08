"""Resumable multi-connection downloader for a large Hugging Face LFS file.

Splits the remote file into fixed ranges, writes each range to its own part
file, appends whatever is already on disk after a restart, then joins the
parts once every byte is present. A state file records the range table so a
restart continues exactly where it stopped.

usage: python pack_downloader.py URL DESTDIR
"""
import json
import os
import sys
import threading
import time
import urllib.request

CHUNK = 1 << 20
PART_SIZE = 512 << 20          # 512 MiB per part
CONNECTIONS = 8                # parallel ranges
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Python-downloader"


def remote_size(url):
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(r.headers["Content-Length"])


def plan(total):
    return [(off, min(PART_SIZE, total - off)) for off in range(0, total, PART_SIZE)]


class Part:
    def __init__(self, index, offset, length, path):
        self.index = index
        self.offset = offset
        self.length = length
        self.path = path

    def have(self):
        try:
            return min(os.path.getsize(self.path), self.length)
        except OSError:
            return 0

    def fetch(self, url, stop):
        got = self.have()
        if got >= self.length:
            return
        start = self.offset + got
        end = self.offset + self.length - 1
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Range": "bytes=%d-%d" % (start, end)}
        )
        with urllib.request.urlopen(req, timeout=120) as r, open(self.path, "ab") as fh:
            while not stop.is_set():
                block = r.read(CHUNK)
                if not block:
                    break
                fh.write(block)
                got += len(block)
                if got >= self.length:
                    break


def main():
    url, dest_dir = sys.argv[1], sys.argv[2]
    os.makedirs(dest_dir, exist_ok=True)
    name = url.rstrip("/").split("/")[-1]
    total = remote_size(url)
    state_path = os.path.join(dest_dir, name + ".state.json")
    parts_dir = os.path.join(dest_dir, name + ".parts")
    os.makedirs(parts_dir, exist_ok=True)

    table = plan(total)
    state = {"url": url, "size": total, "part_size": PART_SIZE, "started": time.time()}
    if not os.path.exists(state_path):
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    print("total bytes: %d (%.2f GiB), %d parts" % (total, total / 2**30, len(table)), flush=True)

    parts = [
        Part(i, off, ln, os.path.join(parts_dir, "part-%05d" % i))
        for i, (off, ln) in enumerate(table)
    ]

    stop = threading.Event()
    lock = threading.Lock()
    pending = [p for p in parts if p.have() < p.length]
    print("already on disk: %d of %d parts" % (len(parts) - len(pending), len(parts)), flush=True)
    done_bytes = sum(p.have() for p in parts)
    t0 = time.time()
    base = done_bytes

    def worker():
        while True:
            with lock:
                if not pending or stop.is_set():
                    return
                part = pending.pop(0)
            try:
                part.fetch(url, stop)
            except Exception as exc:                       # retried by the same queue
                print("part %d error: %s" % (part.index, exc), flush=True)
                with lock:
                    pending.append(part)
                time.sleep(2)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(CONNECTIONS)]
    for t in threads:
        t.start()

    while any(t.is_alive() for t in threads):
        time.sleep(10)
        now = sum(p.have() for p in parts)
        rate = (now - base) / max(1e-6, time.time() - t0) / 1e6
        print(
            "%.2f / %.2f GiB  %.1f MB/s  parts left %d"
            % (now / 2**30, total / 2**30, rate, sum(1 for p in parts if p.have() < p.length)),
            flush=True,
        )

    now = sum(p.have() for p in parts)
    if now != total:
        print("INCOMPLETE: %d of %d bytes" % (now, total), flush=True)
        return 1

    final = os.path.join(dest_dir, name)
    tmp = final + ".joining"
    with open(tmp, "wb") as out:
        for p in parts:
            with open(p.path, "rb") as fh:
                while True:
                    block = fh.read(8 << 20)
                    if not block:
                        break
                    out.write(block)
    os.replace(tmp, final)
    print("joined -> %s (%.2f GiB)" % (final, os.path.getsize(final) / 2**30), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
