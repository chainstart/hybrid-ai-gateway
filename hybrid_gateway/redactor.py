"""Reversible PII, secret, and internal-schema redaction engine (v0.2.1).

Supports deterministic HMAC short-hash placeholders (e.g. <PHONE_a3f9>) so
multi-turn history truncation/reordering never breaks placeholder numbering
or invalidates upstream Prompt Caching prefixes.

Rules are applied in order on the progressively redacted text, so an earlier
rule (e.g. a connection string or a JWT) consumes its whole span before later,
narrower rules (e-mail, IP, key=value) can see a fragment of it. Later rules
never match inside an already emitted placeholder.

Names and postal addresses need NER and are NOT covered by this module.
"""

import hashlib
import hmac
import json
import os
import re
from collections.abc import Callable
from typing import Any

SENSITIVITY_RANK: dict[str, int] = {"L1_PUBLIC": 1, "L2_REDACTED": 2, "L3_HIGH": 3}

# Matches any placeholder this module can emit (incl. the rare collision suffix "x").
PLACEHOLDER_RE = re.compile(r"<[A-Za-z][A-Za-z0-9_]*_[0-9a-fx]+>")

_NOT_ALNUM_BEFORE = r"(?<![0-9A-Za-z])"
_NOT_ALNUM_AFTER = r"(?![0-9A-Za-z])"
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"


def luhn_valid(digits: str) -> bool:
    """Luhn (mod 10) checksum used by payment card numbers."""
    if not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def stronger_sensitivity(*levels: str | None) -> str:
    """Return the highest valid level among ``levels`` (L3 > L2 > L1); invalid values are ignored."""
    best = "L1_PUBLIC"
    for lv in levels:
        norm = lv.strip().upper() if isinstance(lv, str) else None
        if norm in SENSITIVITY_RANK and SENSITIVITY_RANK[norm] > SENSITIVITY_RANK[best]:
            best = norm
    return best


# A validator receives the match and returns the absolute (start, end) span to
# replace, or None to leave the match untouched.
Validator = Callable[[re.Match[str]], tuple[int, int] | None]


def _whole(m: re.Match[str]) -> tuple[int, int] | None:
    return m.span()


def _bank_card_span(m: re.Match[str]) -> tuple[int, int] | None:
    text = m.group(0)
    digits = re.sub(r"\D", "", text)
    if 13 <= len(digits) <= 19 and luhn_valid(digits):
        return m.span()
    # Grouped 4-4-4-4 followed by an unrelated trailing 3-digit group: try the 16-digit head.
    groups = re.split(r"[ -]", text)
    if len(groups) == 5:
        head = "".join(groups[:4])
        if luhn_valid(head):
            return m.start(), m.start() + len(" ".join(groups[:4]))
    return None


_KV_SKIP_VALUES = {"none", "null", "nil", "true", "false", "undefined", "xxx", "xxxx", "******", "***", "..."}


def _kv_value_span(m: re.Match[str]) -> tuple[int, int] | None:
    for g in ("vq", "vs", "vu"):
        if m.group(g) is not None:
            start, end = m.span(g)
            break
    else:
        return None
    # Unquoted values run to the next whitespace / quote / non-ASCII char. Trailing
    # punctuation is deliberately kept inside the secret: trimming it could leave
    # the last character(s) of a real password in clear text.
    value = m.string[start:end]
    if not value or value.lower() in _KV_SKIP_VALUES or set(value) <= {"*", "x", "X", "."}:
        return None
    # Code expressions / env references (os.getenv("X"), ${DB_PASS}, cfg["pwd"]) are not literal secrets.
    if g == "vu" and any(c in value for c in "()[]{}$"):
        return None
    return start, end


def _group_v_span(m: re.Match[str]) -> tuple[int, int] | None:
    return m.span("v")


_KV_KEYS = (
    r"password|passwd|pwd|"
    r"secret[_-]?access[_-]?key|secret[_-]?key|secret|"
    r"api[_-]?key|access[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|auth[_-]?token|token|"
    r"密码|口令"
)


class Redactor:
    """Scans messages for sensitive entities, masks with placeholders, and restores responses."""

    # Credentials / identity bindings / semantic confidentiality -> L3_HIGH (local only).
    HIGH_RISK_TAGS = {
        "CONN_STR",
        "PRIVATE_KEY",
        "AUTH_TOKEN",
        "JWT",
        "GITHUB_TOKEN",
        "AWS_KEY",
        "API_KEY",
        "PASSWORD",
        "SECRET",
        "ID_CARD",
        "CONFIDENTIAL",
    }

    # (tag, pattern, validator). Order matters: broad credential spans first, then
    # key=value secrets, then identity numbers, then contact data / network info.
    RULES: list[tuple[str, re.Pattern[str], Validator]] = [
        (
            "PRIVATE_KEY",
            re.compile(
                r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
                r"[\s\S]*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----|\Z)"
            ),
            _whole,
        ),
        (
            "CONN_STR",
            re.compile(
                r"(?i)(?<![A-Za-z0-9+])(?:postgres(?:ql)?|mysql|mariadb|redis|rediss|mongodb(?:\+srv)?"
                r"|amqps?|mssql|sqlserver|oracle)(?:\+[a-z0-9]+)?://[^\s'\"<>]+"
            ),
            _whole,
        ),
        (
            "AUTH_TOKEN",
            re.compile(
                r"(?i)(?:(?<![A-Za-z0-9])Bearer|Authorization\s*[\"']?\s*[:=]\s*[\"']?\s*Basic)\s+"
                r"(?P<v>[A-Za-z0-9\-._~+/]{16,}=*)"
            ),
            _group_v_span,
        ),
        (
            "JWT",
            re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*(?![A-Za-z0-9_-])"),
            _whole,
        ),
        (
            "GITHUB_TOKEN",
            re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})(?![A-Za-z0-9_])"),
            _whole,
        ),
        (
            "AWS_KEY",
            re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])"),
            _whole,
        ),
        (
            "API_KEY",
            re.compile(r"(?<![A-Za-z0-9_-])(?:sk-[A-Za-z0-9_-]{16,}|token_live_[A-Za-z0-9]+)(?![A-Za-z0-9_-])"),
            _whole,
        ),
        (
            # key=value secrets: only the value is replaced, the key name is kept.
            "KV_SECRET",
            re.compile(
                r"(?i)(?<![A-Za-z0-9])(?P<k>" + _KV_KEYS + r")[\"']?\s*(?:[:=：]|是)\s*"
                r"(?!<[A-Za-z][A-Za-z0-9_]*_[0-9a-fx]+>)"
                r"(?:\"(?P<vq>[^\"\n]+)\"|'(?P<vs>[^'\n]+)'|(?P<vu>[!#-&(-~]+))"
            ),
            _kv_value_span,
        ),
        (
            "ID_CARD",
            re.compile(
                _NOT_ALNUM_BEFORE
                + r"[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]"
                + _NOT_ALNUM_AFTER
            ),
            _whole,
        ),
        (
            "BANK_CARD",
            re.compile(
                _NOT_ALNUM_BEFORE
                + r"(?:[2-69]\d{12,18}"  # contiguous 13-19 digits
                + r"|[2-69]\d{3}(?:[ -]\d{4}){3}(?:[ -]\d{3})?"  # 4-4-4-4[-3]
                + r"|3\d{3}[ -]\d{6}[ -]\d{5})"  # 4-6-5 (Amex)
                + _NOT_ALNUM_AFTER
            ),
            _bank_card_span,
        ),
        (
            "USCC",
            re.compile(_NOT_ALNUM_BEFORE + r"[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}" + _NOT_ALNUM_AFTER),
            _whole,
        ),
        (
            "PHONE",
            re.compile(r"(?<![\d+])(?:(?:\+|00)?86[ -]?)?1[3-9]\d(?:[ -]?\d{4}){2}(?!\d)"),
            _whole,
        ),
        (
            "EMAIL",
            re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9-])"),
            _whole,
        ),
        (
            "IPV4",
            re.compile(
                r"(?<![\d.])(?:10\.{o}\.{o}\.{o}|172\.(?:1[6-9]|2\d|3[01])\.{o}\.{o}|192\.168\.{o}\.{o})(?!\.?\d)".format(
                    o=_OCTET
                )
            ),
            _whole,
        ),
    ]

    _PASSWORD_KEYS = {"password", "passwd", "pwd", "密码", "口令"}

    DEFAULT_DICT_TERMS: list[tuple[str, str]] = [
        ("SCHEMA", "prod_finance_core"),
        ("TABLE", "t_vip_wallet"),
        ("ORG", "星辰科技"),
        ("PROJ", "Project-Phoenix"),
    ]

    CONFIDENTIAL_MARKERS: tuple[str, ...] = (
        "内部绝密",
        "核心商业方案",
        "核心源码",
        "STRICT_LOCAL",
        "CONFIDENTIAL",
    )

    def __init__(
        self,
        extra_terms: list[tuple[str, str]] | None = None,
        deterministic: bool = True,
        hmac_secret: str | None = None,
    ):
        self.dict_terms = sorted(
            self.DEFAULT_DICT_TERMS + (extra_terms or []),
            key=lambda x: len(x[1]),
            reverse=True,
        )
        self.deterministic = deterministic
        secret_str = hmac_secret or os.getenv("REDACTION_HMAC_SECRET", "hybrid-gateway-dev-salt")
        self._secret = secret_str.encode("utf-8")

    def _make_placeholder(self, tag: str, secret: str, counters: dict[str, int]) -> str:
        if self.deterministic:
            digest = hmac.new(self._secret, f"{tag}:{secret}".encode("utf-8"), hashlib.sha256).hexdigest()[:4]
            return f"<{tag}_{digest}>"
        counters[tag] = counters.get(tag, 0) + 1
        return f"<{tag}_{counters[tag]}>"

    def _tag_for(self, rule_tag: str, m: re.Match[str]) -> str:
        if rule_tag == "KV_SECRET":
            return "PASSWORD" if m.group("k").lower() in self._PASSWORD_KEYS else "SECRET"
        return rule_tag

    def redact_text(
        self,
        text: str,
        mapping: dict[str, str],
        counters: dict[str, int],
        found_tags: set[str],
    ) -> str:
        redacted = text

        for marker in self.CONFIDENTIAL_MARKERS:
            if marker in redacted:
                found_tags.add("CONFIDENTIAL")

        def replace_with_tag(tag: str, secret: str) -> str:
            found_tags.add(tag)
            for k, v in mapping.items():
                if v == secret:
                    return k
            ph = self._make_placeholder(tag, secret, counters)
            # Handle rare 4-hex hash collision in deterministic mode
            while ph in mapping and mapping[ph] != secret:
                ph = f"{ph[:-1]}x>"
            mapping[ph] = secret
            return ph

        for rule_tag, pattern, validator in self.RULES:

            def _sub(m: re.Match[str], rule_tag: str = rule_tag, validator: Validator = validator) -> str:
                span = validator(m)
                if span is None:
                    return m.group(0)
                s, e = span
                src = m.string
                ph = replace_with_tag(self._tag_for(rule_tag, m), src[s:e])
                return src[m.start() : s] + ph + src[e : m.end()]

            redacted = pattern.sub(_sub, redacted)

        for tag, term in self.dict_terms:
            if term in redacted:
                ph = replace_with_tag(tag, term)
                redacted = redacted.replace(term, ph)

        return redacted

    def redact_messages(
        self,
        messages: list[dict[str, Any]],
        requested_sensitivity: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str], str]:
        """Redact all text content (and historical tool-call arguments).

        ``requested_sensitivity`` (e.g. from an ``X-Sensitivity`` header) can only
        raise the detected level, never lower it; invalid values are ignored.
        """
        mapping: dict[str, str] = {}
        counters: dict[str, int] = {}
        found_tags: set[str] = set()
        out_msgs: list[dict[str, Any]] = []

        def red(s: str) -> str:
            return self.redact_text(s, mapping, counters, found_tags)

        for msg in messages:
            if not isinstance(msg, dict):
                out_msgs.append(msg)
                continue
            new_msg = dict(msg)
            content = msg.get("content")
            if isinstance(content, str):
                new_msg["content"] = red(content)
            elif isinstance(content, list):
                new_parts = []
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        new_part = dict(part)
                        new_part["text"] = red(part["text"])
                        new_parts.append(new_part)
                    else:
                        new_parts.append(part)
                new_msg["content"] = new_parts
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                new_calls = []
                for tc in tool_calls:
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                        new_tc = dict(tc)
                        new_tc["function"] = {**fn, "arguments": red(fn["arguments"])}
                        new_calls.append(new_tc)
                    else:
                        new_calls.append(tc)
                new_msg["tool_calls"] = new_calls
            out_msgs.append(new_msg)

        if found_tags & self.HIGH_RISK_TAGS:
            detected = "L3_HIGH"
        elif mapping:
            detected = "L2_REDACTED"
        else:
            detected = "L1_PUBLIC"

        return out_msgs, mapping, stronger_sensitivity(detected, requested_sensitivity)

    @staticmethod
    def restore_text(text: str, mapping: dict[str, str]) -> str:
        if not mapping or not text:
            return text
        return PLACEHOLDER_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)

    @classmethod
    def restore_json_text(cls, text: str, mapping: dict[str, str]) -> str:
        """Restore placeholders inside a JSON document (e.g. tool-call arguments).

        Originals may contain quotes/backslashes, so restoration happens on the
        parsed structure and is re-serialised; if the text is not valid JSON the
        originals are inserted JSON-string-escaped (placeholders are expected to
        sit inside string literals).
        """
        if not mapping or not text or not PLACEHOLDER_RE.search(text):
            return text
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return PLACEHOLDER_RE.sub(
                lambda m: json.dumps(mapping[m.group(0)], ensure_ascii=False)[1:-1]
                if m.group(0) in mapping
                else m.group(0),
                text,
            )

        def walk(o: Any) -> Any:
            if isinstance(o, str):
                return cls.restore_text(o, mapping)
            if isinstance(o, list):
                return [walk(x) for x in o]
            if isinstance(o, dict):
                return {walk(k): walk(v) for k, v in o.items()}
            return o

        return json.dumps(walk(obj), ensure_ascii=False)
