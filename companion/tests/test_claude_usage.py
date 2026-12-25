import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from companion.codex_display.claude_usage import (
    ClaudeSnapshotCache, TokenScanner, build_claude_snapshot, running_sessions)
from companion.codex_display.protocol import encode_snapshot

NOW = 1_800_000_000


def record(stamp, msg, req, tokens=(1, 2, 3, 4)):
    usage = dict(zip(("input_tokens", "output_tokens", "cache_creation_input_tokens",
                      "cache_read_input_tokens"), tokens))
    return json.dumps({"type": "assistant", "timestamp": datetime.fromtimestamp(stamp).astimezone()
                       .isoformat(), "requestId": req, "message": {"id": msg, "usage": usage}})


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.addCleanup(self.dir.cleanup)

    def build(self, limits, sessions=None, detail=None):
        rate, sess, detail_path = self.root / "r.json", self.root / "s.json", self.root / "d.json"
        if limits is not None:
            rate.write_text(json.dumps(limits))
        if sessions is not None:
            sess.write_text(json.dumps({"sessions": sessions}))
        if detail is not None:
            detail_path.write_text(json.dumps(detail))
        return build_claude_snapshot((5, 9), rate, sess, NOW, detail_path)

    def test_both_windows(self):
        s = self.build({"five_hour": {"used_percentage": 23.5, "resets_at": NOW + 600},
                        "seven_day": {"used_percentage": 41.2, "resets_at": NOW + 9000}},
                       {"a": NOW - 5, "old": NOW - 7 * 3600})
        self.assertEqual((s.remaining_percent, s.limit_window_minutes, s.quota_reset_seconds),
                         (76, 300, 600))
        self.assertEqual((s.secondary_available, s.secondary_remaining_percent,
                          s.secondary_limit_window_minutes, s.secondary_quota_reset_seconds),
                         (True, 58, 10080, 9000))
        self.assertEqual((s.tokens_today, s.tokens_7d, s.active_threads), (5, 9, 1))
        self.assertFalse(s.tokens_today_estimated or s.paid_credits_available)
        self.assertLessEqual(len(encode_snapshot(s, 1)), 180)

    def test_unavailable_and_expired(self):
        s = self.build(None)
        self.assertEqual((s.remaining_percent, s.limit_window_minutes, s.quota_reset_seconds,
                          s.secondary_available), (0, 0, 0, False))
        s = self.build({"five_hour": {"used_percentage": 99, "resets_at": NOW - 1},
                        "seven_day": {"used_percentage": 99, "resets_at": NOW}})
        self.assertEqual((s.remaining_percent, s.limit_window_minutes, s.quota_reset_seconds),
                         (100, 300, 0))
        self.assertEqual((s.secondary_remaining_percent, s.secondary_quota_reset_seconds), (100, 0))
        s = self.build({"five_hour": {"used_percentage": 150, "resets_at": NOW + 1}})
        self.assertEqual(s.remaining_percent, 0)
        encode_snapshot(s, 1)

    def test_sessions_expiry_and_cap(self):
        path = self.root / "s.json"
        sessions = {str(i): NOW for i in range(300)}
        sessions["x"] = NOW - 6 * 3600
        path.write_text(json.dumps({"sessions": sessions}))
        self.assertEqual(running_sessions(path, NOW + 1), 255)
        self.assertEqual(running_sessions(self.root / "missing.json", NOW), 0)

    def test_newer_detail_replaces_both_windows_and_preserves_json_format(self):
        rate = {"captured_at": NOW - 100,
                "five_hour": {"used_percentage": 60, "resets_at": NOW + 100},
                "seven_day": {"used_percentage": 80, "resets_at": NOW + 200}}
        newer = {"last_ok": {"captured_at": NOW - 50, "body": {
            "five_hour": {"utilization": 6, "resets_at": "2027-01-15T08:10:00.846431+00:00"},
            "seven_day": {"utilization": 17, "resets_at": "2027-01-15T10:30:00.846448+00:00"}}}}
        result = self.build(rate, detail=newer)
        self.assertEqual((result.remaining_percent, result.quota_reset_seconds,
                          result.secondary_remaining_percent, result.secondary_quota_reset_seconds),
                         (94, 600, 83, 9000))
        payload = json.loads(encode_snapshot(result, 1))
        self.assertEqual((payload["r"], payload["R"]), (94, 83))
        self.assertEqual(set(payload), {"v", "s", "t", "o", "r", "u", "q", "d", "n", "R",
                                        "U", "Q", "e", "w", "p", "b", "c", "x", "a"})
        for captured in (NOW - 100, NOW - 101, 1 << 64):
            newer["last_ok"]["captured_at"] = captured
            result = self.build(rate, detail=newer)
            self.assertEqual((result.remaining_percent, result.secondary_remaining_percent), (40, 20))

    def test_newer_detail_missing_or_invalid_window_is_unavailable(self):
        newer = {"last_ok": {"captured_at": NOW, "body": {
            "five_hour": {"utilization": 6, "resets_at": "not-a-date"}}}}
        result = self.build({"captured_at": NOW - 1}, detail=newer)
        self.assertEqual((result.limit_window_minutes, result.secondary_available), (0, False))

    def test_newer_detail_unstarted_window_is_full(self):
        rate = {"captured_at": NOW - 1, "five_hour": {"used_percentage": 60, "resets_at": NOW + 100}}
        newer = {"last_ok": {"captured_at": NOW, "body": {
            "five_hour": {"utilization": 0, "resets_at": None}}}}
        result = self.build(rate, detail=newer)
        self.assertEqual((result.remaining_percent, result.limit_window_minutes,
                          result.quota_reset_seconds), (100, 300, 0))
        for window in ({"utilization": 6, "resets_at": None}, {"utilization": 0},
                       {"utilization": False, "resets_at": None}):
            newer["last_ok"]["body"]["five_hour"] = window
            self.assertEqual(self.build(rate, detail=newer).limit_window_minutes, 0)


class ScannerTests(unittest.TestCase):
    def test_dedupe_buckets_window_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects"
            (projects / "p" / "sub").mkdir(parents=True)
            now = time.time()
            day = 86400
            lines = [record(now, "m1", "r1"), record(now, "m1", "r1"),   # duplicate block
                     record(now, "m2", "r2", (10, 0, 0, 0)),
                     record(now - 3 * day, "m3", "r3", (100, 0, 0, 0)),
                     record(now - 7 * day, "m4", "r4", (1000, 0, 0, 0)),  # outside 7 days
                     "not json {", '{"type":"assistant"}']
            (projects / "p" / "a.jsonl").write_text("\n".join(lines))
            (projects / "p" / "sub" / "b.jsonl").write_text(record(now, "m1", "r1") + "\n")
            old = projects / "p" / "old.jsonl"
            old.write_text(record(now, "m9", "r9", (7, 0, 0, 0)))
            os.utime(old, (now - 9 * day, now - 9 * day))
            scanner = TokenScanner(projects)
            self.assertEqual(scanner.totals(now), (20, 120))
            cached = dict(scanner.files)
            self.assertEqual(scanner.totals(now), (20, 120))
            self.assertTrue(all(scanner.files[k] is cached[k] for k in cached))  # not reparsed
            with open(projects / "p" / "a.jsonl", "a") as handle:
                handle.write("\n" + record(now, "m5", "r5", (1, 0, 0, 0)))
            self.assertEqual(scanner.totals(now), (21, 121))

    def test_grown_file_is_read_from_the_last_complete_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, now = Path(tmp) / "a.jsonl", time.time()
            scanner = TokenScanner(Path(tmp))

            def check(text, mode="a"):
                with open(path, mode, newline="") as handle:
                    handle.write(text)
                result = scanner.totals(now)
                self.assertEqual(result, TokenScanner(Path(tmp)).totals(now))
                return result[0]

            def line(message, tokens):
                return record(now, message, "r", (tokens, 0, 0, 0)) + "\n"

            self.assertEqual(check(line("m1", 1) + line("m2", 2)), 3)
            offset = path.stat().st_size
            self.assertEqual(check(line("m3", 4)), 7)
            half = line("m4", 8)
            self.assertEqual(check(half[:40]), 7)
            self.assertEqual(scanner.files[str(path)][3], offset + len(line("m3", 4)))
            self.assertEqual(check(half[40:]), 15)          # finished later, counted once
            self.assertEqual(check(line("m4", 16)[:-1]), 23)  # same id again, no newline yet
            self.assertEqual(check("\n" + line("m5", 32)), 55)
            self.assertEqual(check(line("n1", 64), "w"), 64)  # truncated
            self.assertEqual(check("".join(line(f"o{i}", 1) for i in range(9)), "w"), 9)  # rewritten, larger
            # A valid unfinished line counts now, but not once it turns out malformed.
            self.assertEqual(check(line("o1", 50)[:-1]), 58)
            self.assertEqual(check("x\n" + line("p1", 2)), 11)
            self.assertEqual(check(line("q1", 1)[:-1], "w"), 1)  # no complete line at all
            self.assertEqual(check(line("q2", 2) + line("q3", 4), "w"), 6)
            # A one-byte last line must not pass for proof that the start is unchanged.
            self.assertEqual(check(line("r1", 1) + "\n", "w"), 1)
            self.assertEqual(check(line("s1", 2) + "\n" + line("s2", 4), "w"), 6)

    def test_replaced_file_is_read_in_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, now = Path(tmp) / "a.jsonl", time.time()
            old, kept, new, added = ((record(now, m, "r", (n, 0, 0, 0)) + "\n").encode()
                                     for m, n in (("m1", 1), ("m2", 2), ("m1", 9), ("m3", 4)))
            path.write_bytes(old + kept)
            scanner = TokenScanner(Path(tmp))
            self.assertEqual(scanner.totals(now)[0], 3)
            (Path(tmp) / "b").write_bytes(new + kept + added)
            os.replace(Path(tmp) / "b", path)
            self.assertEqual(scanner.totals(now)[0], 15)

    def test_failed_read_leaves_the_cached_records_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, now = Path(tmp) / "a.jsonl", time.time()
            lines = [record(now, f"m{n}", "r", (n, 0, 0, 0)) + "\n" for n in (1, 2, 4)]
            path.write_text(lines[0], newline="")
            scanner = TokenScanner(Path(tmp))
            scanner.totals(now)
            path.write_text("".join(lines) + '{"assistant":1}\n', newline="")
            loads = json.loads

            def fail_on_last(line):
                if line.startswith(b'{"assistant"'):
                    raise RecursionError
                return loads(line)

            with patch("companion.codex_display.claude_usage.json.loads", fail_on_last), \
                    self.assertRaises(RecursionError):
                scanner.totals(now)
            path.write_text("".join(lines[:2]), newline="")
            self.assertEqual(scanner.totals(now)[0], 3)

    def test_unchanged_part_is_not_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, now = Path(tmp) / "a.jsonl", time.time()
            first = record(now, "m1", "r", (1, 0, 0, 0)) + "\n"
            filler = "x" * 300 + "\n"  # keeps the first line out of the compared bytes
            path.write_bytes((first + record(now, "m2", "r", (2, 0, 0, 0)) + "\n" + filler).encode())
            scanner = TokenScanner(Path(tmp))
            self.assertEqual(scanner.totals(now)[0], 3)
            with open(path, "r+b") as handle:
                handle.write(b"x" * (len(first) - 1))  # would vanish on a full read
                handle.seek(0, os.SEEK_END)
                handle.write((record(now, "m3", "r", (4, 0, 0, 0)) + "\n").encode())
            self.assertEqual(scanner.totals(now)[0], 7)

    def test_cache_sequence_and_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = ClaudeSnapshotCache(60, root, root / "r.json", root / "s.json", root / "d.json")
            cache.snapshot()
            first = cache.sequence
            cache.snapshot()
            self.assertEqual(cache.sequence, first)
            (root / "s.json").write_text(json.dumps({"sessions": {"a": time.time()}}))
            self.assertEqual(cache.snapshot().active_threads, 1)
            self.assertEqual(cache.sequence, first + 1)


class BackgroundScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_scan_never_delays_a_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = ClaudeSnapshotCache(0, root, root / "r.json", root / "s.json", root / "d.json")
            gate, results = threading.Event(), [(1, 2), (3, 4)]

            def totals(now):
                gate.wait(10)
                return results.pop(0)

            async def tokens():
                payload = await asyncio.wait_for(cache.encoded(), 2)
                return payload and json.loads(payload)["d"]

            cache.scanner.totals = totals
            try:
                self.assertIsNone(await tokens())  # no false zero before the first totals
                waiting = asyncio.create_task(cache.ready())
                await asyncio.sleep(0)
                waiting.cancel()  # giving up the wait must not cancel the scan
                gate.set()
                await asyncio.wait_for(cache.ready(), 5)
                gate.clear()
                self.assertEqual(await tokens(), 1)  # the next scan is stuck, old totals go out
                self.assertEqual(await tokens(), 1)
                scan = cache.scan
                cache.refresh_seconds = 60
                gate.set()
                await asyncio.wait_for(scan, 5)
                self.assertEqual(await tokens(), 3)
                self.assertEqual(results, [])  # never two scans at once
            finally:
                gate.set()

    async def test_failed_scan_keeps_the_last_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = ClaudeSnapshotCache(0, root, root / "r.json", root / "s.json", root / "d.json")
            cache.scanner.totals = lambda now: (5, 6)
            await cache.ready()

            def broken(now):
                raise RuntimeError("scan")

            cache.scanner.totals = broken
            with self.assertLogs(level="ERROR"):
                await cache.encoded()
                await cache.scan
            self.assertEqual(json.loads(await cache.encoded())["d"], 5)
            await cache.scan

    async def test_ready_retries_a_failed_first_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = ClaudeSnapshotCache(60, root, root / "r.json", root / "s.json", root / "d.json")
            results = [RuntimeError("scan"), (5, 6)]

            def totals(now):
                result = results.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result

            cache.scanner.totals = totals
            with self.assertLogs(level="ERROR"):
                await asyncio.wait_for(cache.ready(0), 5)
            self.assertEqual(json.loads(await cache.encoded())["d"], 5)

    def test_unusable_records_do_not_fail_the_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            lines = [record(now, "ok", "r")]
            for stamp in ("1960-01-01T00:00:00Z", "9999-01-01T00:00:00Z", "1960-01-01T00:00:00"):
                bad = json.loads(record(now, stamp, "r"))
                bad["timestamp"] = stamp
                lines.append(json.dumps(bad))
            bad = json.loads(record(now, "inf", "r"))
            bad["message"]["usage"]["input_tokens"] = float("inf")
            lines.append(json.dumps(bad))
            (Path(tmp) / "a.jsonl").write_text("\n".join(lines) + "\n")
            expected = TokenScanner(Path(tmp))
            day, week = expected.totals(now)
            self.assertGreater(day, 0)
            self.assertEqual(day, week)
            (Path(tmp) / "a.jsonl").write_text(lines[0] + "\n")
            self.assertEqual(TokenScanner(Path(tmp)).totals(now), (day, week))


if __name__ == "__main__":
    unittest.main()
