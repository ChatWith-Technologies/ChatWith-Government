"""Zero-dependency local, OpenAI-compatible, Anthropic-compatible, and offline LLM backends.

Privacy-first defaults:
  - Defaults strictly to zero-network `OfflineDeterministicBackend` even if `OPENAI_API_KEY` or
    `ANTHROPIC_API_KEY` happens to exist in the user's shell environment.
  - Local OpenAI-compatible server (Ollama, llama.cpp, vLLM, TabbyAPI): active ONLY when
    `CHATWITH_LLM_BASE_URL` is explicitly set or `CHATWITH_LLM_PROVIDER=local`.
  - Hosted OpenAI / Anthropic: active ONLY when the user explicitly opts in via
    `CHATWITH_LLM_PROVIDER=openai|anthropic` OR `CHATWITH_ALLOW_REMOTE_LLM=1` (with API key set).
  - Private BYOD document excerpts are NEVER sent to a remote LLM provider unless
    `CHATWITH_ALLOW_REMOTE_BYOD=1` is explicitly set.

Uses Python stdlib only. Never silently fabricates primary records or passes an unavailable evaluator.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlparse

DEFAULT_LOCAL_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_API_VERSION = "2023-06-01"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class LLMUnavailableError(RuntimeError):
    """Raised when a configured local/remote LLM endpoint cannot be reached."""


class PrivateBYODRemoteBlockedError(PermissionError):
    """Raised when private BYOD excerpts would be sent to a remote LLM without explicit opt-in."""


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def is_loopback_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    return parsed.scheme in ("http", "https") and host in LOOPBACK_HOSTS


def remote_byod_allowed() -> bool:
    """Private BYOD excerpts may only leave this machine with explicit CHATWITH_ALLOW_REMOTE_BYOD=1."""
    return _env_truthy("CHATWITH_ALLOW_REMOTE_BYOD")


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "offline"  # offline | local | openai | anthropic | auto
    base_url: str | None = None
    small_model: str = "local-small"
    flagship_model: str = "local-flagship"
    api_key: str | None = None
    timeout_seconds: float = 30.0
    max_tokens: int = 2048

    @classmethod
    def from_env(cls) -> "LLMConfig":
        provider = os.environ.get("CHATWITH_LLM_PROVIDER", "").strip().lower()
        allow_remote = _env_truthy("CHATWITH_ALLOW_REMOTE_LLM")
        base = os.environ.get("CHATWITH_LLM_BASE_URL", "").strip() or None
        chatwith_key = os.environ.get("CHATWITH_LLM_API_KEY", "").strip() or None
        openai_key = os.environ.get("OPENAI_API_KEY", "").strip() or None
        anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip() or None

        if provider == "offline":
            return cls(provider="offline")

        if provider == "local":
            return cls(
                provider="local",
                base_url=base or DEFAULT_LOCAL_BASE_URL,
                small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "local-small").strip() or "local-small",
                flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "local-flagship").strip() or "local-flagship",
                api_key=chatwith_key,
            )

        if provider == "anthropic":
            api_key = chatwith_key or anthropic_key
            if not api_key:
                return cls(provider="offline")
            return cls(
                provider="anthropic",
                base_url=base or os.environ.get("ANTHROPIC_BASE_URL", "").strip() or DEFAULT_ANTHROPIC_BASE_URL,
                small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "claude-haiku-4-5").strip() or "claude-haiku-4-5",
                flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "claude-sonnet-4-5").strip() or "claude-sonnet-4-5",
                api_key=api_key,
            )

        if provider == "openai":
            api_key = chatwith_key or openai_key
            if not api_key:
                return cls(provider="offline")
            return cls(
                provider="openai",
                base_url=base or os.environ.get("OPENAI_BASE_URL", "").strip() or DEFAULT_OPENAI_BASE_URL,
                small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
                flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "gpt-4o").strip() or "gpt-4o",
                api_key=api_key,
            )

        # Explicit local OpenAI-compatible server via CHATWITH_LLM_BASE_URL
        if base:
            return cls(
                provider="local",
                base_url=base,
                small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "local-small").strip() or "local-small",
                flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "local-flagship").strip() or "local-flagship",
                api_key=chatwith_key,
            )

        # Hosted OpenAI / Anthropic ONLY when explicitly opted in via CHATWITH_ALLOW_REMOTE_LLM=1
        if allow_remote:
            if not openai_key and anthropic_key:
                return cls(
                    provider="anthropic",
                    base_url=os.environ.get("ANTHROPIC_BASE_URL", "").strip() or DEFAULT_ANTHROPIC_BASE_URL,
                    small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "claude-haiku-4-5").strip() or "claude-haiku-4-5",
                    flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "claude-sonnet-4-5").strip() or "claude-sonnet-4-5",
                    api_key=chatwith_key or anthropic_key,
                )
            if openai_key:
                return cls(
                    provider="openai",
                    base_url=os.environ.get("OPENAI_BASE_URL", "").strip() or DEFAULT_OPENAI_BASE_URL,
                    small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
                    flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "gpt-4o").strip() or "gpt-4o",
                    api_key=chatwith_key or openai_key,
                )

        # Default strictly to zero-network offline mode (merely having API keys in env never opts in)
        return cls(
            provider="offline",
            base_url=None,
            small_model=os.environ.get("CHATWITH_LLM_SMALL_MODEL", "local-small").strip() or "local-small",
            flagship_model=os.environ.get("CHATWITH_LLM_FLAGSHIP_MODEL", "local-flagship").strip() or "local-flagship",
            api_key=None,
        )

    def model_for_tier(self, tier: str) -> str:
        return self.small_model if tier == "small" else self.flagship_model


class LLMBackend(Protocol):
    mode: str

    def complete(self, *, role: str, model_tier: str, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        ...


def is_remote_backend(backend: LLMBackend) -> bool:
    """Return True if sending prompts to `backend` transmits data to a remote / hosted provider."""
    mode = getattr(backend, "mode", "offline_deterministic")
    if mode == "offline_deterministic":
        return False
    if mode in ("openai_compatible", "anthropic_compatible"):
        return True
    cfg = getattr(backend, "config", None)
    if isinstance(cfg, LLMConfig):
        if cfg.provider in ("openai", "anthropic"):
            return True
        if cfg.base_url and not is_loopback_url(cfg.base_url):
            return True
    return False


def guard_private_byod_for_backend(backend: LLMBackend, *, contains_private_byod: bool) -> None:
    """Refuse to send private BYOD document excerpts to a remote LLM unless explicitly opted in."""
    if contains_private_byod and is_remote_backend(backend) and not remote_byod_allowed():
        raise PrivateBYODRemoteBlockedError(
            "Refusing to send private BYOD document excerpts to a remote LLM provider. "
            "Use offline/local mode or set CHATWITH_ALLOW_REMOTE_BYOD=1 explicitly."
        )


def describe_backend(backend: LLMBackend) -> dict[str, Any]:
    """Return transparent provider status metadata for APIs and pre-submission UI badges."""
    mode = str(getattr(backend, "mode", "offline_deterministic"))
    cfg = getattr(backend, "config", None)
    remote = is_remote_backend(backend)
    if mode == "offline_deterministic":
        provider_mode = "offline_deterministic"
        model_name = "offline-deterministic"
        small_model = "offline-deterministic-small"
        flagship_model = "offline-deterministic-flagship"
    elif mode == "openai_compatible":
        provider_mode = "remote_openai"
        model_name = cfg.flagship_model if isinstance(cfg, LLMConfig) else "openai"
        small_model = cfg.small_model if isinstance(cfg, LLMConfig) else model_name
        flagship_model = model_name
    elif mode == "anthropic_compatible":
        provider_mode = "remote_anthropic"
        model_name = cfg.flagship_model if isinstance(cfg, LLMConfig) else "anthropic"
        small_model = cfg.small_model if isinstance(cfg, LLMConfig) else model_name
        flagship_model = model_name
    elif mode == "local_openai_compatible":
        provider_mode = "remote_openai_compatible" if remote else "local_llm"
        model_name = cfg.flagship_model if isinstance(cfg, LLMConfig) else "local-llm"
        small_model = cfg.small_model if isinstance(cfg, LLMConfig) else model_name
        flagship_model = model_name
    else:
        provider_mode = mode
        model_name = cfg.flagship_model if isinstance(cfg, LLMConfig) else mode
        small_model = cfg.small_model if isinstance(cfg, LLMConfig) else model_name
        flagship_model = model_name

    return {
        "provider_mode": provider_mode,
        "backend_mode": mode,
        "is_remote": remote,
        "model_name": model_name,
        "small_model": small_model,
        "flagship_model": flagship_model,
        "data_leaves_machine": remote,
        "allow_remote_byod": remote_byod_allowed(),
    }


class OfflineDeterministicBackend:
    """Zero-network deterministic backend for offline operation and reproducible CI tests."""

    mode = "offline_deterministic"

    def complete(
        self,
        *,
        role: str,
        model_tier: str,
        system_prompt: str,
        user_prompt: str,
        contains_private_byod: bool = False,
    ) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "role": role,
            "model": f"offline-deterministic-{model_tier}",
            "content": f"[{role}] Deterministic offline synthesis completed without external network calls.",
        }


class LocalOpenAIClient:
    """Minimal stdlib OpenAI-compatible `/v1/chat/completions` client for local or OpenAI endpoints."""

    mode = "local_openai_compatible"

    def __init__(self, config: LLMConfig) -> None:
        if not config.base_url or not config.base_url.startswith(("http://", "https://")):
            raise ValueError("LocalOpenAIClient requires an http:// or https:// base_url")
        self.config = config
        if config.provider == "openai":
            self.mode = "openai_compatible"

    def complete(
        self,
        *,
        role: str,
        model_tier: str,
        system_prompt: str,
        user_prompt: str,
        contains_private_byod: bool = False,
    ) -> dict[str, Any]:
        guard_private_byod_for_backend(self, contains_private_byod=contains_private_byod)
        base = self.config.base_url.rstrip("/")
        url = base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")
        model = self.config.model_for_tier(model_tier)
        body = json.dumps(
            {
                "model": model,
                "temperature": 0.1,
                "max_tokens": self.config.max_tokens,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMUnavailableError(f"LLM endpoint unreachable ({url}): {exc}") from exc

        try:
            data = json.loads(raw)
            content = str(data["choices"][0]["message"]["content"])
        except Exception as exc:
            raise LLMUnavailableError(f"Malformed LLM completion response: {exc}") from exc

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        out: dict[str, Any] = {
            "mode": self.mode,
            "role": role,
            "model": model,
            "content": content,
        }
        if usage is not None:
            out["usage"] = usage
        return out


class AnthropicClient:
    """Minimal stdlib Anthropic Messages API (`/v1/messages`) client."""

    mode = "anthropic_compatible"

    def __init__(self, config: LLMConfig) -> None:
        base = config.base_url or DEFAULT_ANTHROPIC_BASE_URL
        if not base.startswith(("http://", "https://")):
            raise ValueError("AnthropicClient requires an http:// or https:// base_url")
        if not config.api_key:
            raise ValueError("AnthropicClient requires an API key (ANTHROPIC_API_KEY or CHATWITH_LLM_API_KEY)")
        self.config = config
        self._base = base.rstrip("/")

    def complete(
        self,
        *,
        role: str,
        model_tier: str,
        system_prompt: str,
        user_prompt: str,
        contains_private_byod: bool = False,
    ) -> dict[str, Any]:
        guard_private_byod_for_backend(self, contains_private_byod=contains_private_byod)
        url = self._base + ("/messages" if self._base.endswith("/v1") else "/v1/messages")
        model = self.config.model_for_tier(model_tier)
        body = json.dumps(
            {
                "model": model,
                "max_tokens": self.config.max_tokens,
                "temperature": 0.1,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "x-api-key": str(self.config.api_key),
            "anthropic-version": ANTHROPIC_API_VERSION,
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMUnavailableError(f"Anthropic endpoint unreachable ({url}): {exc}") from exc

        try:
            data = json.loads(raw)
            blocks = data["content"]
            content = "".join(
                str(block.get("text", ""))
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            )
            if not content:
                raise ValueError("Empty text content block")
        except Exception as exc:
            raise LLMUnavailableError(f"Malformed Anthropic completion response: {exc}") from exc

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        out: dict[str, Any] = {
            "mode": self.mode,
            "role": role,
            "model": model,
            "content": content,
        }
        if usage is not None:
            out["usage"] = usage
        return out


def create_llm_backend(config: LLMConfig | None = None) -> LLMBackend:
    """Create the appropriate LLM backend from config/env, defaulting strictly to offline."""
    cfg = config or LLMConfig.from_env()
    if cfg.provider == "offline":
        return OfflineDeterministicBackend()
    if cfg.provider == "anthropic" and cfg.api_key:
        return AnthropicClient(cfg)
    if cfg.provider == "openai":
        if cfg.api_key or (cfg.base_url and is_loopback_url(cfg.base_url)):
            return LocalOpenAIClient(cfg)
        return OfflineDeterministicBackend()
    if cfg.provider in ("local", "auto") and cfg.base_url:
        return LocalOpenAIClient(cfg)
    return OfflineDeterministicBackend()
