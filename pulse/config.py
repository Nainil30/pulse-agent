"""Central settings, read once from environment variables (or a .env file).

Everything has a safe default so the project runs with zero configuration:
the default LLM provider is the offline `demo` model, which needs no API key.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional: load .env if python-dotenv is installed
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent.parent


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    # --- LLM ---------------------------------------------------------------
    # demo   -> offline, deterministic, free (no key)       [default]
    # groq   -> free tier, needs GROQ_API_KEY
    # gemini -> free tier, needs GOOGLE_API_KEY
    # ollama -> local model, needs Ollama running
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "demo").lower())
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", ""))

    # --- Storage -----------------------------------------------------------
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("PULSE_DATA_DIR", ROOT / "data")))

    # --- Governance --------------------------------------------------------
    policy_file: Path = field(default_factory=lambda: Path(os.getenv("PULSE_POLICY_FILE", ROOT / "policies" / "org_policy.yaml")))
    model_calls_per_run: int = field(default_factory=lambda: _int("MODEL_CALLS_PER_RUN", 8))
    model_calls_per_hour: int = field(default_factory=lambda: _int("MODEL_CALLS_PER_HOUR", 300))
    max_run_attempts: int = field(default_factory=lambda: _int("MAX_RUN_ATTEMPTS", 3))

    # --- Runtime -----------------------------------------------------------
    workers: int = field(default_factory=lambda: _int("PULSE_WORKERS", 2))
    scheduler_tick_seconds: int = field(default_factory=lambda: _int("SCHEDULER_TICK_SECONDS", 5))
    enable_scheduler: bool = field(default_factory=lambda: os.getenv("ENABLE_SCHEDULER", "true").lower() == "true")
    default_user: str = field(default_factory=lambda: os.getenv("PULSE_USER", "nainil"))

    @property
    def app_db(self) -> Path:
        return self.data_dir / "pulse.db"

    @property
    def checkpoint_db(self) -> Path:
        return self.data_dir / "checkpoints.db"

    @property
    def store_db(self) -> Path:
        return self.data_dir / "memory.db"

    @property
    def world_db(self) -> Path:
        return self.data_dir / "world.db"


settings = Settings()
