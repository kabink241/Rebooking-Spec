"""What the agent page shows. Pure functions: stored suggestions in, page data out. No fixed suggestion text lives here.

Page statuses (from the acceptance criteria):
  ready_to_confirm     one suggested rebooking for the whole party
  split_party_confirm  a party of 4 split 3 together + 1 on another flight
  no_option_found      no flight met the rules (or the request must go to Revenue Management)
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from .candidates import SPLIT_PARTY_SIZE
from .models import Booking, Flight
from .rules import RuleSet

TARGET_AVERAGE_SECONDS = 7 * 60  # accepted at: average under 7 minutes
TARGET_MAX_SECONDS = 9 * 60  # and no single itinerary over 9 minutes

NO_OPTION_STEP = {
    "NO_OPTION": "Ask a lead. Later dates or other routing are outside this assistant.",
    "ROUTE_TO_REVENUE_MANAGEMENT": "Send this request to Revenue Management for manual review.",
    "BLOCKED": "The waiver status is missing. Fix the booking data before quoting.",
}


def parse_ts(v) -> datetime:
    if isinstance(v, datetime):
        d = v
    else:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def agent_status(service_status: str, split: bool, has_flights: bool) -> str:
    if service_status == "SUGGESTED" and has_flights:
        return "split_party_confirm" if split else "ready_to_confirm"
    return "no_option_found"


def fare_text(booking: Booking, groups: list[dict]) -> str:
    if booking.waiver_eligible is None:
        return "Waiver status is missing, so no fare outcome can be stated."
    if booking.waiver_eligible:
        return "Storm waiver applies: no fare difference, no change fee, and the fare carries over."
    text = f"Not covered by the waiver: the original {booking.fare_class} rules apply."
    if groups:
        diff = sum(g["fare_outcome"]["difference_usd"] for g in groups)
        text += f" Fare difference to collect if the open fare is higher: ${diff:.2f}."
    return text


def _who(booking: Booking, group: dict, index: int, split: bool, same_flight: bool = False) -> str:
    if split and index == 0:
        lead = booking.lead_passenger_name.strip() or "the lead passenger"
        return f"{group['seats']} passengers seated together, including {lead}"
    if split:
        if same_flight and group["seats"] == 1:
            return "the fourth passenger, in a seat apart from the other three on this same flight"
        return "the fourth passenger" if group["seats"] == 1 else f"{group['seats']} passengers"
    n = group["seats"]
    return f"All {n} passengers" + (" seated together" if group["seats_adjacent"] or n == 1 else ", seats not all together")


def suggestion_view(booking: Booking, row: dict) -> dict:
    pick = row.get("pick") or None
    has_flights = bool(pick and pick.get("flights"))
    split = bool(pick and pick.get("split"))
    same_flight = bool(pick and pick.get("same_flight"))
    status = agent_status(row["status"], split, has_flights)
    groups = (pick or {}).get("groups", [])
    flights = [
        {
            "flight_no": g["flight_no"],
            "departure_datetime": g["departure"],
            "arrival_datetime": g["arrival"],
            "open_seats_total": g["open_seats_total"],
            "open_seats_adjacent_max": g["open_seats_adjacent_max"],
            "seats_assigned": g["seats"],
            "seats_together": bool(g["seats_adjacent"]) or g["seats"] == 1,
            "role": ("together_group" if i == 0 else "single_traveller") if split else "whole_party",
            "who": _who(booking, g, i, split, same_flight),
            "flight_status": g["flight_status"],
        }
        for i, g in enumerate(groups)
    ]
    picked_by = row.get("picked_by")
    if picked_by == "model":
        source = f"Chosen by the model {row.get('model')}."
    elif picked_by == "rules_fallback":
        source = "Chosen by the rules ranking: the model's answer could not be used."
    else:
        source = "Chosen by the rules ranking (the model was not used)."
    no_option = status == "no_option_found"
    return {
        "suggestion_id": row["id"],
        "suggestion_status": status,
        "reason": (row.get("status_reason") if no_option else (pick or {}).get("reason")) or "",
        "picked_by": picked_by,
        "model": row.get("model"),
        "source": source if not no_option else "",
        "model_error": (row.get("model_error") or "")[:200] if picked_by == "rules_fallback" else "",
        "flights": flights,
        "same_flight": same_flight,
        "waiver_eligible": booking.waiver_eligible,
        "fare_text": fare_text(booking, groups),
        "documentation_line": groups[0].get("documentation_line") if groups else None,
        "warnings": list(row.get("warnings") or []),
        "no_option": {
            "message": "No flight met the rules.",
            "why": row.get("status_reason") or "",
            "next_step": NO_OPTION_STEP.get(row["status"], NO_OPTION_STEP["NO_OPTION"]),
        } if no_option else None,
        "created_at": str(row.get("created_at") or ""),
    }


def queue_row(booking: Booking, row: Optional[dict], open_row: Optional[dict], as_of: date, now: Optional[datetime] = None) -> dict:
    fresh = row is not None and str(row.get("as_of")) == as_of.isoformat()  # a suggestion made for another rule date is stale
    now = now or datetime.now(timezone.utc)
    opened_ago = None
    if open_row:
        opened_ago = max(0.0, (now - parse_ts(open_row["opened_at"])).total_seconds())
    return {
        "booking_id": booking.booking_id,
        "lead_passenger_name": booking.lead_passenger_name,
        "party_size": booking.party_size,
        "origin_airport": booking.origin_airport,
        "destination_airport": booking.destination_airport,
        "cancellation_time": booking.cancellation_time.isoformat(timespec="minutes"),
        "earliest_acceptable_departure": booking.earliest_acceptable_departure.isoformat(timespec="minutes"),
        "waiver_eligible": booking.waiver_eligible,
        "agent_note": booking.agent_note,
        "opened_seconds_ago": opened_ago,
        "suggestion": suggestion_view(booking, row) if fresh else None,
    }


def validate_pick(booking: Booking, flights: list[Flight], rules: RuleSet, as_of: date, groups: list[dict], allow_same_flight: bool = False) -> list[str]:
    """Re-check a suggestion against the seat data as it is now. Returns problems; an empty list means it still stands.

    Rules: not cancelled, at or after earliest_acceptable_departure, original airport pair, inside the waiver window when
    covered; open seats cover the passengers on each flight; a party of 4 is on one flight only with 4 seats together,
    otherwise split 3 together + 1 on a different flight, and only when no flight has 4 together.
    """
    gate = rules.gate(booking, as_of)
    if gate.status != "OK":
        return [gate.reason]
    eligible, _ = rules.filter_flights(booking, flights)
    by_no = {f.flight_no: f for f in eligible}
    problems = []
    for g in groups:
        if g["flight_no"] not in by_no:
            problems.append(f"{g['flight_no']} is no longer usable: it is cancelled, full, too early, outside the waiver window, or gone.")
    if problems:
        return problems
    n = booking.party_size
    if len(groups) == 1:
        f = by_no[groups[0]["flight_no"]]
        if f.open_seats_total < n:
            problems.append(f"{f.flight_no} has {f.open_seats_total} open seats now, fewer than the party of {n}.")
        if n == SPLIT_PARTY_SIZE and f.open_seats_adjacent_max < SPLIT_PARTY_SIZE:
            problems.append(f"{f.flight_no} has only {f.open_seats_adjacent_max} seats together now; a party of 4 needs 4 together or the 3 + 1 split.")
    elif len(groups) == 2:
        a, b = (by_no[g["flight_no"]] for g in groups)
        if n != SPLIT_PARTY_SIZE or [g["seats"] for g in groups] != [3, 1]:
            problems.append("Only a party of 4 is split, as 3 together + 1.")
        if a.flight_no == b.flight_no:
            if not allow_same_flight:
                problems.append("The split must use two different flights.")
            elif a.open_seats_total < SPLIT_PARTY_SIZE:
                problems.append(f"{a.flight_no} has only {a.open_seats_total} open seats now, fewer than the party of 4.")
        if a.open_seats_adjacent_max < 3:
            problems.append(f"{a.flight_no} has only {a.open_seats_adjacent_max} seats together now; the group of 3 needs 3 together.")
        if b.open_seats_total < 1:
            problems.append(f"{b.flight_no} has no open seat for the fourth passenger.")
        if any(f.open_seats_adjacent_max >= SPLIT_PARTY_SIZE for f in eligible):
            problems.append("A flight with all 4 seats together is available now, so the party should not be split.")
    else:
        problems.append("A suggestion uses one flight or a 3 + 1 split of two flights.")
    return problems


def timings_summary(confirmations: list[dict]) -> dict:
    rows = [
        {
            "booking_id": c["booking_id"], "agent_name": c.get("agent_name"), "flights": c["flights"], "split": bool(c.get("split")),
            "opened_at": str(c["opened_at"]), "confirmed_at": str(c["confirmed_at"]),
            "seconds_open_to_confirm": float(c["seconds_open_to_confirm"]),
        }
        for c in confirmations
    ]
    secs = [r["seconds_open_to_confirm"] for r in rows]
    return {
        "count": len(rows),
        "average_seconds": round(sum(secs) / len(secs), 1) if secs else None,
        "max_seconds": max(secs) if secs else None,
        "target": {"average_under_seconds": TARGET_AVERAGE_SECONDS, "max_seconds": TARGET_MAX_SECONDS},
        "confirmations": rows,
    }
