# Hybrid AI Gateway (`v0.1.0`)

基于 **LiteLLM Proxy** 二开的企业级混合 AI 网关，聚焦解决两个核心问题：
1. **敏感数据保护**：请求出域前自动进行 PII / 秘钥 / 内部库表名脱敏与密级判定（`L3_HIGH` 强制留本地，`L2_REDACTED` 脱敏占位后可走低价云端，返回时精确还原）。
2. **Token 成本控制**：通过大小模型混合路由（轻量/高敏走本地小模型，复杂架构/疑难 Debug 走云端旗舰）+ LiteLLM 原生 Prompt Caching 透传，在保障代码质量与业务可用性的同时大幅降本。

## 架构概览

```text
Client / IDE (OpenAI / Anthropic 兼容)
          │
          ▼
   [ LiteLLM Proxy ]
          │  pre_call / post_call (CustomGuardrail)
          ├──► Redactor (敏感词/PII 识别 + 占位符映射 + 密级判定)
          ├──► HybridRouter (L3 强制本地 | 复杂任务旗舰 | 常规脱敏低价云)
          └──► StreamRestoreBuffer (SSE 流式分片安全还原)
          │
          ├──► local-fast     (本地 llama.cpp / vLLM / Ollama)
          ├──► cloud-econ     (高性价比云端 API，如 DeepSeek)
          └──► cloud-flagship (云端旗舰模型，如 Claude / GPT)
```

## 快速开始

```bash
cp .env.example .env
# 按需填入 CLOUD_ECON_API_KEY / CLOUD_FLAGSHIP_API_KEY

# 运行单元测试
.venv/bin/pytest -v

# 启动网关 (默认监听 127.0.0.1:4000)
bash scripts/start_gateway.sh
```

## 目录结构

- `hybrid_gateway/redactor.py`：可逆敏感数据脱敏与密级判定引擎
- `hybrid_gateway/router.py`：基于密级与复杂度的混合路由策略
- `hybrid_gateway/stream_buffer.py`：SSE 流式响应占位符还原滑动窗口缓冲
- `hybrid_gateway/guardrail.py`：LiteLLM `CustomGuardrail` 插件适配器
- `config/litellm_config.yaml`：LiteLLM Proxy 模型池与 Guardrail 配置文件
- `tests/`：核心模块与 Guardrail 单元测试
