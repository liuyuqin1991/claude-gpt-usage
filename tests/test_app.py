import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from datetime import datetime

from app import CST, display_model_usage
import app


class DisplayModelUsageTest(unittest.TestCase):
    def test_today_uses_current_scan_totals(self):
        today = datetime.now(CST).strftime("%Y-%m-%d")
        saved = {today: {"stale-model": 1}}
        current = {today: {"live-model": 42}}

        self.assertEqual({"live-model": 42}, display_model_usage(today, saved, current))

    def test_historical_day_keeps_saved_snapshot(self):
        day = "2000-01-01"
        saved = {day: {"saved-model": 10}}
        current = {day: {"reparsed-model": 20}}

        self.assertEqual({"saved-model": 10}, display_model_usage(day, saved, current))


class CodexTokenAccountingTest(unittest.TestCase):
    def parse(self, entries):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
            return app.parse_codex_file(path)

    def event(self, ts, last, cumulative=None):
        info = {"last_token_usage": last}
        if cumulative is not None:
            info["total_token_usage"] = cumulative
        return {"type": "event_msg", "timestamp": ts,
                "payload": {"type": "token_count", "info": info}}

    def usage(self, inp=100, out=20, cached=80, reasoning=5):
        return {"input_tokens": inp, "output_tokens": out,
                "cached_input_tokens": cached, "reasoning_output_tokens": reasoning,
                "total_tokens": inp + out}

    def test_repeated_snapshots_are_ignored_but_identical_new_requests_count(self):
        ts = "2026-11-12T01:00:00Z"
        last = self.usage()
        baseline = self.usage(1000, 200, 800, 50)
        grown = {key: value + last[key] for key, value in baseline.items()}
        entries = [
            {"type": "turn_context", "timestamp": ts,
             "payload": {"model": "test-model", "turn_id": "turn"}},
            {"type": "event_msg", "timestamp": ts,
             "payload": {"type": "user_message", "message": "\u8bf7\u68c0\u67e5"}},
            self.event(ts, last, baseline), self.event(ts, last, baseline),
            {"type": "event_msg", "timestamp": ts,
             "payload": {"type": "token_count", "info": None}},
            self.event(ts, last, baseline),
            self.event(ts, last, grown),
            self.event(ts, {"total_tokens": 999}, grown),
        ]
        data = self.parse(entries)
        row = data["days"]["2026-11-12"]
        self.assertEqual(240, row["codex_total"])
        self.assertEqual(200, row["codex_input"])
        self.assertEqual(160, row["codex_cache_read"])
        self.assertEqual(40, row["codex_output"])
        self.assertEqual({"test-model": 240}, data["model_totals"]["2026-11-12"])
        self.assertEqual(200, data["prompts"][0]["input"])
        self.assertEqual(40, data["prompts"][0]["output"])

    def test_cumulative_delta_takes_priority_over_stale_last_usage(self):
        ts = "2026-11-12T01:00:00Z"
        last = self.usage()
        grown = {key: value * 3 for key, value in last.items()}
        data = self.parse([self.event(ts, last, last), self.event(ts, last, grown)])
        self.assertEqual(360, data["days"]["2026-11-12"]["codex_total"])

    def test_old_logs_and_cumulative_reset_use_last_request(self):
        ts = "2026-11-12T01:00:00Z"
        last = self.usage()
        data = self.parse([
            self.event(ts, last, self.usage(1000, 200, 800, 50)),
            self.event(ts, last, last),
            self.event(ts, last),
        ])
        self.assertEqual(360, data["days"]["2026-11-12"]["codex_total"])

    def test_cache_and_reasoning_are_subsets_of_input_and_output(self):
        row = app.empty_day()
        row.update(codex_input=100, codex_output=20, codex_cache_read=80,
                   codex_reasoning=5)
        summary = app.build_summary({"2026-11-12": row}, total_sessions=1)
        self.assertEqual(20, summary["codex_input"])
        self.assertEqual(20, summary["codex_output"])
        saved = app.format_daily_usage_rows("2026-11-12", row)[1]
        self.assertTrue(saved.endswith("| 120 |\n"))


if __name__ == "__main__":
    unittest.main()
