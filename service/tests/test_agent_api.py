"""The agent page's API, checked against the handoff acceptance criteria."""
import pytest
from fastapi.testclient import TestClient

from app.agent_view import validate_pick
from app.config import Settings
from app.main import create_app
from app.picker import Picker
from app.repo import MemoryRepo
from app.service import RebookingService
from tests.helpers import AS_OF, RULES, SETTINGS, booking, flight, three_together_flights
from tests.test_picker import FakeClient

S_MODEL = Settings(_env_file=None, as_of_default=AS_OF, use_model=True, openrouter_model="vendor/model:free")

SPLIT, READY, NONE_, NONCOV = "B-SPLIT", "B-READY", "B-NONE", "B-NONCOV"


def make(settings=SETTINGS, fake=None):
    bookings = [
        booking(booking_id=SPLIT, party_size=4, lead_passenger_name="Ada Lovelace", cancellation_time="2026-11-16T09:00:00",
                agent_note="Party of 4 must sit together."),
        booking(booking_id=READY, party_size=2, lead_passenger_name="Grace Hopper", destination_airport="LAS", cancellation_time="2026-11-17T08:00:00"),
        booking(booking_id=NONE_, party_size=4, lead_passenger_name="Alan Turing", destination_airport="SAN", cancellation_time="2026-11-15T07:00:00"),
        booking(booking_id=NONCOV, party_size=1, lead_passenger_name="Edsger D", destination_airport="LAS", cancellation_time="2026-11-14T06:00:00",
                waiver_eligible=False, fare_paid_usd=100.0),
    ]
    flights = (three_together_flights()
               + [flight("L1", "2026-11-18T10:00", 3, 3, dest="LAS", base=150.0), flight("L2", "2026-11-18T12:00", 3, 3, dest="LAS", base=150.0)]
               + [flight("S1", "2026-11-18T10:00", 4, 2, dest="SAN")])
    repo = MemoryRepo(bookings, flights)
    svc = RebookingService(settings, repo, RULES, Picker(settings, fake))
    return TestClient(create_app(service=svc)), repo, svc


def fill(c, ids=(SPLIT, READY, NONE_, NONCOV), **body):
    return {i: c.post(f"/agent/bookings/{i}/suggestion", json=body).json()["suggestion"] for i in ids}


def open_(c, i, agent="Rosalind"):
    r = c.post(f"/agent/bookings/{i}/open", json={"agent_name": agent})
    assert r.status_code == 200, r.text
    return r.json()


def confirm(c, i, sug, **kw):
    return c.post(f"/agent/bookings/{i}/confirm", json={"suggestion_id": sug["suggestion_id"], "agent_name": "Rosalind", **kw})


# ---------------------------------------------------------------- the list
def test_the_list_has_every_waiting_booking_newest_cancellation_first_with_the_row_fields():
    c, *_ = make()
    q = c.get("/agent/queue").json()
    assert [b["booking_id"] for b in q["bookings"]] == [READY, SPLIT, NONE_, NONCOV]  # 17 Nov, 16 Nov, 15 Nov, 14 Nov
    assert q["waiting"] == 4
    row = q["bookings"][1]
    for field in ("booking_id", "lead_passenger_name", "party_size", "origin_airport", "destination_airport", "earliest_acceptable_departure"):
        assert row[field] not in (None, "")
    assert row["lead_passenger_name"] == "Ada Lovelace" and row["party_size"] == 4 and row["earliest_acceptable_departure"] == "2026-11-18T08:00"


def test_a_booking_with_no_stored_suggestion_is_listed_without_a_made_up_one():
    c, *_ = make()
    q = c.get("/agent/queue").json()
    assert all(b["suggestion"] is None for b in q["bookings"]) and q["without_suggestion"] == 4


def test_each_row_gets_exactly_one_suggestion_with_one_of_the_three_statuses():
    c, *_ = make()
    sugs = fill(c)
    assert sugs[READY]["suggestion_status"] == "ready_to_confirm"
    assert sugs[SPLIT]["suggestion_status"] == "split_party_confirm"
    assert sugs[NONE_]["suggestion_status"] == "no_option_found"
    q = c.get("/agent/queue").json()
    assert q["without_suggestion"] == 0
    assert {b["suggestion"]["suggestion_status"] for b in q["bookings"]} <= {"ready_to_confirm", "split_party_confirm", "no_option_found"}


def test_suggestion_text_comes_from_the_model_not_from_the_page():
    fake = FakeClient('{"flights": ["L2"], "reason": "Afternoon departure suits the customer."}')
    c, *_ = make(S_MODEL, fake)
    sug = c.post(f"/agent/bookings/{READY}/suggestion", json={}).json()["suggestion"]
    assert sug["reason"] == "Afternoon departure suits the customer." and sug["picked_by"] == "model" and sug["model"] == "vendor/model:free"
    assert sug["flights"][0]["flight_no"] == "L2" and "vendor/model:free" in sug["source"]


def test_asking_again_reuses_the_stored_suggestion_and_does_not_call_the_model_again():
    fake = FakeClient('{"flights": ["L2"], "reason": "r"}')
    c, *_ = make(S_MODEL, fake)
    a = c.post(f"/agent/bookings/{READY}/suggestion", json={}).json()["suggestion"]
    b = c.post(f"/agent/bookings/{READY}/suggestion", json={}).json()["suggestion"]
    assert a["suggestion_id"] == b["suggestion_id"] and len(fake.calls) == 1
    c.post(f"/agent/bookings/{READY}/suggestion", json={"refresh": True})
    assert len(fake.calls) == 2


def test_rules_only_retry_labels_the_source_honestly():
    c, *_ = make(S_MODEL, FakeClient("not json"))
    bad = c.post(f"/agent/bookings/{READY}/suggestion", json={}).json()["suggestion"]
    assert bad["picked_by"] == "rules_fallback" and "could not be used" in bad["source"] and bad["model_error"]
    rules = c.post(f"/agent/bookings/{READY}/suggestion", json={"refresh": True, "use_model": False}).json()["suggestion"]
    assert rules["picked_by"] == "rules" and "not used" in rules["source"]


def test_suggestions_made_for_another_rule_date_are_stale_and_not_shown():
    c, *_ = make()
    fill(c)
    assert c.get("/agent/queue", params={"as_of": "2026-11-19"}).json()["without_suggestion"] == 4


# ---------------------------------------------------------------- the opened booking
def test_opened_booking_shows_flight_departure_seats_waiver_and_reason():
    c, *_ = make()
    sug = fill(c)[READY]
    f = sug["flights"][0]
    assert {"flight_no", "departure_datetime", "open_seats_total", "open_seats_adjacent_max"} <= set(f)
    assert f["open_seats_total"] >= 2 and f["flight_no"] in {"L1", "L2"}
    assert sug["waiver_eligible"] is True and "no fare difference" in sug["fare_text"] and sug["reason"]


def test_fare_text_follows_the_waiver_flag():
    c, *_ = make()
    sugs = fill(c)
    assert "Storm waiver applies" in sugs[READY]["fare_text"] and sugs[READY]["documentation_line"] == f"STORM WAIVER DEN NOV26 {READY}"
    nc = sugs[NONCOV]
    assert nc["waiver_eligible"] is False and "original Wanna Get Away rules" in nc["fare_text"] and nc["documentation_line"] is None
    assert "$" in nc["fare_text"]


def test_the_split_shows_three_together_including_the_lead_and_the_other_flight_for_the_fourth():
    c, *_ = make()
    sug = fill(c)[SPLIT]
    together, single = sug["flights"]
    assert together["role"] == "together_group" and together["seats_assigned"] == 3 and together["seats_together"]
    assert "including Ada Lovelace" in together["who"] and together["open_seats_adjacent_max"] >= 3
    assert single["role"] == "single_traveller" and single["seats_assigned"] == 1 and "fourth passenger" in single["who"]
    assert single["flight_no"] != together["flight_no"] and single["departure_datetime"]
    assert any("must agree" in w for w in sug["warnings"])


def test_a_split_never_puts_four_on_the_three_seat_flight_or_more_passengers_than_open_seats():
    c, *_ = make()
    sug = fill(c)[SPLIT]
    assert sum(f["seats_assigned"] for f in sug["flights"]) == 4
    assert all(f["seats_assigned"] <= f["open_seats_total"] for f in sug["flights"])
    assert all(f["flight_status"] != "cancelled" and f["departure_datetime"] >= "2026-11-18T08:00" for f in sug["flights"])


def test_no_option_found_still_opens_and_says_so_plainly():
    c, *_ = make()
    sug = fill(c)[NONE_]
    assert sug["suggestion_status"] == "no_option_found" and sug["flights"] == []
    assert sug["no_option"]["message"] == "No flight met the rules." and sug["no_option"]["why"] and sug["no_option"]["next_step"]
    assert open_(c, NONE_)["still_valid"] is True  # it opens: no error, nothing to re-check


def test_after_the_waiver_ends_a_booking_is_no_option_found_with_the_revenue_management_step():
    c, *_ = make()
    sug = c.post(f"/agent/bookings/{READY}/suggestion", json={"as_of": "2026-11-26"}).json()["suggestion"]
    assert sug["suggestion_status"] == "no_option_found" and "Revenue Management" in sug["no_option"]["next_step"]


# ---------------------------------------------------------------- the clock
def test_the_clock_starts_at_the_first_open_and_a_second_open_does_not_restart_it():
    c, *_ = make()
    fill(c)
    first = open_(c, READY)
    second = open_(c, READY)
    assert first["opened_at"] == second["opened_at"] and second["opened_seconds_ago"] >= first["opened_seconds_ago"]


def test_opening_a_booking_with_no_suggestion_yet_is_refused():
    c, *_ = make()
    assert c.post(f"/agent/bookings/{READY}/open", json={}).status_code == 409


def test_confirm_needs_the_booking_to_be_opened_first():
    c, *_ = make()
    sug = fill(c)[READY]
    r = confirm(c, READY, sug)
    assert r.status_code == 409 and "Open the booking first" in r.json()["detail"]["message"]


# ---------------------------------------------------------------- Confirm
def test_confirm_records_the_decision_and_the_booking_leaves_the_waiting_list():
    c, repo, _ = make()
    sug = fill(c)[READY]
    open_(c, READY)
    r = confirm(c, READY, sug)
    assert r.status_code == 200 and r.json()["confirmed"] and r.json()["seconds_open_to_confirm"] >= 0
    assert "does not book" in r.json()["message"]
    assert READY not in [b["booking_id"] for b in c.get("/agent/queue").json()["bookings"]]
    saved = repo.list_confirmations()[0]
    assert saved["booking_id"] == READY and saved["flights"] == [sug["flights"][0]["flight_no"]] and saved["agent_name"] == "Rosalind"


def test_a_booking_cannot_be_confirmed_twice():
    c, *_ = make()
    sug = fill(c)[READY]
    open_(c, READY)
    assert confirm(c, READY, sug).status_code == 200
    assert confirm(c, READY, sug).status_code == 409


def test_a_split_is_never_confirmed_without_both_acknowledgements():
    c, repo, _ = make()
    sug = fill(c)[SPLIT]
    open_(c, SPLIT)
    for kw in ({}, {"customer_agreed_to_split": True}, {"lone_traveller_is_adult": True}):
        r = confirm(c, SPLIT, sug, **kw)
        assert r.status_code == 422 and "both boxes" in r.json()["detail"]["message"]
    assert SPLIT in [b["booking_id"] for b in c.get("/agent/queue").json()["bookings"]] and repo.list_confirmations() == []


def test_the_family_of_four_split_is_confirmed_when_both_boxes_are_ticked_and_stays_listed_until_then():
    c, repo, _ = make()
    sug = fill(c)[SPLIT]
    assert SPLIT in [b["booking_id"] for b in c.get("/agent/queue").json()["bookings"]]  # a split is never confirmed automatically
    open_(c, SPLIT)
    r = confirm(c, SPLIT, sug, customer_agreed_to_split=True, lone_traveller_is_adult=True)
    assert r.status_code == 200 and r.json()["split"] is True and len(r.json()["flights"]) == 2
    assert SPLIT not in [b["booking_id"] for b in c.get("/agent/queue").json()["bookings"]]
    assert repo.list_confirmations()[0]["acknowledgements"] == {"customer_agreed_to_split": True, "lone_traveller_is_adult": True}


def test_no_option_found_cannot_be_confirmed_and_stays_in_the_list():
    c, *_ = make()
    sug = fill(c)[NONE_]
    open_(c, NONE_)
    r = confirm(c, NONE_, sug)
    assert r.status_code == 409 and "no suggested flight" in r.json()["detail"]["message"]
    assert NONE_ in [b["booking_id"] for b in c.get("/agent/queue").json()["bookings"]]


def test_a_suggestion_whose_seats_have_since_gone_is_refused_and_the_booking_stays_waiting():
    c, repo, _ = make()
    sug = fill(c)[READY]
    open_(c, READY)
    for f in repo.flights:
        f.open_seats_total, f.open_seats_adjacent_max = 0, 0  # someone else took every seat
    r = confirm(c, READY, sug)
    assert r.status_code == 409 and r.json()["detail"]["problems"] and "changed" in r.json()["detail"]["message"]
    assert READY in [b["booking_id"] for b in c.get("/agent/queue").json()["bookings"]]


def test_opening_after_the_seats_changed_says_the_suggestion_no_longer_stands():
    c, repo, _ = make()
    fill(c)
    for f in repo.flights:
        if f.flight_no in {"L1", "L2"}:
            f.flight_status = "cancelled"
    o = open_(c, READY)
    assert o["still_valid"] is False and any("no longer usable" in p for p in o["problems"])


def test_an_out_of_date_suggestion_id_cannot_be_confirmed():
    c, *_ = make()
    old = fill(c)[READY]
    c.post(f"/agent/bookings/{READY}/suggestion", json={"refresh": True})
    open_(c, READY)
    assert confirm(c, READY, old).status_code == 409


def test_timings_report_one_figure_per_itinerary_and_the_targets():
    c, *_ = make()
    sugs = fill(c)
    for i, kw in ((READY, {}), (SPLIT, {"customer_agreed_to_split": True, "lone_traveller_is_adult": True})):
        open_(c, i)
        assert confirm(c, i, sugs[i], **kw).status_code == 200
    t = c.get("/agent/timings").json()
    assert t["count"] == 2 and len(t["confirmations"]) == 2 and t["target"] == {"average_under_seconds": 420, "max_seconds": 540}
    assert t["max_seconds"] >= t["average_seconds"] >= 0 and {x["booking_id"] for x in t["confirmations"]} == {READY, SPLIT}


# ---------------------------------------------------------------- access
def test_agent_endpoints_need_the_api_key_when_one_is_set():
    s = Settings(_env_file=None, as_of_default=AS_OF, use_model=False, service_api_key="secret")
    c, *_ = make(s)
    assert c.get("/agent/queue").status_code == 401 and c.get("/agent/timings").status_code == 401
    assert c.post(f"/agent/bookings/{READY}/open", json={}).status_code == 401
    assert c.get("/agent/queue", headers={"X-API-Key": "secret"}).status_code == 200


# ---------------------------------------------------------------- the validator (the rules, restated)
def groups(*pairs):
    return [{"flight_no": f, "seats": n} for f, n in pairs]


def check(party, grp, flights=None):
    b = booking(party_size=party)
    return validate_pick(b, flights or three_together_flights() + [flight("F_T", "2026-11-21T13:25", 4, 4)], RULES, AS_OF, grp)


def test_validator_accepts_a_proper_split_and_a_proper_single():
    flights = three_together_flights()
    assert check(4, groups(("F_A", 3), ("F_B", 1)), flights) == []
    assert check(4, groups(("F_T", 4)), flights + [flight("F_T", "2026-11-21T13:25", 4, 4)]) == []


def test_validator_rejects_all_four_on_the_three_seat_flight():
    assert any("needs 4 together" in p for p in check(4, groups(("F_A", 4))))


def test_validator_rejects_more_passengers_than_open_seats_and_cancelled_flights():
    assert any("fewer than the party" in p for p in check(5, groups(("F_T", 5))))
    flights = three_together_flights() + [flight("X", "2026-11-18T09:00", 8, 3, status="cancelled")]
    assert any("no longer usable" in p for p in check(4, groups(("X", 3), ("F_B", 1)), flights))


def test_validator_rejects_a_flight_before_the_earliest_acceptable_departure():
    flights = [flight("EARLY", "2026-11-18T07:00", 8, 3), flight("OK", "2026-11-18T18:00", 8, 3)]
    assert any("no longer usable" in p for p in check(4, groups(("EARLY", 3), ("OK", 1)), flights))


def test_validator_rejects_a_split_when_a_four_together_flight_exists_or_flights_repeat():
    assert any("should not be split" in p for p in check(4, groups(("F_A", 3), ("F_B", 1))))  # F_T has 4 together
    assert any("two different flights" in p for p in check(4, groups(("F_A", 3), ("F_A", 1)), three_together_flights()))
    assert any("Only a party of 4" in p for p in check(3, groups(("F_A", 2), ("F_B", 1)), three_together_flights()))


def test_timings_can_be_limited_to_one_agent_so_test_clicks_do_not_mix_into_the_run():
    c, *_ = make()
    sugs = fill(c)
    open_(c, READY, agent="Tester")
    assert c.post(f"/agent/bookings/{READY}/confirm", json={"suggestion_id": sugs[READY]["suggestion_id"], "agent_name": "Tester"}).status_code == 200
    open_(c, SPLIT, agent="Rosalind")
    assert confirm(c, SPLIT, sugs[SPLIT], customer_agreed_to_split=True, lone_traveller_is_adult=True).status_code == 200
    assert c.get("/agent/timings").json()["count"] == 2
    only = c.get("/agent/timings", params={"agent": "rosalind"}).json()
    assert only["count"] == 1 and only["confirmations"][0]["booking_id"] == SPLIT


def test_same_flight_seats_apart_shows_as_split_party_confirm_on_one_flight_and_needs_both_ticks():
    s = Settings(_env_file=None, as_of_default=AS_OF, use_model=False, allow_same_flight_seats_apart=True)
    c, repo, _ = make(s)
    sug = fill(c)[SPLIT]
    assert sug["suggestion_status"] == "split_party_confirm" and sug["same_flight"] is True
    together, apart = sug["flights"]
    assert together["flight_no"] == apart["flight_no"] and together["seats_assigned"] == 3 and apart["seats_assigned"] == 1
    assert "including Ada Lovelace" in together["who"] and "seat apart" in apart["who"] and "same flight" in apart["who"]
    open_(c, SPLIT)
    assert confirm(c, SPLIT, sug).status_code == 422
    r = confirm(c, SPLIT, sug, customer_agreed_to_split=True, lone_traveller_is_adult=True)
    assert r.status_code == 200 and r.json()["flights"] == [together["flight_no"]] and r.json()["split"] is True


def test_with_the_flag_off_the_same_booking_is_split_across_two_flights():
    c, *_ = make()
    sug = fill(c)[SPLIT]
    assert sug["same_flight"] is False and sug["flights"][0]["flight_no"] != sug["flights"][1]["flight_no"]
