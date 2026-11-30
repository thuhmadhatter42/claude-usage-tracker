"""0.2.1 backward compatibility of the shared folder.

0.1.x and 0.2.0 installs read every `*.json` in the shared folder; 0.1.x's dashboard crashes on a v3
body. So 0.2.1 writes the full report as `.r3` and a 0.1.x-shaped copy as `.json`. These tests run
the REAL readers of CUT-0.1.32, CUT-0.1.38 and CUT-0.2.0 (extracted with `git archive` into a temp
folder, run in a subprocess with a temp HOME) over a folder this version wrote, and check this
version's own reader on every mix of files it can meet."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from ju import ledger_db, pricing, share, timeutil
from ju.config import ConfigStore
from ju.constants import COLS

from tests.engine import support
from tests.engine.test_dash_fixtures import RULES, account, meter

ROOT = Path(__file__).resolve().parents[2]
UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
PRICES = {"_multipliers": {"cache_5m": 1.25, "cache_1h": 2.0},
          "claude-opus-5": {"input": 5.0, "output": 25.0, "cache_read": 0.5}}

OLD_READER = r'''
import datetime as dt, json, sys
src, rd = sys.argv[1], sys.argv[2]
sys.path.insert(0, src)
import claude_usage as cu, dashboard
reps = cu.load_reports(rd)
html = dashboard.render(reps, cu.VERSION)
c = cu.db()
sp = cu.split_reports(c, {"reports_dir": rd, "user": "Reader"}, reps)
splits = {}
for r in reps:
    for label, lv in (r.get("live") or {}).items():
        for m in lv.get("meters") or []:
            splits[r["user"] + "|" + label + "|" + m["name"]] = cu.meter_split(m["name"], m.get("resets_at"), label, sp)
people = cu.other_people(reps, dt.date.today().isoformat())
print(json.dumps({"version": cu.VERSION, "who": sorted(r["user"] + "@" + r["host"] for r in reps),
                  "html": html, "splits": splits, "people": people, "notes": cu.REPORT_NOTES}))
'''

READER_020 = r'''
import json, sys
src, rd = sys.argv[1], sys.argv[2]
sys.path.insert(0, src + "/engine")
from ju import share, timeutil
from ju.dash import page
now = timeutil.now()
reps, notes = share.load_reports(rd, None)
people = share.people(reps, now)
html = page.render(reps, list(notes), "0.2.0", now, json.loads(sys.argv[3]))
print(json.dumps({"keys": sorted(r.key for r in reps), "names": sorted(r.name for r in reps), "notes": notes,
                  "people": [p.to_feed() for p in people], "html_len": len(html)}))
'''


def _git_ok() -> bool:
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-inside-work-tree"],
                           capture_output=True, text=True)
    except OSError:
        return False
    return r.returncode == 0 and r.stdout.strip() == "true"


class Extracted:
    """Old releases' source, extracted once per test run."""
    _dirs = {}
    _base = None

    @classmethod
    def get(cls, tag: str) -> Path:
        if tag not in cls._dirs:
            if cls._base is None:
                cls._base = Path(tempfile.mkdtemp(prefix="jusage-oldsrc-"))
            d = cls._base / tag
            d.mkdir()
            arc = subprocess.run(["git", "-C", str(ROOT), "archive", tag], capture_output=True)
            if arc.returncode != 0:
                raise AssertionError(f"git archive {tag} failed: {arc.stderr.decode(errors='replace')}")
            subprocess.run(["tar", "-x", "-C", str(d)], input=arc.stdout, check=True)
            cls._dirs[tag] = d
        return cls._dirs[tag]

    @classmethod
    def cleanup(cls):
        if cls._base is not None:
            shutil.rmtree(cls._base, ignore_errors=True)
            cls._base, cls._dirs = None, {}


def tearDownModule():
    Extracted.cleanup()


class Case(unittest.TestCase):
    """A real v3 report for install a1b2 (user Sam), built by build_report from a ledger with spend
    in the current 5-hour window and on earlier days, with live meters for two accounts."""

    def setUp(self):
        self.home = support.temp_home()
        self.addCleanup(self.home.cleanup)
        self.dir = Path(tempfile.mkdtemp(prefix="jusage-reports-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.conn = ledger_db.open_db(self.home.state, log=lambda *a, **k: None)
        self.addCleanup(self.conn.close)
        pf = self.home.home / "pricing.json"
        pf.write_text(json.dumps(PRICES))
        self.pricing = pricing.load(pf)
        self.now = timeutil.now().replace(microsecond=0)
        self.n = 0
        fa, fb = "/a/.claude", "/b/.claude-two"
        for hours_ago, folder, out in ((1, fa, 2_000_000), (2, fa, 500_000), (1, fb, 300_000),
                                       (30, fa, 1_000_000), (80, fb, 700_000)):
            self.add(self.now - timedelta(hours=hours_ago), folder, out)
        with ConfigStore.edit(self.home.state) as c:
            c.user, c.install_id = "Sam", "a1b2"
            c.identities = {fa: {"email": "a@x.test", "uuid": UUID_A}, fb: {"email": "b@x.test", "uuid": UUID_B}}
            c.accounts = {fa: 1, fb: 2}
        self.cfg = ConfigStore.load(self.home.state)
        self.report = share.build_report(self.conn, self.cfg, self.live(), self.pricing, True, now=self.now)

    def add(self, when, folder, output):
        self.n += 1
        ts = timeutil.iso(when)
        ledger_db.insert_record(self.conn, ledger_db.Row(
            key=f"k{self.n}", ts=ts, day=ts[:10], account=folder, model="claude-opus-5", project="demo",
            session="s", input=1000, cache_5m=10, cache_1h=20, cache_read=5000, output=output,
            stop_reason="end_turn", complete=1))

    def live(self):
        def m(mid, pct, resets_h):
            x = meter(mid, pct=pct)
            x["read_at"] = timeutil.iso(self.now - timedelta(minutes=2))
            x["resets_at"] = timeutil.iso(self.now + timedelta(hours=resets_h))
            return x
        a = account(uuid=UUID_A, email="a@x.test", number=1,
                    meters=[m("session", 41.0, 3), m("weekly", 12.5, 100), m("weekly:fable", 3.0, 100)])
        b = account(uuid=UUID_B, email="b@x.test", number=2, meters=[m("session", 7.0, 4)],
                    error={"kind": "rate_limited", "text": "Rate limited", "until": None})
        a["key"], b["key"] = "acct:" + UUID_A, "acct:" + UUID_B
        return {UUID_A: a, UUID_B: b}

    def write_both(self, directory=None):
        d = directory or self.dir
        r3, _ = share.write_report(d, self.report, self.cfg)
        js = share.write_legacy(d, self.report, self.cfg)
        return r3, js

    def peer_0138(self):
        """A report exactly as an 0.1.38 install writes it (another person, same account A)."""
        start = (self.now - timedelta(hours=1)).astimezone().replace(minute=0, second=0)
        day = self.now.astimezone().date().isoformat()
        return {"user": "Kim", "host": "kim-mac", "install_id": "e5f6", "tool_version": "0.1.38",
                "generated": timeutil.iso(self.now), "accounts": ["a@x.test"], "account_ids": {"a@x.test": UUID_A},
                "live": {}, "blocks": {"a@x.test": [{"start": start.isoformat(timespec="minutes"),
                                                     "end": (start + timedelta(hours=5)).isoformat(timespec="minutes"),
                                                     "tokens": 10, "calls": 1, "cost": 30.0}]},
                "days": {day: {**{c: 1 for c in COLS}, "calls": 1, "cost": 30.0, "unpriced": 0,
                               "models": {}, "accounts": {"a@x.test": {"tokens": 5, "cost": 30.0}}, "projects": {}}}}

    def put(self, name, obj, directory=None):
        ((directory or self.dir) / name).write_text(json.dumps(obj))


# ---------------------------------------------------------------- (a) old readers on what 0.2.1 writes

@unittest.skipUnless(_git_ok(), "not a git checkout: the old releases cannot be extracted")
class OldReaders(Case):
    def run_reader(self, tag, script, *extra):
        src = Extracted.get(tag)
        home = Path(tempfile.mkdtemp(prefix="jusage-oldhome-"))
        self.addCleanup(lambda: shutil.rmtree(home, ignore_errors=True))
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        r = subprocess.run([sys.executable, "-I", "-c", script, str(src), str(self.dir), *extra],
                           capture_output=True, text=True, env=env, cwd=str(home))
        return r

    def test_harness_can_fail_v3_json_crashes_old_dashboard(self):
        """The bug itself, so the passing tests below are not a check that cannot fail."""
        self.put("Sam@mac-a1b2.json", self.report)
        for tag in ("CUT-0.1.32", "CUT-0.1.38"):
            with self.subTest(tag):
                r = self.run_reader(tag, OLD_READER)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("TypeError: sequence item 0: expected str instance, dict found", r.stderr)

    def test_old_readers_render_and_split_what_021_writes(self):
        r3, js = self.write_both()
        self.put("Kim@kim-mac-e5f6.json", self.peer_0138())
        today = self.now.astimezone().date().isoformat()
        want_today = self.report["days"][today]["usd"]
        for tag, version in (("CUT-0.1.32", "0.1.32"), ("CUT-0.1.38", "0.1.38")):
            with self.subTest(tag):
                r = self.run_reader(tag, OLD_READER)
                self.assertEqual(r.returncode, 0, r.stderr)
                out = json.loads(r.stdout)
                self.assertEqual(out["version"], version)
                self.assertEqual(out["who"], sorted([f"Sam@{self.report['host']}", "Kim@kim-mac"]))
                self.assertEqual(out["notes"], [])                      # the .r3 is never seen, nothing skipped
                html = out["html"]
                for text in ("a@x.test", "b@x.test", "5 hours", "7 days", "stale — that Mac could not refresh it",
                             "logged into: a@x.test, b@x.test", "read on Sam&#x27;s Mac"):
                    self.assertTrue(text in html, f"{text!r} not on the {tag} page")
                # this Mac's meters, split by spend in the period: Sam and Kim both spent on account A
                sp = out["splits"][f"Sam|a@x.test|five_hour"]
                self.assertEqual(sorted(p["user"] for p in sp["parts"]), ["Kim", "Sam"])
                self.assertEqual(sp["missing"], [])
                self.assertIsNotNone(out["splits"]["Sam|a@x.test|seven_day_fable"])
                sam = next(p for p in out["people"] if p["user"] == "Sam")
                self.assertAlmostEqual(sam["today"]["cost"], round(want_today, 2), places=2)
                self.assertEqual(sorted(sam["live"]), ["a@x.test", "b@x.test"])
                self.assertEqual([m["name"] for m in sam["live"]["a@x.test"]["meters"]],
                                 ["five_hour", "seven_day", "seven_day_fable"])
                self.assertEqual(sam["account_ids"], {"a@x.test": UUID_A, "b@x.test": UUID_B})

    def test_020_reader_sees_only_the_json_once(self):
        self.write_both()
        self.put("Kim@kim-mac-e5f6.json", self.peer_0138())
        r = self.run_reader("CUT-0.2.0", READER_020, json.dumps(RULES))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["keys"], ["a1b2", "e5f6"])                  # one entry for this install
        self.assertEqual(out["notes"], [])
        self.assertGreater(out["html_len"], 1000)
        sam = next(p for p in out["people"] if p["user"] == "Sam")
        week = sum(d["usd"] for day, d in self.report["days"].items()
                   if day >= (self.now.astimezone().date() - timedelta(days=6)).isoformat())
        self.assertAlmostEqual(sam["week"]["usd"], round(week, 2), places=2)


# ---------------------------------------------------------------- (b) 0.2.1's own reader

class Reader021(Case):
    def test_pair_is_one_entry_from_the_r3(self):
        self.write_both()
        reps, notes = share.load_reports(self.dir, None)
        self.assertEqual(len(reps), 1)
        self.assertEqual(notes, [])
        self.assertTrue(reps[0].name.endswith(".r3"))
        self.assertEqual(sorted(reps[0].live), [UUID_A, UUID_B])

    def test_r3_wins_even_when_the_json_is_newer(self):
        self.write_both()
        legacy_path = self.dir / share.legacy_name(self.cfg)
        body = json.loads(legacy_path.read_text())
        body["generated"] = timeutil.iso(self.now + timedelta(hours=1))
        legacy_path.write_text(json.dumps(body))
        reps, notes = share.load_reports(self.dir, None)
        self.assertEqual([r.name.endswith(".r3") for r in reps], [True])
        self.assertEqual(notes, [])

    def test_json_alone_from_021_still_reads(self):
        """The .json synced before its .r3: counted, account ids mapped, no live meters."""
        share.write_legacy(self.dir, self.report, self.cfg)
        reps, notes = share.load_reports(self.dir, None)
        self.assertEqual(notes, [])
        self.assertEqual(len(reps), 1)
        self.assertFalse(reps[0].legacy)
        self.assertEqual(reps[0].uuids, frozenset({UUID_A, UUID_B}))

    def test_v3_json_from_020_reads(self):
        self.put("Lee@lee-mac-c3d4.json", dict(self.report, user="Lee", host="lee-mac", install_id="c3d4"))
        reps, notes = share.load_reports(self.dir, None)
        self.assertEqual((notes, [r.key for r in reps]), ([], ["c3d4"]))
        self.assertEqual(sorted(reps[0].live), [UUID_A, UUID_B])

    def test_01x_json_reads(self):
        self.put("Kim@kim-mac-e5f6.json", self.peer_0138())
        reps, notes = share.load_reports(self.dir, None)
        self.assertEqual((notes, [r.key for r in reps]), ([], ["e5f6"]))
        self.assertEqual(reps[0].uuids, frozenset({UUID_A}))

    def test_own_install_drops_both_files(self):
        self.write_both()
        self.put("Kim@kim-mac-e5f6.json", self.peer_0138())
        reps, _ = share.load_reports(self.dir, "a1b2")
        self.assertEqual([r.key for r in reps], ["e5f6"])

    def test_write_report_cleans_only_this_installs_old_names(self):
        self.write_both()
        old_r3 = dict(self.report, host="old-host")
        self.put("Sam@old-host-a1b2.r3", old_r3)
        self.put("Sam@old-host-a1b2.json", old_r3)
        self.put("Lee@lee-mac-c3d4.r3", dict(self.report, user="Lee", host="lee-mac", install_id="c3d4"))
        _, removed = share.write_report(self.dir, self.report, self.cfg)
        self.assertEqual(sorted(removed), ["Sam@old-host-a1b2.json", "Sam@old-host-a1b2.r3"])
        left = sorted(p.name for p in self.dir.iterdir())
        _, _, r3name = share.report_id(self.cfg)
        self.assertEqual(left, sorted(["Lee@lee-mac-c3d4.r3", r3name, share.legacy_name(self.cfg)]))


# ---------------------------------------------------------------- (c) totals are the same numbers

class Totals(Case):
    def test_legacy_totals_equal_v3(self):
        leg = share.legacy_report(self.report)
        self.assertEqual(sorted(leg["days"]), sorted(self.report["days"]))
        for day, d in self.report["days"].items():
            x = leg["days"][day]
            for c in COLS + ("calls", "unpriced"):
                self.assertEqual(x[c], d[c], (day, c))
            self.assertEqual(x["cost"], d["usd"])
            self.assertAlmostEqual(sum(a["cost"] for a in x["accounts"].values()),
                                   sum(a["usd"] for a in d["accounts"].values()), places=2)
            self.assertEqual(sum(a["tokens"] for a in x["accounts"].values()),
                             sum(a["tokens"] for a in d["accounts"].values()))
            self.assertEqual({m: v["cost"] for m, v in x["models"].items()},
                             {m: v["usd"] for m, v in d["models"].items()})
        for u, bl in self.report["blocks"].items():
            lab = {a["uuid"]: a["email"] for a in self.report["accounts"]}[u]
            self.assertEqual(sum(b["usd"] for b in bl), sum(b["cost"] for b in leg["blocks"][lab]))
        self.assertNotIn("report_version", leg)
        self.assertEqual(leg["accounts"], ["a@x.test", "b@x.test"])

    def test_people_totals_equal_from_either_file(self):
        r3, js = self.write_both()
        full = share._parse_report(r3.name, json.loads(r3.read_text()))
        copy = share._parse_report(js.name, json.loads(js.read_text()))
        a, b = share.people([full], self.now)[0], share.people([copy], self.now)[0]
        self.assertEqual((a.today, a.week), (b.today, b.week))


# ---------------------------------------------------------------- (d) a failing copy never costs the report

class Failure(Case):
    def test_converter_failure_leaves_the_r3_and_no_json(self):
        with mock.patch.object(share, "legacy_report", side_effect=ValueError("boom")):
            share.write_report(self.dir, self.report, self.cfg)
            with self.assertRaises(ValueError):
                share.write_legacy(self.dir, self.report, self.cfg)
        names = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(names, [share.report_id(self.cfg)[2]])         # no .json, no temp file left

    def test_runner_logs_and_keeps_going(self):
        """The engine's own Run.write_legacy_copy (real share module): engine.log + share_warning."""
        import importlib.util
        from ju import houselog
        spec = importlib.util.spec_from_file_location("claude_usage", ROOT / "engine" / "claude_usage.py")
        cu = importlib.util.module_from_spec(spec)
        sys.modules["claude_usage"] = cu
        spec.loader.exec_module(cu)
        houselog.configure(self.home.state)
        self.addCleanup(houselog.reset)
        run = cu.Run(state=self.home.state, env={}, args=None)
        run.cfg = self.cfg
        share.write_report(self.dir, self.report, self.cfg)
        with mock.patch.object(share, "legacy_report", side_effect=KeyError("days")):
            run.write_legacy_copy(share, self.dir, self.report)        # never raises
        self.assertIn("Copy for older jusage installs not written: KeyError", run.share_warning)
        log = houselog.log_path(self.home.state).read_text()
        self.assertIn("share: copy for older jusage installs not written", log)
        self.assertIn("KeyError", log)
        self.assertTrue((self.dir / share.report_id(self.cfg)[2]).exists())

    def test_bad_input_refused_by_converter(self):
        with self.assertRaises(ValueError):
            share.legacy_report(dict(self.report, report_version=2))
        with self.assertRaises(ValueError):
            share.write_legacy(self.dir, dict(self.report, install_id="zzzz"), self.cfg)


if __name__ == "__main__":
    unittest.main()
