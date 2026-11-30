"""Check keys and tables before you start the service. Prints whether each key is set, never its value.

    python -m scripts.check_env
    python -m scripts.check_env --list-free-models     # asks OpenRouter which ':free' models exist right now
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import difflib
import json
import os
import re
import sys
from pathlib import Path

from pydantic import ValidationError

from app.console import make_console_safe
from app.config import describe_settings_error, get_settings


EXPECTED_NAMES = {
    "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_KEY", "DATA_BACKEND", "BOOKINGS_CSV", "FLIGHTS_CSV",
    "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_BASE_URL", "OPENROUTER_REFERER", "OPENROUTER_TITLE",
    "USE_MODEL", "MODEL_TIMEOUT_S", "MODEL_MAX_TOKENS", "OPENROUTER_JSON_MODE", "AS_OF_DEFAULT", "SERVICE_API_KEY", "RULES_PATH", "MAX_CANDIDATES", "BATCH_CONCURRENCY",
}


def env_files_found(s) -> list[Path]:
    files = s.model_config.get("env_file") or ()
    files = (files,) if isinstance(files, (str, Path)) else files
    return [Path(f).resolve() for f in files if Path(f).is_file()]


def env_name_hints(paths) -> list[str]:
    """Names in .env the service does not read, with the closest name it does read. Names only, never values."""
    hints = []
    for path in paths:
        for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", raw)
            if not m or m.group(1).upper() in EXPECTED_NAMES:
                continue
            close = difflib.get_close_matches(m.group(1).upper(), sorted(EXPECTED_NAMES), n=1, cutoff=0.8)
            hints.append(f"{m.group(1)} is not read by the service" + (f"; did you mean {close[0]}?" if close else "."))
    return hints


def key_shape(key: str) -> str:
    """Describe an OpenRouter key without showing any of it: length and common copy-paste mistakes."""
    notes = []
    if key != key.strip():
        notes.append("has spaces or a line break at the start or end")
    if key[:1] in "\"'" or key[-1:] in "\"'":
        notes.append("has quote characters in the value")
    if key.lower().startswith("bearer "):
        notes.append("starts with 'Bearer ' (remove that)")
    if not key.strip().strip("\"'").startswith("sk-or-"):
        notes.append("does not start with sk-or- (OpenRouter keys do)")
    return f"{len(key)} characters" + (": " + "; ".join(notes) if notes else ", starts with sk-or-")


def env_override_hints(paths) -> list[str]:
    """Variables set in the system environment with a different value than .env. The system value wins. Names only."""
    from dotenv import dotenv_values

    hints = []
    for path in paths:
        for name, value in dotenv_values(path, encoding="utf-8-sig").items():
            for env_name in (n for n in os.environ if n.upper() == name.upper()):
                if os.environ[env_name] != (value or ""):
                    hints.append(f"{name} is also set in your system environment with a different value, and the system value wins over .env")
    return hints


def supabase_key_kind(key: str) -> str:
    """service_role | anon | secret | publishable | unknown. Reads the key's role claim only; never prints the key."""
    if key.startswith("sb_secret_"):
        return "secret"
    if key.startswith("sb_publishable_"):
        return "publishable"
    parts = key.split(".")
    if len(parts) == 3:
        try:
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
            return str(payload.get("role", "unknown"))
        except Exception:
            return "unknown"
    return "unknown"


def list_free_models(s) -> int:
    import httpx

    r = httpx.get(s.openrouter_base_url.rstrip("/") + "/models", timeout=30)
    r.raise_for_status()
    ids = sorted(m["id"] for m in r.json().get("data", []) if m.get("id", "").endswith(":free"))
    print(f"{len(ids)} free models listed by OpenRouter right now:")
    for i in ids:
        print("  ", i)
    print("Set OPENROUTER_MODEL in .env to one of these (free model ids change, so re-check if calls start failing).")
    return 0


def ping_model(s, http=None) -> tuple[bool, str]:
    """One tiny completion with the configured key and model. Returns (ok, message); never includes the key."""
    from app.picker import OpenRouterClient

    try:
        out = asyncio.run(OpenRouterClient(s, http=http).complete("Reply with exactly: OK", "ping"))
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:300]
    text = " ".join(out["text"].split())[:60]
    return True, f"{s.openrouter_model} replied {text!r}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list-free-models", action="store_true")
    ap.add_argument("--ping-model", action="store_true", help="make one tiny call to the configured free model")
    args = ap.parse_args(argv)
    make_console_safe()
    try:
        s = get_settings()
    except ValidationError as exc:  # e.g. a model id that does not end in :free
        print(f"[BAD] .env problem: {describe_settings_error(exc)}")
        return 1
    if args.list_free_models:
        return list_free_models(s)

    ok = True
    found = env_files_found(s)
    print("reading .env from:", ", ".join(str(p) for p in found) if found else "no .env file found (using environment variables only)")
    for h in env_name_hints(found) + env_override_hints(found):
        print(f"[HINT] {h}")

    def line(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"[{'ok' if good else 'MISSING'}] {name} {detail}")

    line("rules file", os.path.exists(s.rules_path), s.rules_path)
    line("OPENROUTER_API_KEY", bool(s.openrouter_api_key), f"({key_shape(s.openrouter_api_key)})" if s.openrouter_api_key else "")
    line("OPENROUTER_MODEL", bool(s.openrouter_model), f"({s.openrouter_model or 'unset'}; must end in :free)")
    if s.data_backend == "supabase":
        line("SUPABASE_URL", s.supabase_url.startswith("https://"))
        line("SUPABASE_SERVICE_ROLE_KEY", bool(s.supabase_service_role_key))
        if s.supabase_service_role_key:
            kind = supabase_key_kind(s.supabase_service_role_key)
            if kind in ("anon", "publishable"):
                line("Supabase key role", False, f"- this is the {kind} key. Row level security blocks it from these tables. "
                                                 "Use the service_role (secret) key: Project Settings, API.")
            elif kind == "unknown":
                line("Supabase key role", True, "- could not tell which kind of key this is; the table checks below will show if it works")
            else:
                line("Supabase key role", True, f"({kind})")
        key_ok = bool(s.supabase_service_role_key) and supabase_key_kind(s.supabase_service_role_key) not in ("anon", "publishable")
        if s.supabase_url and key_ok:
            from supabase import create_client

            sb = create_client(s.supabase_url, s.supabase_service_role_key)
            for t in ("cancelled_bookings", "open_seats", "rebooking_suggestions", "ingest_rejects", "booking_opens", "rebooking_confirmations"):
                try:
                    n = sb.table(t).select("*", count="exact").limit(1).execute().count
                    line(f"table {t}", True, f"({n} rows)")
                except Exception as exc:  # table missing, or the key is wrong
                    line(f"table {t}", False, str(exc)[:120] + ("  (run supabase/agent_page.sql)" if t in ("booking_opens", "rebooking_confirmations") else ""))
    else:
        line("bookings csv", os.path.exists(s.bookings_csv), s.bookings_csv)
        line("flights csv", os.path.exists(s.flights_csv), s.flights_csv)
    if args.ping_model:
        if s.openrouter_api_key and s.openrouter_model:
            good, msg = ping_model(s)
            line("model ping", good, msg)
            if not good and "401" in msg:
                print("       OpenRouter does not recognise this key. Create a new one at openrouter.ai/keys, paste it whole into .env "
                      "with no quotes or spaces, and check no old OPENROUTER_API_KEY is set in your system environment (see any [HINT] above).")
            if not good and "404" in msg:
                print("       A 404 about a data policy usually means free endpoints are switched off in your OpenRouter privacy settings.")
        else:
            line("model ping", False, "(needs OPENROUTER_API_KEY and OPENROUTER_MODEL)")
    print(f"[{'ok' if s.service_api_key else 'note'}] SERVICE_API_KEY "
          f"{'is set: callers must send X-API-Key' if s.service_api_key else 'is empty: the API has no auth. Fine locally, set one before deploying.'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
