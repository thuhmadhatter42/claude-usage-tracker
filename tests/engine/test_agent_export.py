import copy
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ju import agent_export
from ju.agent_export import AgentExportError
from tests.engine import support


class ExportCase(unittest.TestCase):
    def setUp(self):
        self.h = support.temp_home()
        self.addCleanup(self.h.cleanup)
        self.base = support.load_fixture("agent-export-v1.json")

    def write(self, body, name="export.json"):
        p = self.h.home / name
        p.write_text(body if isinstance(body, str) else json.dumps(body))
        return p

    def refused(self, body, kind, field=None):
        with self.assertRaises(AgentExportError) as cm:
            agent_export.read(self.write(body))
        self.assertEqual(cm.exception.kind, kind, cm.exception.text)
        if field is not None:
            self.assertIn(field, cm.exception.text)
        return cm.exception

    def mutated(self, fn):
        d = copy.deepcopy(self.base)
        fn(d)
        return d


class ReadTests(ExportCase):
    def test_the_fixture_reads(self):
        e = agent_export.read(self.write(self.base))
        self.assertEqual((e.source, e.label, e.host), ("my-agents", "My agents", "Server"))
        self.assertEqual(e.generated, datetime(2026, 12, 9, 12, 35, tzinfo=timezone(timedelta(hours=-8))))
        self.assertEqual(e.covers_from, datetime(2026, 12, 1, 12, 35, tzinfo=timezone(timedelta(hours=-8))))
        self.assertEqual(len(e.spans), 2)
        s = e.spans[0]
        self.assertEqual((s.account, s.kind, s.model), ("11111111-1111-1111-1111-111111111111", "responder", "claude-sonnet-5-5"))
        self.assertEqual((s.input, s.cache_5m, s.cache_1h, s.cache_read, s.output), (12, 0, 40211, 380112, 2210))
        self.assertEqual(s.end - s.start, timedelta(minutes=2, seconds=29))
        self.assertEqual(s.row(), {"model": "claude-sonnet-5-5", "input": 12, "cache_5m": 0, "cache_1h": 40211,
                                   "cache_read": 380112, "output": 2210})

    def test_empty_spans_is_a_valid_export(self):
        e = agent_export.read(self.write(self.mutated(lambda d: d.update(spans=[]))))
        self.assertEqual(e.spans, ())

    def test_missing_file(self):
        with self.assertRaises(AgentExportError) as cm:
            agent_export.read(self.h.home / "nope.json")
        self.assertEqual(cm.exception.kind, "missing")
        self.assertIn("nope.json", cm.exception.text)

    def test_not_json_and_not_an_object_are_unreadable(self):
        self.refused("{nope", "unreadable")
        self.refused("[1, 2]", "unreadable")

    def test_a_directory_is_unreadable(self):
        with self.assertRaises(AgentExportError) as cm:
            agent_export.read(self.h.home)
        self.assertEqual(cm.exception.kind, "unreadable")

    def test_a_file_over_2_mb_is_refused_before_it_is_read(self):
        p = self.write(" " * (2 * 1024 * 1024 + 1))
        with self.assertRaises(AgentExportError) as cm:
            agent_export.read(p)
        self.assertEqual(cm.exception.kind, "unreadable")
        self.assertIn("2 MB", cm.exception.text)

    def test_a_file_of_exactly_2_mb_is_read(self):
        body = json.dumps(self.base)
        p = self.write(body + " " * (2 * 1024 * 1024 - len(body)))
        self.assertEqual(agent_export.read(p).source, "my-agents")

    def test_version_2_is_refused_naming_the_version(self):
        e = self.refused(self.mutated(lambda d: d.update(version=2)), "version")
        self.assertIn("2", e.text)

    def test_version_must_be_an_integer(self):
        self.refused(self.mutated(lambda d: d.update(version=True)), "version")
        self.refused(self.mutated(lambda d: d.update(version="1")), "version")

    def test_wrong_format_names_the_field(self):
        self.refused(self.mutated(lambda d: d.update(format="other")), "bad_format", "format")

    def test_every_top_level_field_is_required(self):
        for k in ("source", "label", "host", "generated", "covers_from", "spans"):
            d = copy.deepcopy(self.base)
            del d[k]
            self.refused(d, "bad_format", k)

    def test_unknown_top_level_key_is_refused(self):
        self.refused(self.mutated(lambda d: d.update(cost_usd=1)), "bad_format", "cost_usd")

    def test_source_rule(self):
        for bad in ("", "Upper", "has space", "x" * 33, 5):
            self.refused(self.mutated(lambda d: d.update(source=bad)), "bad_format", "source")
        agent_export.read(self.write(self.mutated(lambda d: d.update(source="a-1" + "x" * 29))))

    def test_label_rule(self):
        for bad in ("", "x" * 17, "two\nlines", 5):
            self.refused(self.mutated(lambda d: d.update(label=bad)), "bad_format", "label")
        agent_export.read(self.write(self.mutated(lambda d: d.update(label="x" * 16))))

    def test_host_must_be_text(self):
        self.refused(self.mutated(lambda d: d.update(host="")), "bad_format", "host")
        self.refused(self.mutated(lambda d: d.update(host=3)), "bad_format", "host")

    def test_naive_and_missing_times_are_refused(self):
        self.refused(self.mutated(lambda d: d.update(generated="2026-12-09T12:35:00")), "bad_format", "generated")
        self.refused(self.mutated(lambda d: d.update(covers_from="yesterday")), "bad_format", "covers_from")
        self.refused(self.mutated(lambda d: d["spans"][0].update(start="2026-12-09T11:20:02")), "bad_format", "spans[0].start")

    def test_end_must_be_after_start(self):
        self.refused(self.mutated(lambda d: d["spans"][1].update(end=d["spans"][1]["start"])), "bad_format", "spans[1].end")

    def test_counts_must_be_whole_non_negative_numbers(self):
        for k in ("input", "cache_5m", "cache_1h", "cache_read", "output"):
            for bad in (-1, 1.5, "7", True, None):
                self.refused(self.mutated(lambda d: d["spans"][0].update({k: bad})), "bad_format", f"spans[0].{k}")

    def test_account_must_be_text(self):
        self.refused(self.mutated(lambda d: d["spans"][0].update(account=7)), "bad_format", "spans[0].account")
        self.refused(self.mutated(lambda d: d["spans"][0].update(account="")), "bad_format", "spans[0].account")

    def test_kind_is_one_of_four(self):
        self.refused(self.mutated(lambda d: d["spans"][0].update(kind="other")), "bad_format", "spans[0].kind")
        for kind in ("judge", "probe", "responder", "handed"):
            agent_export.read(self.write(self.mutated(lambda d: d["spans"][0].update(kind=kind))))

    def test_model_must_be_text(self):
        self.refused(self.mutated(lambda d: d["spans"][0].update(model="")), "bad_format", "spans[0].model")

    def test_span_keys_are_exact(self):
        self.refused(self.mutated(lambda d: d["spans"][0].update(title="x")), "bad_format", "spans[0].title")
        self.refused(self.mutated(lambda d: d["spans"][0].pop("cache_1h")), "bad_format", "spans[0].cache_1h")

    def test_spans_must_be_a_list_of_objects(self):
        self.refused(self.mutated(lambda d: d.update(spans={})), "bad_format", "spans")
        self.refused(self.mutated(lambda d: d.update(spans=[1])), "bad_format", "spans[0]")


if __name__ == "__main__":
    unittest.main()
