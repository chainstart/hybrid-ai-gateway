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
