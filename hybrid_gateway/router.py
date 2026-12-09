"""Sensitivity- and complexity-aware hybrid model router."""

from typing import Any


class HybridRouter:
    """Selects target LiteLLM model alias (`local-fast`, `cloud-econ`, `cloud-flagship`)."""

    COMPLEX_KEYWORDS = (
        "架构设计",
        "系统设计",
        "竞态",
        "死锁",
        "并发",
        "跨模块",
        "重构整个",
        "distributed",
        "race condition",
        "architecture",
        "idempotency",
        "state machine",
    )

    def __init__(
        self,
        local_model: str = "local-fast",
        econ_model: str = "cloud-econ",
        flagship_model: str = "cloud-flagship",
        has_cloud_econ: bool = True,
        has_cloud_flagship: bool = True,
        long_context_chars: int = 2500,
    ):
        self.local_model = local_model
        self.econ_model = econ_model
        self.flagship_model = flagship_model
        self.has_cloud_econ = has_cloud_econ
        self.has_cloud_flagship = has_cloud_flagship
        self.long_context_chars = long_context_chars

    def select_model(
        self,
        requested_model: str,
        messages: list[dict[str, Any]],
        sensitivity: str,
    ) -> tuple[str, str]:
        """Return (selected_model_alias, routing_reason)."""
        if requested_model and requested_model not in ("auto", "hybrid-auto"):
            return requested_model, "explicit_model"

        if sensitivity == "L3_HIGH":
            return self.local_model, "l3_high_sensitivity_local_only"

        text_parts: list[str] = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, str):
                text_parts.append(c)
            elif isinstance(c, list):
                for p in c:
                    if isinstance(p, dict) and isinstance(p.get("text"), str):
                        text_parts.append(p["text"])
        full_text = "\n".join(text_parts).lower()

        is_complex = len(full_text) > self.long_context_chars or any(
            kw in full_text for kw in self.COMPLEX_KEYWORDS
        )
        if is_complex:
            if self.has_cloud_flagship:
                return self.flagship_model, "complex_task_flagship"
            return self.local_model, "complex_task_local_fallback"

        if sensitivity == "L2_REDACTED" and self.has_cloud_econ:
            return self.econ_model, "l2_redacted_cloud_econ"

        return self.local_model, "lightweight_local_default"
