import json
import unittest
from datetime import timedelta

from ju import timeutil
from tests.engine import support
from tests.engine import test_cli as tc


def export_body(label="My agents", account="u-1", minutes_ago=30, generated_ago=0, spans=None, host="srv"):
    now = timeutil.now()
    spans = spans if spans is not None else [{
        "account": account, "kind": "responder", "model": "claude-opus-5",
        "start": timeutil.iso(now - timedelta(minutes=minutes_ago + 1)), "end": timeutil.iso(now - timedelta(minutes=minutes_ago)),
        "input": 1_000_000, "cache_5m": 0, "cache_1h": 0, "cache_read": 0, "output": 0}]
    return {"format": "jusage-agent-export", "version": 1, "source": "my-agents", "label": label, "host": host,
            "generated": timeutil.iso(now - timedelta(seconds=generated_ago)),
            "covers_from": timeutil.iso(now - timedelta(days=8)), "spans": spans}


class AgentsCase(tc.Base):
    def sources(self):
        f = self.h.state / "config.json"
        return json.loads(f.read_text()).get("agent_sources", []) if f.exists() else []

    def export(self, name="export.json", **kw):
        p = self.h.home / name
        p.write_text(json.dumps(export_body(**kw)))
        return p


class Add(AgentsCase):
    def test_add_stores_path_and_the_label_from_the_file(self):
        p = self.export()
        r = self.run_cli("agents", "add", str(p))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.cfg()["agent_sources"], [{"path": str(p), "label": "My agents"}])
        self.assertIn("My agents", r.stdout)

    def test_add_twice_keeps_one_entry_with_the_newest_label(self):
        p = self.export()
        self.run_cli("agents", "add", str(p))
        p.write_text(json.dumps(export_body(label="Renamed")))
        self.assertEqual(self.run_cli("agents", "add", str(p)).returncode, 0)
        self.assertEqual(self.cfg()["agent_sources"], [{"path": str(p), "label": "Renamed"}])

    def test_add_expands_a_tilde(self):
        self.export()
        r = self.run_cli("agents", "add", "~/export.json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.cfg()["agent_sources"][0]["path"], str(self.h.home / "export.json"))

    def test_add_refuses_a_missing_file_in_one_line(self):
        r = self.run_cli("agents", "add", str(self.h.home / "nope.json"))
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1)
        self.assertIn("does not exist", r.stderr)
        self.assertEqual(self.sources(), [])

    def test_add_refuses_an_off_contract_file_naming_the_problem(self):
        p = self.export()
        body = json.loads(p.read_text())
        body["version"] = 2
        p.write_text(json.dumps(body))
        r = self.run_cli("agents", "add", str(p))
        self.assertEqual(r.returncode, 1)
        self.assertIn("version", r.stderr)
        body["version"] = 1
        body["spans"][0]["title"] = "x"
        p.write_text(json.dumps(body))
        r = self.run_cli("agents", "add", str(p))
        self.assertEqual(r.returncode, 1)
        self.assertIn("title", r.stderr)

    def test_add_refuses_a_path_inside_the_shared_reports_folder(self):
        shared = self.h.home / "shared"
        shared.mkdir()
        (self.h.state / "config.json").write_text(json.dumps({"reports_dir": str(shared)}))
        inside = shared / "sub"
        inside.mkdir()
        for p in (shared / "export.json", inside / "export.json"):
            p.write_text(json.dumps(export_body()))
            r = self.run_cli("agents", "add", str(p))
            self.assertEqual(r.returncode, 1, p)
            self.assertIn("shared reports folder", r.stderr)
        self.assertEqual(self.sources(), [])

    def test_add_refuses_a_symlink_that_points_into_the_shared_folder(self):
        shared = self.h.home / "shared"
        shared.mkdir()
        (shared / "export.json").write_text(json.dumps(export_body()))
        link = self.h.home / "link.json"
        link.symlink_to(shared / "export.json")
        (self.h.state / "config.json").write_text(json.dumps({"reports_dir": str(shared)}))
        r = self.run_cli("agents", "add", str(link))
        self.assertEqual(r.returncode, 1)
        self.assertIn("shared reports folder", r.stderr)

    def test_a_file_beside_the_shared_folder_is_fine(self):
        shared = self.h.home / "shared"
        shared.mkdir()
        (self.h.state / "config.json").write_text(json.dumps({"reports_dir": str(shared)}))
        p = self.export(name="shared-not.json")
        self.assertEqual(self.run_cli("agents", "add", str(p)).returncode, 0)


class Remove(AgentsCase):
    def test_remove_round_trip(self):
        p, q = self.export(), self.export(name="two.json", label="Two")
        self.run_cli("agents", "add", str(p))
        self.run_cli("agents", "add", str(q))
        r = self.run_cli("agents", "remove", str(p))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.cfg()["agent_sources"], [{"path": str(q), "label": "Two"}])

    def test_remove_works_when_the_file_is_gone(self):
        p = self.export()
        self.run_cli("agents", "add", str(p))
        p.unlink()
        self.assertEqual(self.run_cli("agents", "remove", str(p)).returncode, 0)
        self.assertEqual(self.cfg()["agent_sources"], [])

    def test_remove_of_an_unknown_path_is_refused(self):
        r = self.run_cli("agents", "remove", str(self.h.home / "x.json"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not an agent source", r.stderr)


class Status(AgentsCase):
    def setUp(self):
        super().setUp()
        self.items = {self.service_for(self.k1): tc.login_blob()}
        self.transcript()

    def status(self):
        with support.FakeUsageServer([(200, {}, tc.reply(37, 52))]) as srv:
            return self.main("agents", url=srv.url)

    def test_no_source_says_how_to_add_one(self):
        rc, out, err = self.main("agents")
        self.assertEqual(rc, 0, err)
        self.assertIn("jusage agents add", out)

    def test_a_source_prints_its_line_and_one_line_per_meter(self):
        p = self.export(generated_ago=180)
        self.main("agents", "add", str(p))
        rc, out, err = self.status()
        self.assertEqual(rc, 0, err)
        lines = out.strip().splitlines()
        self.assertTrue(lines[0].startswith("My agents  "), lines[0])
        self.assertIn("~/export.json", lines[0])
        self.assertIn("read 3m ago", lines[0])
        self.assertIn("1 spans (0 unmatched)", lines[0])
        meters = [l.split() for l in lines[1:]]
        self.assertEqual([m[:2] for m in meters], [["#1", "Session"], ["#1", "Weekly"]])
        self.assertTrue(all(m[3] == "points" and m[4].startswith("$") and m[5] == "of" and m[7] == "API-rate"
                            for m in meters), lines)
        self.assertGreater(float(meters[1][2]), 30.0)

    def test_unmatched_spans_are_counted(self):
        p = self.export()
        self.main("agents", "add", str(p))
        body = export_body()
        body["spans"] += [dict(body["spans"][0], account="someone-else"), dict(body["spans"][0], account="u-9")]
        p.write_text(json.dumps(body))
        rc, out, err = self.status()
        self.assertIn("3 spans (2 unmatched)", out.splitlines()[0])

    def test_an_unreadable_source_is_named_with_its_kind_and_logged(self):
        p = self.export()
        self.main("agents", "add", str(p))
        p.write_text("{nope")
        rc, out, err = self.status()
        self.assertEqual(rc, 0, err)
        self.assertIn("My agents", out)
        self.assertIn("unreadable", out)
        log = (self.h.state / "logs" / "engine.log").read_text()
        self.assertIn("agent source not read", log)
        self.assertIn("unreadable", log)


class FeedAgents(AgentsCase):
    def setUp(self):
        super().setUp()
        self.items = {self.service_for(self.k1): tc.login_blob()}
        self.transcript()

    def feed(self):
        with support.FakeUsageServer([(200, {}, tc.reply(37, 52))]) as srv:
            rc, out, err = self.main("menu-json", url=srv.url)
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_no_source_is_an_empty_section(self):
        self.assertEqual(self.feed()["agents"], {"sources": [], "shares": []})

    def test_a_source_adds_one_share_per_session_and_weekly_and_leaves_the_account_blocks_alone(self):
        before = self.feed()["accounts"]
        p = self.export()
        self.main("agents", "add", str(p))
        f = self.feed()
        a = f["agents"]
        self.assertEqual(len(a["sources"]), 1)
        self.assertEqual((a["sources"][0]["label"], a["sources"][0]["error"]), ("My agents", None))
        self.assertEqual(len(a["sources"][0]["id"]), 8)
        self.assertEqual([(s["meter"], s["account"]) for s in a["shares"]], [("session", self.k1), ("weekly", self.k1)])
        weekly = a["shares"][1]
        self.assertEqual(weekly["source"], a["sources"][0]["id"])
        self.assertGreater(weekly["points"], 0)
        self.assertEqual(weekly["usd"], 5.0)
        self.assertGreaterEqual(weekly["total_usd"], weekly["usd"])
        self.assertEqual(weekly["as_of"], a["sources"][0]["generated"])
        strip = lambda blocks: [{k: v for k, v in b.items() if k not in ("meters", "session_share")} for b in blocks]
        self.assertEqual(strip(f["accounts"]), strip(before))

    def test_a_broken_source_is_an_error_entry_and_no_share(self):
        p = self.export()
        self.main("agents", "add", str(p))
        p.unlink()
        a = self.feed()["agents"]
        self.assertEqual(a["shares"], [])
        self.assertEqual(a["sources"][0]["label"], "My agents")
        self.assertIsNone(a["sources"][0]["generated"])
        self.assertEqual(a["sources"][0]["error"]["kind"], "missing")
        self.assertIn(str(p), a["sources"][0]["error"]["text"])

    def test_a_share_needs_the_export_to_cover_the_meter_period(self):
        body = export_body()
        body["covers_from"] = timeutil.iso(timeutil.now() - timedelta(hours=1))
        p = self.h.home / "short.json"
        p.write_text(json.dumps(body))
        self.main("agents", "add", str(p))
        a = self.feed()["agents"]
        self.assertEqual(a["sources"][0]["error"], None)
        self.assertEqual(a["shares"], [])


if __name__ == "__main__":
    unittest.main()
