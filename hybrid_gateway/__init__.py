"""Hybrid AI Gateway v0.2.1 - LiteLLM-based security & routing layer."""

from typing import Any

from .redactor import Redactor
from .router import HybridRouter
from .stream_buffer import StreamRestoreBuffer

__version__ = "0.2.1"

__all__ = [
    "Redactor",
    "HybridRouter",
    "StreamRestoreBuffer",
    "SensitiveRedactionGuardrail",
]


def __getattr__(name: str) -> Any:
    # Imported lazily so the pure-Python redactor/router can be used (and tested)
    # without importing litellm.
    if name == "SensitiveRedactionGuardrail":
        from .guardrail import SensitiveRedactionGuardrail

        return SensitiveRedactionGuardrail
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
