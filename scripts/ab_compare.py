#!/usr/bin/env python3
"""Head-to-head A/B comparison across local 9B, economy cloud, and reasoning/chat models."""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

# Reuse exact 8 tasks and verifiers from llm-lab
sys.path.insert(0, "/home/biostar/work/projects/llm-lab/experiments/hybrid_gateway_poc")
from eval_tasks import TASKS  # noqa: E402


def call_openai_compat(base_url: str, api_key: str, model: str, prompt: str, max_tokens: int = 2048) -> dict:
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=45) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    dt = time.perf_counter() - t0
    usage = body.get("usage") or {}
    content = body["choices"][0]["message"].get("content") or ""
    return {
        "text": content,
        "total_s": round(dt, 2),
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
    }


def main():
    env = {}
    for l in Path("/home/biostar/work/projects/hybrid-ai-gateway/.env").read_text().splitlines():
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1)
            env[k] = v

    # Prices in RMB per 1M tokens (from kaigong/.env reference)
    models = [
        {
            "skip": True, "name": "qwen3.8-flash (Bailian)",
            "base_url": env["BAILIAN_BASE_URL"],
            "api_key": env["BAILIAN_API_KEY"],
            "model": "qwen3.8-flash",
            "in_rmb_m": 0.8,
            "out_rmb_m": 2.7,
        },
        {
            "name": "deepseek-v4-flash",
            "base_url": env["CLOUD_ECON_BASE_URL"],
            "api_key": env["CLOUD_ECON_API_KEY"],
            "model": "deepseek-v4-flash",
            "in_rmb_m": 1.5,
            "out_rmb_m": 4.5,
        },
        {
            "name": "deepseek-chat",
            "base_url": env["CLOUD_ECON_BASE_URL"],
            "api_key": env["CLOUD_ECON_API_KEY"],
            "model": "deepseek-chat",
            "in_rmb_m": 2.0,
            "out_rmb_m": 8.0,
        },
    ]

    all_summaries = []
    for m in models:
        if m.get("skip"): continue
        passed = 0
        tot_s = 0.0
        tot_in = 0
        tot_out = 0
        rows = []
        print(f"\n=== Testing {m['name']} ===")
        for t in TASKS:
            try:
                res = call_openai_compat(m["base_url"], m["api_key"], m["model"], t.prompt)
                ok, detail = t.verifier(res["text"])
            except Exception as e:
                res = {"total_s": 0.0, "prompt_tokens": 0, "completion_tokens": 0}
                ok, detail = False, f"ERR: {e}"
            if ok:
                passed += 1
            tot_s += res["total_s"]
            tot_in += res["prompt_tokens"]
            tot_out += res["completion_tokens"]
            rows.append({
                "task_id": t.task_id,
                "passed": ok,
                "total_s": res["total_s"],
                "in_tok": res["prompt_tokens"],
                "out_tok": res["completion_tokens"],
                "detail": detail,
            })
            print(f"  [{'PASS' if ok else 'FAIL'}] {t.task_id} | {res['total_s']}s | tok={res['prompt_tokens']}+{res['completion_tokens']} | {detail}")

        cost_rmb = (tot_in * m["in_rmb_m"] + tot_out * m["out_rmb_m"]) / 1_000_000.0
        summary = {
            "name": m["name"],
            "passed": passed,
            "total": len(TASKS),
            "total_s": round(tot_s, 2),
            "avg_s": round(tot_s / len(TASKS), 2),
            "tot_in": tot_in,
            "tot_out": tot_out,
            "cost_rmb_8tasks": round(cost_rmb, 6),
            "rows": rows,
        }
        all_summaries.append(summary)
        print(f"Summary: {passed}/{len(TASKS)} | total={tot_s:.2f}s (avg {summary['avg_s']}s) | "
              f"tokens={tot_in}+{tot_out} | cost=¥{cost_rmb:.5f}")

    Path("/home/biostar/work/projects/hybrid-ai-gateway/ab_results.json").write_text(
        json.dumps(all_summaries, ensure_ascii=False, indent=2)
    )


if __name__ == "__main__":
    main()
