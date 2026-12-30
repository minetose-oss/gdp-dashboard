"""Offline no-send entry-point tests. Timestamp/previous-close metadata are
synthetic fixtures for guard behavior only, not a real provider/calendar receipt.
"""
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

BASE = Path(__file__).resolve().parent
# No network imports or actions. requests mocked for original exact fetch_quote.
requests = types.ModuleType("requests")
requests.RequestException = Exception
requests.get = MagicMock()
sys.modules["requests"] = requests
sys.path.insert(0, str(BASE))
import market_brief as staged
from reviewed_market_gate import reviewed_quotes, DataGap
import market_news_daily as original_fetch

ASOF = "2026-12-29T23:02:25+00:00"
SYMBOLS = [idx.symbol for _, _, items in staged.REGIONS for idx in items]
# Entirely synthetic prices, returns, calendar and known-at timestamps; no
# production report, provider extracts, or personal data are embedded.
ROWS = [
    dict(symbol=symbol, issued_session="2026-12-29" if i in (0,1,2,14) else "2026-12-28",
         reviewed_close=1000.0 + i*10, reviewed_change_pct=1.25 if i<9 else -0.75)
    for i, symbol in enumerate(SYMBOLS)
]
class Fixed(datetime):
    @classmethod
    def now(cls, tz=None):
        d = datetime.fromisoformat(ASOF)
        return d.astimezone(tz) if tz else d.replace(tzinfo=None)

class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.c = Path(self.tmp.name) / "calendar.json"
        self.q = Path(self.tmp.name) / "snapshot.json"
        self.cal = dict(version=1, as_of=ASOF, published_at="2026-12-29T22:00:00+00:00", source="SYNTHETIC_REVIEWED_CALENDAR_FIXTURE",
                        sessions=[dict(symbol=s, status="OPEN", session="2026-12-29", prior_session="2026-12-28",
                                       prior_close_at="2026-12-28T21:00:00+00:00", close_at="2026-12-29T21:00:00+00:00") for s in SYMBOLS])
        self.snap = dict(version=1, as_of=ASOF, published_at="2026-12-29T22:05:00+00:00", quotes=[])
        for r in ROWS:
            pct, close = r["reviewed_change_pct"], r["reviewed_close"]
            self.snap["quotes"].append(dict(symbol=r["symbol"], session="2026-12-29", prior_session="2026-12-28",
                 close=close, prior_close=close/(1+pct/100), change_pct=pct,
                 published_at="2026-12-29T21:30:00+00:00", read_at="2026-12-29T22:00:00+00:00",
                 source="FIXTURE_ONLY", source_record="synthetic-test-record"))
    def save(self):
        self.c.write_text(json.dumps(self.cal))
        self.snap["calendar_sha256"] = hashlib.sha256(self.c.read_bytes()).hexdigest()
        self.q.write_text(json.dumps(self.snap))
    def gate(self):
        self.save()
        return reviewed_quotes(str(self.c), str(self.q), SYMBOLS, {"FIXTURE_ONLY"}, ASOF)
    def entry(self, expect, *, manual=True):
        self.save()
        args=["market_brief.py"] + ([] if manual else ["--dry-run"])
        env={"MARKET_BRIEF_REVIEWED_CALENDAR":str(self.c), "MARKET_BRIEF_REVIEWED_SNAPSHOT":str(self.q),
             "MARKET_BRIEF_APPROVED_SOURCES":"FIXTURE_ONLY", "MARKET_BRIEF_AS_OF":ASOF}
        with patch.dict(os.environ, env, clear=True), patch.object(sys,"argv",args), patch.object(staged,"datetime",Fixed), \
             patch.object(staged,"render") as render, patch.object(staged,"send_email") as smtp, \
             patch.object(staged,"fetch_headlines") as news, patch.object(staged,"fetch_analysis") as analysis:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(staged.main(),expect)
            smtp.assert_not_called(); news.assert_not_called(); analysis.assert_not_called()
            if expect==0:
                render.assert_called_once()
                html=render.call_args.args[0]
                self.assertIn("<b>9/16</b>",html)
                self.assertIn("SHADOW ONLY",html)
                self.assertIn("+1.25%",html)
            else:
                render.assert_not_called()
    def test_clean_shadow_manual_still_no_send(self): self.entry(0)
    def test_clean_dry_run(self): self.entry(0,manual=False)
    def test_mixed_session_pattern_rejected_pre_render(self):
        for row, evidence in zip(self.snap["quotes"],ROWS):
            row["session"]=evidence["issued_session"]
        self.assertEqual(sum(r["session"]!="2026-12-29" for r in self.snap["quotes"]),12)
        self.entry(2)
    def test_exact_session_wrong_return(self):
        self.snap["quotes"][0]["change_pct"]=0.50
        self.entry(2)
    def test_missing_previous_close(self):
        self.snap["quotes"][0]["prior_close"]=None
        self.entry(2)
    def test_old_prior_not_adjacent(self):
        self.snap["quotes"][0]["prior_session"]="2026-12-24"
        self.entry(2)
    def test_future_read(self):
        self.snap["quotes"][0]["read_at"]="2026-12-30T00:00:00+00:00"
        self.entry(2)
    def test_snapshot_cannot_precede_input_read(self):
        self.snap["published_at"]="2026-12-29T21:55:00+00:00"
        self.cal["published_at"]="2026-12-29T21:00:00+00:00"
        self.entry(2)
    def test_missing_row(self):
        self.snap["quotes"].pop()
        self.entry(2)
    def test_duplicate_row(self):
        self.snap["quotes"].append(self.snap["quotes"][0])
        self.entry(2)
    def test_unapproved_source(self):
        self.snap["quotes"][0]["source"]="YAHOO"
        self.entry(2)
    def test_closed_venue_fail_closed(self):
        self.cal["sessions"][0]["status"]="CLOSED"
        self.entry(2)
    def test_tampered_calendar(self):
        self.save()
        self.c.write_text(self.c.read_text()+" ")
        with self.assertRaises(DataGap): reviewed_quotes(str(self.c),str(self.q),SYMBOLS,{"FIXTURE_ONLY"},ASOF)
    def test_original_discards_session_metadata(self):
        response=MagicMock()
        response.json.return_value={"chart":{"result":[{"timestamp":[1798400000,1798500000,1798600000], "indicators":{"quote":[{"close":[100,101,None]}]}, "meta":{}}]}}
        requests.get.return_value=response
        result=original_fetch.fetch_quote("^KS11")
        self.assertEqual(result.close,101)
        self.assertAlmostEqual(result.change_pct,1)
        self.assertFalse(hasattr(result,"session"))
    def test_original_missing_prior_becomes_zero(self):
        response=MagicMock()
        response.json.return_value={"chart":{"result":[{"timestamp":[1798500000], "indicators":{"quote":[{"close":[101]}]}, "meta":{}}]}}
        requests.get.return_value=response
        result=original_fetch.fetch_quote("^KS11")
        self.assertEqual(result.change_pct,0)
if __name__=="__main__": unittest.main(verbosity=2)
