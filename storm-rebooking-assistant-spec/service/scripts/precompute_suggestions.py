"""Get a model suggestion stored for every waiting booking, before the page is opened.

    python -m scripts.precompute_suggestions                 # every waiting booking that has no suggestion for the rule date
    python -m scripts.precompute_suggestions --limit 20      # the 20 newest
    python -m scripts.precompute_suggestions --refresh       # ask the model again, even where one is stored
    python -m scripts.precompute_suggestions --no-model      # rules only (fast, free)

One booking at a time, newest cancellation first, so free-tier rate limits are not hit in bursts. It stops early if the model
fails several times in a row, so a broken model id or a used-up daily limit does not burn through the queue.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter

from pydantic import ValidationError

from app.config import describe_settings_error, get_settings, resolve_as_of
from app.console import make_console_safe
from app.models import SuggestRequest


def run(service, repo, limit=None, refresh=False, use_model=True, stop_after=5, say=print) -> dict:
    as_of = resolve_as_of(None, service.settings)
    total = repo.count_bookings()
    bookings = []
    for off in range(0, total, 500):
        bookings += repo.list_bookings(500, off)
    done_ids = repo.confirmed_booking_ids()
    stored = repo.latest_suggestions()
    todo = [b for b in sorted(bookings, key=lambda b: (b.cancellation_time, b.booking_id), reverse=True) if b.booking_id not in done_ids]
    if not refresh:
        todo = [b for b in todo if str((stored.get(b.booking_id) or {}).get("as_of")) != as_of.isoformat()]
    if limit:
        todo = todo[:limit]
    counts, streak, stopped = Counter(), 0, False
    for i, b in enumerate(todo, start=1):
        out = asyncio.run(service.suggest(b, SuggestRequest(as_of=as_of, use_model=use_model, persist=True)))
        counts[out["picked_by"] if out["flights"] else "no_option"] += 1
        say(f"[{i}/{len(todo)}] {b.booking_id}: {out['picked_by'] if out['flights'] else 'no_option'}" + (f" ({out['model_error'][:80]})" if out.get("model_error") else ""))
        streak = streak + 1 if (use_model and out["picked_by"] == "rules_fallback") else 0
        if stop_after and streak >= stop_after:
            say(f"Stopped: the model failed {stop_after} times in a row. Check `python -m scripts.probe_model <booking_id>` and your daily limit.")
            stopped = True
            break
    say(f"done: {dict(counts)} of {len(todo)} planned; {total - len(done_ids) - len(todo)} already had a suggestion")
    return {"counts": dict(counts), "planned": len(todo), "stopped_early": stopped}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--no-model", action="store_true")
    ap.add_argument("--stop-after", type=int, default=5, help="stop after this many model failures in a row (0 = never)")
    args = ap.parse_args(argv)
    make_console_safe()
    try:
        s = get_settings()
    except ValidationError as exc:
        print(f"[FAIL] .env problem: {describe_settings_error(exc)}")
        return 2
    from app.picker import Picker
    from app.repo import build_repo
    from app.rules import RuleSet
    from app.service import RebookingService

    repo = build_repo(s)
    service = RebookingService(s, repo, RuleSet.load(s.rules_path), Picker(s))
    if not args.no_model and not service.picker.model_available:
        print("[FAIL] no model configured (OPENROUTER_API_KEY and OPENROUTER_MODEL). Use --no-model for rules only.")
        return 2
    result = run(service, repo, args.limit, args.refresh, not args.no_model, args.stop_after)
    return 1 if result["stopped_early"] else 0


if __name__ == "__main__":
    sys.exit(main())
