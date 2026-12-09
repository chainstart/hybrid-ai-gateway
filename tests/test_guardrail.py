import asyncio
import json
from types import SimpleNamespace

import pytest

from hybrid_gateway.guardrail import MappingStore, SensitiveRedactionGuardrail

PHONE = "13900001111"
API_KEY = "sk-proj-abcdef1234567890xyz"


@pytest.fixture
def guardrail(monkeypatch):
    monkeypatch.setenv("CLOUD_ECON_API_KEY", "dummy-econ")
    monkeypatch.setenv("CLOUD_FLAGSHIP_API_KEY", "dummy-flagship")
    monkeypatch.delenv("GATEWAY_AUDIT_LOG", raising=False)
    return SensitiveRedactionGuardrail(guardrail_name="test-guardrail")


def _pre(g, data):
    return asyncio.run(g.async_pre_call_hook(None, None, data, "acompletion"))


def _placeholder(g, data, original):
    """Find the placeholder used for ``original`` in the redacted request (test helper)."""
    key = g._store_key(data)
    mapping = g.mapping_store._data[key][1]
    return next(ph for ph, orig in mapping.items() if orig == original)


def test_guardrail_pre_and_post_hooks(monkeypatch, tmp_path, guardrail):
    audit_file = tmp_path / "audit.jsonl"
    guardrail.audit_log_path = str(audit_file)
    data = {
        "model": "auto",
        "litellm_call_id": "call-1",
        "messages": [{"role": "user", "content": f"通知 {PHONE} 订单已发货"}],
    }

    updated = _pre(guardrail, data)
    assert updated["model"] == "cloud-econ"
    assert PHONE not in updated["messages"][0]["content"]

    ph = _placeholder(guardrail, updated, PHONE)
    fake_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=f"已通知 {ph}"))])
    restored = asyncio.run(guardrail.async_post_call_success_hook(updated, None, fake_resp))
    assert restored.choices[0].message.content == f"已通知 {PHONE}"
    assert audit_file.exists()
    assert PHONE not in audit_file.read_text()
    # one-shot: mapping released after restoration
    assert len(guardrail.mapping_store) == 0


def test_metadata_never_contains_originals(guardrail):
    data = {
        "model": "auto",
        "litellm_call_id": "call-meta",
        "metadata": {"user_tag": "x"},
        "messages": [{"role": "user", "content": f"电话 {PHONE}，密钥 {API_KEY}"}],
    }
    updated = _pre(guardrail, data)
    meta = updated["metadata"]
    dumped = json.dumps(meta, ensure_ascii=False)
    assert PHONE not in dumped and API_KEY not in dumped
    assert "_hybrid_redaction_mapping" not in meta
    assert meta["_hybrid_sensitivity"] == "L3_HIGH"
    assert meta["_hybrid_redacted_entities"] == 2
    assert meta["_hybrid_route_reason"] == "l3_high_sensitivity_local_only"
    assert meta["user_tag"] == "x"
    # nothing else in the request dict carries the originals either
    assert PHONE not in json.dumps(updated, ensure_ascii=False, default=str)
    assert len(guardrail.mapping_store) == 1


def test_call_id_missing_is_generated(guardrail):
    data = {"model": "auto", "messages": [{"role": "user", "content": f"电话 {PHONE}"}]}
    updated = _pre(guardrail, data)
    assert updated["litellm_call_id"]
    assert guardrail._store_key(updated) is not None


def test_reused_call_id_does_not_cross_requests(guardrail):
    a = _pre(guardrail, {"model": "auto", "litellm_call_id": "dup", "messages": [{"role": "user", "content": "电话 13900001111"}]})
    b = _pre(guardrail, {"model": "auto", "litellm_call_id": "dup", "messages": [{"role": "user", "content": "电话 13812345678"}]})
    assert len(guardrail.mapping_store) == 2
    ph_a = _placeholder(guardrail, a, "13900001111")
    # A response for request b that echoes a's placeholder must not be restored with a's data.
    resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=ph_a))])
    asyncio.run(guardrail.async_post_call_success_hook(b, None, resp))
    assert resp.choices[0].message.content == ph_a


def test_client_injected_mapping_ref_is_ignored(guardrail):
    a = _pre(guardrail, {"model": "auto", "litellm_call_id": "c-a", "messages": [{"role": "user", "content": "电话 13900001111"}]})
    stolen_ref = a["metadata"]["_hybrid_mapping_ref"]
    b = _pre(
        guardrail,
        {
            "model": "auto",
            "litellm_call_id": "c-a",
            "metadata": {"_hybrid_mapping_ref": stolen_ref, "_hybrid_redaction_mapping": {"<X_1>": "y"}},
            "messages": [{"role": "user", "content": "普通问题"}],
        },
    )
    assert "_hybrid_mapping_ref" not in b["metadata"]
    assert "_hybrid_redaction_mapping" not in b["metadata"]


def test_guardrail_header_overrides(guardrail):
    data = {
        "model": "auto",
        "messages": [{"role": "user", "content": "普通文本"}],
        "proxy_server_request": {"headers": {"X-Sensitivity": "L3_HIGH"}},
    }
    updated = _pre(guardrail, data)
    assert updated["model"] == "local-fast"


@pytest.mark.parametrize("header", ["L1_PUBLIC", "L2_REDACTED", "garbage"])
def test_header_cannot_downgrade_detected_l3(guardrail, header):
    data = {
        "model": "auto",
        "messages": [{"role": "user", "content": f"用这个密钥 {API_KEY} 调接口"}],
        "proxy_server_request": {"headers": {"X-Sensitivity": header}},
    }
    updated = _pre(guardrail, data)
    assert updated["model"] == "local-fast"
    assert updated["metadata"]["_hybrid_sensitivity"] == "L3_HIGH"


def test_header_can_raise_l1_to_l2(guardrail):
    data = {
        "model": "auto",
        "messages": [{"role": "user", "content": "写一个 merge_intervals 函数"}],
        "proxy_server_request": {"headers": {"x-sensitivity": "l2_redacted"}},
    }
    updated = _pre(guardrail, data)
    assert updated["metadata"]["_hybrid_sensitivity"] == "L2_REDACTED"
    assert updated["model"] == "cloud-econ"


def test_explicit_cloud_model_cannot_bypass_l3(guardrail):
    data = {"model": "cloud-flagship", "messages": [{"role": "user", "content": f"password=hunter2 key {API_KEY}"}]}
    updated = _pre(guardrail, data)
    assert updated["model"] == "local-fast"
    assert updated["metadata"]["_hybrid_route_reason"] == "l3_high_override_explicit_cloud"


def test_explicit_local_model_kept_for_l3(guardrail):
    data = {"model": "local-27b", "messages": [{"role": "user", "content": f"key {API_KEY}"}]}
    updated = _pre(guardrail, data)
    assert updated["model"] == "local-27b"


def test_non_stream_tool_call_arguments_restored(guardrail):
    data = {"model": "auto", "litellm_call_id": "tc", "messages": [{"role": "user", "content": f"给 {PHONE} 发短信"}]}
    updated = _pre(guardrail, data)
    ph = _placeholder(guardrail, updated, PHONE)
    fn = SimpleNamespace(name="send_sms", arguments=json.dumps({"to": ph, "text": "hi"}))
    msg = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id="c1", type="function", function=fn)])
    resp = SimpleNamespace(choices=[SimpleNamespace(message=msg)])
    asyncio.run(guardrail.async_post_call_success_hook(updated, None, resp))
    assert json.loads(fn.arguments) == {"to": PHONE, "text": "hi"}
    assert msg.content is None


def test_failure_hook_releases_mapping(guardrail):
    updated = _pre(guardrail, {"model": "auto", "litellm_call_id": "f", "messages": [{"role": "user", "content": f"电话 {PHONE}"}]})
    assert len(guardrail.mapping_store) == 1
    asyncio.run(
        guardrail.async_post_call_failure_hook(
            request_data=updated, original_exception=RuntimeError("x"), user_api_key_dict=None
        )
    )
    assert len(guardrail.mapping_store) == 0


def test_mapping_store_ttl_and_capacity():
    now = [0.0]
    store = MappingStore(ttl_seconds=10, max_entries=2, clock=lambda: now[0])
    store.put(("a", "1"), {"<P_1>": "x"})
    store.put(("b", "1"), {"<P_2>": "y"})
    store.put(("c", "1"), {"<P_3>": "z"})  # evicts oldest ("a")
    assert len(store) == 2
    assert store.pop(("a", "1")) is None
    now[0] = 11.0  # past TTL
    assert store.pop(("b", "1")) is None
    assert len(store) == 0


# ---------------------------------------------------------------- streaming


class FakeChunk:
    """Mimics litellm ModelResponseStream's constructor contract (dict choices accepted)."""

    def __init__(self, choices=None, id=None, created=None, model=None):
        self.id = id
        self.created = created
        self.model = model
        self.choices = []
        for c in choices or []:
            if isinstance(c, dict):
                d = c.get("delta") or {}
                c = SimpleNamespace(
                    index=c.get("index", 0),
                    finish_reason=c.get("finish_reason"),
                    delta=SimpleNamespace(content=d.get("content"), tool_calls=None),
                )
            self.choices.append(c)


def _chunk(text, finish=None, index=0):
    return FakeChunk(
        id="resp-1",
        created=1,
        model="cloud-econ",
        choices=[{"index": index, "delta": {"content": text}, "finish_reason": finish}],
    )


async def _agen(items):
    for it in items:
        yield it


def _run_stream(g, request_data, chunks):
    async def collect():
        return [c async for c in g.async_post_call_streaming_iterator_hook(None, _agen(chunks), request_data)]

    return asyncio.run(collect())


def _text(chunks):
    return "".join(ch.delta.content or "" for c in chunks for ch in c.choices)


def test_stream_restores_split_placeholder_and_merges_into_finish_chunk(guardrail):
    updated = _pre(guardrail, {"model": "auto", "litellm_call_id": "s1", "messages": [{"role": "user", "content": f"电话 {PHONE}"}]})
    ph = _placeholder(guardrail, updated, PHONE)
    chunks = [_chunk("请联系 "), _chunk(ph[:4]), _chunk(ph[4:]), _chunk(" 好的"), _chunk(None, finish="stop")]
    out = _run_stream(guardrail, updated, chunks)
    assert _text(out) == f"请联系 {PHONE} 好的"
    assert len(out) == len(chunks)
    assert all(isinstance(c, FakeChunk) for c in out)


def test_stream_tail_without_finish_reason_uses_chunk_type(guardrail):
    updated = _pre(guardrail, {"model": "auto", "litellm_call_id": "s2", "messages": [{"role": "user", "content": f"电话 {PHONE}"}]})
    ph = _placeholder(guardrail, updated, PHONE)
    # Stream ends while a partial placeholder prefix is still held back.
    chunks = [_chunk("结尾 "), _chunk(ph[:5])]
    out = _run_stream(guardrail, updated, chunks)
    assert len(out) == 3
    tail = out[-1]
    assert not isinstance(tail, dict)
    assert isinstance(tail, FakeChunk)
    assert tail.id == "resp-1" and tail.choices[0].delta.content == ph[:5]
    assert _text(out) == "结尾 " + ph[:5]


def test_stream_without_mapping_passes_through(guardrail):
    updated = _pre(guardrail, {"model": "auto", "messages": [{"role": "user", "content": "普通问题"}]})
    chunks = [_chunk("a <b"), _chunk("c>")]
    out = _run_stream(guardrail, updated, chunks)
    assert out == chunks and _text(out) == "a <bc>"


def test_stream_tail_with_real_litellm_chunk_type(guardrail):
    types_utils = pytest.importorskip("litellm.types.utils")
    ModelResponseStream = types_utils.ModelResponseStream
    updated = _pre(guardrail, {"model": "auto", "litellm_call_id": "s3", "messages": [{"role": "user", "content": f"电话 {PHONE}"}]})
    ph = _placeholder(guardrail, updated, PHONE)
    chunks = [
        ModelResponseStream(id="r", model="m", choices=[{"index": 0, "delta": {"content": "号码 "}}]),
        ModelResponseStream(id="r", model="m", choices=[{"index": 0, "delta": {"content": ph[:5]}}]),
    ]
    out = _run_stream(guardrail, updated, chunks)
    assert isinstance(out[-1], ModelResponseStream)
    assert out[-1].choices[0].delta.content == ph[:5]
