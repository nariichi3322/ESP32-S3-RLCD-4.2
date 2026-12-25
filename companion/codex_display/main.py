# Adapted from codex-usage-display (MIT); see THIRD_PARTY_NOTICES.md
import argparse
import asyncio
import ctypes
import json
import logging
import os
import platform
from dataclasses import replace
from logging.handlers import RotatingFileHandler
from typing import Optional

from .app_server import AppServerClient
from .ble import BleCompanion
from .claude_detail import current_claude_detail, decode_claude_detail
from .claude_usage import ClaudeSnapshotCache
from .gemini_usage import GeminiSnapshotCache, find_agy_binary
from .hook_events import HookActivityTracker
from .local_usage import read_local_tokens
from .metrics import Snapshot, collect_active_thread_state, collect_snapshot_state
from .protocol import encode_snapshot


_INSTANCE_MUTEX_NAME = "Local\\CodexUsageDisplayCompanion"
_ERROR_ALREADY_EXISTS = 183
# Codex often misses its initialize timeout right after logon; retry this long
# after each failed attempt instead of staying Claude-only until a restart.
_CODEX_RETRY_SECONDS = 300
_CANCEL_RETRY_SECONDS = 10  # longer than the 5 s a BLE disconnect may take


def acquire_instance_mutex() -> tuple[object, int] | None:
    """Return the Win32 mutex owner, or None when a companion already runs."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool,
                                      ctypes.c_wchar_p)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_bool
    handle = kernel32.CreateMutexW(None, False, _INSTANCE_MUTEX_NAME)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return kernel32, handle


class SnapshotCache:
    def __init__(self, client: AppServerClient, refresh_seconds: float) -> None:
        self.client, self.refresh_seconds = client, refresh_seconds
        self.snapshot: Optional[Snapshot] = None
        self.sequence = 0
        self.sent_tokens: Optional[int] = None
        self.lock = asyncio.Lock()
        self.active_paths: set[str] = set()
        self.queries = self.applied_query = 0
        self.activity: Optional[HookActivityTracker] = None
        self.status_changed = asyncio.Event()
        self.ready = asyncio.Event()
        self.quota_signature: Optional[tuple[int, int]] = None

    def attach_activity(self, activity: HookActivityTracker) -> None:
        self.activity = activity

    def current(self) -> Snapshot:
        assert self.snapshot is not None
        snapshot = self.snapshot
        local = read_local_tokens()
        if (snapshot.tokens_today_estimated and local is not None and
                local > snapshot.tokens_today):
            snapshot = replace(snapshot, tokens_today=local, tokens_today_estimated=True)
        extra = self.activity.extra_count(self.active_paths) if self.activity else 0
        return replace(snapshot, active_threads=snapshot.active_threads + extra)

    async def encoded(self) -> Optional[bytes]:
        # Never query or take the lock here: refresh() holds it for a whole
        # app-server round trip, and Claude data shares this send path.
        if self.snapshot is None:
            return None
        snapshot = self.current()
        # The local token file changes on its own, and the display ignores new
        # values under a sequence it has already seen.
        if self.sent_tokens not in (None, snapshot.tokens_today):
            self.sequence += 1
        self.sent_tokens = snapshot.tokens_today
        return encode_snapshot(snapshot, self.sequence)

    def _next_query(self) -> int:
        self.queries += 1
        return self.queries

    def _apply_threads(self, query: int, count: int, paths: set[str]) -> None:
        # Queries overlap: a slow older one must not undo a newer result.
        if self.snapshot is not None and query > self.applied_query:
            self.snapshot = replace(self.snapshot, active_threads=count)
            self.active_paths, self.applied_query = paths, query

    async def refresh(self) -> None:
        async with self.lock:
            query = self._next_query()
            self.snapshot, self.active_paths = await collect_snapshot_state(self.client)
            self.applied_query = query  # the lock kept newer results waiting
            signature = (self.snapshot.limit_window_minutes,
                         self.snapshot.secondary_limit_window_minutes
                         if self.snapshot.secondary_available else 0)
            if signature != self.quota_signature:
                logging.info("Codex quota windows: primary=%dm secondary=%s",
                             signature[0],
                             f"{signature[1]}m" if signature[1]
                             else "unavailable")
                self.quota_signature = signature
            self.sequence += 1

    async def refresh_until_ready(self, retry_seconds: float = 30) -> None:
        # The network may not be up yet right after logon; keep retrying
        # instead of exiting, since Task Scheduler won't restart on exit code 1.
        while True:
            try:
                await self.refresh()
                return
            except Exception as error:
                logging.warning("Initial snapshot failed (%s); retrying in %gs",
                                error, retry_seconds)
                await asyncio.sleep(retry_seconds)

    async def refresh_forever(self, connected: asyncio.Event) -> None:
        if self.snapshot is None:  # run_claude_only hands over a primed cache
            await self.refresh_until_ready()
        self.ready.set()
        self.status_changed.set()
        while True:
            await asyncio.sleep(self.refresh_seconds)
            await connected.wait()
            try:
                await self.refresh()
                self.status_changed.set()
            except Exception:
                logging.exception("Snapshot refresh failed; sending cached data")

    async def activity_changed(self) -> None:
        query = self._next_query()
        try:
            count, paths = await collect_active_thread_state(self.client)
        except Exception:
            count, paths = None, set()
        async with self.lock:
            if count is not None:
                self._apply_threads(query, count, paths)
            self.sequence += 1
            self.status_changed.set()

    async def reconcile(self) -> None:
        if self.snapshot is None:
            return
        query = self._next_query()
        count, paths = await collect_active_thread_state(self.client)
        async with self.lock:
            before = self.current().active_threads
            self._apply_threads(query, count, paths)
            if self.current().active_threads != before:
                self.sequence += 1
                self.status_changed.set()


async def reconcile_loop(cache: SnapshotCache, seconds: float,
                         connected: asyncio.Event) -> None:
    while True:
        await asyncio.sleep(seconds)
        if connected.is_set():
            try:
                await cache.reconcile()
            except Exception:
                logging.exception("Periodic RUN reconciliation failed")


async def encoded_claude_detail() -> bytes:
    return await asyncio.to_thread(current_claude_detail)


async def cancel_all(tasks: list[asyncio.Task]) -> None:
    pending = set(tasks)
    while pending:
        # Python 3.11 and older: a wait_for() that finishes just as it is
        # cancelled swallows the cancel, and the task would run on forever.
        for task in pending:
            task.cancel()
        _, pending = await asyncio.wait(pending, timeout=_CANCEL_RETRY_SECONDS)
    await asyncio.gather(*tasks, return_exceptions=True)


async def run_codex(args: argparse.Namespace, client: AppServerClient,
                    claude: ClaudeSnapshotCache, gemini: Optional[GeminiSnapshotCache] = None,
                    cache: Optional[SnapshotCache] = None) -> None:
    if cache is None:
        cache = SnapshotCache(client, max(1, args.refresh_seconds))
    activity = HookActivityTracker(cache.activity_changed)
    cache.attach_activity(activity)
    ble = BleCompanion(cache.encoded, args.device,
                       args.heartbeat_seconds, cache.status_changed,
                       claude.encoded, encoded_claude_detail,
                       gemini.encoded if gemini else None)

    async def link() -> None:
        # Connect once either source has data: the firmware drops a secured
        # link that gets no status within 20 s.
        sources = [asyncio.create_task(cache.ready.wait()),
                   asyncio.create_task(claude.ready())]
        try:
            await asyncio.wait(sources, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for source in sources:
                source.cancel()
        await ble.run_forever()

    tasks = [asyncio.create_task(activity.run_forever()),
             asyncio.create_task(reconcile_loop(cache, args.run_reconcile_seconds,
                                                ble.connected_event)),
             asyncio.create_task(link()),
             asyncio.create_task(client.wait_for_exit()),
             asyncio.create_task(cache.refresh_forever(ble.connected_event))]
    if gemini:
        tasks.append(asyncio.create_task(gemini.run(ble)))
    try:
        done, _ = await asyncio.wait(tasks[2:4], return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        await cancel_all(tasks)


async def start_codex(codex_bin: Optional[str]) -> Optional[AppServerClient]:
    try:
        client = AppServerClient(codex_bin)
        await client.start()
        return client
    except Exception as error:
        logging.warning("Codex unavailable (%s); running Claude-only",
                        str(error) or repr(error))
        return None


async def run_claude_only(args: argparse.Namespace, claude: ClaudeSnapshotCache,
                          gemini: Optional[GeminiSnapshotCache] = None,
                          retry_seconds: float = _CODEX_RETRY_SECONDS
                          ) -> Optional[SnapshotCache]:
    """Serve Claude and Gemini over BLE until Codex starts; return its primed cache."""
    ble = BleCompanion(None, args.device, args.heartbeat_seconds,
                       claude_provider=claude.encoded,
                       claude_detail_provider=encoded_claude_detail,
                       gemini_provider=gemini.encoded if gemini else None)

    async def link() -> None:
        await claude.ready()  # nothing to send before the first transcript scan
        await ble.run_forever()

    tasks = [asyncio.create_task(link())]
    if gemini:
        tasks.append(asyncio.create_task(gemini.run(ble)))
    client: Optional[AppServerClient] = None
    try:
        # The wait restarts after each attempt, so attempts never overlap.
        while client is None:
            done, _ = await asyncio.wait(tasks[:1], timeout=retry_seconds)
            if done:
                tasks[0].result()
                return None
            client = await start_codex(args.codex_bin)
            if client is None:
                continue
            # Switch only with a first snapshot in hand: the switch reconnects BLE,
            # which is not worth it for a Codex that cannot answer yet.
            cache = SnapshotCache(client, max(1, args.refresh_seconds))
            try:
                await cache.refresh()
            except Exception as error:
                logging.warning("Codex first snapshot failed (%s); staying Claude-only",
                                str(error) or repr(error))
                await client.stop()
                client = None
        logging.info("Codex available; leaving Claude-only mode")
        return cache
    except BaseException:
        if client is not None:
            await client.stop()
        raise
    finally:
        try:
            await cancel_all(tasks)
        except BaseException:
            if client is not None:  # cancelled mid-handoff: the caller never gets it
                await client.stop()
            raise


async def run(args: argparse.Namespace) -> None:
    if args.print_claude_detail:
        print(json.dumps(decode_claude_detail(current_claude_detail()), indent=2))
        return
    if platform.system() != "Windows":
        raise RuntimeError("This companion supports Windows only")
    claude = ClaudeSnapshotCache(max(1, args.refresh_seconds))
    binary = None if args.no_gemini else find_agy_binary()
    if not args.no_gemini and not binary:
        logging.info("Antigravity CLI not found; Gemini polling disabled")
    gemini = GeminiSnapshotCache(binary) if binary else None
    client = await start_codex(args.codex_bin)
    try:
        if args.once:
            if client is not None:
                cache = SnapshotCache(client, args.refresh_seconds)
                await cache.refresh()
                print((await cache.encoded()).decode())
            await asyncio.to_thread(claude.scan_now)
            print((await claude.encoded()).decode())
            if gemini:
                await gemini.poll()
                for index in range(2):
                    print((await gemini.encoded(index)).decode())
            return
        cache = None
        if client is None:
            cache = await run_claude_only(args, claude, gemini)
            if cache is None:
                return
            client = cache.client
        await run_codex(args, client, claude, gemini, cache)
    finally:
        if client is not None:
            await client.stop()


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Codex Usage Display Windows BLE companion")
    result.add_argument("--device", default="Codex Display")
    result.add_argument("--codex-bin")
    result.add_argument("--refresh-seconds", type=float, default=60)
    result.add_argument("--heartbeat-seconds", type=float, default=15)
    result.add_argument("--run-reconcile-seconds", type=float, default=30)
    result.add_argument("--log-path")
    result.add_argument("--once", action="store_true")
    result.add_argument("--no-gemini", action="store_true")
    result.add_argument("--print-claude-detail", action="store_true")
    result.add_argument("--verbose", action="store_true")
    return result


def main() -> None:
    args = parser().parse_args()
    log_path = args.log_path or os.environ.get("CODEX_DISPLAY_LOG")
    handlers = [RotatingFileHandler(log_path, maxBytes=1024 * 1024,
                                    backupCount=1, encoding="utf-8")] if log_path else None
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    one_shot = args.once or args.print_claude_detail
    mutex = None if one_shot else acquire_instance_mutex()
    if not one_shot and mutex is None:
        logging.warning("Another Codex Display companion is already running; exiting")
        return
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.exception("Companion exited unexpectedly")
        raise SystemExit(1)
    finally:
        if mutex is not None:
            kernel32, handle = mutex
            kernel32.CloseHandle(handle)
