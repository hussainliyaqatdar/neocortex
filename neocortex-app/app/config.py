"""Runtime settings, read once from environment variables (and .env for local dev)."""
from __future__ import annotations

import os
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT.parent / "engine" / "neocortex.env")     # written by engine/setup.py on a machine that runs the engine


# Set while NeoCortex's own team runs evals, so the same NVIDIA Nemotron model answers every run whatever the product uses.
EVAL_MODEL_ACTIVE: ContextVar[bool] = ContextVar("nc_eval_model_active", default=False)

NEMOTRON_DEFAULT = "nvidia/nemotron-3.5-lightning-30b-a3b"
NVIDIA_URL_DEFAULT = "https://integrate.api.nvidia.com/v1"


def _provider() -> str:
    """Which model service is used. An NVIDIA key selects NVIDIA unless LLM_PROVIDER says otherwise."""
    return (os.getenv("LLM_PROVIDER") or ("nvidia" if os.getenv("NVIDIA_API_KEY") else "gemini")).strip().lower()


def _model_env(nvidia: str, other: str, nvidia_default: str, other_default: str) -> str:
    return os.getenv(nvidia, nvidia_default) if _provider() == "nvidia" else os.getenv(other, other_default)


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _norm_db_url(url: str) -> str:
    # Render hands out postgres:// or postgresql:// URLs. SQLAlchemy + psycopg3 needs the driver name.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


@dataclass(frozen=True)
class Settings:
    # --- model (an OpenAI-compatible endpoint: NVIDIA's API catalog, or Gemini) ---
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    llm_provider: str = field(default_factory=_provider)
    llm_api_key: str = field(default_factory=lambda: _model_env("NVIDIA_API_KEY", "GEMINI_API_KEY", "", ""))
    llm_base_url: str = field(default_factory=lambda: _model_env(
        "NVIDIA_BASE_URL", "LLM_BASE_URL", "https://integrate.api.nvidia.com/v1",
        "https://generativelanguage.googleapis.com/v1beta/openai/"))
    llm_model: str = field(default_factory=lambda: _model_env(
        "NVIDIA_MODEL", "LLM_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b", "gemini-3.8-flash"))
    # --- evals: the internal panel always uses NVIDIA Nemotron when an NVIDIA key is set (EVAL_MODEL picks the model) ---
    eval_api_key: str = field(default_factory=lambda: os.getenv("NVIDIA_API_KEY", ""))
    eval_base_url: str = field(default_factory=lambda: os.getenv("NVIDIA_BASE_URL", NVIDIA_URL_DEFAULT))
    eval_model: str = field(default_factory=lambda: os.getenv("EVAL_MODEL") or os.getenv("NVIDIA_MODEL", NEMOTRON_DEFAULT))
    # --- the ontology engine (NVIDIA Auto Ontology) and the sample warehouse, both set by engine/setup.py ---
    engine_url: str = field(default_factory=lambda: os.getenv("ENGINE_URL", "").rstrip("/"))
    wwi_database_url: str = field(default_factory=lambda: _norm_db_url(os.getenv("WWI_DATABASE_URL", "")))
    reasoning_effort: str = field(default_factory=lambda: os.getenv("LLM_REASONING_EFFORT", "low"))
    # "auto": live when a key is set, otherwise the scripted demo model. Force with "live" or "fake".
    llm_mode_setting: str = field(default_factory=lambda: os.getenv("LLM_MODE", "auto").lower())

    # --- analytics data (the connector's source database) ---
    data_database_url: str = field(
        default_factory=lambda: _norm_db_url(
            os.getenv("DATA_DATABASE_URL")
            or os.getenv("DATABASE_URL")
            or f"sqlite:///{(ROOT / 'data' / 'demo.db').as_posix()}"
        )
    )

    # --- Granola (calls) ---
    granola_api_key: str = field(default_factory=lambda: os.getenv("GRANOLA_API_KEY", ""))
    granola_base_url: str = field(
        default_factory=lambda: os.getenv("GRANOLA_BASE_URL", "https://public-api.granola.ai/v1")
    )

    # --- Langfuse Cloud ---
    langfuse_public_key: str = field(default_factory=lambda: os.getenv("LANGFUSE_PUBLIC_KEY", ""))
    langfuse_secret_key: str = field(default_factory=lambda: os.getenv("LANGFUSE_SECRET_KEY", ""))
    langfuse_host: str = field(
        default_factory=lambda: os.getenv("LANGFUSE_BASE_URL")
        or os.getenv("LANGFUSE_HOST")
        or "https://cloud.langfuse.com"
    )

    # Langfuse "environment" keeps test traces out of production dashboards. Render sets it to production.
    environment: str = field(default_factory=lambda: (
        os.getenv("LANGFUSE_TRACING_ENVIRONMENT") or os.getenv("APP_ENV") or ("production" if os.getenv("RENDER") else "development")
    ).lower())
    # Release label on every trace so quality and cost can be compared across deploys.
    release: str = field(default_factory=lambda: (os.getenv("APP_RELEASE") or os.getenv("RENDER_GIT_COMMIT", "")[:7] or "local"))

    # --- Phase 1: app state, auth, secrets ---
    # Users, connectors, runs and the audit log live here. Use Postgres on a real deployment.
    app_database_url: str = field(
        default_factory=lambda: _norm_db_url(
            os.getenv("APP_DATABASE_URL") or f"sqlite:///{(ROOT / 'data' / 'app.db').as_posix()}"
        )
    )
    # Encrypts connector secrets at rest. If unset, a key is generated and kept in data/secret.key (local dev only).
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))
    admin_email: str = field(default_factory=lambda: os.getenv("ADMIN_EMAIL", "").strip().lower())
    admin_password: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD", ""))
    # Seeds three demo users (admin, PM, limited PM) so the roles can be tried at once.
    demo_users: bool = field(default_factory=lambda: os.getenv("DEMO_USERS", "").lower() in ("1", "true", "yes"))
    demo_password: str = field(default_factory=lambda: os.getenv("DEMO_PASSWORD", ""))
    session_ttl_h: int = field(default_factory=lambda: _int("SESSION_TTL_HOURS", 12))
    cookie_secure: bool = field(default_factory=lambda: os.getenv("COOKIE_SECURE", "").lower() in ("1", "true", "yes")
                                or bool(os.getenv("RENDER")))

    # Where vendors send the browser back after OAuth sign-in. Render sets RENDER_EXTERNAL_URL itself.
    public_base_url: str = field(default_factory=lambda: (
        os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/"))

    # --- email: invitations and password links (see mailer.py) ---
    resend_api_key: str = field(default_factory=lambda: os.getenv("RESEND_API_KEY", ""))
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST", ""))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_username: str = field(default_factory=lambda: os.getenv("SMTP_USERNAME", ""))
    smtp_password: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD", ""))
    mail_from: str = field(default_factory=lambda: os.getenv("MAIL_FROM", "").strip())
    mail_outbox_dir: Path = field(default_factory=lambda: Path(os.getenv("MAIL_OUTBOX_DIR", str(ROOT / "data" / "outbox"))))

    # --- NeoCortex's own team: the first member of the internal panel (/internal) ---
    internal_admin_email: str = field(default_factory=lambda: os.getenv("INTERNAL_ADMIN_EMAIL", "").strip().lower())
    internal_admin_password: str = field(default_factory=lambda: os.getenv("INTERNAL_ADMIN_PASSWORD", ""))

    # --- safety rails for a public deployment ---
    max_runs_per_day: int = field(default_factory=lambda: _int("MAX_RUNS_PER_DAY", 0))   # 0 = no cap; limits will follow account-level pricing
    max_turns: int = field(default_factory=lambda: _int("MAX_TURNS", 24))
    max_tool_calls: int = field(default_factory=lambda: _int("MAX_TOOL_CALLS", 60))
    specialist_max_turns: int = field(default_factory=lambda: _int("SPECIALIST_MAX_TURNS", 10))
    run_timeout_s: int = field(default_factory=lambda: _int("RUN_TIMEOUT_S", 600))  # one whole analysis
    sql_max_rows: int = field(default_factory=lambda: _int("SQL_MAX_ROWS", 200))
    sql_timeout_s: int = field(default_factory=lambda: _int("SQL_TIMEOUT_S", 10))

    port: int = field(default_factory=lambda: _int("PORT", 8000))
    runs_dir: Path = field(default_factory=lambda: Path(os.getenv("RUNS_DIR", str(ROOT / "runs"))))

    @property
    def evals_active(self) -> bool:
        """True while an eval or spike check runs and an NVIDIA key is set."""
        return bool(EVAL_MODEL_ACTIVE.get() and self.eval_api_key and self.llm_mode_setting != "fake")

    @property
    def llm_mode(self) -> str:
        if self.evals_active:
            return "live"
        if self.llm_mode_setting in ("live", "fake"):
            return self.llm_mode_setting
        return "live" if self.llm_api_key else "fake"

    @property
    def active_provider(self) -> str:
        return "nvidia" if self.evals_active else self.llm_provider

    @property
    def active_model(self) -> str:
        return self.eval_model if self.evals_active else self.llm_model

    @property
    def active_base_url(self) -> str:
        return self.eval_base_url if self.evals_active else self.llm_base_url

    @property
    def active_api_key(self) -> str:
        return self.eval_api_key if self.evals_active else self.llm_api_key

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def granola_mode(self) -> str:
        return "live" if self.granola_api_key else "fixture"

    @property
    def data_dialect(self) -> str:
        return "postgres" if self.data_database_url.startswith("postgresql") else "sqlite"


settings = Settings()
