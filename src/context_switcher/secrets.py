"""Secret placeholder parsing, environment resolution, and MCP rendering."""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any

from context_switcher.models import (
    ProfileSpec,
    ProfileValidationError,
    SecretResolutionError,
)

SECRET_KEY_RE = re.compile(r"^[a-zA-Z0-9_]+$")
_SECRET_TOKEN_CANDIDATE_RE = re.compile(r"\$\{SECRET(?::[^}]*\}?|\})")
_VALID_SECRET_TOKEN_RE = re.compile(r"\$\{SECRET:([a-zA-Z0-9_]+)\}")


def env_var_name_for_secret(key: str) -> str:
    """Return the environment variable name for a secret key."""
    if not isinstance(key, str) or not SECRET_KEY_RE.fullmatch(key):
        raise ProfileValidationError(
            f"Invalid secret key {key!r}: must match ^[a-zA-Z0-9_]+$."
        )
    return f"CCENV_SECRET_{key.upper()}"


def _resolve_secret(key: str, env: Mapping[str, str]) -> str | None:
    """Return the value for `key` from `env`, or None if it is unset or empty."""
    return env.get(env_var_name_for_secret(key)) or None


def _scan_string_for_secrets(text: str, found: set[str]) -> None:
    """Validate all `${SECRET:...}` tokens in a string and record referenced keys."""
    for match in _SECRET_TOKEN_CANDIDATE_RE.finditer(text):
        token = match.group(0)
        valid = _VALID_SECRET_TOKEN_RE.fullmatch(token)
        if not valid:
            raise ProfileValidationError(
                f"Malformed secret placeholder {token!r}: expected ${{SECRET:<key_name>}} "
                "where <key_name> matches ^[a-zA-Z0-9_]+$."
            )
        found.add(valid.group(1))


def _walk_extract(value: Any, found: set[str]) -> None:
    if isinstance(value, str):
        _scan_string_for_secrets(value, found)
    elif isinstance(value, Mapping):
        for v in value.values():
            _walk_extract(v, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _walk_extract(item, found)


def extract_secret_keys(mcp_servers: Mapping[str, Any]) -> list[str]:
    """Recursively scan mcp_servers and return sorted unique secret key names."""
    found: set[str] = set()
    _walk_extract(mcp_servers, found)
    return sorted(found)


def _format_missing_secrets_message(missing: list[str]) -> str:
    lines = ["Missing required secrets:"]
    for key in missing:
        env_var = env_var_name_for_secret(key)
        lines.append(f"  - {key}: export {env_var}=<value>")
    return "\n".join(lines)


def resolve_all_secrets(
    keys: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve every key in `keys`, raising SecretResolutionError if any are missing."""
    active_env = os.environ if env is None else env
    unique_keys = sorted(set(keys))
    resolved: dict[str, str] = {}
    missing: list[str] = []

    for key in unique_keys:
        value = _resolve_secret(key, active_env)
        if value is None:
            missing.append(key)
        else:
            resolved[key] = value

    if missing:
        raise SecretResolutionError(
            _format_missing_secrets_message(missing),
            missing_secrets=missing,
        )

    return resolved


def check_profile_secrets(
    profile: ProfileSpec,
    env: Mapping[str, str] | None = None,
) -> dict[str, bool]:
    """Report whether each secret required by `profile` is present, without exposing values."""
    active_env = os.environ if env is None else env
    keys = extract_secret_keys(profile.mcp_servers)
    return {key: _resolve_secret(key, active_env) is not None for key in keys}


def _render_value(value: Any, resolved_secrets: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        # Validate placeholder syntax before substituting
        found: set[str] = set()
        _scan_string_for_secrets(value, found)
        missing = sorted(k for k in found if k not in resolved_secrets)
        if missing:
            raise SecretResolutionError(
                _format_missing_secrets_message(missing),
                missing_secrets=missing,
            )
        return _VALID_SECRET_TOKEN_RE.sub(
            lambda m: resolved_secrets[m.group(1)],
            value,
        )
    if isinstance(value, Mapping):
        return {k: _render_value(v, resolved_secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_value(item, resolved_secrets) for item in value]
    if isinstance(value, tuple):
        return [_render_value(item, resolved_secrets) for item in value]
    return copy.deepcopy(value)


def render_mcp_config(
    mcp_servers: Mapping[str, Any],
    resolved_secrets: Mapping[str, str],
) -> str:
    """Substitute `${SECRET:<key>}` tokens and render formatted `mcp.json` content."""
    # Pre-validate and detect all missing secrets across the full tree at once.
    required_keys = extract_secret_keys(mcp_servers)
    missing = [k for k in required_keys if k not in resolved_secrets]
    if missing:
        raise SecretResolutionError(
            _format_missing_secrets_message(missing),
            missing_secrets=missing,
        )

    rendered_servers = _render_value(dict(mcp_servers), resolved_secrets)
    payload = {"mcpServers": rendered_servers}
    return json.dumps(payload, indent=2) + "\n"
