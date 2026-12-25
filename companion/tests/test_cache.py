import asyncio
import unittest
from unittest.mock import patch

from companion.codex_display.main import SnapshotCache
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
        with patch("companion.codex_display.main.read_local_tokens", return_value=None):
            first = await cache.encoded()
            client.fail = True
            second = await cache.encoded()
            with self.assertLogs(level="ERROR"):
                await cache._refresh_task
        self.assertEqual(first, second)
        self.assertFalse(cache.status_changed.is_set())

    async def test_stale_snapshot_is_sent_without_waiting_for_app_server(self):
        client = FakeClient()
        cache = SnapshotCache(client, 0)
        release, methods = asyncio.Event(), []
        answer = client.request

        async def hanging(method, params=None):
            methods.append(method)
            await release.wait()
            return await answer(method, params)

        with patch("companion.codex_display.main.read_local_tokens", return_value=None):
            first = await cache.encoded()
            client.request = hanging
            second = await asyncio.wait_for(cache.encoded(), 1)
            third = await asyncio.wait_for(cache.encoded(), 1)
            # A reconnect's first write reads the cache while the refresh holds the lock.
            cached = await asyncio.wait_for(cache.encoded_cached(), 1)
            self.assertEqual({first, second, third, cached}, {first})
            release.set()
            await cache._refresh_task
            self.assertEqual(len(methods), 3)  # one background refresh, not one per send
            self.assertFalse(cache.status_changed.is_set())  # no self-triggered resend loop
            self.assertNotEqual(await cache.encoded_cached(), first)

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
