"""Secret placeholder parsing, resolution, keyring storage, and MCP rendering."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from typing import Any, Literal, Protocol

from context_switcher.models import (
    ProfileSpec,
    ProfileValidationError,
    SecretResolutionError,
    SecretStoreError,
)

SECRET_KEY_RE = re.compile(r"^[a-zA-Z0-9_]+$")
_SECRET_TOKEN_CANDIDATE_RE = re.compile(r"\$\{SECRET(?::[^}]*\}?|\})")
_VALID_SECRET_TOKEN_RE = re.compile(r"\$\{SECRET:([a-zA-Z0-9_]+)\}")
KEYRING_SERVICE_NAME = "context_switcher"


class SecretResolver(Protocol):
    """Protocol for resolving secrets by key name along with their source."""

    def resolve_with_source(
        self, key: str
    ) -> tuple[str, Literal["keyring", "env"]] | None: ...


class DefaultSecretResolver:
    """Resolve secrets from OS keyring (secret-tool) first, falling back to env vars."""

    def __init__(
        self,
        *,
        service_name: str = KEYRING_SERVICE_NAME,
        keyring_timeout: float = 5.0,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.service_name = service_name
        self.keyring_timeout = keyring_timeout
        self._env = env

    def resolve_with_source(
        self, key: str
    ) -> tuple[str, Literal["keyring", "env"]] | None:
        """Resolve a single secret key from keyring or environment fallback."""
        if not SECRET_KEY_RE.fullmatch(key):
            raise ProfileValidationError(
                f"Invalid secret key {key!r}: must match ^[a-zA-Z0-9_]+$."
            )

        if shutil.which("secret-tool"):
            try:
                proc = subprocess.run(
                    [
                        "secret-tool",
                        "lookup",
                        "service",
                        self.service_name,
                        "key",
                        key,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=self.keyring_timeout,
                )
            except (subprocess.TimeoutExpired, OSError):
                proc = None

            if proc is not None and proc.returncode == 0:
                value = proc.stdout.rstrip("\r\n")
                if value:
                    return (value, "keyring")

        env_map = os.environ if self._env is None else self._env
        env_value = env_map.get(env_var_name_for_secret(key))
        if env_value:
            return (env_value, "env")

        return None


def env_var_name_for_secret(key: str) -> str:
    """Return the fallback environment variable name for a secret key."""
    if not isinstance(key, str) or not SECRET_KEY_RE.fullmatch(key):
        raise ProfileValidationError(
            f"Invalid secret key {key!r}: must match ^[a-zA-Z0-9_]+$."
        )
    return f"CCENV_SECRET_{key.upper()}"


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
        lines.append(
            f"  - {key}: store via `ccenv secret set {key}` or export `{env_var}=<value>`"
        )
    return "\n".join(lines)


def resolve_all_secrets(
    keys: Iterable[str],
    resolver: SecretResolver | None = None,
) -> dict[str, str]:
    """Resolve every key in `keys`, raising SecretResolutionError if any are missing."""
    active_resolver = resolver if resolver is not None else DefaultSecretResolver()
    unique_keys = sorted(set(keys))
    resolved: dict[str, str] = {}
    missing: list[str] = []

    for key in unique_keys:
        result = active_resolver.resolve_with_source(key)
        if result is None:
            missing.append(key)
        else:
            value, _source = result
            resolved[key] = value

    if missing:
        raise SecretResolutionError(
            _format_missing_secrets_message(missing),
            missing_secrets=missing,
        )

    return resolved


def check_profile_secrets(
    profile: ProfileSpec,
    resolver: SecretResolver | None = None,
) -> dict[str, Literal["keyring", "env"] | None]:
    """Inspect secret availability for a profile without exposing secret values."""
    active_resolver = resolver if resolver is not None else DefaultSecretResolver()
    keys = extract_secret_keys(profile.mcp_servers)
    report: dict[str, Literal["keyring", "env"] | None] = {}
    for key in keys:
        result = active_resolver.resolve_with_source(key)
        report[key] = None if result is None else result[1]
    return report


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


def store_secret_in_keyring(key: str, secret_value: str) -> None:
    """Store a secret in the system keyring via `secret-tool store`."""
    if not isinstance(key, str) or not SECRET_KEY_RE.fullmatch(key):
        raise SecretStoreError(
            f"Invalid secret key {key!r}: must match ^[a-zA-Z0-9_]+$."
        )
    if not isinstance(secret_value, str) or not secret_value:
        raise SecretStoreError("Secret value must be a non-empty string.")

    if not shutil.which("secret-tool"):
        raise SecretStoreError(
            "`secret-tool` was not found on PATH. Install libsecret or set "
            f"{env_var_name_for_secret(key)} in your environment instead."
        )

    try:
        proc = subprocess.run(
            [
                "secret-tool",
                "store",
                "--label",
                f"{KEYRING_SERVICE_NAME}:{key}",
                "service",
                KEYRING_SERVICE_NAME,
                "key",
                key,
            ],
            input=secret_value,
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise SecretStoreError(
            f"Failed to invoke `secret-tool store` for key {key!r}: {exc}"
        ) from exc

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        detail = f": {stderr}" if stderr else ""
        raise SecretStoreError(
            f"`secret-tool store` exited with status {proc.returncode} for key {key!r}{detail}"
        )
