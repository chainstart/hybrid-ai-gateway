#!/usr/bin/env python3
"""Realistic complex engineering benchmark: Async WebhookDispatcher with 10 adversarial tests."""

import asyncio
import json
import re
import time
import urllib.request
from pathlib import Path

PROMPT = """请用 Python 3.11+ 标准库（`asyncio`, `time`, `dataclasses`, `typing` 等，不要引入第三方库）实现一个生产级异步 Webhook 分发器 `WebhookDispatcher`，只输出一个 Python 代码块。

必须严格满足以下接口与全部 5 项业务约束：

1. **数据结构与接口**：
```python
@dataclass
class WebhookEvent:
    event_id: str
    endpoint_url: str
    payload: dict

@dataclass
class DeliveryResult:
    event_id: str
    status: str  # "DELIVERED" | "SKIPPED_DUPLICATE" | "DLQ"
    attempts: int
    reason: str = ""
```
`WebhookDispatcher.__init__(self, sender, max_retries: int = 2, base_delay: float = 0.02, rate_limit_per_sec: float = 100.0, burst: int = 10, cb_threshold: int = 3, cb_cooldown: float = 0.2)`
- `sender` 是一个异步函数：`async def sender(endpoint_url: str, payload: dict) -> int`（返回 HTTP 状态码如 200/400/429/500，也可能抛出 `TimeoutError` 或 `ConnectionError`）。
- 核心方法：`async def dispatch(self, event: WebhookEvent) -> DeliveryResult`
- 属性：`self.dlq: list[dict]`（每条记录至少包含 `event_id`, `attempts`, `reason`）。

2. **幂等去重（含并发防重）**：
- 若 `event_id` 已经 `DELIVERED`，直接返回 `DeliveryResult(event_id, "SKIPPED_DUPLICATE", 0, "duplicate")`；
- 若同一 `event_id` 正在并发投递中，第二个调用不得重复调用 `sender`，等待或直接返回 `SKIPPED_DUPLICATE`。

3. **按 endpoint 独立限流（令牌桶）**：
- 每个 `endpoint_url` 拥有独立令牌桶（初始 `burst` 个令牌，每秒补充 `rate_limit_per_sec` 个），令牌不足时 `await asyncio.sleep(...)` 等待补充；不同 `endpoint_url` 互不阻塞。

4. **分级重试与死信队列（DLQ）**：
- `200 <= code < 300`：投递成功，标记已投递，返回 `DELIVERED`。
- `400 <= code < 500` 且 `code != 429`：客户端不可恢复错误，**禁止重试**，直接进 `self.dlq` 并返回 `DLQ`。
- `code == 429` 或 `code >= 500` 或抛出 `TimeoutError`/`ConnectionError`：最多重试 `max_retries` 次（总尝试次数最多 `1 + max_retries` 次），每次重试前按 `base_delay * (2 ** attempt)` 退避。耗尽后进 `self.dlq` 并返回 `DLQ`。

5. **熔断器（按 endpoint）**：
- 同一 `endpoint_url` 连续最终失败（进入 DLQ）达到 `cb_threshold` 次后打开熔断器；
- 在 `cb_cooldown` 秒内的新请求**不得调用 `sender`**，直接进 `self.dlq` 并返回 `DeliveryResult(event_id, "DLQ", 0, "CIRCUIT_OPEN")`；
- 冷却期结束后允许半开试探，若成功则重置连续失败计数。
"""


def extract_code(text: str) -> str:
    m = re.search(r"```python\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"```\s*\n(.*?)```", text, re.DOTALL)
    return m2.group(1).strip() if m2 else text.strip()


async def run_10_tests(code: str) -> tuple[int, int, list[str]]:
    ns: dict = {}
    failures: list[str] = []
    try:
        exec(code, ns)
        WebhookEvent = ns["WebhookEvent"]
        WebhookDispatcher = ns["WebhookDispatcher"]
    except Exception as e:
        return 0, 10, [f"Compile/Import error: {e}"]

    async def safe_test(name: str, coro):
        try:
            await asyncio.wait_for(coro, timeout=5.0)
            return True
        except Exception as e:
            failures.append(f"{name}: {type(e).__name__}: {e}")
            return False

    passed = 0

    # T1: Normal delivery
    async def t1():
        calls = []
        async def sender(url, payload):
            calls.append(url)
            return 200
        d = WebhookDispatcher(sender)
        r = await d.dispatch(WebhookEvent("e1", "https://a.test", {"x": 1}))
        assert r.status == "DELIVERED" and r.attempts == 1 and len(calls) == 1

    # T2: Duplicate after delivered
    async def t2():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            return 200
        d = WebhookDispatcher(sender)
        await d.dispatch(WebhookEvent("e1", "https://a.test", {}))
        r2 = await d.dispatch(WebhookEvent("e1", "https://a.test", {}))
        assert r2.status == "SKIPPED_DUPLICATE" and calls == 1

    # T3: Concurrent duplicate in-flight
    async def t3():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return 200
        d = WebhookDispatcher(sender)
        r1, r2 = await asyncio.gather(
            d.dispatch(WebhookEvent("e_conc", "https://a.test", {})),
            d.dispatch(WebhookEvent("e_conc", "https://a.test", {})),
        )
        statuses = sorted([r1.status, r2.status])
        assert calls == 1, f"expected 1 call, got {calls}"
        assert statuses == ["DELIVERED", "SKIPPED_DUPLICATE"], f"got {statuses}"

    # T4: 4xx (400) must NOT retry -> direct DLQ
    async def t4():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            return 400
        d = WebhookDispatcher(sender, max_retries=3)
        r = await d.dispatch(WebhookEvent("e400", "https://a.test", {}))
        assert r.status == "DLQ" and calls == 1 and len(d.dlq) == 1

    # T5: 5xx transient -> retry and succeed
    async def t5():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            return 503 if calls < 3 else 200
        d = WebhookDispatcher(sender, max_retries=2, base_delay=0.01)
        r = await d.dispatch(WebhookEvent("e503", "https://a.test", {}))
        assert r.status == "DELIVERED" and r.attempts == 3 and len(d.dlq) == 0

    # T6: 429 rate-limit response -> retry and eventually DLQ if exhausted
    async def t6():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            return 429
        d = WebhookDispatcher(sender, max_retries=2, base_delay=0.005)
        r = await d.dispatch(WebhookEvent("e429", "https://a.test", {}))
        assert r.status == "DLQ" and calls == 3 and r.attempts == 3 and len(d.dlq) == 1

    # T7: TimeoutError exception -> retry and succeed
    async def t7():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("net timeout")
            return 202
        d = WebhookDispatcher(sender, max_retries=2, base_delay=0.005)
        r = await d.dispatch(WebhookEvent("eto", "https://a.test", {}))
        assert r.status == "DELIVERED" and r.attempts == 2

    # T8: Circuit breaker opens after cb_threshold consecutive failures
    async def t8():
        calls = 0
        async def sender(url, payload):
            nonlocal calls
            calls += 1
            return 500
        d = WebhookDispatcher(sender, max_retries=0, cb_threshold=2, cb_cooldown=0.5)
        await d.dispatch(WebhookEvent("f1", "https://cb.test", {}))
        await d.dispatch(WebhookEvent("f2", "https://cb.test", {}))
        before = calls
        r3 = await d.dispatch(WebhookEvent("f3", "https://cb.test", {}))
        assert calls == before, f"circuit open should not call sender (calls={calls})"
        assert r3.status == "DLQ" and "CIRCUIT" in r3.reason.upper()

    # T9: Circuit breaker half-open recovery after cooldown
    async def t9():
        fail = True
        async def sender(url, payload):
            return 500 if fail else 200
        d = WebhookDispatcher(sender, max_retries=0, cb_threshold=2, cb_cooldown=0.06)
        await d.dispatch(WebhookEvent("c1", "https://rec.test", {}))
        await d.dispatch(WebhookEvent("c2", "https://rec.test", {}))
        r_open = await d.dispatch(WebhookEvent("c3", "https://rec.test", {}))
        assert r_open.status == "DLQ"
        await asyncio.sleep(0.08)
        fail = False
        r_ok = await d.dispatch(WebhookEvent("c4", "https://rec.test", {}))
        assert r_ok.status == "DELIVERED"

    # T10: Per-endpoint rate limit isolation (slow endpoint A must not block B)
    async def t10():
        async def sender(url, payload):
            return 200
        d = WebhookDispatcher(sender, rate_limit_per_sec=2.0, burst=1)
        await d.dispatch(WebhookEvent("a1", "https://slow.test", {}))
        t_start = time.perf_counter()
        # slow.test has 0 tokens left, fast.test has full burst=1
        r_fast = await d.dispatch(WebhookEvent("b1", "https://fast.test", {}))
        dt_fast = time.perf_counter() - t_start
        assert r_fast.status == "DELIVERED" and dt_fast < 0.1, f"fast endpoint blocked: {dt_fast:.3f}s"

    for name, fn in [
        ("T1_normal", t1), ("T2_dup", t2), ("T3_concurrent_dup", t3),
        ("T4_4xx_no_retry", t4), ("T5_5xx_retry_ok", t5), ("T6_429_dlq", t6),
        ("T7_timeout_retry", t7), ("T8_cb_open", t8), ("T9_cb_recover", t9),
        ("T10_rate_isolation", t10),
    ]:
        if await safe_test(name, fn()):
            passed += 1

    return passed, 10, failures


def call_model(base_url: str, api_key: str, model: str, max_tokens: int) -> dict:
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    dt = time.perf_counter() - t0
    usage = body.get("usage") or {}
    return {
        "text": body["choices"][0]["message"].get("content") or "",
        "latency_s": round(dt, 2),
        "in_tok": int(usage.get("prompt_tokens") or 0),
        "out_tok": int(usage.get("completion_tokens") or 0),
    }


async def main():
    env = {}
    for l in Path("/home/biostar/work/projects/hybrid-ai-gateway/.env").read_text().splitlines():
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1)
            env[k] = v

    targets = [
        ("Qwen3.5-9B (Local)", env["LOCAL_LLM_BASE_URL"], env["LOCAL_LLM_API_KEY"], "qwen3.5-9b-q4_k_m-local", 4096, 0.0, 0.0),
        ("deepseek-v4-flash", env["CLOUD_ECON_BASE_URL"], env["CLOUD_ECON_API_KEY"], "deepseek-v4-flash", 4096, 1.5, 4.5),
        ("deepseek-chat", env["CLOUD_ECON_BASE_URL"], env["CLOUD_ECON_API_KEY"], "deepseek-chat", 4096, 2.0, 8.0),
        ("deepseek-reasoner", env["CLOUD_ECON_BASE_URL"], env["CLOUD_ECON_API_KEY"], "deepseek-reasoner", 8192, 4.0, 16.0),
    ]

    for name, base, key, model, max_tok, in_p, out_p in targets:
        try:
            res = call_model(base, key, model, max_tok)
            code = extract_code(res["text"])
            passed, total, fails = await run_10_tests(code)
            cost_rmb = (res["in_tok"] * in_p + res["out_tok"] * out_p) / 1_000_000.0
            print(f"\n[{name}] Passed: {passed}/{total} | Time: {res['latency_s']}s | "
                  f"Tokens: {res['in_tok']}+{res['out_tok']} | Cost: ¥{cost_rmb:.5f}")
            for f in fails:
                print(f"  - FAIL: {f}")
        except Exception as e:
            print(f"\n[{name}] ERROR: {e}")


if __name__ == "__main__":
    asyncio.run(main())
