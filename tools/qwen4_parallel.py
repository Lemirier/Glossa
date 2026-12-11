"""Resume the pinned Qwen4 pack in independent HTTP ranges."""

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

SIZE = 46176601744
BLOCK_SIZE = 16 * 1024 * 1024


def read_range(url, start, end, sink):
    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    with requests.get(url, headers=headers, stream=True, timeout=(8, 20)) as response:
        response.raise_for_status()
        expected = f"bytes {start}-{end}/{SIZE}"
        if response.status_code != 206 or response.headers.get("Content-Range") != expected:
            raise ValueError("服务器没有返回所请求的文件分段")
        remaining = end - start + 1
        for data in response.iter_content(128 * 1024):
            if len(data) > remaining:
                raise ValueError("分段超长")
            sink(data)
            remaining -= len(data)
        if remaining:
            raise ValueError("分段提前结束")


def probe_sources(urls):
    def measure(url):
        started = time.monotonic()
        try:
            read_range(url, 0, 512 * 1024 - 1, lambda data: None)
        except (requests.RequestException, ValueError) as exc:
            print(f"{url.split('/')[2]} 测速失败：{type(exc).__name__}", flush=True)
            return None
        elapsed = time.monotonic() - started
        print(f"{url.split('/')[2]} 已返回测试分段，耗时 {elapsed:.2f} 秒", flush=True)
        return elapsed, url

    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        results = [item for item in pool.map(measure, urls) if item]
    if not results:
        raise RuntimeError("两个下载源都没有返回可用的 HTTP 分段。")
    return [url for _, url in sorted(results)]


def download(model, urls, digest, verify):
    sources = probe_sources(urls)
    print(f"优先使用 {sources[0].split('/')[2]}，并行下载 12 段。", flush=True)
    # The versioned bitmap refers only to this partial file and block size.
    partial = model.with_name(f"{model.name}.{digest[:12]}.{BLOCK_SIZE}.part")
    bitmap = partial.with_suffix(".map")
    count = (SIZE + BLOCK_SIZE - 1) // BLOCK_SIZE
    if not (partial.exists() and partial.stat().st_size == SIZE and bitmap.exists()
            and bitmap.stat().st_size == count):
        bitmap.write_bytes(bytes(count))
        with partial.open("wb") as output:
            output.truncate(SIZE)
    marks = bitmap.read_bytes()
    todo = [index for index in range(count) if marks[index] != 1]
    def block_size(index):
        return min(BLOCK_SIZE, SIZE - index * BLOCK_SIZE)

    done = SIZE - sum(block_size(index) for index in todo)
    started = last_report = time.monotonic()
    initial = done
    cancelled = threading.Event()

    def fetch(index):
        start = index * BLOCK_SIZE
        for attempt in range(4):
            if cancelled.is_set():
                return
            try:
                with partial.open("r+b", buffering=0) as output:
                    output.seek(start)
                    read_range(sources[attempt % len(sources)], start, start + block_size(index) - 1, output.write)
                    os.fsync(output.fileno())
                return index
            except (requests.RequestException, ValueError):
                if attempt == 3:
                    raise
                cancelled.wait(1 + attempt)

    with bitmap.open("r+b", buffering=0) as progress, ThreadPoolExecutor(max_workers=12) as pool:
        jobs = [pool.submit(fetch, i) for i in todo]
        try:
            for future in as_completed(jobs):
                index = future.result()
                progress.seek(index)
                progress.write(b"\x01")
                done += block_size(index)
                now = time.monotonic()
                if now - last_report >= 10 or done == SIZE:
                    speed = (done - initial) / max(now - started, 0.001) / 1e6
                    print(f"{done / 1e9:.2f} / {SIZE / 1e9:.2f} GB，平均 {speed:.2f} MB/s", flush=True)
                    last_report = now
        finally:
            cancelled.set()
            for job in jobs:
                job.cancel()
    try:
        verify(partial)
    except ValueError:
        bitmap.unlink(missing_ok=True)
        raise
    if model.exists():
        verify(model)
        partial.unlink()
    else:
        partial.rename(model)
    bitmap.unlink(missing_ok=True)
