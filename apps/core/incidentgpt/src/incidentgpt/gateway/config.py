"""Settings for the restricted gateway. Environment-driven and fail-closed.

Nothing here has a default for a secret: a gateway with no token, a short token, or the
same token as the API's own service token refuses to exist, rather than start in a state
where a public tunnel would be unprotected.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from urllib.parse import urlsplit

MIN_TOKEN_LENGTH = 32
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_UPSTREAM_URL = "http://127.0.0.1:8000"


class ConfigError(ValueError):
    """The gateway is not safe to start with these settings."""


def is_loopback_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    # No credentials in the URL, and only plain http(s) to this machine.
    return (
        parts.scheme in {"http", "https"}
        and host in LOOPBACK_HOSTS
        and parts.username is None
        and parts.password is None
    )


@dataclasses.dataclass(frozen=True)
class Settings:
    #: Tokens a caller may present to the gateway (more than one allows rotation).
    tokens: tuple[str, ...]
    #: Where the IncidentGPT API is (always this machine: the kubectl port-forward).
    upstream_url: str
    #: The API's own read token. The gateway adds it; callers never see or send it.
    upstream_token: str
    #: Per-client allowance: a burst of this many requests, refilled at `per_second`.
    burst: int = 40
    per_second: float = 20.0
    #: After this many failed authentications from one client within the window, lock it out.
    max_failures: int = 10
    failure_window_seconds: float = 60.0
    max_response_bytes: int = 5_000_000
    upstream_timeout_seconds: float = 8.0

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        raw_tokens = env.get("INCIDENTGPT_GATEWAY_TOKENS", "")
        settings = cls(
            tokens=tuple(token.strip() for token in raw_tokens.split(",") if token.strip()),
            upstream_url=(env.get("INCIDENTGPT_UPSTREAM_URL") or DEFAULT_UPSTREAM_URL).strip(),
            upstream_token=env.get("INCIDENTGPT_UPSTREAM_TOKEN", "").strip(),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if not self.tokens:
            raise ConfigError(
                "INCIDENTGPT_GATEWAY_TOKENS is not set: the gateway will not start without a token"
            )
        for token in self.tokens:
            if len(token) < MIN_TOKEN_LENGTH:
                raise ConfigError(
                    f"every gateway token must be at least {MIN_TOKEN_LENGTH} characters"
                )
        if not self.upstream_token:
            raise ConfigError(
                "INCIDENTGPT_UPSTREAM_TOKEN is not set: the gateway needs the API's read token"
            )
        if self.upstream_token in self.tokens:
            raise ConfigError(
                "the gateway tokens and the upstream API token must differ, "
                "so a leaked tunnel token is never the API's own service token"
            )
        if not is_loopback_url(self.upstream_url):
            raise ConfigError(
                "the upstream URL must be a plain http(s) address on this machine "
                "(127.0.0.1, localhost or [::1]), without credentials"
            )
