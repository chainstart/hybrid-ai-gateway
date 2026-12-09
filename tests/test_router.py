from hybrid_gateway.router import HybridRouter


def test_router_policies_v2():
    router = HybridRouter(has_cloud_econ=True, has_cloud_flagship=True)

    # L3 high sensitivity -> strictly local even if complex keywords appear
    m1, r1 = router.select_model("auto", [{"role": "user", "content": "架构设计与并发限流"}], "L3_HIGH")
    assert m1 == "local-fast"
    assert r1 == "l3_high_sensitivity_local_only"

    # Multi-constraint engineering prompt (>= 2 signals) -> cloud-flagship (away from 9B)
    m2, r2 = router.select_model(
        "auto",
        [{"role": "user", "content": "实现异步 WebhookDispatcher，支持令牌桶限流、幂等去重、熔断器与死信队列"}],
        "L1_PUBLIC",
    )
    assert m2 == "cloud-flagship"
    assert r2.startswith("complex_task_flagship")

    # Single simple coding task -> local-fast
    m3, r3 = router.select_model("auto", [{"role": "user", "content": "写一个 merge_intervals 函数"}], "L1_PUBLIC")
    assert m3 == "local-fast"
    assert r3 == "lightweight_local_default"

    # L2 redacted lightweight -> cloud-econ
    m4, r4 = router.select_model("auto", [{"role": "user", "content": "回复 <PHONE_a1b2>"}], "L2_REDACTED")
    assert m4 == "cloud-econ"
    assert r4 == "l2_redacted_cloud_econ"


def test_router_relaxes_max_tokens_for_reasoning_models():
    router = HybridRouter()
    data = {"max_tokens": 1024}
    router.adjust_request_params("cloud-pro", data)
    assert data["max_tokens"] == 8192

    data2 = {"max_tokens": 512}
    router.adjust_request_params("local-fast", data2)
    assert data2["max_tokens"] == 512


def test_l3_explicit_cloud_model_is_overridden_to_local():
    router = HybridRouter(has_cloud_econ=True, has_cloud_flagship=True)
    msgs = [{"role": "user", "content": "<API_KEY_ab12>"}]
    for cloud in ("cloud-flagship", "cloud-econ", "cloud-pro", "gpt-4o"):
        m, r = router.select_model(cloud, msgs, "L3_HIGH")
        assert m == "local-fast"
        assert r == "l3_high_override_explicit_cloud"


def test_l3_explicit_local_model_is_kept():
    router = HybridRouter()
    m, r = router.select_model("local-27b", [{"role": "user", "content": "x"}], "L3_HIGH")
    assert (m, r) == ("local-27b", "explicit_local_model")


def test_explicit_model_still_honoured_below_l3():
    router = HybridRouter()
    for sens in ("L1_PUBLIC", "L2_REDACTED"):
        m, r = router.select_model("cloud-pro", [{"role": "user", "content": "x"}], sens)
        assert (m, r) == ("cloud-pro", "explicit_model")


def test_long_context_threshold_default_and_env(monkeypatch):
    monkeypatch.delenv("ROUTER_LONG_CONTEXT_CHARS", raising=False)
    router = HybridRouter()
    assert router.long_context_chars == 12000
    paste = [{"role": "user", "content": "a" * 5000}]
    assert router.select_model("auto", paste, "L1_PUBLIC")[0] == "local-fast"
    long_paste = [{"role": "user", "content": "a" * 12001}]
    assert router.select_model("auto", long_paste, "L1_PUBLIC")[0] == "cloud-flagship"

    monkeypatch.setenv("ROUTER_LONG_CONTEXT_CHARS", "3000")
    assert HybridRouter().long_context_chars == 3000
    assert HybridRouter().select_model("auto", paste, "L1_PUBLIC")[0] == "cloud-flagship"

    for bad in ("abc", "0", "-5", ""):
        monkeypatch.setenv("ROUTER_LONG_CONTEXT_CHARS", bad)
        assert HybridRouter().long_context_chars == 12000

    # explicit constructor argument wins over env
    monkeypatch.setenv("ROUTER_LONG_CONTEXT_CHARS", "3000")
    assert HybridRouter(long_context_chars=500).long_context_chars == 500
