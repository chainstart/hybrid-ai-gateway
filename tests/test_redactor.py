import json

import pytest

from hybrid_gateway.redactor import Redactor, luhn_valid, stronger_sensitivity


def _redact(text: str, r: Redactor | None = None):
    r = r or Redactor(hmac_secret="test-secret")
    redacted, mapping, sensitivity = r.redact_messages([{"role": "user", "content": text}])
    out = redacted[0]["content"]
    # Every redaction must be exactly reversible.
    assert Redactor.restore_text(out, mapping) == text
    return out, mapping, sensitivity


def test_redactor_high_sensitivity_and_restore():
    r = Redactor()
    secret_url = "postgresql://admin:Pass123!@10.0.0.5:5432/prod_finance_core"
    msgs = [{"role": "user", "content": f"检查 {secret_url} 和密钥 sk-proj-abcdef1234567890xyz"}]
    redacted, mapping, sensitivity = r.redact_messages(msgs)

    assert sensitivity == "L3_HIGH"
    assert secret_url not in redacted[0]["content"]
    assert "sk-proj-abcdef1234567890xyz" not in redacted[0]["content"]
    assert r.restore_text(redacted[0]["content"], mapping) == msgs[0]["content"]


def test_redactor_deterministic_across_truncated_history():
    r = Redactor(deterministic=True, hmac_secret="test-secret")
    m_full = [
        {"role": "user", "content": "客户1: 13900001111"},
        {"role": "user", "content": "客户2: 13812345678"},
    ]
    m_truncated = [
        {"role": "user", "content": "客户2: 13812345678"},
    ]
    red_full, _, _ = r.redact_messages(m_full)
    red_trunc, _, _ = r.redact_messages(m_truncated)

    # Even after earlier message is dropped, placeholder for 13812345678 stays identical
    assert red_full[1]["content"] == red_trunc[0]["content"]
    assert "<PHONE_" in red_trunc[0]["content"]


def test_redactor_confidential_semantic_marker_forces_l3():
    r = Redactor()
    msgs = [{"role": "user", "content": "这是公司内部绝密商业方案，请帮忙总结要点"}]
    _, _, sensitivity = r.redact_messages(msgs)
    assert sensitivity == "L3_HIGH"


# ---------------------------------------------------------------- IPv4 (regression)


@pytest.mark.parametrize(
    "ip",
    ["10.0.0.5", "10.255.255.254", "172.16.3.4", "172.31.0.1", "192.168.1.10"],
)
def test_internal_ipv4_replaced_as_whole(ip):
    out, mapping, sensitivity = _redact(f"连接 {ip}:22 失败。")
    assert ip not in out
    assert list(mapping.values()) == [ip]
    # Regression: 10.0.0.5 used to become "<IPV4_xxxx>.5"
    assert out.startswith("连接 <IPV4_") and out.endswith(">:22 失败。")
    assert sensitivity == "L2_REDACTED"


@pytest.mark.parametrize(
    "text",
    ["8.8.8.8", "172.32.0.1", "192.169.1.1", "10.0.0.256", "1.10.0.0.5", "版本 10.0.1"],
)
def test_non_internal_or_invalid_ipv4_untouched(text):
    out, mapping, _ = _redact(text)
    assert out == text and not mapping


def test_ipv4_with_chinese_neighbours():
    out, mapping, _ = _redact("服务器10.1.2.3宕机")
    assert out.startswith("服务器<IPV4_") and out.endswith(">宕机")
    assert list(mapping.values()) == ["10.1.2.3"]


# ---------------------------------------------------------------- phone


@pytest.mark.parametrize(
    "phone",
    ["13812345678", "+86 138 1234 5678", "+8613812345678", "86-138-1234-5678", "138-1234-5678", "138 1234 5678"],
)
def test_phone_formats(phone):
    out, mapping, sensitivity = _redact(f"电话{phone}，尽快回电")
    assert list(mapping.values()) == [phone]
    assert "<PHONE_" in out and sensitivity == "L2_REDACTED"


@pytest.mark.parametrize("text", ["订单号 123456789012", "数量 12345678901", "编号 23812345678"])
def test_phone_no_false_positive(text):
    out, mapping, _ = _redact(text)
    assert out == text and not mapping


# ---------------------------------------------------------------- bank card


@pytest.mark.parametrize(
    "card",
    ["6222021234567890128", "4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111", "378282246310005"],
)
def test_bank_card_luhn_valid(card):
    assert luhn_valid(card.replace(" ", "").replace("-", ""))
    out, mapping, sensitivity = _redact(f"卡号{card}请核对")
    assert list(mapping.values()) == [card]
    assert "<BANK_CARD_" in out
    assert sensitivity == "L2_REDACTED"


def test_bank_card_grouped_with_unrelated_trailing_digits():
    out, mapping, _ = _redact("卡 4111 1111 1111 1111 123 元")
    assert list(mapping.values()) == ["4111 1111 1111 1111"]
    assert out.endswith("> 123 元")


@pytest.mark.parametrize(
    "text",
    [
        "订单号 6222021234567890124",  # Luhn fails
        "时间戳 1733740000000",  # starts with 1 -> not a card prefix
        "流水 41111111111111112222",  # 20 digits
    ],
)
def test_bank_card_no_false_positive(text):
    out, mapping, _ = _redact(text)
    assert out == text and not mapping


def test_id_card_not_double_matched_as_bank_card():
    out, mapping, sensitivity = _redact("身份证110101199003071234请核实")
    assert len(mapping) == 1
    assert next(iter(mapping)).startswith("<ID_CARD_")
    assert sensitivity == "L3_HIGH"


# ---------------------------------------------------------------- credentials (L3)


GH_TOKEN = "ghp_" + "A1b2C3d4E5" * 3 + "abcdef"
GH_PAT = "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz"
JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA0abc\nQWERTY123==\n-----END RSA PRIVATE KEY-----"


@pytest.mark.parametrize(
    "secret,tag",
    [
        (GH_TOKEN, "GITHUB_TOKEN"),
        ("gho_" + "x" * 36, "GITHUB_TOKEN"),
        ("ghs_" + "Y" * 36, "GITHUB_TOKEN"),
        (GH_PAT, "GITHUB_TOKEN"),
        ("AKIAIOSFODNN7EXAMPLE", "AWS_KEY"),
        ("ASIA" + "FAKEKEYFORTEST00", "AWS_KEY"),  # 拼接构造的假值，避免被密钥扫描误报
        (JWT, "JWT"),
        (PEM, "PRIVATE_KEY"),
    ],
)
def test_credential_formats_are_l3(secret, tag):
    out, mapping, sensitivity = _redact(f"配置如下:\n{secret}\n请检查")
    assert secret not in out
    assert list(mapping.values()) == [secret]
    assert next(iter(mapping)).startswith(f"<{tag}_")
    assert sensitivity == "L3_HIGH"


def test_unterminated_private_key_is_redacted_to_end():
    text = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAA"
    out, mapping, sensitivity = _redact(text)
    assert out.startswith("<PRIVATE_KEY_") and sensitivity == "L3_HIGH"


def test_bearer_header_keeps_scheme_redacts_value():
    out, mapping, sensitivity = _redact("Authorization: Bearer abcDEF0123456789xyzTOKEN")
    assert out.startswith("Authorization: Bearer <AUTH_TOKEN_")
    assert list(mapping.values()) == ["abcDEF0123456789xyzTOKEN"]
    assert sensitivity == "L3_HIGH"


def test_bearer_with_jwt_is_single_replacement():
    out, mapping, _ = _redact(f"curl -H 'Authorization: Bearer {JWT}'")
    assert len(mapping) == 1 and JWT not in out


@pytest.mark.parametrize(
    "text",
    [
        "ghp_short",  # too short for a GitHub token
        "AKIA1234",  # too short
        "eyJhbGciOi is just a prefix",
        "Bearer tokens are described in RFC 6750",
        "-----BEGIN PUBLIC KEY-----\nMIIBIjAN\n-----END PUBLIC KEY-----",
        "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
    ],
)
def test_credential_no_false_positive(text):
    out, mapping, sensitivity = _redact(text)
    assert out == text and not mapping and sensitivity == "L1_PUBLIC"


# ---------------------------------------------------------------- key=value secrets


@pytest.mark.parametrize(
    "text,value,key_prefix,tag",
    [
        ("password=hunter2", "hunter2", "password=", "PASSWORD"),
        ("db passwd: S3cr3t!x", "S3cr3t!x", "db passwd: ", "PASSWORD"),
        ("pwd=abc123", "abc123", "pwd=", "PASSWORD"),
        ("client_secret = 9f8e7d6c5b", "9f8e7d6c5b", "client_secret = ", "SECRET"),
        ('{"api_key": "xyz 123 abc"}', "xyz 123 abc", '{"api_key": "', "SECRET"),
        ("ACCESS_TOKEN=tok_abcdef", "tok_abcdef", "ACCESS_TOKEN=", "SECRET"),
        ("token：q1w2e3r4", "q1w2e3r4", "token：", "SECRET"),
        ("数据库密码：Abc123!，请保管", "Abc123!", "数据库密码：", "PASSWORD"),
        ("口令是P@ssw0rd 记得改", "P@ssw0rd", "口令是", "PASSWORD"),
        ("aws_secret_access_key=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
         "aws_secret_access_key=", "SECRET"),
    ],
)
def test_kv_secret_value_only(text, value, key_prefix, tag):
    out, mapping, sensitivity = _redact(text)
    assert value not in out
    assert out.startswith(key_prefix + f"<{tag}_")  # key name preserved
    assert list(mapping.values()) == [value]
    assert sensitivity == "L3_HIGH"


@pytest.mark.parametrize(
    "text",
    [
        "你的密码是什么",
        "忘记密码怎么办",
        "max_tokens=8192 的含义",  # 'tokens' is not the 'token' key
        'secret = os.getenv("APP_SECRET")',
        "password = ${DB_PASSWORD}",
        "password: None",
        "password=******",
        "tokenizer: bpe",
    ],
)
def test_kv_secret_no_false_positive(text):
    out, mapping, sensitivity = _redact(text)
    assert out == text and not mapping and sensitivity == "L1_PUBLIC"


def test_kv_value_already_redacted_not_double_replaced():
    out, mapping, _ = _redact("api_key=sk-proj-abcdefghijklmnop12 token=" + JWT)
    assert len(mapping) == 2
    assert {k.split("_")[0] for k in mapping} == {"<API", "<JWT"}


def test_email_with_chinese_neighbours():
    out, mapping, sensitivity = _redact("邮箱abc.def@example.com请查收")
    assert list(mapping.values()) == ["abc.def@example.com"]
    assert sensitivity == "L2_REDACTED"


# ---------------------------------------------------------------- sensitivity floor & tool calls


def test_requested_sensitivity_can_only_raise():
    r = Redactor(hmac_secret="t")
    msgs = [{"role": "user", "content": "密钥 sk-proj-abcdef1234567890xyz"}]
    assert r.redact_messages(msgs, requested_sensitivity="L1_PUBLIC")[2] == "L3_HIGH"
    assert r.redact_messages(msgs, requested_sensitivity="L2_REDACTED")[2] == "L3_HIGH"
    plain = [{"role": "user", "content": "普通文本"}]
    assert r.redact_messages(plain, requested_sensitivity="L3_HIGH")[2] == "L3_HIGH"
    assert r.redact_messages(plain, requested_sensitivity="l2_redacted")[2] == "L2_REDACTED"
    assert r.redact_messages(plain, requested_sensitivity="bogus")[2] == "L1_PUBLIC"
    assert stronger_sensitivity("L2_REDACTED", None, "nope") == "L2_REDACTED"


def test_history_tool_call_arguments_are_redacted():
    r = Redactor(hmac_secret="t")
    msgs = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "sms", "arguments": '{"to": "13812345678"}'}}
            ],
        }
    ]
    red, mapping, sensitivity = r.redact_messages(msgs)
    args = red[0]["tool_calls"][0]["function"]["arguments"]
    assert "13812345678" not in args and sensitivity == "L2_REDACTED"
    assert msgs[0]["tool_calls"][0]["function"]["arguments"] == '{"to": "13812345678"}'  # input untouched


def test_restore_json_text_escapes_originals():
    mapping = {"<PASSWORD_abcd>": 'pa"ss\\word'}
    args = '{"pwd": "<PASSWORD_abcd>"}'
    restored = Redactor.restore_json_text(args, mapping)
    assert json.loads(restored) == {"pwd": 'pa"ss\\word'}
    # not valid JSON -> still escaped as a JSON string fragment
    partial = Redactor.restore_json_text('{"pwd": "<PASSWORD_abcd>"', mapping)
    assert partial == '{"pwd": "pa\\"ss\\\\word"'
