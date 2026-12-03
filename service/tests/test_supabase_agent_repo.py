"""The Supabase methods behind the agent page, run against a fake client that behaves like PostgREST."""
import pytest

from app.repo import ConfirmationExists, SupabaseRepo
from tests.test_data_layer import FakeQuery, FakeSupabase


class Q(FakeQuery):
    def upsert(self, row, on_conflict=None, ignore_duplicates=False, **_):
        key = on_conflict or "id"
        for existing in self.rows:
            if existing.get(key) == row.get(key):
                if not ignore_duplicates:
                    existing.update(row)
                return self._noop()
        self.rows.append(dict(row))
        return self._noop()

    def _noop(self):
        self.execute = lambda: type("R", (), {"data": [], "count": None})()
        return self

    def insert(self, row):
        unique = self.table == "rebooking_confirmations" and any(r["booking_id"] == row["booking_id"] for r in self.rows)
        if unique:
            raise Exception('{"code":"23505","message":"duplicate key value violates unique constraint"}')
        return super().insert(row)


class DB(FakeSupabase):
    def table(self, name):
        return Q(self.tables.setdefault(name, []), name)


def repo(**tables):
    return SupabaseRepo("", "", client=DB(tables))


def test_latest_suggestions_reads_the_view_one_row_per_booking():
    r = repo(latest_suggestions=[{"booking_id": "B1", "id": "s1"}, {"booking_id": "B2", "id": "s2"}])
    assert r.latest_suggestions() == {"B1": {"booking_id": "B1", "id": "s1"}, "B2": {"booking_id": "B2", "id": "s2"}}


def test_get_suggestion_by_id():
    r = repo(rebooking_suggestions=[{"id": "s1", "booking_id": "B1"}])
    assert r.get_suggestion("s1")["booking_id"] == "B1" and r.get_suggestion("nope") is None


def test_the_first_open_wins_and_a_second_open_does_not_move_the_clock():
    r = repo(booking_opens=[])
    first = r.record_open("B1", "Rosalind")
    second = r.record_open("B1", "Someone else")
    assert first["opened_at"] == second["opened_at"] and second["agent_name"] == "Rosalind"
    assert list(r.opens_map()) == ["B1"]


def test_a_confirmation_is_saved_listed_and_marks_the_booking_confirmed():
    r = repo(rebooking_confirmations=[])
    rec = {"booking_id": "B1", "suggestion_id": "s1", "agent_name": "R", "flights": ["WN1"], "split": False, "groups": [], "acknowledgements": {},
           "opened_at": "2026-11-17T10:00:00+00:00", "confirmed_at": "2026-11-17T10:03:00+00:00", "seconds_open_to_confirm": 180.0}
    r.save_confirmation(rec)
    assert r.confirmed_booking_ids() == {"B1"} and r.list_confirmations()[0]["seconds_open_to_confirm"] == 180.0


def test_a_second_confirmation_for_the_same_booking_is_refused_by_the_database_and_surfaced_cleanly():
    r = repo(rebooking_confirmations=[])
    rec = {"booking_id": "B1", "suggestion_id": "s1", "flights": [], "groups": [], "opened_at": "x", "confirmed_at": "y", "seconds_open_to_confirm": 1}
    r.save_confirmation(rec)
    with pytest.raises(ConfirmationExists):
        r.save_confirmation(rec)


def test_other_database_errors_are_not_swallowed():
    class Boom(DB):
        def table(self, name):
            q = super().table(name)
            q.insert = lambda row: (_ for _ in ()).throw(Exception("connection reset"))
            return q
    with pytest.raises(Exception, match="connection reset"):
        SupabaseRepo("", "", client=Boom({})).save_confirmation({"booking_id": "B1"})
