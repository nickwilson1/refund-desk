import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from desk import data, policy  # noqa: E402
from desk.policy import Facts, Trip  # noqa: E402


def flight(**over):
    base = {"id": "2024-01-15|AA|1|AAA|BBB", "date": "2024-01-15", "cancelled": 0,
            "diverted": 0, "arr_delay": 0, "dep_delay": 0, "carrier_delay": 0,
            "late_aircraft_delay": 0}
    return base | over


class DecideFlight(unittest.TestCase):
    def d(self, traveled="no", filed="2024-02-01", **over):
        return policy.decide_flight(flight(**over), traveled, filed)

    def test_threshold_is_arrival_delay_at_180(self):
        self.assertEqual(self.d(arr_delay=179).decision, "DENY")
        self.assertEqual(self.d(arr_delay=180).decision, "REFUND")
        self.assertEqual(self.d(arr_delay=100, dep_delay=240).decision, "DENY")

    def test_cancelled(self):
        self.assertEqual(self.d(cancelled=1, arr_delay=None).decision, "REFUND")
        self.assertEqual(self.d("yes", cancelled=1, arr_delay=None).reason, "REBOOKED")

    def test_filing_day_60_in_time_day_61_late(self):
        self.assertEqual(self.d(filed="2024-03-15", cancelled=1).decision, "REFUND")
        self.assertEqual(self.d(filed="2024-03-16", cancelled=1).reason, "LATE_FILING")

    def test_diverted_goes_to_a_person(self):
        self.assertEqual(self.d(diverted=1, arr_delay=None).decision, "ESCALATE")

    def test_unknown_travel_only_matters_when_money_turns_on_it(self):
        self.assertEqual(self.d("unknown", arr_delay=30).decision, "DENY")
        self.assertEqual(self.d("unknown", arr_delay=200).reason, "NEED_TRAVEL_STATUS")
        self.assertEqual(self.d("unknown", cancelled=1).reason, "NEED_TRAVEL_STATUS")

    def test_credit_needs_half_the_delay_to_be_the_carriers(self):
        self.assertEqual(self.d("yes", arr_delay=200, carrier_delay=60, late_aircraft_delay=40).decision, "CREDIT_75")
        self.assertEqual(self.d("yes", arr_delay=200, carrier_delay=60, late_aircraft_delay=39).reason, "NOT_CARRIER_CAUSED")
        self.assertEqual(self.d("yes", arr_delay=299, carrier_delay=299).decision, "CREDIT_75")
        self.assertEqual(self.d("yes", arr_delay=300, carrier_delay=300).decision, "CREDIT_150")


class Identify(unittest.TestCase):
    def test_city_covers_every_airport_and_code_only_one(self):
        both = data.search("2024-01-15", origin="Chicago", dest="Atlanta")
        self.assertEqual({r["origin"] for r in both}, {"ORD", "MDW"})
        self.assertEqual({r["origin"] for r in data.search("2024-01-15", origin="ORD", dest="ATL")}, {"ORD"})

    def test_brand_covers_regional_partner(self):
        rows = data.search("2024-01-12", carrier="Delta", number="4804", origin="LIT")
        self.assertEqual([r["carrier"] for r in rows], ["9E"])
        self.assertEqual(rows, data.search("2024-01-12", carrier="DL", number="4804", origin="LIT"))

    def test_two_legs_under_one_number_are_ambiguous(self):
        self.assertEqual(policy.decide(Facts(date="2024-01-12", carrier="Delta", number="4804"), "2024-02-01").reason, "AMBIGUOUS")

    def test_missing_details_not_found_and_bad_dates(self):
        self.assertEqual(policy.decide(Facts(date="2024-01-12", origin="ATL"), "2024-02-01").reason, "NEED_FLIGHT_DETAILS")
        self.assertEqual(policy.decide(Facts(date="2024-13-40", number="1"), "2024-02-01").reason, "NEED_FLIGHT_DETAILS")
        self.assertEqual(policy.decide(Facts(date="2024-01-12", number="9999", origin="ATL", dest="JFK"), "2024-02-01").reason, "NOT_FOUND")

    def test_rollover_finds_the_scheduled_day(self):
        got = policy.decide(Facts(date="2024-01-14", carrier="Delta", number="364", origin="LAS", dest="DTW", traveled="yes"), "2024-02-01")
        self.assertEqual(got.flight_id, "2024-01-13|DL|364|LAS|DTW")

    def test_search_is_read_only(self):
        with self.assertRaises(Exception):
            data.db().execute("DELETE FROM flights")


class Trips(unittest.TestCase):
    cancelled = Facts(date="2024-01-15", carrier="UA", number="1699", origin="MSY", dest="IAH", traveled="no")
    fine = Facts(date="2024-01-17", carrier="United", number="2170", origin="IAH", dest="MSY", traveled="yes")

    def test_refund_is_fare_times_travelers(self):
        got = policy.decide_trip(Trip((self.cancelled, self.fine), (14825, 12106), 3), "2024-02-01")
        self.assertEqual((got.decision, got.refund_cents, got.credit_cents), ("PAY", 44475, 0))

    def test_no_stated_party_is_one_traveler(self):
        self.assertEqual(policy.decide_trip(Trip((self.cancelled,), (14825,)), "2024-02-01").refund_cents, 14825)

    def test_missing_fare_on_a_refund_escalates_the_whole_claim(self):
        self.assertEqual(policy.decide_trip(Trip((self.cancelled, self.fine), (None, 12106), 2), "2024-02-01").reason, "NEED_FARE")
        self.assertEqual(policy.decide_trip(Trip((self.cancelled, self.fine), (14825, None), 2), "2024-02-01").decision, "PAY")

    def test_one_escalation_stops_all_payment(self):
        bad = Facts(date="2024-01-15", number="9999", origin="MSY", dest="IAH", traveled="no")
        got = policy.decide_trip(Trip((self.cancelled, bad), (14825, 100), 1), "2024-02-01")
        self.assertEqual((got.decision, got.refund_cents), ("ESCALATE", 0))

    def test_nothing_owed_is_deny(self):
        self.assertEqual(policy.decide_trip(Trip((self.fine,), (12106,), 2), "2024-02-01").decision, "DENY")


if __name__ == "__main__":
    unittest.main()
