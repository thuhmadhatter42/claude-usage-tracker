import unittest
from datetime import datetime, timedelta, timezone

from ju import agent_export, agent_share, pricing, share
from ju.contracts import Meter
from ju.share import ReporterSpend

UTC = timezone.utc
NOW = datetime(2026, 11, 26, 18, 0, 0, tzinfo=UTC)
RESET = datetime(2026, 11, 26, 20, 0, 0, tzinfo=UTC)
U = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
PRICES = pricing.Pricing({"m": pricing.Rate(1.0, 0.0, 0.0)}, {"cache_5m": 1.25, "cache_1h": 2.0})


def at(h, m=0):
    return datetime(2026, 11, 26, h, m, tzinfo=UTC)


def span(start, end, usd, account=U, model="m"):
    return agent_export.Span(account, "responder", model, start, end, int(usd * 1_000_000), 0, 0, 0, 0)


def export(spans, host="Server", covers_from=at(0), generated=NOW - timedelta(minutes=3)):
    return agent_export.AgentExport("src", "Agent X", host, generated, covers_from, tuple(spans))


def rep(user, usd, host="mac", covered=NOW):
    return ReporterSpend(user, user.lower(), host, covered, usd)


def meter(mid="session", pct=50.0, resets=RESET, period=18000):
    return Meter(mid, mid.title(), pct, resets, period)


class ShareMath(unittest.TestCase):
    def share(self, spans, reporters, m=None, **kw):
        return agent_share.meter_share(m or meter(), U, export(spans, **kw), reporters, PRICES, NOW)

    def test_no_spans_for_the_account_is_no_line(self):
        self.assertIsNone(self.share([span(at(16), at(17), 4.0, account=OTHER)], [rep("Sam", 10.0)]))
        self.assertIsNone(self.share([], [rep("Sam", 10.0)]))

    def test_spans_that_price_to_zero_are_no_line(self):
        self.assertIsNone(self.share([span(at(16), at(17), 4.0, model="unpriced-model")], [rep("Sam", 10.0)]))

    def test_without_a_reporter_for_the_agent_host_total_is_every_reporter_plus_the_agent(self):
        s = self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0), rep("Lee", 20.0, host="lee")])
        self.assertEqual((s.usd, s.total_usd), (4.0, 34.0))
        self.assertEqual(s.points, round(50.0 * 4.0 / 34.0, 2))
        self.assertEqual((s.source, s.as_of), ("src", NOW - timedelta(minutes=3)))

    def test_agent_host_report_is_trusted_up_to_its_generated_and_the_rest_is_added(self):
        reporters = [rep("Sam", 10.0), rep("Lee", 20.0, host="lee"), rep("Srv", 3.0, host="Server", covered=at(16, 30))]
        s = self.share([span(at(16), at(17), 4.0)], reporters)
        self.assertEqual(s.total_usd, 10.0 + 20.0 + 3.0 + 2.0)
        self.assertEqual(s.points, round(50.0 * 4.0 / 35.0, 2))

    def test_agent_host_report_below_what_the_agent_spent_before_it_is_floored_at_that(self):
        reporters = [rep("Sam", 10.0), rep("Lee", 20.0, host="lee"), rep("Srv", 1.0, host="Server", covered=at(16, 30))]
        s = self.share([span(at(16), at(17), 4.0)], reporters)
        self.assertEqual(s.total_usd, 10.0 + 20.0 + 2.0 + 2.0)

    def test_agent_host_report_newer_than_every_span_holds_the_whole_agent_spend(self):
        reporters = [rep("Sam", 10.0), rep("Srv", 6.0, host="Server", covered=at(17, 30))]
        s = self.share([span(at(16), at(17), 4.0)], reporters)
        self.assertEqual(s.total_usd, 16.0)

    def test_newest_report_of_the_agent_host_is_the_one_trusted(self):
        reporters = [rep("Sam", 10.0), rep("Old", 50.0, host="Server", covered=at(15, 30)),
                     rep("Srv", 3.0, host="Server", covered=at(16, 30))]
        s = self.share([span(at(16), at(17), 4.0)], reporters)
        self.assertEqual(s.total_usd, 10.0 + 50.0 + 3.0 + 2.0)

    def test_this_mac_as_the_agent_host_counts_as_covered_to_now(self):
        reporters = [rep("Sam", 5.0, host="Server", covered=NOW), rep("Lee", 20.0, host="lee")]
        s = self.share([span(at(16), at(17), 4.0)], reporters)
        self.assertEqual(s.total_usd, 5.0 + 20.0)

    def test_a_span_cut_by_the_period_start_and_the_report_time_is_prorated_by_its_full_length(self):
        reporters = [rep("Sam", 10.0), rep("Srv", 0.0, host="Server", covered=at(15, 30))]
        s = self.share([span(at(14), at(16), 6.0)], reporters)
        self.assertEqual(s.usd, 3.0)
        self.assertEqual(s.total_usd, 10.0 + 1.5 + 1.5)

    def test_a_span_after_the_meter_period_or_before_covers_from_is_not_counted(self):
        self.assertIsNone(self.share([span(at(18, 30), at(19), 4.0)], [rep("Sam", 10.0)]))
        self.assertIsNone(self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0)], covers_from=at(15, 1)))

    def test_covers_from_at_the_period_start_is_enough(self):
        self.assertIsNotNone(self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0)], covers_from=at(15)))

    def test_reset_passed_is_no_line(self):
        past = meter(resets=NOW - timedelta(minutes=1))
        self.assertIsNone(self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0)], m=past))
        self.assertIsNone(self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0)], m=meter(resets=NOW)))

    def test_no_reset_time_is_no_line(self):
        self.assertIsNone(self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0)], m=meter(resets=None)))

    def test_per_model_meters_have_no_line(self):
        self.assertIsNone(self.share([span(at(16), at(17), 4.0)], [rep("Sam", 10.0)],
                                     m=meter("weekly:fable", resets=datetime(2026, 11, 27, tzinfo=UTC), period=604800)))

    def test_weekly_uses_the_seven_day_period(self):
        m = meter("weekly", pct=44.0, resets=datetime(2026, 11, 30, 0, 0, tzinfo=UTC), period=604800)
        s = self.share([span(at(16), at(17), 4.0)], [rep("Sam", 396.0)], m=m, covers_from=datetime(2026, 11, 23, tzinfo=UTC))
        self.assertEqual((s.usd, s.total_usd), (4.0, 400.0))
        self.assertEqual(s.points, round(44.0 * 4.0 / 400.0, 2))

    def test_the_agents_own_spend_alone_is_the_whole_meter(self):
        s = self.share([span(at(16), at(17), 4.0)], [rep("Sam", 0.0)])
        self.assertEqual(s.points, 50.0)

    def test_points_never_exceed_the_meter(self):
        s = self.share([span(at(16), at(17), 4.0)], [rep("Sam", 0.0), rep("Srv", 1.0, host="Server", covered=at(18))])
        self.assertLessEqual(s.points, 50.0)

    def test_cache_and_output_are_priced_by_the_table(self):
        p = pricing.Pricing({"m": pricing.Rate(1.0, 5.0, 0.5)}, {"cache_5m": 1.25, "cache_1h": 2.0})
        sp = agent_export.Span(U, "judge", "m", at(16), at(17), 1_000_000, 1_000_000, 1_000_000, 2_000_000, 1_000_000)
        s = agent_share.meter_share(meter(), U, export([sp]), [rep("Sam", 0.0)], p, NOW)
        self.assertEqual(s.usd, 1.0 + 1.25 + 2.0 + 1.0 + 5.0)


if __name__ == "__main__":
    unittest.main()
