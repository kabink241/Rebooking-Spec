"""Settings. Every key is read from the environment or a .env file; nothing is hard-coded."""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parent


class Settings(BaseSettings):
    # .env is looked up in the working directory, then one level up (the repo root).
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore", populate_by_name=True)

    data_backend: str = "supabase"  # "supabase" | "csv" (csv is for local runs and tests)
    bookings_csv: str = "data/cancelled_bookings_denver_storm.csv"
    flights_csv: str = "data/flight_seat_availability.csv"
    rules_path: str = str(REPO_ROOT / "rules" / "storm-waiver-den-nov26.yaml")

    # Date used to evaluate the waiver rules. None means today.
    as_of_default: Optional[date] = None

    supabase_url: str = ""
    # SUPABASE_KEY is accepted as a second name, but the value must still be the service_role (secret) key.
    supabase_service_role_key: str = Field(default="", validation_alias=AliasChoices("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_KEY"))

    # OpenRouter. The model id must end in ":free" so this service can never spend money.
    openrouter_api_key: str = ""
    openrouter_model: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_referer: str = ""  # optional, shown on OpenRouter's usage page
    openrouter_title: str = "Storm Rebooking Service"
    model_timeout_s: float = 45.0
    model_max_tokens: int = 4000  # reasoning models spend output tokens thinking before they answer (6,000+ characters seen)
    openrouter_json_mode: bool = False  # ask the provider for JSON; some free providers reject the option
    use_model: bool = True

    service_api_key: str = ""

    # SPEC 11.3 option 1: a party of 4 with three seats together and a fourth seat elsewhere on the SAME flight. Off by default
    # (OQ-05): the acceptance criteria say all four on the three-seat flight fails, so Nadia Ferris decides before it is turned on.
    allow_same_flight_seats_apart: bool = False
    max_candidates: int = 5
    batch_concurrency: int = 2  # free models are rate limited

    @field_validator("openrouter_model")
    @classmethod
    def _free_models_only(cls, v: str) -> str:
        v = v.strip()
        if v and not v.endswith(":free"):
            raise ValueError(f"OPENROUTER_MODEL must be a free model (id ending in ':free'), got {v!r}")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()


def describe_settings_error(exc) -> str:
    """One line per bad setting, from the error's location and message only (never the value that was typed)."""
    parts = []
    for e in exc.errors():
        name = ".".join(str(x) for x in e["loc"]).upper()
        parts.append(f"{name}: {e['msg'].replace('Value error, ', '')}")
    return "; ".join(parts)


def resolve_as_of(requested: Optional[date], settings: Settings) -> date:
    return requested or settings.as_of_default or date.today()
