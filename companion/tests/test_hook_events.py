import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from companion.codex_display.hook_events import HookActivityTracker


class HookEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_counts_and_matching_complete_removes(self):
        changed = 0

        async def on_change():
            nonlocal changed
            changed += 1

        with tempfile.TemporaryDirectory() as root:
            rollout = Path(root) / "rollout.jsonl"
            rollout.write_text(json.dumps({"type": "event_msg", "payload": {
                "type": "task_started", "turn_id": "turn"}}) + "\n", encoding="utf-8")
            tracker = HookActivityTracker(on_change, Path(root) / "events")
            event = {"event": "UserPromptSubmit", "session_id": "session",
                     "turn_id": "turn", "transcript_path": str(rollout), "at": 1}
            await tracker.process_event(event)
            self.assertEqual(tracker.extra_count(set()), 1)
            rollout.write_text(json.dumps({"type": "event_msg", "payload": {
                "type": "task_complete", "turn_id": "turn"}}) + "\n", encoding="utf-8")
            await tracker.reconcile(now=2)
            self.assertEqual(tracker.extra_count(set()), 0)
            self.assertEqual(changed, 2)

    async def test_half_written_line_waits_without_blocking_the_loop(self):
        seen = []
        with tempfile.TemporaryDirectory() as root:
            events = Path(root) / "events"
            tracker = HookActivityTracker(AsyncMock(), events, poll_seconds=0.01)

            async def process(event):
                seen.append(event)

            tracker.process_event = process
            task = asyncio.create_task(tracker.run_forever())
            await asyncio.sleep(0.05)
            with events.open("a", encoding="utf-8") as handle:
                handle.write('{"n":')
                handle.flush()
                await asyncio.sleep(0.1)  # a spinning tracker never returns from here
                self.assertEqual(seen, [])
                handle.write("1}\n")
            await asyncio.sleep(0.1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(seen, [{"n": 1}])
