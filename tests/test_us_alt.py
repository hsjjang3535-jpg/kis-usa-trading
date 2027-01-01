"""추가 시뮬 신호·주간 보고. 네트워크와 실주문은 쓰지 않는다."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta

import us_alt


def _prior(n: int, start: float = 100.0, step: float = 0.2) -> list[dict]:
    """최신 순 일봉. 과거로 갈수록 가격이 낮아 상승 추세."""
    rows = []
    price = start
    day = datetime(2026, 12, 30)
    for _ in range(n):
        rows.append({
            "date": day.strftime("%Y%m%d"),
            "open": price - 0.4,
            "high": price + 0.5,
            "low": price - 0.8,
            "close": price,
            "volume": 1_000_000,
        })
        price -= step
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    return rows


class SignalTests(unittest.TestCase):
    def test_swing_accepts_ma_tag_and_reclaim(self):
        prior = _prior(60, start=100)
        m20 = sum([100] + [r["close"] for r in prior[:19]]) / 20
        today = {"open": m20 - 0.2, "high": m20 + 0.8, "low": m20 * 0.995, "close": m20 + 0.3}
        self.assertTrue(us_alt.signal_swing(prior, today))

    def test_swing_rejects_extended_day(self):
        prior = _prior(60, start=100)
        today = {"open": 100, "high": 110, "low": 99, "close": 108}
        self.assertFalse(us_alt.signal_swing(prior, today))

    def test_overnight_needs_close_near_high(self):
        prior = _prior(30, start=100)
        good = {"open": 101, "high": 103.5, "low": 100.5, "close": 103}
        weak = {"open": 103, "high": 103.5, "low": 100.5, "close": 101}
        self.assertTrue(us_alt.signal_overnight(prior, good))
        self.assertFalse(us_alt.signal_overnight(prior, weak))


class WeekReportTests(unittest.TestCase):
    def setUp(self):
        us_alt.load_state({})
        us_alt._closed.clear()
        us_alt._archived_day_keys.clear()
        us_alt._swing.clear()
        us_alt._overnight.clear()
        us_alt._week_reported = ""

    def test_archive_is_once_per_day(self):
        trades = [{
            "symbol": "SOFI",
            "exchange": "NAS",
            "quantity": 10,
            "buy_price": 10,
            "sell_price": 10.3,
            "profit_pct": 3.0,
            "net_pct": 2.5,
            "strategy": "ORB",
            "sell_reason": "익절",
        }]
        self.assertEqual(us_alt.archive_day_trades("2027-01-04", trades), 1)
        self.assertEqual(us_alt.archive_day_trades("2027-01-04", trades), 0)
        self.assertEqual(len(us_alt._closed), 1)
        self.assertEqual(us_alt._closed[0]["method"], "day:ORB")
        self.assertEqual(us_alt._closed[0]["net_pct"], 2.5)

    def test_week_bucket_uses_fee_adjusted_average(self):
        us_alt._closed.extend([
            {
                "day": "2027-01-05", "exit_day": "2027-01-05", "method": "swing",
                "symbol": "A", "pct": 4.0, "net_pct": 3.5, "pnl_usd": 30,
            },
            {
                "day": "2027-01-06", "exit_day": "2027-01-06", "method": "swing",
                "symbol": "B", "pct": -2.0, "net_pct": -2.5, "pnl_usd": -15,
            },
        ])
        text = us_alt.format_week_report("2027-01-04", as_of="2027-01-08")
        self.assertIn("20일선 눌림 스윙: 2건 승률 50.0%", text)
        self.assertIn("수수료후 +0.50%", text)
        self.assertIn("$+15.00", text)

    def test_empty_week_says_no_closes(self):
        text = us_alt.format_week_report("2027-01-04", as_of="2027-01-08")
        self.assertIn("이번 주 청산 없음", text)
        self.assertIn("2027-01-04~2027-01-08", text)

    def test_new_year_friday_is_not_a_session_so_thursday_closes_the_week(self):
        self.assertTrue(us_alt.is_last_session_of_week("2026-12-31"))
        self.assertFalse(us_alt.is_last_session_of_week("2027-01-01"))
        self.assertFalse(us_alt.is_last_session_of_week("2027-01-07"))
        self.assertTrue(us_alt.is_last_session_of_week("2027-01-08"))

    def test_week_report_waits_for_last_session(self):
        self.assertIsNone(us_alt.week_report_text("2027-01-07"))
        text = us_alt.week_report_text("2027-01-08")
        self.assertIsNotNone(text)
        us_alt.mark_week_reported("2027-01-08")
        self.assertIsNone(us_alt.week_report_text("2027-01-08"))

    def test_hold_count_skips_holiday_and_weekend(self):
        # 2026-12-31 진입 → 2027-01-04 는 다음 거래일 1일 (1/1 휴장, 주말)
        self.assertEqual(us_alt.sessions_held("2026-12-31", "2027-01-04"), 1)
        self.assertEqual(us_alt.sessions_held("2027-01-04", "2027-01-04"), 0)


if __name__ == "__main__":
    unittest.main()
