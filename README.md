# Hybrid AI Gateway (`v0.2.1`)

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
│   │     (X-Sensitivity 只能调高，不能调低)                   │
│   ├─ 3. HybridRouter:                                       │
│   │     • L3_HIGH（含显式指定云端模型的请求）─► local          │
│   │     • 多约束复杂工程 / 长上下文 / X-Task-Tier:complex ─► flagship │
│   │     • L2_REDACTED 已脱敏常规流量 ─► cloud-econ           │
│   │     • 其他轻量默认任务 ─► local-fast                     │
│   ├─ 4. 参数调优 & 脱敏后审计日志 (GATEWAY_AUDIT_LOG)         │
│   └─ 5. 对照表存进程内存 (按 litellm_call_id+随机 nonce, TTL) │
│                                                             │
│  [post_call]                                                │
│   ├─ 非流式: 还原 content 与 tool_calls[].function.arguments │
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
| [hybrid_gateway/redactor.py](hybrid_gateway/redactor.py) | 可逆脱敏引擎：按固定顺序应用正则规则（见下表），另有企业敏感词表、语义绝密标记识别及确定性 HMAC 占位符；同一段文本只替换一次，后续规则不会匹配到已生成的占位符内部。请求头密级只能把检测结果调高。 |
| [hybrid_gateway/router.py](hybrid_gateway/router.py) | 混合路由引擎：基于密级、多约束工程复杂度信号（`COMPLEX_SIGNALS`）与上下文长度（`ROUTER_LONG_CONTEXT_CHARS`，默认 12000 字符）分流；`L3_HIGH` 时即使显式指定云端模型也改走本地（`l3_high_override_explicit_cloud`），指定 `local-*` 模型则照用；为思考型模型自动放宽 `max_tokens`。 |
| [hybrid_gateway/stream_buffer.py](hybrid_gateway/stream_buffer.py) | SSE 流式还原滑动窗口：避免 `<PHONE_a3f9>` 被流式分片切碎导致未还原泄漏。 |
| [hybrid_gateway/guardrail.py](hybrid_gateway/guardrail.py) | LiteLLM `CustomGuardrail` 适配器：串联 `pre_call`、`post_call`、流式迭代器、失败钩子与 JSONL 脱敏审计日志。占位符对照表只保存在 guardrail 实例内存中（键为 `litellm_call_id` + 网关生成的随机 nonce，带 TTL 与容量上限，取用一次即删除）；request `metadata` 只放密级、路由原因、目标模型、实体数和不含原文的 nonce。流式结束时残留的尾段并入带 `finish_reason` 的 chunk，或按上游 chunk 的类型补发，不再发裸 dict。 |
| [config/litellm_config.yaml](config/litellm_config.yaml) | LiteLLM Proxy 模型池与 Guardrail 全局挂载配置。 |
| [scripts/start_gateway.sh](scripts/start_gateway.sh) | 一键加载 `.env` 并启动 LiteLLM Proxy（默认 `127.0.0.1:4000`）。 |
| [scripts/mini_bench.py](scripts/mini_bench.py) | 易/中/难三题端到端网关联调脚本。 |
| [tests/](tests/) | 覆盖脱敏、确定性哈希、路由策略、流式缓冲与 Guardrail 钩子的单元测试。 |

### 脱敏规则与密级

| 标签 | 识别内容 | 密级 |
| :--- | :--- | :--- |
| `PRIVATE_KEY` | PEM 私钥块 `-----BEGIN … PRIVATE KEY-----` 至 END（缺 END 时到文本末尾） | L3 |
| `CONN_STR` | postgres/mysql/mariadb/redis/mongodb/amqp/mssql/oracle 连接串 | L3 |
| `AUTH_TOKEN` | `Bearer <token>`、`Authorization: Basic <…>`（只替换值） | L3 |
| `JWT` | `eyJ…` 开头的三段 base64url | L3 |
| `GITHUB_TOKEN` | `ghp_/gho_/ghs_/ghu_/ghr_`、`github_pat_` | L3 |
| `AWS_KEY` | `AKIA`/`ASIA` + 16 位 Access Key ID | L3 |
| `API_KEY` | `sk-…`、`token_live_…` | L3 |
| `PASSWORD` / `SECRET` | `password/passwd/pwd/密码/口令`、`secret/api_key/access_key/token…` 后接 `:` `=` `：` `是` 的值（只替换值，保留键名；`os.getenv(…)`、`${VAR}`、`None`、`***` 等非字面值不替换） | L3 |
| `ID_CARD` | 18 位身份证号 | L3 |
| `BANK_CARD` | 13–19 位银行卡号（连续或 4-4-4-4 分组），首位 2–6/9，须通过 Luhn 校验 | L2 |
| `USCC` | 统一社会信用代码 | L2 |
| `PHONE` | 大陆手机号，可带 `+86`/`86`/`0086`，可用空格或短横线分隔 | L2 |
| `EMAIL` | 邮箱 | L2 |
| `IPV4` | 10/8、172.16/12、192.168/16 内网地址（完整四段，每段 0–255） | L2 |
| 词表 / 绝密标记 | `DEFAULT_DICT_TERMS` 与 `CONFIDENTIAL_MARKERS` | L2 / L3 |

`X-Sensitivity` 请求头与检测结果取更高一级（L3 > L2 > L1），非法值忽略。

### 安全边界（未覆盖与已知限制）

- **姓名、地址等需要 NER 的实体不识别**：本版只有正则与词表，人名、住址、公司外的机构名都会原样发往云端；有此类数据时请用 `X-Sensitivity: L3_HIGH` 或在客户端侧处理。
- 规则是启发式的：银行卡 Luhn 校验仍有约 10% 的随机长数字误报；键值密码只识别 ASCII 值（中文值、跨行值不识别）；未列出的凭据格式（如各云厂商的其他密钥、Slack/Stripe 令牌、AWS Secret Key 未带键名时）不识别。
- 只脱敏消息文本和历史 `tool_calls` 参数；`tools` 定义、图片/文件附件及 `messages` 以外的请求字段不处理。
- 流式响应只还原 `delta.content`；流式 `tool_calls` 参数中的占位符不还原。非 OpenAI chat 格式的流（如 Anthropic `/v1/messages` 转换路由）未验证。
- 对照表在单个网关进程的内存里：多 worker / 多实例部署时，pre_call 与 post_call 必须落在同一进程（LiteLLM 单请求本身满足）；TTL 过期、容量淘汰或进程重启后，回复中的占位符将保持未还原（宁缺毋泄）。
- 还原后的回复会经过 LiteLLM 的成功日志/回调，若开启了响应内容日志，原文可能出现在回复日志中，需要在 LiteLLM 侧关闭消息内容记录。
- `L3_HIGH` 强制本地依赖 `local-*` 命名约定：把云端模型命名为 `local-…` 会绕过该保护。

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
* `X-Sensitivity: L3_HIGH`：强制锁定本地模型，绝不出域。该头只能调高密级：检测为 `L3_HIGH` 的内容即使带 `X-Sensitivity: L1_PUBLIC` 也仍走本地。
* `X-Task-Tier: complex`：强制路由至云端旗舰模型（前提是不含 `L3_HIGH` 高敏内容）。
* 显式指定 `model`（非 `auto`）时：`L3_HIGH` 内容若指定云端模型会被改路由到 `local-fast`（审计 reason 为 `l3_high_override_explicit_cloud`），指定 `local-*` 模型则照用。

**相关环境变量（见 `.env.example`）：**
* `ROUTER_LONG_CONTEXT_CHARS`：总字符数超过该值的 `auto` 请求视为长上下文、走云端旗舰，默认 `12000`。
* `GATEWAY_MAPPING_TTL_SECONDS` / `GATEWAY_MAPPING_MAX_ENTRIES`：进程内对照表的过期时间（默认 900 秒）与容量上限（默认 10000 条）。
