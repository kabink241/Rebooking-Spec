import asyncio
import subprocess
from pathlib import Path

import pytest

from app.config import REPO_ROOT, Settings
from app.picker import Picker
from app.repo import MemoryRepo
from app.service import RebookingService
from scripts import precompute_suggestions as pre
from scripts import scan_secrets as scan
from tests.helpers import AS_OF, RULES, booking, flight, three_together_flights
from tests.test_picker import FakeClient

S_MODEL = Settings(_env_file=None, as_of_default=AS_OF, use_model=True, openrouter_model="vendor/model:free")


def svc(fake):
    bookings = [booking(booking_id=f"B{i}", party_size=1, cancellation_time=f"2026-11-1{i}T08:00:00") for i in range(1, 6)]
    repo = MemoryRepo(bookings, [flight("F1", "2026-11-18T10:00", 3, 3), flight("F2", "2026-11-18T12:00", 3, 3)])
    return RebookingService(S_MODEL, repo, RULES, Picker(S_MODEL, fake)), repo


# ---------------------------------------------------------------- precompute
def test_precompute_stores_a_model_suggestion_for_every_waiting_booking_newest_first():
    fake = FakeClient('{"flights": ["F2"], "reason": "r"}')
    s, repo = svc(fake)
    log = []
    out = pre.run(s, repo, say=log.append, pause=0)
    assert out["counts"] == {"model": 5} and len(repo.latest_suggestions()) == 5
    assert [l.split()[1] for l in log[:5]] == ["B5:", "B4:", "B3:", "B2:", "B1:"]


def test_precompute_skips_bookings_that_already_have_a_suggestion_unless_refreshing():
    fake = FakeClient('{"flights": ["F2"], "reason": "r"}')
    s, repo = svc(fake)
    pre.run(s, repo, say=lambda *_: None, pause=0)
    n = len(fake.calls)
    pre.run(s, repo, say=lambda *_: None, pause=0)
    assert len(fake.calls) == n
    pre.run(s, repo, refresh=True, limit=2, say=lambda *_: None, pause=0)
    assert len(fake.calls) == n + 2


def test_precompute_stops_early_when_the_model_keeps_failing():
    s, repo = svc(FakeClient("not json"))
    out = pre.run(s, repo, stop_after=3, say=lambda *_: None, pause=0)
    assert out["stopped_early"] and sum(out["counts"].values()) == 3


def test_precompute_no_model_is_rules_only():
    fake = FakeClient('{"flights": ["F1"], "reason": "r"}')
    s, repo = svc(fake)
    out = pre.run(s, repo, use_model=False, say=lambda *_: None, pause=0)
    assert out["counts"] == {"rules": 5} and fake.calls == []


class LoopBoundClient:
    """Behaves like the real OpenRouter client: its connection pool belongs to the event loop it first ran on."""
    def __init__(self): self.loop = None; self.calls = 0

    async def complete(self, system, user):
        loop = asyncio.get_running_loop()
        self.loop = self.loop or loop
        if loop is not self.loop:
            raise RuntimeError("Event loop is closed")
        self.calls += 1
        return {"text": '{"flights": ["F2"], "reason": "r"}', "usage": {}}


def test_a_client_tied_to_one_event_loop_really_fails_when_each_booking_gets_a_new_loop():
    """The live failure: precompute made a new loop per booking, so every second booking fell back to the rules."""
    client = LoopBoundClient()
    s, repo = svc(client)
    picks = [asyncio.run(s.suggest(b, __import__("app.models", fromlist=["SuggestRequest"]).SuggestRequest(persist=False)))["picked_by"] for b in repo.bookings[:2]]
    assert picks == ["model", "rules_fallback"]


def test_precompute_uses_one_event_loop_so_no_booking_fails_with_event_loop_is_closed():
    client = LoopBoundClient()
    s, repo = svc(client)
    out = pre.run(s, repo, say=lambda *_: None, pause=0)
    assert out["counts"] == {"model": 5} and client.calls == 5


def test_precompute_pauses_between_model_calls_to_stay_under_the_free_tier_limit(monkeypatch):
    waits = []
    async def fake_sleep(seconds): waits.append(seconds)
    monkeypatch.setattr(pre.asyncio, "sleep", fake_sleep)
    s, repo = svc(FakeClient('{"flights": ["F2"], "reason": "r"}'))
    pre.run(s, repo, say=lambda *_: None, pause=4.0)
    assert waits == [4.0] * 4  # between five calls, not after the last


def test_rows_that_fell_back_are_tried_again_but_model_picks_are_not():
    s, repo = svc(FakeClient("not json"))
    pre.run(s, repo, stop_after=0, say=lambda *_: None, pause=0)
    assert {r["picked_by"] for r in repo.latest_suggestions().values()} == {"rules_fallback"}
    good = FakeClient('{"flights": ["F2"], "reason": "r"}')
    s2 = RebookingService(S_MODEL, repo, RULES, Picker(S_MODEL, good))
    out = pre.run(s2, repo, say=lambda *_: None, pause=0)
    assert out["counts"] == {"model": 5} and {r["picked_by"] for r in repo.latest_suggestions().values()} == {"model"}
    again = pre.run(s2, repo, say=lambda *_: None, pause=0)
    assert again["planned"] == 0 and len(good.calls) == 5


def test_needs_model_rules():
    assert pre.needs_model(None, True) and pre.needs_model(None, False)
    assert pre.needs_model({"picked_by": "rules_fallback"}, True)
    assert pre.needs_model({"picked_by": "rules", "model_reason": "x (model not used)"}, True)
    assert not pre.needs_model({"picked_by": "rules", "model_reason": "x (only one valid option, no model call)"}, True)
    assert not pre.needs_model({"picked_by": "model"}, True) and not pre.needs_model({"picked_by": "none"}, True)
    assert not pre.needs_model({"picked_by": "rules_fallback"}, False)


# ---------------------------------------------------------------- secret scan
def make_repo(tmp_path, files):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for name, content in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


def scan_dir(tmp_path):
    return scan.find_secrets(scan.candidate_files(tmp_path), tmp_path)


def test_the_scanner_finds_each_kind_of_key_and_never_returns_the_secret(tmp_path):
    or_key = "sk-or-v1-" + "a1" * 20
    jwt = "eyJ" + "h" * 20 + ".eyJ" + "p" * 20 + "." + "s" * 20
    make_repo(tmp_path, {"a.py": f'KEY = "{or_key}"\n', "b.md": f"token {jwt}\n", "c.txt": "OPENROUTER_API_KEY=" + "x9" * 12 + "\n",
                         "d.txt": "sb_secret_" + "q" * 20 + "\n"})
    hits = scan_dir(tmp_path)
    assert {h[0] for h in hits} == {"a.py", "b.md", "c.txt", "d.txt"}
    assert all(len(h) == 3 and or_key not in str(h) and jwt not in str(h) for h in hits)


def test_the_scanner_ignores_placeholders_empty_values_and_names_only(tmp_path):
    make_repo(tmp_path, {".env.example": "OPENROUTER_API_KEY=\nSUPABASE_SERVICE_ROLE_KEY=\nSUPABASE_URL=https://YOUR-PROJECT-REF.supabase.co\n",
                         "README.md": "Set OPENROUTER_API_KEY=<your key> and SUPABASE_SERVICE_ROLE_KEY=<key>.\nKeys start with sk-or-v1-...\n"})
    assert scan_dir(tmp_path) == []


def test_a_real_env_file_is_flagged_even_before_it_is_added(tmp_path):
    make_repo(tmp_path, {"service/.env": "OPENROUTER_API_KEY=short\n"})
    assert scan_dir(tmp_path) == [("service/.env", 0, "a real .env file is tracked or about to be committed")]


def test_a_gitignored_env_file_is_not_flagged(tmp_path):
    make_repo(tmp_path, {".gitignore": ".env\n", ".env": "OPENROUTER_API_KEY=" + "z8" * 12 + "\n"})
    assert scan_dir(tmp_path) == []


def test_this_repo_holds_no_keys():
    try:
        files = scan.candidate_files(REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("not a git checkout")
    assert scan.find_secrets(files, REPO_ROOT) == []
