import asyncio
from types import SimpleNamespace

from hybrid_gateway.guardrail import SensitiveRedactionGuardrail


def test_guardrail_pre_and_post_hooks(monkeypatch):
    monkeypatch.setenv("CLOUD_ECON_API_KEY", "dummy-econ")
    monkeypatch.setenv("CLOUD_FLAGSHIP_API_KEY", "dummy-flagship")

    g = SensitiveRedactionGuardrail(guardrail_name="test-guardrail")
    data = {
        "model": "auto",
        "messages": [{"role": "user", "content": "通知 13900001111 订单已发货"}],
    }

    updated = asyncio.run(g.async_pre_call_hook(None, None, data, "acompletion"))
    assert updated["model"] == "cloud-econ"
    assert "13900001111" not in updated["messages"][0]["content"]

    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="已通知 <PHONE_1>"))]
    )
    restored = asyncio.run(g.async_post_call_success_hook(updated, None, fake_resp))
    assert restored.choices[0].message.content == "已通知 13900001111"
