"""Reversible PII, secret, and internal-schema redaction engine."""

import re
from typing import Any


class Redactor:
    """Scans messages for sensitive entities, masks with placeholders, and restores responses."""

    HIGH_RISK_TAGS = {"CONN_STR", "API_KEY", "ID_CARD"}

    RULES: list[tuple[str, re.Pattern[str]]] = [
        ("CONN_STR", re.compile(r"(?:postgresql|mysql|redis|mongodb)://[^\s'\"]+")),
        ("API_KEY", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|token_live_[A-Za-z0-9]+)\b")),
        ("ID_CARD", re.compile(r"\b[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]\b")),
        ("USCC", re.compile(r"\b[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}\b")),
        ("PHONE", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
        ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
        ("IPV4", re.compile(r"\b(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b")),
    ]

    DEFAULT_DICT_TERMS: list[tuple[str, str]] = [
        ("SCHEMA", "prod_finance_core"),
        ("TABLE", "t_vip_wallet"),
        ("ORG", "星辰科技"),
        ("PROJ", "Project-Phoenix"),
    ]

    def __init__(self, extra_terms: list[tuple[str, str]] | None = None):
        self.dict_terms = sorted(
            self.DEFAULT_DICT_TERMS + (extra_terms or []),
            key=lambda x: len(x[1]),
            reverse=True,
        )

    def redact_text(
        self,
        text: str,
        mapping: dict[str, str],
        counters: dict[str, int],
        found_tags: set[str],
    ) -> str:
        redacted = text

        def replace_with_tag(tag: str, secret: str) -> str:
            found_tags.add(tag)
            for k, v in mapping.items():
                if v == secret:
                    return k
            counters[tag] = counters.get(tag, 0) + 1
            ph = f"<{tag}_{counters[tag]}>"
            mapping[ph] = secret
            return ph

        for tag, pattern in self.RULES:
            redacted = pattern.sub(lambda m, t=tag: replace_with_tag(t, m.group(0)), redacted)

        for tag, term in self.dict_terms:
            if term in redacted:
                ph = replace_with_tag(tag, term)
                redacted = redacted.replace(term, ph)

        return redacted

    def redact_messages(self, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str], str]:
        mapping: dict[str, str] = {}
        counters: dict[str, int] = {}
        found_tags: set[str] = set()
        out_msgs: list[dict[str, Any]] = []

        for msg in messages:
            new_msg = dict(msg)
            content = msg.get("content")
            if isinstance(content, str):
                new_msg["content"] = self.redact_text(content, mapping, counters, found_tags)
            elif isinstance(content, list):
                new_parts = []
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        new_part = dict(part)
                        new_part["text"] = self.redact_text(part["text"], mapping, counters, found_tags)
                        new_parts.append(new_part)
                    else:
                        new_parts.append(part)
                new_msg["content"] = new_parts
            out_msgs.append(new_msg)

        if found_tags & self.HIGH_RISK_TAGS:
            sensitivity = "L3_HIGH"
        elif mapping:
            sensitivity = "L2_REDACTED"
        else:
            sensitivity = "L1_PUBLIC"

        return out_msgs, mapping, sensitivity

    @staticmethod
    def restore_text(text: str, mapping: dict[str, str]) -> str:
        if not mapping or not text:
            return text
        restored = text
        for ph, original in mapping.items():
            restored = restored.replace(ph, original)
        return restored
