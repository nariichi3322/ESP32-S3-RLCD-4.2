import importlib.util
import io
import json
import msvcrt
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from companion import claude_display_event


SCRIPT = Path(__file__).resolve().parents[2] / ".codex" / "hooks" / "codex_display_event.py"
SPEC = importlib.util.spec_from_file_location("codex_display_event", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class HookScriptTests(unittest.TestCase):
    def test_token_delta_reads_complete_matching_utc_records_only(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "rollout.jsonl"
            records = [
                {"timestamp": "2026-08-27T01:00:00Z", "type": "event_msg",
                 "payload": {"type": "token_count", "info": {
                     "last_token_usage": {"total_tokens": 123}}}},
                {"timestamp": "2026-08-26T01:00:00Z", "type": "event_msg",
                 "payload": {"type": "token_count", "info": {
                     "last_token_usage": {"total_tokens": 999}}}},
            ]
            path.write_text("\n".join(map(json.dumps, records)) + "\n", encoding="utf-8")
            tokens, offset = MODULE.token_delta(str(path), 0, "2026-08-27")
            self.assertEqual(tokens, 123)
            self.assertEqual(offset, path.stat().st_size)

    def test_stop_event_survives_a_failing_token_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            event = {"hook_event_name": "Stop", "session_id": "s", "turn_id": "t",
                     "transcript_path": "x"}
            with patch.multiple(MODULE, ROOT=root, EVENTS=root / "events", LOCK=root / "lock"), \
                    patch.object(MODULE, "update_usage", side_effect=OSError), \
                    patch("sys.argv", ["hook"]), patch("sys.stdout", io.StringIO()), \
                    patch("sys.stdin", io.StringIO(json.dumps(event))):
                self.assertEqual(MODULE.main(), 0)
            self.assertEqual(json.loads((root / "events").read_text())["event"], "Stop")

    def test_token_count_survives_a_failing_event_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            event = {"hook_event_name": "Stop", "session_id": "s", "turn_id": "t",
                     "transcript_path": "x"}
            with patch.multiple(MODULE, ROOT=root, LOCK=root / "lock"), \
                    patch.object(MODULE, "append_event", side_effect=OSError), \
                    patch.object(MODULE, "update_usage") as usage, \
                    patch("sys.argv", ["hook"]), patch("sys.stdout", io.StringIO()), \
                    patch("sys.stdin", io.StringIO(json.dumps(event))):
                self.assertEqual(MODULE.main(), 0)
            usage.assert_called_once_with("x")

    def test_brief_lock_contention_does_not_cost_a_second(self):
        for module in (MODULE, claude_display_event):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "lock"
                path.write_bytes(b"\0")
                holder, waiter = (os.open(path, os.O_RDWR) for _ in range(2))
                try:
                    msvcrt.locking(holder, msvcrt.LK_NBLCK, 1)
                    release = threading.Timer(0.1, os.close, [holder])
                    release.start()
                    started = time.perf_counter()
                    module.lock_descriptor(waiter)
                    elapsed = time.perf_counter() - started
                    release.join()
                finally:
                    os.close(waiter)
                self.assertGreater(elapsed, 0.05)  # it did wait for the holder
                self.assertLess(elapsed, 0.9)
