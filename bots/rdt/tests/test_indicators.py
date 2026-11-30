import unittest
from datetime import datetime, timedelta, timezone

from rdt_bot.indicators import Bar, atr, rrs, rrs_value, rvol_time_of_day, session_vwap, true_range


def bars_from_closes(closes, start, step_min=5, rng=0.0, vols=None):
    out = []
    for i, c in enumerate(closes):
        t = int((start + timedelta(minutes=step_min * i)).timestamp() * 1000)
        v = vols[i] if vols else 1000.0
        out.append(Bar(t, c, c + rng / 2, c - rng / 2, c, v))
    return out


class RRSWorkedExamples(unittest.TestCase):
    """The two worked examples in u/HSeldon2020's post rp5rmx."""

    def test_spy_down_stock_held(self):
        # SPY -$2.00 on a $0.50 hourly ATR (power index -4); stock -$0.20 on a $0.20 ATR -> RRS 3.0
        self.assertAlmostEqual(rrs_value(-0.20, 0.20, -2.00, 0.50), 3.0)

    def test_spy_up_stock_lagged(self):
        # SPY +$1.50 (power index 3); stock +$0.20, expected +$0.60 -> RRS -2.0
        self.assertAlmostEqual(rrs_value(0.20, 0.20, 1.50, 0.50), -2.0)

    def test_candle_five_jump(self):
        # The 12-candle example: SPY power index 2.0, stock +$1 on a $0.20 ATR -> RRS 3.0
        self.assertAlmostEqual(rrs_value(1.00, 0.20, 1.00, 0.50), 3.0)


class RollingRRS(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 11, 23, 14, 30, tzinfo=timezone.utc)

    def test_stock_tracking_spy_in_atr_units_is_zero(self):
        # Constant bar range => ATR equals the range; both rise exactly one ATR per hour.
        spy = bars_from_closes([500 + 0.5 * i / 12 for i in range(40)], self.start, rng=0.5)
        stk = bars_from_closes([100 + 0.2 * i / 12 for i in range(40)], self.start, rng=0.2)
        vals = [v for v in rrs(stk, spy, 12) if v is not None]
        self.assertTrue(vals)
        for v in vals:
            self.assertAlmostEqual(v, 0.0, places=6)

    def test_flat_stock_vs_rising_spy_is_weak(self):
        spy = bars_from_closes([500 + 0.5 * i / 12 for i in range(40)], self.start, rng=0.5)
        stk = bars_from_closes([100.0] * 40, self.start, rng=0.2)
        self.assertAlmostEqual(rrs(stk, spy, 12)[-1], -1.0, places=6)

    def test_misaligned_series_rejected(self):
        spy = bars_from_closes([500.0] * 20, self.start, rng=0.5)
        stk = bars_from_closes([100.0] * 19, self.start, rng=0.2)
        with self.assertRaises(ValueError):
            rrs(stk, spy, 12)


class Basics(unittest.TestCase):
    def test_true_range_uses_previous_close_gap(self):
        b = [Bar(0, 10, 11, 9, 10, 1), Bar(1, 13, 14, 12.5, 13, 1)]
        self.assertEqual(true_range(b), [2, 4])

    def test_atr_seeded_with_sma(self):
        start = datetime(2026, 11, 23, 14, 30, tzinfo=timezone.utc)
        b = bars_from_closes([100.0] * 5, start, rng=1.0)
        self.assertEqual(atr(b, 3)[2], 1.0)

    def test_vwap_resets_each_day(self):
        d1 = bars_from_closes([10, 20], datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc))
        d2 = bars_from_closes([30], datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(session_vwap(d1 + d2), [10, 15, 30])


class RVol(unittest.TestCase):
    def day(self, date, vols):
        start = datetime(date.year, date.month, date.day, 14, 30, tzinfo=timezone.utc)
        return bars_from_closes([100.0] * len(vols), start, vols=vols)

    def test_same_profile_is_one_and_double_is_two(self):
        base = datetime(2026, 11, 2)
        bars = []
        for k in range(5):
            bars += self.day(base + timedelta(days=k), [3000, 1000, 1000, 2000])
        bars += self.day(base + timedelta(days=7), [6000, 2000, 2000, 4000])
        out = rvol_time_of_day(bars, days=5)
        self.assertTrue(all(v is None for v in out[:20]))
        for v in out[20:]:
            self.assertAlmostEqual(v, 2.0)

    def test_heavy_open_then_normal_decays(self):
        base = datetime(2026, 11, 2)
        bars = []
        for k in range(5):
            bars += self.day(base + timedelta(days=k), [1000, 1000])
        bars += self.day(base + timedelta(days=7), [3000, 1000])
        self.assertEqual(rvol_time_of_day(bars, 5)[-2:], [3.0, 2.0])


if __name__ == "__main__":
    unittest.main()
