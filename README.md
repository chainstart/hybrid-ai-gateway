# Hybrid AI Gateway (`v0.2.0`)

基于 **LiteLLM Proxy** 二开的企业级混合 AI 网关，面向**企业 AI 应用交付**与**研发团队 AI 编程**两个高频场景，在**敏感数据保护**与 **Token 成本控制**之间提供可落地的工程平衡方案。

---

## 一、 核心设计原则（基于实测经验）

本项目的所有路由与脱敏策略均基于真实本地模型（`Qwen3.5-9B`、`bonsai2-27b`）与商业 API（`DeepSeek-V4.1-Flash` / `deepseek-chat` / `Qwen3.8-Flash`）的基准对比实测得出：

1. **划清本地小模型的能力边界**：
   - 本地 `9B` 关思考模型在结构化提取、SQL 生成、单函数实现、单测与早返回重构上耗时仅 **1~2.5s**，准确率极高且 0 API 费用；
   - 面对**多状态并发交织的复杂工程任务**（如同时包含限流、幂等、熔断、死信队列的异步分发器），`9B` 会直接出现语法错误（`0/10`），必须由路由层自动切走，交由云端强模型承接。
2. **避开“默认思考型 Flash 模型”的成本与延迟陷阱**：
   - 实测表明，默认开启思考链的低价 Flash 模型在常规任务上会输出 3 倍以上的 Token，导致**单价更低但总价更贵、耗时更慢**；而在复杂任务上容易把 `max_tokens` 预算耗尽在思考过程中导致正文截断。
   - 因此网关默认将非思考直出强模型（`deepseek-chat`）作为 `cloud-econ` / `cloud-flagship` 主力，仅在显式调用 `cloud-pro` 等推理模型时自动放宽 `max_tokens`（`>= 8192`）。
3. **确定性脱敏 + 多轮 Prompt Caching 兼容**：
   - 采用基于 `HMAC-SHA256` 截断的**确定性短哈希占位符**（如 `<PHONE_a3f9>`），替代容易在历史裁剪后重排的自增编号（`<PHONE_1>`），确保多轮对话中占位符稳定且不破坏云端前缀缓存。
4. **坦诚的安全边界（防泄密 ≠ 万能脱敏）**：
   - 占位符脱敏保护的是**个人隐私（PII）与基础设施凭证/身份绑定**；涉及公司核心商业方案、核心源码等**语义级机密**，网关通过 `L3_HIGH` 密级判定**强制路由到本地模型，物理不出域**。

---

## 二、 整体架构

```text
Client / IDE (OpenAI / Anthropic 兼容，请求 model="auto")
          │
          ▼
┌─────────────────────────────────────────────────────────────┐
│                   LiteLLM Proxy (Port 4000)                 │
│                                                             │
│  [pre_call] SensitiveRedactionGuardrail                     │
│   ├─ 1. Redactor: 正则 + 词表 + HMAC 占位符 (<PHONE_a3f9>)   │
│   ├─ 2. 密级判定: L3_HIGH / L2_REDACTED / L1_PUBLIC          │
│   ├─ 3. HybridRouter:                                       │
│   │     • L3_HIGH / 绝密标记 / X-Sensitivity:L3_HIGH ─► local │
│   │     • 多约束复杂工程 / 长上下文 / X-Task-Tier:complex ─► flagship │
│   │     • L2_REDACTED 已脱敏常规流量 ─► cloud-econ           │
│   │     • 其他轻量默认任务 ─► local-fast                     │
│   └─ 4. 参数调优 & 脱敏后审计日志 (GATEWAY_AUDIT_LOG)         │
│                                                             │
│  [post_call]                                                │
│   ├─ 非流式: 内存 mapping 精确还原占位符                      │
│   └─ 流式 SSE: StreamRestoreBuffer 滑动窗口防分片截断还原     │
└──────────────┬──────────────────────────┬───────────────────┘
               │                          │
               ▼                          ▼
   [ 本地推理层 (不出域) ]       [ 商业 API 层 (按需/脱敏后) ]
   • local-fast (Qwen3.5-9B)    • cloud-econ (deepseek-chat)
   • local-27b  (bonsai2-27b)   • cloud-bailian (qwen3.8-flash)
                                • cloud-flagship / cloud-pro
```

---

## 三、 目录与模块说明

| 路径 | 说明 |
| :--- | :--- |
| [hybrid_gateway/redactor.py](hybrid_gateway/redactor.py) | 可逆脱敏引擎：支持 7 类正则（连接串/API Key/身份证/信用代码/手机/邮箱/内网 IP）、企业敏感词表、语义绝密标记识别及确定性 HMAC 占位符。 |
| [hybrid_gateway/router.py](hybrid_gateway/router.py) | 混合路由引擎：基于密级、多约束工程复杂度信号（`COMPLEX_SIGNALS`）与上下文长度分流，并为思考型模型自动放宽 `max_tokens`。 |
| [hybrid_gateway/stream_buffer.py](hybrid_gateway/stream_buffer.py) | SSE 流式还原滑动窗口：避免 `<PHONE_a3f9>` 被流式分片切碎导致未还原泄漏。 |
| [hybrid_gateway/guardrail.py](hybrid_gateway/guardrail.py) | LiteLLM `CustomGuardrail` 适配器：串联 `pre_call`、`post_call`、流式迭代器与 JSONL 脱敏审计日志。 |
| [config/litellm_config.yaml](config/litellm_config.yaml) | LiteLLM Proxy 模型池与 Guardrail 全局挂载配置。 |
| [scripts/start_gateway.sh](scripts/start_gateway.sh) | 一键加载 `.env` 并启动 LiteLLM Proxy（默认 `127.0.0.1:4000`）。 |
| [scripts/mini_bench.py](scripts/mini_bench.py) | 易/中/难三题端到端网关联调脚本。 |
| [tests/](tests/) | 覆盖脱敏、确定性哈希、路由策略、流式缓冲与 Guardrail 钩子的单元测试。 |

---

## 四、 快速开始

### 1. 环境准备与配置
```bash
# 1. 创建环境并安装依赖
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 2. 配置环境变量（按需填入商业 API Key）
cp .env.example .env
```

### 2. 运行单元测试
```bash
.venv/bin/pytest -v
```

### 3. 启动网关
```bash
# 确保本地模型服务已在 8000 端口就绪（若使用 local-fast）
bash scripts/start_gateway.sh
```

### 4. 调用示例

**自动混合路由（推荐）：**
```bash
curl -s http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer sk-hybrid-dev-master" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "联系客户 13812345678，回复订单已发货"}]
  }'
```

**通过 HTTP Header 显式控制密级或复杂度：**
* `X-Sensitivity: L3_HIGH`：强制锁定本地模型，绝不出域。
* `X-Task-Tier: complex`：强制路由至云端旗舰模型（前提是不含 `L3_HIGH` 高敏内容）。
