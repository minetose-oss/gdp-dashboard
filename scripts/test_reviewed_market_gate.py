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
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import patch, MagicMock

BASE = Path(__file__).resolve().parent
# No network imports or actions. requests mocked for original exact fetch_quote.
requests = types.ModuleType("requests")
requests.RequestException = Exception
requests.get = MagicMock()
sys.modules["requests"] = requests
sys.path.insert(0, str(BASE))
import market_brief as staged
from reviewed_market_gate import reviewed_quotes, market_claim, DataGap
import market_news_daily as original_fetch

ASOF = "2026-12-30T23:02:25+00:00"
SYMBOLS = [idx.symbol for _, _, items in staged.REGIONS for idx in items]
# Entirely synthetic prices, returns, calendar and known-at timestamps; no
# production report, provider extracts, or personal data are embedded.
ROWS = [
    dict(symbol=symbol, issued_session="2026-12-30" if i in (0,1,2,14) else "2026-12-29",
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
        self.asof=ASOF
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.c = Path(self.tmp.name) / "calendar.json"
        self.q = Path(self.tmp.name) / "snapshot.json"
        self.cal = dict(version=2, as_of=ASOF, published_at="2026-12-30T22:00:00+00:00", source="SYNTHETIC_REVIEWED_CALENDAR_FIXTURE",
                        sessions=[dict(symbol=s, status="OPEN", session="2026-12-30", prior_session="2026-12-29", target_session="2026-12-30", timezone="UTC",
                                       prior_close_at="2026-12-29T21:00:00+00:00", close_at="2026-12-30T21:00:00+00:00") for s in SYMBOLS])
        self.snap = dict(version=2, as_of=ASOF, published_at="2026-12-30T22:05:00+00:00", quotes=[])
        for r in ROWS:
            pct, close = r["reviewed_change_pct"], r["reviewed_close"]
            self.snap["quotes"].append(dict(symbol=r["symbol"], session="2026-12-30", prior_session="2026-12-29",
                 close=close, prior_close=close/(1+pct/100), change_pct=pct,
                 published_at="2026-12-30T21:30:00+00:00", read_at="2026-12-30T22:00:00+00:00",
                 source="FIXTURE_ONLY", source_record="synthetic-test-record"))
    def save(self):
        self.c.write_text(json.dumps(self.cal))
        self.snap["calendar_sha256"] = hashlib.sha256(self.c.read_bytes()).hexdigest()
        self.q.write_text(json.dumps(self.snap))
    def gate(self):
        self.save()
        return reviewed_quotes(str(self.c), str(self.q), SYMBOLS, {"FIXTURE_ONLY"}, self.asof)
    def entry(self, expect, *, manual=True, breadth="9/16", expected_pct="+1.25%"):
        self.save()
        args=["market_brief.py"] + ([] if manual else ["--dry-run"])
        env={"MARKET_BRIEF_REVIEWED_CALENDAR":str(self.c), "MARKET_BRIEF_REVIEWED_SNAPSHOT":str(self.q),
             "MARKET_BRIEF_APPROVED_SOURCES":"FIXTURE_ONLY", "MARKET_BRIEF_AS_OF":self.asof}
        instant=datetime.fromisoformat(self.asof)
        class FixedAsOf(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
        with patch.dict(os.environ, env, clear=True), patch.object(sys,"argv",args), patch.object(staged,"datetime",FixedAsOf), \
             patch.object(staged,"render") as render, patch.object(staged,"send_email") as smtp, \
             patch.object(staged,"fetch_headlines") as news, patch.object(staged,"fetch_analysis") as analysis:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(staged.main(),expect)
            smtp.assert_not_called(); news.assert_not_called(); analysis.assert_not_called()
            if expect==0:
                render.assert_called_once()
                html=render.call_args.args[0]
                if breadth == "0/0":
                    self.assertNotIn("ตลาดที่ซื้อขายปิดบวก",html)
                else:
                    self.assertIn(f"<b>{breadth}</b>",html)
                    self.assertIn(expected_pct,html)
                self.assertIn("SHADOW ONLY",html)
                return html
            else:
                render.assert_not_called()
    def test_clean_shadow_manual_still_no_send(self): self.entry(0)
    def test_clean_dry_run(self): self.entry(0,manual=False)
    def test_mixed_session_pattern_rejected_pre_render(self):
        for row, evidence in zip(self.snap["quotes"],ROWS):
            row["session"]=evidence["issued_session"]
        self.assertEqual(sum(r["session"]!="2026-12-30" for r in self.snap["quotes"]),12)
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
        self.snap["quotes"][0]["read_at"]="2026-12-31T00:00:00+00:00"
        self.entry(2)
    def test_snapshot_cannot_precede_input_read(self):
        self.snap["published_at"]="2026-12-30T21:55:00+00:00"
        self.cal["published_at"]="2026-12-30T21:00:00+00:00"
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
    def close_venue(self, i):
        c, q = self.cal["sessions"][i], self.snap["quotes"][i]
        c.update(status="CLOSED", closure_reason="synthetic exchange holiday",
                 session="2026-12-29", prior_session="2026-12-28",
                 close_at="2026-12-29T21:00:00+00:00", prior_close_at="2026-12-28T21:00:00+00:00")
        q.update(session="2026-12-29", prior_session="2026-12-28",
                 published_at="2026-12-29T21:30:00+00:00")
    def test_unverified_closed_venue_fails(self):
        self.cal["sessions"][0]["status"]="CLOSED"
        self.entry(2)
    def test_unknown_market_fails(self):
        self.cal["sessions"][0]["status"]="UNKNOWN"
        self.entry(2)
    def test_holiday_carry_excluded_from_breadth(self):
        for i in (7,8,14,15): self.close_venue(i)
        html=self.entry(0,breadth="7/12")
        self.assertEqual(html.count(">CLOSED</span>"),4)
        self.assertIn("ปิดทำการ 4 ตลาด", html)
        self.assertIn("2026-12-29",html)
        self.assertIn("ปิดทำการ 2026-12-30; ราคาปิดล่าสุด 2026-12-29",html)
    def test_all_closed_no_fake_zero_or_breadth(self):
        for i in range(len(SYMBOLS)): self.close_venue(i)
        html=self.entry(0,breadth="0/0")
        self.assertEqual(html.count(">CLOSED</span>"),16)
        self.assertNotIn("+1.25%",html)
        self.assertNotIn("-0.75%",html)
    def test_per_venue_target_not_global_date(self):
        # Synthetic early cutoff: a different last *completed* active session is
        # permitted only if the independent calendar explicitly expects it.
        self.close_venue(7)
        self.cal["sessions"][7].update(status="OPEN", target_session="2026-12-29")
        self.entry(0)
    def test_closed_quote_with_wrong_session_fails(self):
        self.close_venue(7)
        self.snap["quotes"][7]["session"]="2026-12-30"
        self.entry(2)
    def test_venue_close_date_must_match_local_session(self):
        self.cal["sessions"][0]["timezone"]="Asia/Tokyo"
        self.entry(2)
    def test_claim_contradiction_rejected(self):
        quotes,_=self.gate()
        symbol=SYMBOLS[0]
        with self.assertRaises(DataGap):
            market_claim(quotes,symbol,quotes[symbol].session,-0.84)
        with self.assertRaises(DataGap):
            market_claim(quotes,symbol,"2026-12-29",quotes[symbol].change_pct)
        with self.assertRaises(DataGap):
            market_claim(quotes,symbol,quotes[symbol].session,0.13)
        with self.assertRaises(DataGap):
            market_claim(quotes,symbol,quotes[symbol].session,1.24)
        self.assertEqual(market_claim(quotes,symbol,quotes[symbol].session,1.25),quotes[symbol])
    def test_closed_cannot_be_claimed_as_active_return(self):
        self.close_venue(7)
        quotes,_=self.gate()
        q=quotes[SYMBOLS[7]]
        with self.assertRaises(DataGap): market_claim(quotes,SYMBOLS[7],q.session,q.change_pct)
    def test_summary_is_bound_to_rows_not_year_end_or_news_claims(self):
        html=self.entry(0)
        self.assertIn("S&amp;P 500 (2026-12-30): +1.25%",html)
        self.assertNotIn("วันซื้อขายสุดท้ายของปี",html)
        self.assertNotIn("0.13%", html)
    def year_turn(self, target, cutoff, *, india_only=False):
        """Dated holiday pattern, synthetic prices and close/receipt clocks.
        An independently reviewed calendar is always required outside this test.
        """
        self.asof=cutoff
        end=datetime.fromisoformat(cutoff)
        self.cal.update(as_of=cutoff,published_at=(end-timedelta(minutes=25)).isoformat())
        self.snap.update(as_of=cutoff,published_at=(end-timedelta(minutes=5)).isoformat())
        dec31_closed={"^GDAXI","FTSEMIB.MI","^N225","^KS11","^BVSP","^JKSE"}
        india={"^BSESN","^NSEI"}
        positives={"000001.SS","^HSI","^BSESN","^NSEI"}
        zones=["America/New_York"]*3+["Europe/Berlin","Europe/Paris","Europe/Madrid","Europe/Rome",
                "Asia/Tokyo","Asia/Seoul","Asia/Shanghai","Asia/Hong_Kong","Asia/Taipei",
                "Asia/Kolkata","Asia/Kolkata","America/Sao_Paulo","Asia/Jakarta"]
        for i,(c,q) in enumerate(zip(self.cal["sessions"],self.snap["quotes"])):
            sym=c["symbol"]
            active=sym in india if india_only else sym not in dec31_closed
            session=target if active else ("2026-12-30" if sym in dec31_closed else "2026-12-31")
            prior={"2027-01-01":"2026-12-31","2026-12-31":"2026-12-30",
                   "2026-12-30":"2026-12-29"}[session]
            tz=ZoneInfo(zones[i])
            # Synthetic close at noon venue local, chosen only for ordering tests.
            close_at=datetime.fromisoformat(session+"T12:00:00").replace(tzinfo=tz)
            prior_at=datetime.fromisoformat(prior+"T12:00:00").replace(tzinfo=tz)
            pct=-0.75 if india_only else (1.25 if sym in positives else -0.75)
            c.update(target_session=target,session=session,prior_session=prior,timezone=zones[i],
                     status="OPEN" if active else "CLOSED",closure_reason="" if active else "reviewed holiday fixture",
                     close_at=close_at.isoformat(),prior_close_at=prior_at.isoformat())
            q.update(session=session,prior_session=prior,prior_close=q["close"]/(1+pct/100),change_pct=pct,
                     published_at=(close_at+timedelta(minutes=15)).isoformat(),read_at=(end-timedelta(minutes=15)).isoformat())

    def test_dec31_six_closures_not_stale_active_breadth(self):
        self.year_turn("2026-12-31","2026-12-31T23:02:18+00:00")
        html=self.entry(0,breadth="4/10")
        self.assertEqual(html.count(">CLOSED</span>"),6)
        self.assertIn("ปิดทำการ 6 ตลาด",html)

    def test_dec31_seven_active_stale_rows_are_rejected(self):
        self.year_turn("2026-12-31","2026-12-31T23:02:18+00:00")
        stale={"^FCHI","^IBEX","000001.SS","^HSI","^TWII","^BSESN","^NSEI"}
        for q in self.snap["quotes"]:
            if q["symbol"] in stale: q["session"]="2026-12-30"
        self.entry(2)

    def test_jan1_india_open_when_us_hk_closed(self):
        self.year_turn("2027-01-01","2027-01-01T23:02:00+00:00",india_only=True)
        html=self.entry(0,breadth="0/2",expected_pct="-0.75%")
        self.assertEqual(html.count(">CLOSED</span>"),14)
        self.assertIn("Sensex (2027-01-01): -0.75%",html)
        self.assertIn("Nifty 50 (2027-01-01): -0.75%",html)
        self.assertIn("Hang Seng: ปิดทำการ 2027-01-01; ราคาปิดล่าสุด 2026-12-31",html)
        self.assertIn("S&amp;P 500: ปิดทำการ 2027-01-01; ราคาปิดล่าสุด 2026-12-31",html)

    def test_india_dec31_carry_rejected_if_calendar_expects_jan1(self):
        self.year_turn("2027-01-01","2027-01-01T23:02:00+00:00",india_only=True)
        for q in self.snap["quotes"]:
            if q["symbol"] in {"^BSESN","^NSEI"}: q["session"]="2026-12-31"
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
