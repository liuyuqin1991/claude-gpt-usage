import unittest
from datetime import datetime

from app import CST, display_model_usage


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


if __name__ == "__main__":
    unittest.main()
