from hybrid_gateway.router import HybridRouter


def test_router_policies():
    router = HybridRouter(has_cloud_econ=True, has_cloud_flagship=True)

    # L3 high sensitivity -> strictly local
    m1, r1 = router.select_model("auto", [{"role": "user", "content": "架构设计"}], "L3_HIGH")
    assert m1 == "local-fast"
    assert r1 == "l3_high_sensitivity_local_only"

    # Complex prompt -> flagship
    m2, r2 = router.select_model("auto", [{"role": "user", "content": "请做分布式支付系统架构设计"}], "L1_PUBLIC")
    assert m2 == "cloud-flagship"
    assert r2 == "complex_task_flagship"

    # L2 redacted lightweight -> cloud-econ
    m3, r3 = router.select_model("auto", [{"role": "user", "content": "回复 <PHONE_1>"}], "L2_REDACTED")
    assert m3 == "cloud-econ"
    assert r3 == "l2_redacted_cloud_econ"

    # L1 lightweight -> local-fast
    m4, r4 = router.select_model("auto", [{"role": "user", "content": "写一个 merge_intervals 函数"}], "L1_PUBLIC")
    assert m4 == "local-fast"
    assert r4 == "lightweight_local_default"
