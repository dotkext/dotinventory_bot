"""Small, forgiving readers for environment configuration."""

from __future__ import annotations

import logging
import os
import re

LOG = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on", "y"}


def env_str(env: dict[str, str], key: str, default: str = "") -> str:
    return (env.get(key) or default).strip()


def env_int(env: dict[str, str], key: str, default: int, *, minimum: int) -> int:
    try:
        return max(minimum, int(env.get(key, default)))
    except (TypeError, ValueError):
        LOG.warning("Ignoring invalid %s=%r", key, env.get(key))
        return default


def env_float(env: dict[str, str], key: str, default: float, *, minimum: float) -> float:
    try:
        return max(minimum, float(env.get(key, default)))
    except (TypeError, ValueError):
        LOG.warning("Ignoring invalid %s=%r", key, env.get(key))
        return default


def env_bool(env: dict[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in _TRUE


def env_ids(env: dict[str, str], key: str) -> frozenset[int]:
    return frozenset(
        int(part) for part in re.split(r"[\s,]+", (env.get(key) or "").strip()) if part.isdigit()
    )


def env_list(env: dict[str, str], key: str) -> tuple[str, ...]:
    return tuple(part for part in re.split(r"[\s,]+", (env.get(key) or "").strip()) if part)


def require_port(env: dict[str, str] | None = None) -> dict[str, str]:
    """Return the process environment (a seam for tests)."""
    return dict(os.environ if env is None else env)