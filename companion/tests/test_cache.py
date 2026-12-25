import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from companion.codex_display.ble import BleCompanion
from companion.codex_display.constants import CLAUDE_STATUS_UUID, STATUS_UUID
from companion.codex_display.main import SnapshotCache, run_codex
from companion.codex_display.metrics import Snapshot


class FakeClient:
    def __init__(self):
        self.fail = False

    async def request(self, method, params=None):
        if self.fail:
            raise RuntimeError("temporary")
        if method == "account/rateLimits/read":
            return {"rateLimits": {"primary": {"usedPercent": 25}}}
        if method == "account/usage/read":
            return {"dailyUsageBuckets": []}
        return {"data": []}


class CacheTests(unittest.IsolatedAsyncioTestCase):
    def test_official_zero_bucket_wins_over_local_estimate(self):
        cache = SnapshotCache(FakeClient(), 60)
        cache.snapshot = Snapshot(0, 0, 100, 0, 0, False, 0, 0, 0,
                                  0, False, 0, False, False, 0, 0, 0, 0)
        with patch("companion.codex_display.main.read_local_tokens", return_value=99):
            self.assertEqual(cache.current().tokens_today, 0)
            self.assertFalse(cache.current().tokens_today_estimated)

    async def test_refresh_failure_keeps_last_good_payload(self):
        client = FakeClient()
        cache = SnapshotCache(client, 0)
        connected = asyncio.Event()
        connected.set()
        with patch("companion.codex_display.main.read_local_tokens", return_value=None):
            await cache.refresh()
            first = await cache.encoded()
            with patch.object(cache, "refresh_until_ready", AsyncMock()), \
                    self.assertLogs(level="ERROR") as logs:
                client.fail = True
                task = asyncio.create_task(cache.refresh_forever(connected))
                for _ in range(100):
                    await asyncio.sleep(0)
                task.cancel()
                self.assertGreater(len(logs.output), 1)  # keeps running after a failure
            second = await cache.encoded()
        self.assertEqual(first, second)

    async def test_new_local_tokens_go_out_under_a_new_sequence(self):
        cache = SnapshotCache(FakeClient(), 60)
        with patch("companion.codex_display.main.read_local_tokens", return_value=5) as local:
            await cache.refresh()
            first = json.loads(await cache.encoded())
            self.assertEqual(json.loads(await cache.encoded())["s"], first["s"])
            local.return_value = 9
            second = json.loads(await cache.encoded())
        self.assertEqual((first["d"], second["d"]), (5, 9))
        self.assertEqual(second["s"], first["s"] + 1)

    async def test_rollout_reads_stay_off_the_event_loop(self):
        threads = []

        def state(_):
            threads.append(threading.current_thread())
            return 2, {"p"}

        cache = SnapshotCache(FakeClient(), 60)
        with patch("companion.codex_display.metrics.active_thread_state", state):
            await cache.refresh()
            await cache.reconcile()
        self.assertEqual((cache.snapshot.active_threads, cache.active_paths), (2, {"p"}))
        self.assertEqual(len(threads), 2 + 1)  # build_snapshot([]) is the third, on no files
        self.assertEqual(threads.count(threading.main_thread()), 1)

    async def test_slow_older_query_does_not_undo_a_newer_result(self):
        cache = SnapshotCache(FakeClient(), 60)
        with patch("companion.codex_display.main.read_local_tokens", return_value=None):
            await cache.refresh()
            release = asyncio.Event()

            async def slow_running(_):
                await release.wait()
                return 1, {"p"}

            with patch("companion.codex_display.main.collect_active_thread_state", slow_running):
                older = asyncio.create_task(cache.reconcile())
                await asyncio.sleep(0)
            with patch("companion.codex_display.main.collect_active_thread_state",
                       AsyncMock(return_value=(0, set()))):
                await cache.activity_changed()
            release.set()
            await older
            self.assertEqual((cache.current().active_threads, cache.active_paths), (0, set()))
            with patch("companion.codex_display.main.collect_active_thread_state",
                       AsyncMock(return_value=(2, {"p", "q"}))):
                await cache.reconcile()
            self.assertEqual(cache.current().active_threads, 2)

    async def test_send_path_never_waits_for_a_codex_query(self):
        async def hang(method, params=None):
            await asyncio.Event().wait()

        client = FakeClient()
        cache = SnapshotCache(client, 60)
        with patch("companion.codex_display.main.read_local_tokens", return_value=None):
            self.assertIsNone(await cache.encoded())
            await cache.refresh()
            client.request = hang
            task = asyncio.create_task(cache.refresh())
            await asyncio.sleep(0)
            self.assertTrue(cache.lock.locked())
            self.assertIsNotNone(await asyncio.wait_for(cache.encoded(), 1))
            task.cancel()

    async def test_claude_is_sent_while_codex_fails_and_codex_follows_when_ready(self):
        client = FakeClient()
        client.fail = True
        client.wait_for_exit = asyncio.Event().wait
        sent = []

        async def write(uuid, payload, response):
            sent.append(uuid)

        display = SimpleNamespace(write_gatt_char=write, services=SimpleNamespace(
            get_characteristic=lambda uuid: uuid == CLAUDE_STATUS_UUID or None))

        async def link(ble):
            await asyncio.sleep(0.01)
            await ble._send_all(display)
            client.fail = False
            await asyncio.wait_for(ble.status_changed.wait(), 1)
            await ble._send_all(display)

        retry = SnapshotCache.refresh_until_ready
        args = SimpleNamespace(refresh_seconds=60, device="x", heartbeat_seconds=15,
                               run_reconcile_seconds=30)
        with patch.object(BleCompanion, "run_forever", link), \
                patch.object(SnapshotCache, "refresh_until_ready", lambda cache: retry(cache, 0.05)), \
                patch("companion.codex_display.main.HookActivityTracker.run_forever", AsyncMock()), \
                patch("companion.codex_display.main.read_local_tokens", return_value=None), \
                self.assertLogs(level="WARNING"):
            await asyncio.wait_for(run_codex(args, client, SimpleNamespace(
                encoded=AsyncMock(return_value=b"claude"), ready=AsyncMock())), 5)
        self.assertEqual(sent, [CLAUDE_STATUS_UUID, STATUS_UUID, CLAUDE_STATUS_UUID])

    async def test_link_waits_for_either_source_not_both(self):
        never = asyncio.Event().wait
        args = SimpleNamespace(refresh_seconds=60, device="x", heartbeat_seconds=15,
                               run_reconcile_seconds=30)
        for codex_ready, claude_ready, links in ((True, False, True), (False, True, True),
                                                 (False, False, False)):
            with self.subTest(codex=codex_ready, claude=claude_ready):
                client = FakeClient()
                client.wait_for_exit = never
                claude = SimpleNamespace(encoded=AsyncMock(return_value=None),
                                         ready=AsyncMock() if claude_ready else never)
                with patch.object(BleCompanion, "run_forever", AsyncMock()) as link, \
                        patch.object(SnapshotCache, "refresh_until_ready",
                                     AsyncMock() if codex_ready else lambda cache: never()), \
                        patch("companion.codex_display.main.HookActivityTracker.run_forever",
                              AsyncMock()):
                    task = asyncio.create_task(run_codex(args, client, claude))
                    await asyncio.wait([task], timeout=0.2)
                    self.assertEqual(link.await_count, int(links))
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_startup_refresh_retries_until_network_is_up(self):
        client = FakeClient()
        client.fail = True
        cache = SnapshotCache(client, 60)
        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 2:
                client.fail = False

        with patch("companion.codex_display.main.asyncio.sleep", fake_sleep), \
                self.assertLogs(level="WARNING"):
            await cache.refresh_until_ready(30)
        self.assertEqual(sleeps, [30, 30])
        self.assertIsNotNone(cache.snapshot)
