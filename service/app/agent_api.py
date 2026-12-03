"""Endpoints behind the agent page. The page reads and records everything through these; nothing is fixed text.

The assistant only suggests. Confirm records the agent's decision against the booking; the flight is booked in
Southwest's own systems.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Callable, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .agent_view import parse_ts, queue_row, suggestion_view, timings_summary, validate_pick
from .config import resolve_as_of
from .models import SuggestRequest
from .repo import ConfirmationExists


class OpenBody(BaseModel):
    agent_name: str = "agent"


class SuggestBody(BaseModel):
    refresh: bool = False  # false: reuse the stored suggestion for this rule date, true: ask again
    use_model: Optional[bool] = None  # false: rules only (used by "Use rules only" after a model timeout)
    as_of: Optional[date] = None


class ConfirmBody(BaseModel):
    suggestion_id: str
    agent_name: str = "agent"
    customer_agreed_to_split: bool = False
    lone_traveller_is_adult: bool = False


def _name(v: str) -> str:
    return (v or "").strip()[:60] or "agent"


def _problem(status: int, message: str, problems: Optional[list[str]] = None) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": message, "problems": problems or []})


def build_agent_router(svc: Callable, auth: Callable) -> APIRouter:
    router = APIRouter(prefix="/agent", tags=["agent page"], dependencies=[Depends(auth)])

    async def call(fn, *a):
        return await anyio.to_thread.run_sync(fn, *a)

    async def booking_or_404(s, booking_id: str):
        b = await call(s.repo.get_booking, booking_id)
        if b is None:
            raise HTTPException(status_code=404, detail=f"booking {booking_id} not found")
        return b

    async def all_bookings(s):
        total = await call(s.repo.count_bookings)
        out = []
        for off in range(0, total, 500):
            out += await call(s.repo.list_bookings, 500, off)
        return out

    @router.get("/queue")
    async def queue(as_of: Optional[date] = None, s=Depends(svc)):
        """Every booking still waiting, newest cancellation first, each with its stored suggestion (or none yet)."""
        day = resolve_as_of(as_of, s.settings)
        bookings, confirmed, latest, opens = (await all_bookings(s), await call(s.repo.confirmed_booking_ids),
                                              await call(s.repo.latest_suggestions), await call(s.repo.opens_map))
        waiting = [b for b in bookings if b.booking_id not in confirmed]
        waiting.sort(key=lambda b: (b.cancellation_time, b.booking_id), reverse=True)
        now = datetime.now(timezone.utc)
        rows = [queue_row(b, latest.get(b.booking_id), opens.get(b.booking_id), day, now) for b in waiting]
        return {
            "as_of": day.isoformat(),
            "rule_set": {"name": s.rules.name, "version": s.rules.version},
            "waiting": len(rows),
            "confirmed": len(confirmed),
            "without_suggestion": sum(1 for r in rows if r["suggestion"] is None),
            "bookings": rows,
        }

    @router.post("/bookings/{booking_id}/suggestion")
    async def suggestion(booking_id: str, body: SuggestBody, s=Depends(svc)):
        """Get (or refresh) the suggestion for one booking. This is where the model is called."""
        b = await booking_or_404(s, booking_id)
        if booking_id in await call(s.repo.confirmed_booking_ids):
            raise _problem(409, f"{booking_id} has already been confirmed.")
        day = resolve_as_of(body.as_of, s.settings)
        existing = await call(s.repo.latest_suggestion, booking_id)
        if not body.refresh and existing and str(existing.get("as_of")) == day.isoformat():
            return {"booking_id": booking_id, "suggestion": suggestion_view(b, existing)}
        out = await s.suggest(b, SuggestRequest(as_of=day, use_model=body.use_model, persist=True))
        row = await call(s.repo.get_suggestion, out["suggestion_id"])
        return {"booking_id": booking_id, "suggestion": suggestion_view(b, row)}

    @router.post("/bookings/{booking_id}/open")
    async def open_booking(booking_id: str, body: OpenBody, s=Depends(svc)):
        """The agent opened the booking. The open-to-confirm clock starts at the first open and never restarts."""
        b = await booking_or_404(s, booking_id)
        if booking_id in await call(s.repo.confirmed_booking_ids):
            raise _problem(409, f"{booking_id} has already been confirmed.")
        day = resolve_as_of(None, s.settings)
        row = await call(s.repo.latest_suggestion, booking_id)
        if row is None or str(row.get("as_of")) != day.isoformat():
            raise _problem(409, "This booking has no suggestion yet. Wait for it to load, then open it.")
        problems: list[str] = []
        pick = row.get("pick")
        if row["status"] == "SUGGESTED" and pick and pick.get("groups"):
            flights = await call(s.repo.flights_for_route, b.origin_airport, b.destination_airport)
            problems = validate_pick(b, flights, s.rules, day, pick["groups"], s.settings.allow_same_flight_seats_apart)
        opened = await call(s.repo.record_open, booking_id, _name(body.agent_name))
        ago = max(0.0, (datetime.now(timezone.utc) - parse_ts(opened["opened_at"])).total_seconds())
        return {"booking_id": booking_id, "opened_at": str(opened["opened_at"]), "opened_seconds_ago": ago,
                "still_valid": not problems, "problems": problems}

    @router.post("/bookings/{booking_id}/confirm")
    async def confirm(booking_id: str, body: ConfirmBody, s=Depends(svc)):
        """Record the agent's decision. Re-checks seats now, and a split also needs both acknowledgements."""
        b = await booking_or_404(s, booking_id)
        if booking_id in await call(s.repo.confirmed_booking_ids):
            raise _problem(409, f"{booking_id} has already been confirmed.")
        opened = (await call(s.repo.opens_map)).get(booking_id)
        if opened is None:
            raise _problem(409, "Open the booking first: the clock and the review start when it is opened.")
        row = await call(s.repo.get_suggestion, body.suggestion_id)
        latest = await call(s.repo.latest_suggestion, booking_id)
        if row is None or row["booking_id"] != booking_id or latest is None or latest["id"] != row["id"]:
            raise _problem(409, "That suggestion is out of date. Reload the booking to see the current one.")
        pick = row.get("pick")
        if row["status"] != "SUGGESTED" or not (pick and pick.get("flights")):
            raise _problem(409, "There is no suggested flight to confirm for this booking.")
        flights = await call(s.repo.flights_for_route, b.origin_airport, b.destination_airport)
        problems = validate_pick(b, flights, s.rules, resolve_as_of(None, s.settings), pick["groups"], s.settings.allow_same_flight_seats_apart)
        if problems:
            raise _problem(409, "The seats or flights changed since this suggestion was made. Get a new suggestion.", problems)
        split = bool(pick.get("split"))
        if split and not (body.customer_agreed_to_split and body.lone_traveller_is_adult):
            raise _problem(422, "A split needs both boxes ticked: the customer agreed to the split, and whoever flies alone is an adult.")
        confirmed_at = datetime.now(timezone.utc)
        seconds = round(max(0.0, (confirmed_at - parse_ts(opened["opened_at"])).total_seconds()), 1)
        record = {
            "booking_id": booking_id, "suggestion_id": row["id"], "agent_name": _name(body.agent_name),
            "flights": pick["flights"], "split": split, "groups": pick["groups"],
            "acknowledgements": {"customer_agreed_to_split": body.customer_agreed_to_split, "lone_traveller_is_adult": body.lone_traveller_is_adult} if split else {},
            "opened_at": str(opened["opened_at"]), "confirmed_at": confirmed_at.isoformat(), "seconds_open_to_confirm": seconds,
        }
        try:
            await call(s.repo.save_confirmation, record)
        except ConfirmationExists:
            raise _problem(409, f"{booking_id} has already been confirmed.")
        return {"confirmed": True, "booking_id": booking_id, "flights": pick["flights"], "split": split,
                "seconds_open_to_confirm": seconds,
                "message": "This assistant does not book: make the booking in Southwest's own systems."}

    @router.get("/timings")
    async def timings(agent: Optional[str] = None, s=Depends(svc)):
        """One figure per confirmed itinerary, measured from the first open to Confirm. Nothing is averaged by hand.
        `?agent=Rosalind` keeps only that agent's confirmations, so test clicks do not mix into an acceptance run."""
        rows = await call(s.repo.list_confirmations)
        if agent:
            rows = [r for r in rows if (r.get("agent_name") or "").lower() == agent.strip().lower()]
        return timings_summary(rows)

    return router
