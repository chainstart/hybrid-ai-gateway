"""Sensitivity- and empirical-complexity-aware hybrid model router (v0.2.1)."""

import os
from typing import Any

DEFAULT_LONG_CONTEXT_CHARS = 12000
AUTO_MODEL_ALIASES = ("auto", "hybrid-auto")


def _long_context_from_env() -> int:
    raw = os.getenv("ROUTER_LONG_CONTEXT_CHARS", "").strip()
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_LONG_CONTEXT_CHARS
    return val if val > 0 else DEFAULT_LONG_CONTEXT_CHARS


class HybridRouter:
    """Selects target LiteLLM model alias and adjusts reasoning-model parameters."""

    # Multi-constraint / concurrency / architecture signals that exceed 9B local capability
    COMPLEX_SIGNALS = (
        "架构设计",
        "系统设计",
        "竞态",
        "死锁",
        "并发",
        "限流",
        "令牌桶",
        "熔断",
        "死信",
        "幂等",
        "状态机",
        "跨模块",
        "重构整个",
        "distributed",
        "race condition",
        "circuit breaker",
        "rate limit",
        "token bucket",
        "architecture",
        "idempotency",
        "state machine",
        "dlq",
    )

    REASONING_MODELS = {"cloud-pro", "local-27b", "deepseek-v4-pro", "deepseek-reasoner"}

    def __init__(
        self,
        local_model: str = "local-fast",
        econ_model: str = "cloud-econ",
        flagship_model: str = "cloud-flagship",
        has_cloud_econ: bool = True,
        has_cloud_flagship: bool = True,
        long_context_chars: int | None = None,
        local_model_prefixes: tuple[str, ...] = ("local-",),
    ):
        self.local_model = local_model
        self.econ_model = econ_model
        self.flagship_model = flagship_model
        self.has_cloud_econ = has_cloud_econ
        self.has_cloud_flagship = has_cloud_flagship
        # None -> ROUTER_LONG_CONTEXT_CHARS env var (default 12000 chars)
        self.long_context_chars = long_context_chars if long_context_chars is not None else _long_context_from_env()
        self.local_model_prefixes = local_model_prefixes

    def is_local_model(self, model: str) -> bool:
        return model == self.local_model or any(model.startswith(p) for p in self.local_model_prefixes)

    @staticmethod
    def _extract_text(messages: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, str):
                parts.append(c)
            elif isinstance(c, list):
                for p in c:
                    if isinstance(p, dict) and isinstance(p.get("text"), str):
                        parts.append(p["text"])
        return "\n".join(parts)

    def is_complex_task(self, messages: list[dict[str, Any]], task_tier: str | None = None) -> tuple[bool, int]:
        if task_tier and task_tier.lower() in ("complex", "hard", "tier4"):
            return True, 99
        full_text = self._extract_text(messages).lower()
        hits = sum(1 for kw in self.COMPLEX_SIGNALS if kw in full_text)
        # Trigger complex routing on >= 2 interacting engineering constraints or long context
        is_complex = hits >= 2 or len(full_text) > self.long_context_chars
        return is_complex, hits

    def select_model(
        self,
        requested_model: str,
        messages: list[dict[str, Any]],
        sensitivity: str,
        task_tier: str | None = None,
    ) -> tuple[str, str]:
        """Return (selected_model_alias, routing_reason)."""
        explicit = bool(requested_model) and requested_model not in AUTO_MODEL_ALIASES

        # L3 high-sensitivity / semantic confidential data never leaves local domain,
        # even when the client explicitly names a cloud model.
        if sensitivity == "L3_HIGH":
            if explicit and self.is_local_model(requested_model):
                return requested_model, "explicit_local_model"
            if explicit:
                return self.local_model, "l3_high_override_explicit_cloud"
            return self.local_model, "l3_high_sensitivity_local_only"

        if explicit:
            return requested_model, "explicit_model"

        is_complex, hits = self.is_complex_task(messages, task_tier=task_tier)
        if is_complex:
            if self.has_cloud_flagship:
                return self.flagship_model, f"complex_task_flagship(hits={hits})"
            if self.has_cloud_econ:
                return self.econ_model, f"complex_task_econ_fallback(hits={hits})"
            return self.local_model, "complex_task_local_fallback"

        if sensitivity == "L2_REDACTED" and self.has_cloud_econ:
            return self.econ_model, "l2_redacted_cloud_econ"

        return self.local_model, "lightweight_local_default"

    def adjust_request_params(self, selected_model: str, data: dict[str, Any]) -> None:
        """Prevent reasoning models from exhausting small max_tokens budgets on thinking."""
        if selected_model in self.REASONING_MODELS:
            max_tok = data.get("max_tokens")
            if isinstance(max_tok, int) and max_tok < 8192:
                data["max_tokens"] = 8192
