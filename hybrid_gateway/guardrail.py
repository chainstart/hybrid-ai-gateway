"""LiteLLM CustomGuardrail integrating deterministic redaction, hybrid routing, and audit logging."""

import json
import os
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from litellm.integrations.custom_guardrail import CustomGuardrail
from litellm.types.guardrails import GuardrailEventHooks

from .redactor import Redactor
from .router import HybridRouter
from .stream_buffer import StreamRestoreBuffer

_META_MAPPING_KEY = "_hybrid_redaction_mapping"
_META_SENSITIVITY_KEY = "_hybrid_sensitivity"
_META_ROUTE_REASON_KEY = "_hybrid_route_reason"
_META_TARGET_MODEL_KEY = "_hybrid_target_model"


class SensitiveRedactionGuardrail(CustomGuardrail):
    """LiteLLM guardrail for pre-call redaction/routing, param tuning, and post-call restoration."""

    def __init__(self, **kwargs: Any):
        kwargs.setdefault(
            "supported_event_hooks",
            [
                GuardrailEventHooks.pre_call,
                GuardrailEventHooks.post_call,
            ],
        )
        super().__init__(**kwargs)
        self.redactor = Redactor(deterministic=True)
        self.router = HybridRouter(
            has_cloud_econ=bool(os.getenv("CLOUD_ECON_API_KEY")),
            has_cloud_flagship=bool(os.getenv("CLOUD_FLAGSHIP_API_KEY")),
        )
        self.audit_log_path = os.getenv("GATEWAY_AUDIT_LOG", "")

    def _write_audit(self, record: dict[str, Any]) -> None:
        if not self.audit_log_path:
            return
        try:
            p = Path(self.audit_log_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass

    @staticmethod
    def _extract_headers(data: dict[str, Any]) -> dict[str, str]:
        raw = data.get("proxy_server_request", {})
        headers = raw.get("headers") if isinstance(raw, dict) else None
        if not isinstance(headers, dict):
            return {}
        return {str(k).lower(): str(v) for k, v in headers.items()}

    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict[str, Any],
        call_type: Any,
    ) -> dict[str, Any]:
        messages = data.get("messages")
        if not isinstance(messages, list):
            return data

        headers = self._extract_headers(data)
        force_sensitivity = headers.get("x-sensitivity")
        task_tier = headers.get("x-task-tier")

        redacted_msgs, mapping, sensitivity = self.redactor.redact_messages(
            messages,
            force_sensitivity=force_sensitivity,
        )
        data["messages"] = redacted_msgs

        requested_model = str(data.get("model", "auto"))
        selected_model, reason = self.router.select_model(
            requested_model=requested_model,
            messages=redacted_msgs,
            sensitivity=sensitivity,
            task_tier=task_tier,
        )
        data["model"] = selected_model
        self.router.adjust_request_params(selected_model, data)

        meta = data.setdefault("metadata", {})
        if isinstance(meta, dict):
            meta[_META_MAPPING_KEY] = mapping
            meta[_META_SENSITIVITY_KEY] = sensitivity
            meta[_META_ROUTE_REASON_KEY] = reason
            meta[_META_TARGET_MODEL_KEY] = selected_model

        self._write_audit({
            "ts": round(time.time(), 3),
            "event": "pre_call",
            "requested_model": requested_model,
            "selected_model": selected_model,
            "reason": reason,
            "sensitivity": sensitivity,
            "redacted_entities": len(mapping),
        })
        return data

    async def async_post_call_success_hook(
        self,
        data: dict[str, Any],
        user_api_key_dict: Any,
        response: Any,
    ) -> Any:
        meta = data.get("metadata") if isinstance(data, dict) else None
        mapping = meta.get(_META_MAPPING_KEY) if isinstance(meta, dict) else None
        if not mapping:
            return response

        choices = getattr(response, "choices", None)
        if not choices:
            return response

        for choice in choices:
            msg = getattr(choice, "message", None)
            content = getattr(msg, "content", None) if msg is not None else None
            if isinstance(content, str):
                msg.content = self.redactor.restore_text(content, mapping)
        return response

    async def async_post_call_streaming_iterator_hook(
        self,
        user_api_key_dict: Any,
        response: Any,
        request_data: dict[str, Any],
    ) -> AsyncGenerator[Any, None]:
        meta = request_data.get("metadata") if isinstance(request_data, dict) else None
        mapping = meta.get(_META_MAPPING_KEY) if isinstance(meta, dict) else None
        buf = StreamRestoreBuffer(mapping or {})

        async for chunk in response:
            if mapping:
                choices = getattr(chunk, "choices", None) or []
                for choice in choices:
                    delta = getattr(choice, "delta", None)
                    content = getattr(delta, "content", None) if delta is not None else None
                    if isinstance(content, str) and content:
                        delta.content = buf.feed(content)
            yield chunk

        tail = buf.flush()
        if tail and mapping:
            yield {"choices": [{"index": 0, "delta": {"content": tail}}]}
