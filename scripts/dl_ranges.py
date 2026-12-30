"""多线程 Range 下载 + sha256 校验。用法: python dl_ranges.py <url> <out> <sha256|-> [chunks]"""
import concurrent.futures
import hashlib
import os
import sys
import time
from pathlib import Path

import requests

url, out, expected = sys.argv[1], sys.argv[2], sys.argv[3]
chunks = int(sys.argv[4]) if len(sys.argv) > 4 else 8
headers = {"User-Agent": "curl/8"}

head = requests.get(url, headers={**headers, "Range": "bytes=0-0"}, stream=True, timeout=40)
head.raise_for_status()
if head.status_code == 206:
    cr = head.headers.get("content-range", "")
    total = int(cr.split("/")[-1])
else:
    total = int(head.headers.get("content-length", "0"))
head.close()
if total <= 0:
    raise SystemExit("cannot determine total size")
print("total", total, "chunks", chunks, flush=True)

size = (total + chunks - 1) // chunks
ranges = [(i, i * size, min(total - 1, (i + 1) * size - 1)) for i in range(chunks) if i * size < total]


def fetch(item):
    i, s, e = item
    need = e - s + 1
    last_err = None
    for attempt in range(10):
        try:
            r = requests.get(url, headers={**headers, "Range": f"bytes={s}-{e}"}, timeout=90)
            if r.status_code == 206 and len(r.content) == need:
                return i, r.content
            last_err = f"status={r.status_code} len={len(r.content)} need={need}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2)
    raise RuntimeError(f"chunk {i} failed: {last_err}")


results = {}
with concurrent.futures.ThreadPoolExecutor(max_workers=chunks) as pool:
    for i, data in pool.map(fetch, ranges):
        results[i] = data
        print("chunk", i, "done", flush=True)

out_path = Path(out)
tmp = out_path.with_suffix(out_path.suffix + ".tmp")
with open(tmp, "wb") as f:
    for i, _, _ in ranges:
        f.write(results[i])
os.replace(tmp, out_path)
sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
print("size", out_path.stat().st_size, "sha256", sha)
if expected != "-" and sha != expected.lower():
    raise SystemExit("SHA256 MISMATCH")
print("OK")
