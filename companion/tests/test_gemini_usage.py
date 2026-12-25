import asyncio
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from companion.codex_display.gemini_usage import GeminiSnapshotCache, parse_usage
from companion.codex_display.main import parser

FIXTURE = Path(__file__).parent / "fixtures" / "agy_usage.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
NOW = int(datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc).timestamp())


class Process:
    def __init__(self, output=None, code=0):
        self.output = FIXTURE.read_bytes() if output is None else output
        self.returncode = code
        self.kill = unittest.mock.Mock()
        self.wait = AsyncMock()

    async def communicate(self):
        return self.output, b""


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixture_and_encoding(self):
        cache = GeminiSnapshotCache("fake")
        cache.buckets = parse_usage(DATA)
        a, b = cache.snapshot(0, NOW), cache.snapshot(1, NOW)
        self.assertEqual((a.remaining_percent, a.secondary_remaining_percent), (57, 76))
        self.assertEqual(a.quota_reset_seconds, int(datetime(2026, 11, 27, 16, 6, 24, tzinfo=timezone.utc).timestamp()) - NOW)
        self.assertEqual(a.secondary_quota_reset_seconds, int(datetime(2026, 12, 4, 4, 45, 49, tzinfo=timezone.utc).timestamp()) - NOW)
        self.assertEqual((b.remaining_percent, b.secondary_remaining_percent, b.quota_reset_seconds, b.secondary_quota_reset_seconds), (100, 100, 0, 0))
        with patch('companion.codex_display.gemini_usage.time.time', return_value=NOW):
            for i in range(2):
                self.assertLessEqual(len(await cache.encoded(i)), 180)

    async def test_missing_and_invalid_buckets(self):
        data = json.loads(json.dumps(DATA))
        data['command']['data']['groups'] = data['command']['data']['groups'][:1]
        buckets = data['command']['data']['groups'][0]['buckets']
        buckets[0]['remaining_fraction'] = float('nan')
        buckets[1]['remaining_fraction'] = '0.5'
        with self.assertRaises(ValueError):
            parse_usage(data)
        buckets[1]['remaining_fraction'] = 0.5
        cache = GeminiSnapshotCache('fake')
        cache.buckets = parse_usage(data)
        self.assertFalse(cache.snapshot(0, NOW).secondary_available)
        self.assertEqual(cache.snapshot(1, NOW).limit_window_minutes, 0)
        buckets[1]['reset_time'] = None
        with self.assertRaises(ValueError):
            parse_usage(data)

    async def test_poll_disables_agy_auto_update(self):
        runner = AsyncMock(return_value=Process())
        with patch('companion.codex_display.gemini_usage.asyncio.create_subprocess_exec', runner), \
                patch.dict('os.environ', {'AGY_CLI_DISABLE_AUTO_UPDATE': '1', 'RLCD_TEST_KEEP': 'x'}):
            await GeminiSnapshotCache('fake').poll()
        env = runner.call_args.kwargs['env']
        self.assertEqual((env['AGY_CLI_DISABLE_AUTO_UPDATE'], env['RLCD_TEST_KEEP']), ('true', 'x'))

    async def test_failures_keep_last_good_data(self):
        cache = GeminiSnapshotCache('fake')
        cache.buckets = parse_usage(DATA)
        old = cache.buckets.copy()
        for process in (Process(b'bad'), Process(json.dumps({'status': 'FAILED'}).encode()),
                        Process(b'{}'), Process(code=7), Process(b'\xff')):
            cache.last_attempt = None
            with patch('companion.codex_display.gemini_usage.asyncio.create_subprocess_exec', AsyncMock(return_value=process)), self.assertLogs(level='WARNING'):
                await cache.poll()
            self.assertEqual(cache.buckets, old)

    async def test_timeout_kills_and_reaps(self):
        cache = GeminiSnapshotCache('fake')
        process = Process()
        process.returncode = None
        process.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        with patch('companion.codex_display.gemini_usage.asyncio.create_subprocess_exec', AsyncMock(return_value=process)), self.assertLogs(level='WARNING'):
            await cache.poll()
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()

    async def test_cancelled_poll_may_run_again_at_once(self):
        cache = GeminiSnapshotCache('fake')
        cancelled = Process()
        cancelled.returncode = None
        cancelled.communicate = AsyncMock(side_effect=asyncio.CancelledError)
        with patch('companion.codex_display.gemini_usage.asyncio.create_subprocess_exec',
                   AsyncMock(side_effect=[cancelled, Process()])):
            with self.assertRaises(asyncio.CancelledError):
                await cache.poll()
            cancelled.kill.assert_called_once()
            await cache.poll()
        self.assertTrue(cache.buckets)

    async def test_spacing_and_connection_gate(self):
        cache = GeminiSnapshotCache('fake')
        event = asyncio.Event()
        ble = SimpleNamespace(connected_event=event, gemini_available=False)
        runner = AsyncMock(return_value=Process())
        async def tick(_):
            raise asyncio.CancelledError
        with patch('companion.codex_display.gemini_usage.asyncio.create_subprocess_exec', runner), patch('companion.codex_display.gemini_usage.asyncio.sleep', tick):
            for connected, available in ((False, True), (True, False), (True, True), (False, True), (True, True)):
                event.set() if connected else event.clear()
                ble.gemini_available = available
                with self.assertRaises(asyncio.CancelledError):
                    await cache.run(ble)
            self.assertEqual(runner.await_count, 1)
            cache.last_attempt -= 900
            with self.assertRaises(asyncio.CancelledError):
                await cache.run(ble)
            self.assertEqual(runner.await_count, 2)

    async def test_sequence_changes_only_with_content(self):
        cache = GeminiSnapshotCache('fake')
        cache.buckets = parse_usage(DATA)
        with patch('companion.codex_display.gemini_usage.time.time', return_value=NOW):
            first = json.loads(await cache.encoded(0))['s']
            self.assertEqual(json.loads(await cache.encoded(0))['s'], first)
            cache.buckets['gemini-5h'] = (42, NOW + 100)
            self.assertEqual(json.loads(await cache.encoded(0))['s'], first + 1)
            self.assertEqual(json.loads(await cache.encoded(1))['s'], 1)

    def test_flag(self):
        self.assertTrue(parser().parse_args(['--no-gemini']).no_gemini)

    async def test_disabled_or_missing_binary_never_polls(self):
        from companion.codex_display import main
        for disabled in (False, True):
            args = parser().parse_args(['--once'] + (['--no-gemini'] if disabled else []))
            with patch.object(main.platform, 'system', return_value='Windows'), \
                 patch.object(main, 'find_agy_binary', return_value=None) as lookup, \
                 patch.object(main, 'AppServerClient', side_effect=RuntimeError()), \
                 patch.object(main.ClaudeSnapshotCache, 'scan_now'), \
                 patch.object(main.ClaudeSnapshotCache, 'encoded', AsyncMock(return_value=b'{}')), \
                 patch('companion.codex_display.gemini_usage.asyncio.create_subprocess_exec', AsyncMock()) as runner:
                await main.run(args)
                runner.assert_not_awaited()
                if disabled:
                    lookup.assert_not_called()
