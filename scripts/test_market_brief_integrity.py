import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from market_brief_integrity import read_snapshot, target_cash_date


def dt(value):
    return datetime.fromisoformat(value)


class IntegrityTest(unittest.TestCase):
    def read(self, cutoff, **rows):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.json"
            path.write_text(json.dumps({"schemaVersion": 1, "rows": rows}))
            return read_snapshot(str(path), rows.keys(), dt(cutoff))

    def row(self, session, **overrides):
        return {"sessionDate": session, "knownAt": session + "T23:00:00+07:00",
                "kind": "cash_close", "close": 123.45, "changePct": 0.23,
                "source": "https://example.test/close", **overrides}

    def test_dec_8_and_9_reject_mixed_close_days(self):
        for day, correct, old in (("08", "07", "04"), ("09", "08", "07")):
            d = self.read("2026-12-" + day + "T06:07:00+07:00",
                          US=self.row("2026-12-" + correct),
                          TAIEX=self.row("2026-12-" + old, changePct=-5.07))
            self.assertEqual(set(d), {"US"})

    def test_rejects_future_intraday_missing_date_and_yahoo(self):
        d = self.read("2026-12-09T06:07:00+07:00",
                      CORRECT=self.row("2026-12-08"),
                      FUTURE=self.row("2026-12-08", knownAt="2026-12-09T08:00:00+07:00"),
                      INTRADAY=self.row("2026-12-08", kind="intraday"),
                      SUNDAY=self.row("2026-12-06"),
                      YAHOO=self.row("2026-12-08", source="https://query1.finance.yahoo.com/a"),
                      BLANK=self.row("2026-12-08", changePct=None))
        self.assertEqual(set(d), {"CORRECT"})

    def test_exact_zero_is_not_missing(self):
        d = self.read("2026-12-09T06:07:00+07:00",
                      FLAT=self.row("2026-12-08", changePct=0))
        self.assertEqual(d["FLAT"].change_pct, 0.0)

    def test_monday_uses_friday_and_rejects_naive_datetime(self):
        self.assertEqual(str(target_cash_date(dt("2026-12-14T06:07:00+07:00"))), "2026-12-11")
        with self.assertRaises(ValueError):
            target_cash_date(dt("2026-12-09T06:00:00"))


if __name__ == "__main__":
    unittest.main()
