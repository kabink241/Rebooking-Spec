import base64
import json

from app.config import Settings
from scripts.check_env import env_files_found, env_name_hints, env_override_hints, key_shape, supabase_key_kind


def jwt(role: str) -> str:
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{b({'alg': 'HS256'})}.{b({'iss': 'supabase', 'role': role})}.signature"


def test_key_kinds_are_read_from_the_role_claim_or_prefix():
    assert supabase_key_kind(jwt("service_role")) == "service_role"
    assert supabase_key_kind(jwt("anon")) == "anon"
    assert supabase_key_kind("sb_secret_abc") == "secret" and supabase_key_kind("sb_publishable_abc") == "publishable"
    assert supabase_key_kind("not-a-key") == "unknown" and supabase_key_kind("a.b.c") == "unknown"


def test_misnamed_variables_get_a_did_you_mean_hint_without_showing_values(tmp_path):
    env = tmp_path / ".env"
    env.write_text("SUPABASE_URL=https://x.supabase.co\nOPENROUTE_MODEL=vendor/m:free\n# comment\nexport SUPABAS_URL=1\nUNRELATED_THING=secret-value\n")
    hints = env_name_hints([env])
    joined = " ".join(hints)
    assert "OPENROUTE_MODEL" in joined and "did you mean OPENROUTER_MODEL" in joined
    assert "did you mean SUPABASE_URL" in joined and "UNRELATED_THING is not read by the service." in joined
    assert "secret-value" not in joined and "vendor/m:free" not in joined


def test_correct_names_produce_no_hints(tmp_path):
    env = tmp_path / ".env"
    env.write_text("SUPABASE_URL=a\nSUPABASE_SERVICE_ROLE_KEY=b\nOPENROUTER_API_KEY=c\nOPENROUTER_MODEL=d:free\n")
    assert env_name_hints([env]) == []


def test_supabase_key_is_accepted_under_either_name(monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("SUPABASE_KEY", "the-key")
    assert Settings(_env_file=None).supabase_service_role_key == "the-key"
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "the-other-key")
    assert Settings(_env_file=None).supabase_service_role_key == "the-other-key"
    assert Settings(_env_file=None, supabase_service_role_key="by-field-name").supabase_service_role_key == "by-field-name"


def test_env_files_found_reports_only_files_that_exist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert env_files_found(Settings()) == []
    (tmp_path / ".env").write_text("SUPABASE_URL=a\n")
    assert [p.name for p in env_files_found(Settings())] == [".env"]


def test_key_shape_flags_copy_paste_mistakes_without_showing_the_key():
    good = "sk-or-v1-" + "a" * 64
    assert key_shape(good) == "73 characters, starts with sk-or-"
    for bad, note in [(good + " ", "spaces"), ('"' + good + '"', "quote"), ("Bearer " + good, "Bearer"), ("abc123", "does not start with sk-or-")]:
        shape = key_shape(bad)
        assert note in shape and "aaaa" not in shape


def test_a_system_environment_variable_that_overrides_env_is_reported_by_name_only(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=from-file\nSUPABASE_URL=https://x.supabase.co\n")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-old-system-value")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")  # same value: not an override
    hints = env_override_hints([env])
    assert len(hints) == 1 and hints[0].startswith("OPENROUTER_API_KEY is also set")
    assert "old-system-value" not in hints[0] and "from-file" not in hints[0]
