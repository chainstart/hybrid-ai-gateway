import asyncio
from types import SimpleNamespace

from hybrid_gateway.guardrail import SensitiveRedactionGuardrail


def test_guardrail_pre_and_post_hooks(monkeypatch, tmp_path):
    monkeypatch.setenv("CLOUD_ECON_API_KEY", "dummy-econ")
    monkeypatch.setenv("CLOUD_FLAGSHIP_API_KEY", "dummy-flagship")
    audit_file = tmp_path / "audit.jsonl"
    monkeypatch.setenv("GATEWAY_AUDIT_LOG", str(audit_file))

    g = SensitiveRedactionGuardrail(guardrail_name="test-guardrail")
    data = {
        "model": "auto",
        "messages": [{"role": "user", "content": "通知 13900001111 订单已发货"}],
    }

    updated = asyncio.run(g.async_pre_call_hook(None, None, data, "acompletion"))
    assert updated["model"] == "cloud-econ"
    assert "13900001111" not in updated["messages"][0]["content"]

    ph = list(updated["metadata"]["_hybrid_redaction_mapping"].keys())[0]
    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=f"已通知 {ph}"))]
    )
    restored = asyncio.run(g.async_post_call_success_hook(updated, None, fake_resp))
    assert restored.choices[0].message.content == "已通知 13900001111"
    assert audit_file.exists()
    assert "13900001111" not in audit_file.read_text()


def test_guardrail_header_overrides(monkeypatch):
    monkeypatch.setenv("CLOUD_ECON_API_KEY", "dummy-econ")
    monkeypatch.setenv("CLOUD_FLAGSHIP_API_KEY", "dummy-flagship")

    g = SensitiveRedactionGuardrail(guardrail_name="test-guardrail")
    data = {
        "model": "auto",
        "messages": [{"role": "user", "content": "普通文本"}],
        "proxy_server_request": {"headers": {"X-Sensitivity": "L3_HIGH"}},
    }
    updated = asyncio.run(g.async_pre_call_hook(None, None, data, "acompletion"))
    assert updated["model"] == "local-fast"
