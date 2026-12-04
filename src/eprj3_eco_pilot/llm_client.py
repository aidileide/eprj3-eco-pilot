"""统一多模型适配层：基于 OpenAI-compatible 协议支持 12 家主流模型厂商横向评测。"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field


class ProviderSpec(BaseModel):
    """单个大模型厂商接口预设。"""

    id: str
    vendor: str
    base_url: str
    env_key: str
    default_model: str
    requires_api_key: bool = True
    notes: str = ""


BUILTIN_PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        id="openai",
        vendor="OpenAI",
        base_url="https://api.openai.com/v1",
        env_key="OPENAI_API_KEY",
        default_model="gpt-4o-mini",
        notes="官方 Chat Completions 接口",
    ),
    ProviderSpec(
        id="anthropic-compat",
        vendor="Anthropic (OpenAI 兼容网关)",
        base_url="https://api.anthropic.com/v1",
        env_key="ANTHROPIC_API_KEY",
        default_model="claude-3-5-sonnet-latest",
        notes="支持官方兼容层或 ANTHROPIC_BASE_URL 代理",
    ),
    ProviderSpec(
        id="gemini",
        vendor="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        env_key="GEMINI_API_KEY",
        default_model="gemini-2.5-flash",
        notes="Google 官方 OpenAI 兼容端点",
    ),
    ProviderSpec(
        id="deepseek",
        vendor="DeepSeek (深度求索)",
        base_url="https://api.deepseek.com/v1",
        env_key="DEEPSEEK_API_KEY",
        default_model="deepseek-chat",
        notes="高性价比代码与结构化 JSON 输出",
    ),
    ProviderSpec(
        id="qwen",
        vendor="阿里云百炼 (Qwen)",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        env_key="DASHSCOPE_API_KEY",
        default_model="qwen-plus",
        notes="DashScope 兼容模式",
    ),
    ProviderSpec(
        id="glm",
        vendor="智谱 AI (GLM)",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        env_key="ZHIPUAI_API_KEY",
        default_model="glm-4-plus",
        notes="智谱开放平台 V4 接口",
    ),
    ProviderSpec(
        id="kimi",
        vendor="月之暗面 (Kimi / Moonshot)",
        base_url="https://api.moonshot.cn/v1",
        env_key="MOONSHOT_API_KEY",
        default_model="moonshot-v1-8k",
        notes="支持长上下文工程分析",
    ),
    ProviderSpec(
        id="doubao",
        vendor="字节火山引擎 (Doubao)",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        env_key="ARK_API_KEY",
        default_model="doubao-pro-32k",
        notes="需配合火山方舟接入点或模型名",
    ),
    ProviderSpec(
        id="minimax",
        vendor="MiniMax",
        base_url="https://api.minimax.chat/v1",
        env_key="MINIMAX_API_KEY",
        default_model="MiniMax-Text-01",
        notes="MiniMax 开放平台兼容接口",
    ),
    ProviderSpec(
        id="spark",
        vendor="讯飞星火 (Spark)",
        base_url="https://spark-api-open.xf-yun.com/v1",
        env_key="SPARK_API_KEY",
        default_model="generalv3.5",
        notes="星火大模型 HTTP OpenAI 兼容接口",
    ),
    ProviderSpec(
        id="siliconflow",
        vendor="硅基流动 (SiliconFlow)",
        base_url="https://api.siliconflow.cn/v1",
        env_key="SILICONFLOW_API_KEY",
        default_model="Qwen/Qwen2.5-72B-Instruct",
        notes="聚合开源大模型统一评测端点",
    ),
    ProviderSpec(
        id="ollama",
        vendor="本地 Ollama",
        base_url="http://127.0.0.1:11434/v1",
        env_key="OLLAMA_API_KEY",
        default_model="qwen2.5-coder:14b",
        requires_api_key=False,
        notes="本地离线模型推理引擎",
    ),
)

PROVIDERS_BY_ID: dict[str, ProviderSpec] = {p.id: p for p in BUILTIN_PROVIDERS}


class ProviderRunRecord(BaseModel):
    """记录单次多模型执行或评测的完整可复现元数据。"""

    provider_id: str
    vendor: str
    model: str
    duration_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    passed: bool = False
    error: str | None = None
    raw_content: str | None = None


class UnifiedLLMClient:
    """统一 OpenAI-compatible 推理客户端，支持跨厂商零代码切换与评测记录。"""

    def __init__(
        self,
        provider_id: str = "deepseek",
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_sec: float = 60.0,
    ) -> None:
        if provider_id not in PROVIDERS_BY_ID:
            valid = ", ".join(PROVIDERS_BY_ID.keys())
            raise ValueError(f"未知厂商 ID '{provider_id}'，可选值: {valid}")
        self.spec = PROVIDERS_BY_ID[provider_id]
        self.model = model or self.spec.default_model
        self.base_url = (base_url or os.environ.get(f"{provider_id.upper()}_BASE_URL") or self.spec.base_url).rstrip(
            "/"
        )
        self.api_key = api_key if api_key is not None else os.environ.get(self.spec.env_key, "")
        self.timeout_sec = timeout_sec

    def is_configured(self) -> bool:
        """检查当前厂商是否具备可调用的凭据（本地 Ollama 无需密钥）。"""
        if not self.spec.requires_api_key:
            return True
        return bool(self.api_key.strip())

    def chat_json(
        self,
        messages: list[dict[str, str]],
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.1,
    ) -> tuple[dict[str, Any], ProviderRunRecord]:
        """发送对话请求并解析严格 JSON 响应，同时返回性能与通过记录。"""
        if not self.is_configured():
            raise RuntimeError(f"厂商 {self.spec.vendor} 未配置环境变量 {self.spec.env_key}")

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        if response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "eco_plan", "schema": response_schema},
            }

        t0 = time.perf_counter()
        with httpx.Client(timeout=self.timeout_sec) as client:
            resp = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        parsed = json.loads(content)
        record = ProviderRunRecord(
            provider_id=self.spec.id,
            vendor=self.spec.vendor,
            model=self.model,
            duration_ms=elapsed_ms,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            passed=isinstance(parsed, dict),
            raw_content=content,
        )
        return parsed, record

    def plan_eco_change(
        self,
        project_summary: dict[str, Any],
        user_request: str,
    ) -> tuple[dict[str, Any], ProviderRunRecord]:
        """根据工程拓扑摘要与用户自然语言指令规划受控 ECO 变更步骤。"""
        system_prompt = (
            "你是精通嘉立创 .eprj3 硬件工程的增量改版 (ECO) 规划专家。"
            "请根据给定工程器件/网络摘要和用户改版需求，输出严格 JSON 对象，包含字段："
            "target_designators (字符串数组)、hops (整数，默认0或1)、"
            "locked_designators (建议锁定的器件位号数组)、actions (增量操作清单)、risk_notes (风险提示数组)。"
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": json.dumps(
                    {"project_summary": project_summary, "eco_request": user_request},
                    ensure_ascii=False,
                ),
            },
        ]
        return self.chat_json(messages)
