"""LiteLLM CustomGuardrail integrating reversible redaction and hybrid routing."""

import os
from collections.abc import AsyncGenerator
from typing import Any

from litellm.integrations.custom_guardrail import CustomGuardrail
from litellm.types.guardrails import GuardrailEventHooks

from .redactor import Redactor
from .router import HybridRouter
from .stream_buffer import StreamRestoreBuffer

_META_MAPPING_KEY = "_hybrid_redaction_mapping"
_META_SENSITIVITY_KEY = "_hybrid_sensitivity"
_META_ROUTE_REASON_KEY = "_hybrid_route_reason"


class SensitiveRedactionGuardrail(CustomGuardrail):
    """LiteLLM guardrail for pre-call redaction/routing and post-call restoration."""

    def __init__(self, **kwargs: Any):
        kwargs.setdefault(
            "supported_event_hooks",
            [
                GuardrailEventHooks.pre_call,
                GuardrailEventHooks.post_call,
            ],
        )
        super().__init__(**kwargs)
        self.redactor = Redactor()
        self.router = HybridRouter(
            has_cloud_econ=bool(os.getenv("CLOUD_ECON_API_KEY")),
            has_cloud_flagship=bool(os.getenv("CLOUD_FLAGSHIP_API_KEY")),
        )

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

        redacted_msgs, mapping, sensitivity = self.redactor.redact_messages(messages)
        data["messages"] = redacted_msgs

        requested_model = str(data.get("model", "auto"))
        selected_model, reason = self.router.select_model(
            requested_model=requested_model,
            messages=redacted_msgs,
            sensitivity=sensitivity,
        )
        data["model"] = selected_model

        meta = data.setdefault("metadata", {})
        if isinstance(meta, dict):
            meta[_META_MAPPING_KEY] = mapping
            meta[_META_SENSITIVITY_KEY] = sensitivity
            meta[_META_ROUTE_REASON_KEY] = reason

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
            # Emit remaining buffered text as a final synthetic delta if needed
            yield {"choices": [{"index": 0, "delta": {"content": tail}}]}
