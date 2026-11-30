import copy
import unittest

from judgment.validate import card_ids, validate_market_feel, validate_read_story

JM = sorted(card_ids("market"))[0]
JS = sorted(card_ids("story"))[0]
AGAINST = next(i for i in card_ids("story") if i.endswith("J02") and "11-part2" in i)  # trade against the market

MF = {
    "kind": "market_feel", "as_of": "2026-11-27T11:00 ET",
    "decision": {"bias": "long", "trade_today": "yes", "regime": "trend_up", "style": "day", "targets": "let_run"},
    "confidence": 3, "story": "SPY held its gap above the 50-day. Dips are bought at VWAP.",
    "key_levels": [{"price": 720.0, "kind": "support", "why": "gap fill"}],
    "invalidation": {"price": 719.6, "direction": "below", "meaning": "gap lost"},
    "recheck": "on a break of 719.60", "rules_cited": [{"id": JM, "how": "trend context"}],
    "risk_flags": [], "missing_inputs": ["news headlines"],
}
RS = {
    "kind": "read_story", "as_of": "2026-11-27T11:05 ET", "symbol": "TSLA",
    "decision": {"action": "take", "direction": "long", "wait_for": None, "entry": 398.0, "stop": 394.0, "target": 406.0},
    "rank": 4, "confidence": 3, "story": "Held gains on the SPY dip. Above VWAP on rising volume.",
    "why_moving": "none_visible", "invalidation": {"price": 394.0, "direction": "below", "meaning": "RS gone"},
    "rules_cited": [{"id": JS, "how": "RS held on the dip"}], "risk_flags": [], "missing_inputs": [],
}
PKT = {"symbol": "TSLA", "market_feel": MF}


class MarketFeel(unittest.TestCase):
    def test_good_answer_passes(self):
        self.assertEqual(validate_market_feel(MF), [])

    def test_unknown_card_rejected(self):
        bad = copy.deepcopy(MF); bad["rules_cited"] = [{"id": "JM-made-up", "how": "x"}]
        self.assertTrue(any("unknown card" in e for e in validate_market_feel(bad)))

    def test_chop_cannot_trade(self):
        bad = copy.deepcopy(MF); bad["decision"]["regime"] = "chop"
        self.assertTrue(validate_market_feel(bad))

    def test_long_story_rejected(self):
        bad = copy.deepcopy(MF); bad["story"] = "One. Two. Three. Four."
        self.assertTrue(any("3 sentences" in e for e in validate_market_feel(bad)))


class ReadStory(unittest.TestCase):
    def test_good_answer_passes(self):
        self.assertEqual(validate_read_story(RS, PKT), [])

    def test_stand_aside_forces_pass(self):
        pkt = copy.deepcopy(PKT); pkt["market_feel"]["decision"]["trade_today"] = "stand_aside"
        self.assertTrue(any("stand_aside" in e for e in validate_read_story(RS, pkt)))

    def test_stop_on_wrong_side(self):
        bad = copy.deepcopy(RS); bad["decision"]["stop"] = 401.0
        self.assertTrue(any("stop < entry < target" in e for e in validate_read_story(bad, PKT)))

    def test_pass_has_no_prices(self):
        bad = copy.deepcopy(RS); bad["decision"]["action"] = "pass"
        self.assertTrue(any("null entry" in e for e in validate_read_story(bad, PKT)))

    def test_wait_needs_condition(self):
        bad = copy.deepcopy(RS); bad["decision"].update(action="wait", entry=None, stop=None, target=None)
        self.assertTrue(any("wait_for" in e for e in validate_read_story(bad, PKT)))

    def test_against_market_needs_card_and_low_confidence(self):
        bad = copy.deepcopy(RS)
        bad["decision"].update(direction="short", entry=398.0, stop=402.0, target=390.0)
        errs = validate_read_story(bad, PKT)
        self.assertTrue(any("confidence <= 2" in e for e in errs))
        self.assertTrue(any("trade-against" in e for e in errs))
        ok = copy.deepcopy(bad); ok["confidence"] = 2
        ok["rules_cited"] = [{"id": AGAINST, "how": "persistent RW against the market"}]
        self.assertEqual(validate_read_story(ok, PKT), [])


if __name__ == "__main__":
    unittest.main()
