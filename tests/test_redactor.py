from hybrid_gateway.redactor import Redactor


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
