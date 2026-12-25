import asyncio
import json
import logging
import math
import os
import shutil
import subprocess
import time
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

from .claude_usage import _utc_offset_minutes
from .metrics import Snapshot
from .protocol import encode_snapshot


def find_agy_binary():
    local = os.environ.get("LOCALAPPDATA")
    fallback = Path(local) / "agy" / "bin" / "agy.exe" if local else None
    return (os.environ.get("AGY_BIN") or shutil.which("agy") or
            (str(fallback) if fallback and fallback.is_file() else None))


def parse_usage(data):
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        raise ValueError("status")
    command = data.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        raise ValueError("command")
    body = command.get("data")
    groups = body.get("groups") if isinstance(body, dict) else None
    if not isinstance(groups, list):
        raise ValueError("groups")
    buckets = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict) or bucket.get("id") not in (
                    "gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"):
                continue
            fraction, reset = bucket.get("remaining_fraction"), bucket.get("reset_time")
            if type(fraction) not in (int, float) or not math.isfinite(fraction) or not isinstance(reset, str):
                continue
            try:
                stamp = datetime.fromisoformat(reset.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    continue
                epoch = int(stamp.timestamp())
                percent = math.floor(max(0, min(1, fraction)) * 100 + 0.5)
            except (ValueError, OverflowError, OSError):
                continue
            buckets[bucket["id"]] = (percent, epoch)
    if not buckets:
        raise ValueError("buckets")
    return buckets


def _window(bucket, now):
    if bucket is None:
        return False, 0, 0
    percent, reset = bucket
    if reset <= 86400 or reset <= now:
        return True, 100, 0
    return True, percent, min(reset - now, 0xFFFFFFFF)


class GeminiSnapshotCache:
    def __init__(self, binary):
        self.binary = binary
        self.buckets = {}
        self.last_attempt = None
        self.lock = asyncio.Lock()
        self.sequences = [0, 0]
        self.signatures = [None, None]

    def snapshot(self, index, now=None):
        now = int(time.time()) if now is None else int(now)
        prefix = ("gemini", "3p")[index]
        primary, remaining, reset = _window(self.buckets.get(prefix + "-5h"), now)
        secondary, second_remaining, second_reset = _window(self.buckets.get(prefix + "-weekly"), now)
        return Snapshot(now, _utc_offset_minutes(now), remaining, 300 if primary else 0, reset,
                        secondary, second_remaining, 10080 if secondary else 0, second_reset,
                        0, False, 0, False, False, 0, 0, 0, 0)

    async def encoded(self, index):
        snapshot = self.snapshot(index)
        signature = asdict(replace(snapshot, generated_at=0, quota_reset_seconds=0,
                                   secondary_quota_reset_seconds=0))
        if signature != self.signatures[index]:
            self.sequences[index] += 1
            self.signatures[index] = signature
        return encode_snapshot(snapshot, self.sequences[index])

    async def poll(self):
        async with self.lock:
            now = asyncio.get_running_loop().time()
            if self.last_attempt is not None and now - self.last_attempt < 900:
                return
            self.last_attempt = now
            process = None
            try:
                options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
                process = await asyncio.create_subprocess_exec(
                    self.binary, "-p", "/usage", "--output-format", "json",
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    # agy's updater opens a visible console every 15 min; "1" is ignored, only "true" works.
                    env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}, **options)
                try:
                    stdout, _ = await asyncio.wait_for(process.communicate(), 30)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                    raise
                if process.returncode != 0:
                    logging.warning("Gemini poll failed (exit, code=%s)", process.returncode)
                    return
                self.buckets = parse_usage(json.loads(stdout.decode("utf-8-sig")))
            except asyncio.CancelledError:
                self.last_attempt = None  # the switch to Codex restarts polling; do not wait 15 min
                raise
            except Exception as error:
                logging.warning("Gemini poll failed (%s, code=%s)", type(error).__name__,
                                process.returncode if process else None)

    async def run(self, ble):
        while True:
            if ble.connected_event.is_set() and ble.gemini_available:
                await self.poll()
            await asyncio.sleep(1)
