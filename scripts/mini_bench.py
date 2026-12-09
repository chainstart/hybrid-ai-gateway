#!/usr/bin/env python3
"""3-task (Easy / Medium / Hard) live end-to-end benchmark via LiteLLM Proxy."""

import json
import re
import time
import urllib.request

BASE_URL = "http://127.0.0.1:4000/v1/chat/completions"
API_KEY = "sk-hybrid-dev-master"


def call_gateway(model: str, prompt: str, max_tokens: int = 1024) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        BASE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    dt = time.perf_counter() - t0
    content = body["choices"][0]["message"]["content"]
    usage = body.get("usage") or {}
    return {
        "actual_model": body.get("model"),
        "latency_s": round(dt, 2),
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "content": content,
    }


def extract_code(text: str, lang: str = "python") -> str:
    m = re.search(rf"```{lang}\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"```\s*\n(.*?)```", text, re.DOTALL)
    return m2.group(1).strip() if m2 else text.strip()


def main():
    # 1. EASY (L2 Redacted -> cloud-econ deepseek-v4-flash)
    p_easy = (
        "从工单提取 JSON 代码块（order_id, phone, urgent）："
        "『订单 ORD-2026-884 异常，请联系客户 13812345678，请加急处理！』"
    )
    r_easy = call_gateway("auto", p_easy, max_tokens=256)
    ok_easy = "13812345678" in r_easy["content"] and "ORD-2026-884" in r_easy["content"]
    print(f"[EASY | {'PASS' if ok_easy else 'FAIL'}] model={r_easy['actual_model']} "
          f"latency={r_easy['latency_s']}s tokens={r_easy['prompt_tokens']}+{r_easy['completion_tokens']} "
          f"| restored_phone={'13812345678' in r_easy['content']}")

    # 2. MEDIUM (L1 Lightweight coding -> local-fast Qwen3.5-9B)
    p_med = (
        "用 Python 实现 `def merge_intervals(intervals: list[list[int]]) -> list[list[int]]:`，"
        "合并所有重叠区间并按左端点升序返回。只输出 Python 代码块。"
    )
    r_med = call_gateway("auto", p_med, max_tokens=512)
    ns: dict = {}
    ok_med = False
    try:
        exec(extract_code(r_med["content"], "python"), ns)
        fn = ns["merge_intervals"]
        assert fn([[1, 3], [2, 6], [8, 10], [15, 18]]) == [[1, 6], [8, 10], [15, 18]]
        assert fn([[1, 4], [4, 5]]) == [[1, 5]]
        ok_med = True
    except Exception as e:
        print("  Med err:", e)
    print(f"[MED  | {'PASS' if ok_med else 'FAIL'}] model={r_med['actual_model']} "
          f"latency={r_med['latency_s']}s tokens={r_med['prompt_tokens']}+{r_med['completion_tokens']}")

    # 3. HARD (Complex concurrency debug -> cloud-flagship deepseek-reasoner)
    p_hard = (
        "分析下面 Python 异步缓存的两个核心隐患（并发竞态与内存泄漏），并给出修复后的完整 `AsyncTTLCache` 类：\n"
        "```python\n"
        "import asyncio, time\n"
        "class AsyncTTLCache:\n"
        "    def __init__(self, ttl: float = 60.0):\n"
        "        self.ttl = ttl\n"
        "        self.store = {}\n"
        "    async def get_or_set(self, key: str, loader):\n"
        "        now = time.time()\n"
        "        if key in self.store:\n"
        "            val, exp = self.store[key]\n"
        "            if now < exp:\n"
        "                return val\n"
        "        val = await loader()\n"
        "        self.store[key] = (val, now + self.ttl)\n"
        "        return val\n"
        "```"
    )
    r_hard = call_gateway("auto", p_hard, max_tokens=4096)
    low = r_hard["content"].lower()
    ok_hard = False
    try:
        ns2: dict = {}
        exec(extract_code(r_hard["content"], "python"), ns2)
        ok_hard = ("lock" in low or "锁" in r_hard["content"]) and ("ttl" in low or "过期" in r_hard["content"] or "evict" in low) and ("AsyncTTLCache" in ns2)
    except Exception as e:
        print("  Hard err:", e)
    print(f"[HARD | {'PASS' if ok_hard else 'FAIL'}] model={r_hard['actual_model']} "
          f"latency={r_hard['latency_s']}s tokens={r_hard['prompt_tokens']}+{r_hard['completion_tokens']}")


if __name__ == "__main__":
    main()
