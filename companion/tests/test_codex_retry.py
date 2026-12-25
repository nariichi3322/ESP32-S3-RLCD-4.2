import asyncio
import unittest
from argparse import Namespace
from unittest.mock import AsyncMock, patch

from companion.codex_display import main
from companion.codex_display.metrics import Snapshot


class FakeClaude:
    async def encoded(self):
        return b"{}"


class FakeClient:
    def __init__(self):
        self.stopped = 0

    async def stop(self):
        self.stopped += 1


class FakeBle:
    instances = []
    cleanup_started = None

    def __init__(self, *args, **kwargs):
        self.cancelled = False
        FakeBle.instances.append(self)

    async def run_forever(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class SlowDisconnectBle(FakeBle):
    async def run_forever(self):
        try:
            await asyncio.Event().wait()
        finally:
            FakeBle.cleanup_started.set()
            await asyncio.sleep(5)  # like run_connection's disconnect wait


class FailingBle(FakeBle):
    async def run_forever(self):
        raise RuntimeError("adapter gone")


ARGS = Namespace(device="Codex Display", heartbeat_seconds=15, codex_bin=None,
                 refresh_seconds=60)
SNAPSHOT = (Snapshot(0, 0, 100, 0, 0, False, 0, 0, 0, 0, False, 0, False, False,
                     0, 0, 0, 0), set())


def snapshots(*effects):
    return AsyncMock(side_effect=[SNAPSHOT if e is None else e for e in effects])


def starts(results, attempts):
    async def fake_start(codex_bin):
        attempts.append(codex_bin)
        return results.pop(0)
    return fake_start


class CodexRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeBle.instances = []

    async def test_claude_only_retries_until_codex_starts(self):
        client, attempts = FakeClient(), []
        with patch.object(main, "BleCompanion", FakeBle), \
                patch.object(main, "start_codex", starts([None, None, client], attempts)), \
                patch.object(main, "collect_snapshot_state", snapshots(None)), \
                self.assertLogs(level="INFO"):
            result = await main.run_claude_only(ARGS, FakeClaude(), retry_seconds=0.01)

        self.assertIs(result.client, client)
        self.assertIsNotNone(result.snapshot)
        self.assertEqual(len(attempts), 3)
        self.assertTrue(FakeBle.instances[0].cancelled)
        self.assertEqual(client.stopped, 0)

    async def test_first_snapshot_failure_stays_claude_only(self):
        broken, good, attempts = FakeClient(), FakeClient(), []
        with patch.object(main, "BleCompanion", FakeBle), \
                patch.object(main, "start_codex", starts([broken, good], attempts)), \
                patch.object(main, "collect_snapshot_state",
                             snapshots(RuntimeError("rate limits"), None)), \
                self.assertLogs(level="WARNING"):
            result = await main.run_claude_only(ARGS, FakeClaude(), retry_seconds=0.01)

        self.assertIs(result.client, good)
        self.assertEqual(broken.stopped, 1)
        self.assertEqual(good.stopped, 0)

    async def test_cancel_during_handoff_stops_new_client(self):
        client = FakeClient()
        FakeBle.cleanup_started = asyncio.Event()
        with patch.object(main, "BleCompanion", SlowDisconnectBle), \
                patch.object(main, "start_codex", starts([client], [])), \
                patch.object(main, "collect_snapshot_state", snapshots(None)), \
                self.assertLogs(level="INFO"):
            task = asyncio.create_task(
                main.run_claude_only(ARGS, FakeClaude(), retry_seconds=0.01))
            await FakeBle.cleanup_started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(client.stopped, 1)

    async def test_ble_failure_still_ends_claude_only_mode(self):
        with patch.object(main, "BleCompanion", FailingBle), \
                patch.object(main, "start_codex", starts([], [])):
            with self.assertRaisesRegex(RuntimeError, "adapter gone"):
                await main.run_claude_only(ARGS, FakeClaude(), retry_seconds=10)

    async def test_run_switches_to_codex_and_stops_client(self):
        client = FakeClient()
        cache = Namespace(client=client)
        args = main.parser().parse_args(["--no-gemini"])
        run_codex = AsyncMock()
        with patch.object(main, "start_codex", AsyncMock(return_value=None)), \
                patch.object(main, "run_claude_only", AsyncMock(return_value=cache)), \
                patch.object(main, "run_codex", run_codex), \
                patch.object(main.platform, "system", return_value="Windows"):
            await main.run(args)

        self.assertIs(run_codex.await_args.args[1], client)
        self.assertIs(run_codex.await_args.args[4], cache)
        self.assertEqual(client.stopped, 1)


if __name__ == "__main__":
    unittest.main()
