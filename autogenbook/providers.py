"""
LLM provider resolution for AutoGenBook.

Resolves base URL, API key, default models and transport quirks for one of
several OpenAI-compatible providers. All settings come from environment
variables; a `.env` file is loaded automatically (see `load_env_files`).

Environment variables
---------------------
AUTOGENBOOK_PROVIDER        requesty | cerit | openrouter | custom (default: requesty)
AUTOGENBOOK_MODEL           global model override (CLI --model); wins over per-provider
AUTOGENBOOK_MODEL_MINI      global cheap-model override (CLI --model-mini)
AUTOGENBOOK_MODEL_<PROV>    per-provider default, e.g. AUTOGENBOOK_MODEL_REQUESTY, AUTOGENBOOK_MODEL_CERIT
AUTOGENBOOK_MODEL_MINI_<PROV>  per-provider cheap model
AUTOGENBOOK_LLM_BASE_URL    explicit base URL (implies provider=custom unless set)
AUTOGENBOOK_LLM_API_KEY     explicit API key (overrides provider-specific key)
AUTOGENBOOK_LLM_TIMEOUT     per-request timeout in seconds (provider default otherwise)
AUTOGENBOOK_LLM_STREAM      1/0 force streaming on/off (provider default otherwise)

Provider-specific keys: REQUESTY_API_KEY, CERIT_API_KEY, OPENROUTER_API_KEY.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    base_url: str
    key_env: str
    default_model: str
    mini_model: str
    stream_default: bool
    timeout_s: float
    uses_openrouter_pricing: bool = False
    requires_key: bool = True


PROVIDERS: Dict[str, ProviderSpec] = {
    "requesty": ProviderSpec(
        name="requesty",
        base_url="https://router.requesty.ai/v1",
        key_env="REQUESTY_API_KEY",
        default_model="openai/gpt-5-mini",
        mini_model="openai/gpt-5-mini",
        stream_default=False,
        timeout_s=600.0,
        uses_openrouter_pricing=True,
    ),
    "cerit": ProviderSpec(
        name="cerit",
        base_url="https://llm.ai.e-infra.cz/v1",
        key_env="CERIT_API_KEY",
        default_model="agentic",
        mini_model="mini",
        # CERIT gateway kills non-streaming requests after 30 min and
        # recommends streaming; 429 bursts are expected.
        stream_default=True,
        timeout_s=1800.0,
    ),
    "openrouter": ProviderSpec(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        key_env="OPENROUTER_API_KEY",
        default_model="openai/gpt-5-mini",
        mini_model="openai/gpt-5-mini",
        stream_default=False,
        timeout_s=600.0,
        uses_openrouter_pricing=True,
    ),
    "custom": ProviderSpec(
        name="custom",
        base_url="http://localhost:1234/v1",
        key_env="AUTOGENBOOK_LLM_API_KEY",
        default_model="local",
        mini_model="local",
        stream_default=False,
        timeout_s=600.0,
        requires_key=False,
    ),
}


@dataclass(frozen=True)
class ResolvedProvider:
    name: str
    base_url: str
    api_key: str
    default_model: str
    mini_model: str
    stream: bool
    timeout_s: float
    uses_openrouter_pricing: bool


_ENV_LOADED = False


def _parse_env_line(line: str) -> Optional[tuple[str, str]]:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[len("export "):].strip()
    if "=" not in line:
        return None
    key, value = line.split("=", 1)
    key = key.strip()
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    if not key:
        return None
    return key, value


def load_env_file(path: Path, *, override: bool = False) -> int:
    """Load KEY=VALUE lines into os.environ. Returns number of keys set."""
    if not path.exists() or not path.is_file():
        return 0
    count = 0
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parsed = _parse_env_line(raw)
        if parsed is None:
            continue
        key, value = parsed
        if override or key not in os.environ:
            os.environ[key] = value
            count += 1
    return count


#: Personal env file used across notebooks/projects on this machine. Loaded before
#: the repository `.env` so a stale key committed to a project does not shadow it.
#: Override with $AUTOGENBOOK_PERSONAL_ENV_FILE (set it empty to disable).
DEFAULT_PERSONAL_ENV_FILE = "~/notebooks/.env"


def load_env_files(*, force: bool = False) -> list[Path]:
    """
    Load environment files in priority order (first wins, process env wins over all):

    1. $AUTOGENBOOK_ENV_FILE (if set)
    2. personal env file: $AUTOGENBOOK_PERSONAL_ENV_FILE or ~/notebooks/.env
    3. ./.env (current working directory)
    4. <repo root>/.env
    5. ~/.config/autogenbook/env (and ~/.config/autogenbook/.env)
    """
    global _ENV_LOADED
    if _ENV_LOADED and not force:
        return []
    _ENV_LOADED = True
    candidates: list[Path] = []
    explicit = os.environ.get("AUTOGENBOOK_ENV_FILE", "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    personal = os.environ.get("AUTOGENBOOK_PERSONAL_ENV_FILE", DEFAULT_PERSONAL_ENV_FILE)
    personal = personal.strip()
    if personal:
        candidates.append(Path(personal).expanduser())
    candidates.append(Path.cwd() / ".env")
    candidates.append(Path(__file__).resolve().parents[1] / ".env")
    candidates.append(Path.home() / ".config" / "autogenbook" / "env")
    candidates.append(Path.home() / ".config" / "autogenbook" / ".env")
    loaded: list[Path] = []
    seen: set[Path] = set()
    for p in candidates:
        try:
            rp = p.resolve()
        except Exception:
            continue
        if rp in seen:
            continue
        seen.add(rp)
        if load_env_file(rp) or rp.exists():
            loaded.append(rp)
    return loaded


def _env_bool(name: str) -> Optional[bool]:
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return None


def provider_name() -> str:
    load_env_files()
    name = os.environ.get("AUTOGENBOOK_PROVIDER", "").strip().lower()
    if name:
        return name
    if os.environ.get("AUTOGENBOOK_LLM_BASE_URL", "").strip():
        return "custom"
    return "requesty"


def _model_from_env(kind: str, name: str, spec: ProviderSpec) -> str:
    """
    Resolve a model id. Precedence:
    1. AUTOGENBOOK_MODEL / AUTOGENBOOK_MODEL_MINI (global, typically set by CLI --model)
    2. AUTOGENBOOK_MODEL_<PROVIDER> / AUTOGENBOOK_MODEL_MINI_<PROVIDER> (per provider, .env)
    3. provider built-in default
    """
    suffix = "" if kind == "default" else "_MINI"
    global_key = f"AUTOGENBOOK_MODEL{suffix}"
    per_provider_key = f"AUTOGENBOOK_MODEL{suffix}_{name.upper()}"
    value = os.environ.get(global_key, "").strip()
    if value:
        return value
    value = os.environ.get(per_provider_key, "").strip()
    if value:
        return value
    return spec.default_model if kind == "default" else spec.mini_model


def resolve_provider(
    *,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> ResolvedProvider:
    """
    Resolve the active provider. Explicit `base_url` / `api_key` arguments take
    precedence over the environment.
    """
    load_env_files()
    name = provider_name()
    spec = PROVIDERS.get(name)
    if spec is None:
        raise RuntimeError(
            f"Unknown AUTOGENBOOK_PROVIDER='{name}'. Expected one of: {', '.join(sorted(PROVIDERS))}."
        )

    resolved_base = (
        (base_url or "").strip()
        or os.environ.get("AUTOGENBOOK_LLM_BASE_URL", "").strip()
        or spec.base_url
    )
    if name == "custom" and base_url is None and not os.environ.get("AUTOGENBOOK_LLM_BASE_URL", "").strip():
        raise RuntimeError("AUTOGENBOOK_PROVIDER=custom requires AUTOGENBOOK_LLM_BASE_URL.")

    resolved_key = (
        (api_key or "").strip()
        or os.environ.get("AUTOGENBOOK_LLM_API_KEY", "").strip()
        or os.environ.get(spec.key_env, "").strip()
    )
    if not resolved_key and name == "openrouter":
        # Backwards compatibility: older setups exported OPENAI_API_KEY.
        resolved_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not resolved_key:
        if spec.requires_key:
            raise RuntimeError(
                f"Missing API key for provider '{name}'. "
                f"Set {spec.key_env} (or AUTOGENBOOK_LLM_API_KEY) in the environment or .env."
            )
        resolved_key = "local"

    default_model = _model_from_env("default", name, spec)
    mini_model = _model_from_env("mini", name, spec)

    stream = _env_bool("AUTOGENBOOK_LLM_STREAM")
    if stream is None:
        stream = spec.stream_default

    timeout_raw = os.environ.get("AUTOGENBOOK_LLM_TIMEOUT", "").strip()
    try:
        timeout_s = float(timeout_raw) if timeout_raw else spec.timeout_s
    except ValueError:
        timeout_s = spec.timeout_s

    return ResolvedProvider(
        name=name,
        base_url=resolved_base,
        api_key=resolved_key,
        default_model=default_model,
        mini_model=mini_model,
        stream=bool(stream),
        timeout_s=timeout_s,
        uses_openrouter_pricing=spec.uses_openrouter_pricing,
    )


def default_model() -> str:
    """Default model id for the active provider (no key required)."""
    load_env_files()
    name = provider_name()
    spec = PROVIDERS.get(name, PROVIDERS["requesty"])
    return _model_from_env("default", name, spec)


def mini_model() -> str:
    """Cheap model id for the active provider (no key required)."""
    load_env_files()
    name = provider_name()
    spec = PROVIDERS.get(name, PROVIDERS["requesty"])
    return _model_from_env("mini", name, spec)


def describe_provider() -> Dict[str, object]:
    """Non-secret summary for logs / run_meta.json."""
    try:
        rp = resolve_provider()
    except RuntimeError as exc:
        return {"provider": provider_name(), "error": str(exc)}
    return {
        "provider": rp.name,
        "base_url": rp.base_url,
        "default_model": rp.default_model,
        "mini_model": rp.mini_model,
        "stream": rp.stream,
        "timeout_s": rp.timeout_s,
        "api_key_set": bool(rp.api_key and rp.api_key != "local"),
    }
