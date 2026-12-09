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


def test_redactor_l2_phone_and_org():
    r = Redactor()
    msgs = [{"role": "user", "content": "联系星辰科技张先生 13812345678"}]
    redacted, mapping, sensitivity = r.redact_messages(msgs)

    assert sensitivity == "L2_REDACTED"
    assert "13812345678" not in redacted[0]["content"]
    assert "星辰科技" not in redacted[0]["content"]
    assert r.restore_text(redacted[0]["content"], mapping) == msgs[0]["content"]
