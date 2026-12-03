"""Show exactly what a free model says to the real prompt for one booking. Nothing is stored.

    python -m scripts.probe_model BKG-10023
    python -m scripts.probe_model BKG-10023 --model vendor/some-model:free     # try a model without editing .env

It builds the same prompt the service sends, prints the raw reply, and says whether the service would accept it.
Passenger names are never in the prompt, and no key is printed.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from pydantic import ValidationError

from app.candidates import build_candidates
from app.console import make_console_safe
from app.config import describe_settings_error, get_settings, resolve_as_of
from app.picker import SYSTEM_PROMPT, OpenRouterClient, build_user_message, describe_bad_reply, parse_model_json


def verdict(text: str, candidates) -> str:
    by_key = {c.key: c for c in candidates}
    try:
        data = parse_model_json(text)
    except ValueError:
        return "REJECTED: " + describe_bad_reply({"text": text})
    flights = data.get("flights")
    flights = [flights] if isinstance(flights, str) else flights
    if not isinstance(flights, list) or not all(isinstance(x, str) for x in flights):
        return f"REJECTED: 'flights' must be a list of flight numbers, got {flights!r}"
    flights = [x.strip().upper() for x in flights]
    chosen = by_key.get("+".join(flights)) or (by_key.get("+".join(reversed(flights))) if len(flights) == 2 else None)
    if chosen is None:
        return f"REJECTED: flights {flights} are not one of the offered candidates"
    return f"ACCEPTED: {chosen.key}. reason: {' '.join(str(data.get('reason', '')).split())[:200]}"


def probe(booking, flights, rules, settings, client) -> list[str]:
    res = build_candidates(booking, flights, rules, resolve_as_of(None, settings), settings)
    if not res.candidates:
        return [f"No candidates for {booking.booking_id}: {res.status} {res.status_reason}"]
    out = asyncio.run(client.complete(SYSTEM_PROMPT, build_user_message(booking, res)))
    lines = [
        f"model          {settings.openrouter_model}",
        f"offered        {[c.key for c in res.candidates]}",
        f"finish_reason  {out.get('finish_reason')}   reasoning chars: {out.get('reasoning_chars', 0)}   usage: {out.get('usage')}",
        "--- raw reply (first 1500 characters) ---",
        (out["text"] or "<empty>")[:1500],
        "--- verdict ---",
        verdict(out["text"], res.candidates),
    ]
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("booking_id")
    ap.add_argument("--model", help="a model id ending in :free, instead of OPENROUTER_MODEL")
    args = ap.parse_args(argv)
    make_console_safe()
    try:
        s = get_settings()
        if args.model:
            if not args.model.endswith(":free"):
                print("[FAIL] --model must be a free model (id ending in ':free')")
                return 2
            s = s.model_copy(update={"openrouter_model": args.model})
    except ValidationError as exc:
        print(f"[FAIL] .env problem: {describe_settings_error(exc)}")
        return 2
    if not (s.openrouter_api_key and s.openrouter_model):
        print("[FAIL] needs OPENROUTER_API_KEY and OPENROUTER_MODEL (or --model)")
        return 2

    from app.repo import build_repo
    from app.rules import RuleSet

    repo = build_repo(s)
    booking = repo.get_booking(args.booking_id)
    if booking is None:
        print(f"[FAIL] {args.booking_id} not found in the {repo.name} backend")
        return 1
    flights = repo.flights_for_route(booking.origin_airport, booking.destination_airport)
    try:
        for line in probe(booking, flights, RuleSet.load(s.rules_path), s, OpenRouterClient(s)):
            print(line)
    except Exception as exc:
        print(f"[FAIL] the model call itself failed: {type(exc).__name__}: {exc}"[:400])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
