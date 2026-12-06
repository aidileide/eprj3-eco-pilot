"""统一多模型适配层：支持 13 家官方厂商、单中转站多模型路由、.env 加载、Tool-Calling 与 AI 语义审图。"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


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
        notes="官方 Chat Completions 或中转站 GPT 模型",
    ),
    ProviderSpec(
        id="anthropic-compat",
        vendor="Anthropic (OpenAI 兼容网关)",
        base_url="https://api.anthropic.com/v1",
        env_key="ANTHROPIC_API_KEY",
        default_model="claude-3-5-sonnet-latest",
        notes="官方兼容层或中转站 Claude 模型",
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
        id="grok",
        vendor="xAI Grok",
        base_url="https://api.x.ai/v1",
        env_key="GROK_API_KEY",
        default_model="grok-4.7",
        notes="xAI 官方端点，或支持 Grok 系模型的中转站",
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


_DOTENV_LOADED: Path | None = None


def load_dotenv_if_present(dotenv_path: Path | None = None, *, force: bool = False) -> Path | None:
    """加载 .env 到进程环境（不覆盖已有环境变量，不依赖第三方包）。

    无参调用是幂等的：首次解析成功后记住来源路径，后续调用直接复用，避免
    ``UnifiedLLMClient`` 在调用方已显式加载某份 .env 之后，又去读取当前工作目录
    的仓库根 .env，把测试/沙箱里被刻意清空的变量重新灌回进程环境。
    显式传入 ``dotenv_path`` 或 ``force=True`` 时始终重新解析，并更新记忆路径。
    """
    global _DOTENV_LOADED

    explicit = dotenv_path is not None
    if not explicit and not force and _DOTENV_LOADED is not None:
        return _DOTENV_LOADED

    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(dotenv_path))
    else:
        candidates.append(Path.cwd() / ".env")
        candidates.append(Path(__file__).resolve().parents[2] / ".env")

    target = next((p for p in candidates if p.is_file()), None)
    if target is None:
        return None

    for raw_line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, sep, val = line.partition("=")
        if not sep:
            continue
        k = key.strip()
        v = val.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1]
        if k:
            os.environ.setdefault(k, v)
    _DOTENV_LOADED = target
    return target


_NO_PROXY_ENV_KEYS = ("NO_PROXY", "no_proxy")
_NO_PROXY_FALLBACK = "localhost,127.0.0.1"


def sanitize_no_proxy() -> list[str]:
    """剔除 NO_PROXY 中会让 httpx 在建立 Client 阶段直接抛错的条件项。

    Windows 代理客户端常把 NO_PROXY 写成 ``localhost,127.0.0.1,::1,[::1]``。
    httpx 的 ``trust_env=True`` 会把每个条目当作 ``URLPattern`` 解析，``[::1]``
    会得到 ``InvalidURL: Invalid port: ':1]'``，导致连 DeepSeek 这种直连厂商都在
    Client 构造阶段失败。这里只保留 httpx 能安全解析的 host / host:port 条目。

    返回被判为不安全并剔除的原始条目，便于调用方记录。
    """
    removed: list[str] = []
    for key in _NO_PROXY_ENV_KEYS:
        raw = os.environ.get(key)
        if not raw:
            continue
        kept: list[str] = []
        for item in raw.split(","):
            token = item.strip()
            if not token:
                continue
            if "]" in token or token.count(":") > 1:
                if token not in removed:
                    removed.append(token)
                continue
            kept.append(token)
        os.environ[key] = ",".join(kept) or _NO_PROXY_FALLBACK
    return removed


def _normalize_message_content(raw_content: Any) -> str:
    """将字符串或内容块列表统一归一为纯文本字符串。"""
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return str(raw_content or "")


def _try_parse_json_dict(raw: str) -> dict[str, Any] | None:
    """尝试以严格与非严格模式解析单个 JSON 对象（允许字符串内含未转义控制字符）。"""
    for strict in (True, False):
        try:
            parsed = json.loads(raw, strict=strict)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def extract_json_object(text: str) -> dict[str, Any]:
    """容错提取模型回复中的 JSON 对象（自动剥离 <think> 思维链与 Markdown 围栏）。"""
    cleaned = _THINK_TAG_RE.sub("", text or "").strip()

    for m in _FENCE_RE.finditer(cleaned):
        candidate = m.group(1).strip()
        if candidate.startswith("{"):
            parsed = _try_parse_json_dict(candidate)
            if parsed is not None:
                return parsed

    parsed = _try_parse_json_dict(cleaned)
    if parsed is not None:
        return parsed

    # 通过感知字符串转义的括号匹配提取最外层 JSON 对象
    n = len(cleaned)
    idx = 0
    while idx < n:
        start = cleaned.find("{", idx)
        if start == -1:
            break
        depth = 0
        in_str = False
        escaped = False
        for pos in range(start, n):
            ch = cleaned[pos]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        snippet = cleaned[start : pos + 1]
                        obj = _try_parse_json_dict(snippet)
                        if obj is not None:
                            return obj
                        break
        idx = start + 1

    raise ValueError(f"无法从模型回复提取合法 JSON 对象: {cleaned[:200]}")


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
    """统一 OpenAI-compatible 推理客户端，支持跨厂商、中转站自动映射、Tool-Calling 与语义审图。"""

    def __init__(
        self,
        provider_id: str = "deepseek",
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_sec: float = 60.0,
    ) -> None:
        load_dotenv_if_present()
        self.no_proxy_removed = sanitize_no_proxy()
        if provider_id not in PROVIDERS_BY_ID:
            valid = ", ".join(PROVIDERS_BY_ID.keys())
            raise ValueError(f"未知厂商 ID '{provider_id}'，可选值: {valid}")
        self.spec = PROVIDERS_BY_ID[provider_id]
        self.timeout_sec = timeout_sec
        self.uses_relay = False

        env_prefixes = [provider_id.upper().replace("-", "_")]
        if provider_id == "anthropic-compat":
            env_prefixes.insert(0, "ANTHROPIC")

        env_model = next((os.environ.get(f"{pfx}_MODEL", "").strip() for pfx in env_prefixes if os.environ.get(f"{pfx}_MODEL", "").strip()), "")
        self.model = (model or "").strip() or env_model or self.spec.default_model

        env_url = next((os.environ.get(f"{pfx}_BASE_URL", "").strip() for pfx in env_prefixes if os.environ.get(f"{pfx}_BASE_URL", "").strip()), "")
        env_key = os.environ.get(self.spec.env_key, "").strip()
        if not env_key and provider_id == "anthropic-compat":
            env_key = os.environ.get("ANTHROPIC_COMPAT_API_KEY", "").strip()

        resolved_url = (base_url or "").strip() or env_url
        resolved_key = api_key if api_key is not None else env_key

        # 单中转站多厂商映射：若该厂商未配独立密钥且配置了 RELAY_BASE_URL + RELAY_API_KEY，自动接管路由
        relay_url = os.environ.get("RELAY_BASE_URL", "").strip()
        relay_key = os.environ.get("RELAY_API_KEY", "").strip()
        if api_key is None and not resolved_key and relay_url and relay_key:
            relay_raw = os.environ.get("RELAY_PROVIDERS", "").strip()
            relay_targets = (
                {x.strip().lower() for x in relay_raw.split(",") if x.strip()}
                if relay_raw
                else {"openai", "anthropic-compat"}
            )
            if provider_id in relay_targets:
                resolved_key = relay_key
                if not resolved_url:
                    resolved_url = relay_url
                self.uses_relay = True

        self.base_url = (resolved_url or self.spec.base_url).rstrip("/")
        self.api_key = resolved_key

    def is_configured(self) -> bool:
        """检查当前厂商是否具备可调用的凭据（本地 Ollama 无需密钥；拦截误把 URL 填入 API Key 的情况）。"""
        if not self.spec.requires_api_key:
            return True
        key = self.api_key.strip()
        if not key:
            return False
        if key.lower().startswith(("http://", "https://")):
            return False
        return True

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _should_use_response_format(self) -> bool:
        """Claude 系与 Anthropic 兼容中转通常不接受 OpenAI response_format，自动跳过避免 400。"""
        if self.spec.id == "anthropic-compat":
            return False
        if "claude" in self.model.lower():
            return False
        return True

    def _http_timeout(self) -> httpx.Timeout:
        """建立包含 25s 连接与 TLS 握手超时的 httpx 超时配置。"""
        return httpx.Timeout(self.timeout_sec, connect=25.0)

    def _post_with_retry(
        self,
        client: httpx.Client,
        payload: dict[str, Any],
        max_attempts: int = 4,
    ) -> httpx.Response:
        """对瞬态网络/TLS 握手超时或 429/502/503/504 网关抖动自动执行退避重试。"""
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                resp = client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=payload)
                if resp.status_code in (429, 502, 503, 504) and attempt < max_attempts:
                    time.sleep(2.0 * attempt)
                    continue
                return resp
            except (httpx.TransportError, TimeoutError) as exc:
                last_exc = exc
                if attempt >= max_attempts:
                    raise
                time.sleep(2.0 * attempt)
        assert last_exc is not None
        raise last_exc

    def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=self._http_timeout()) as client:
            resp = self._post_with_retry(client, payload)
            if resp.status_code in (400, 422) and "response_format" in payload:
                fallback = {k: v for k, v in payload.items() if k != "response_format"}
                resp = self._post_with_retry(client, fallback)
            resp.raise_for_status()
            return resp.json()

    def _apply_provider_payload_defaults(self, payload: dict[str, Any]) -> None:
        """为 Claude / Anthropic 兼容中转补充足够 max_tokens，避免网关按过低默认值截断长 JSON。"""
        if self.spec.id == "anthropic-compat" or "claude" in self.model.lower():
            payload.setdefault("max_tokens", 4096)

    def chat_json(
        self,
        messages: list[dict[str, Any]],
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.1,
    ) -> tuple[dict[str, Any], ProviderRunRecord]:
        """发送对话请求并稳健提取 JSON 对象（首轮截断/残缺自动自修复重试 1 次），同时返回 Token 与耗时。"""
        if not self.is_configured():
            raise RuntimeError(f"厂商 {self.spec.vendor} 未配置环境变量 {self.spec.env_key} 或中转站 RELAY_API_KEY")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        self._apply_provider_payload_defaults(payload)
        if self._should_use_response_format():
            if response_schema is not None:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "eco_plan", "schema": response_schema},
                }
            else:
                payload["response_format"] = {"type": "json_object"}

        t0 = time.perf_counter()
        data = self._post_chat(payload)
        msg_obj = (data.get("choices") or [{}])[0].get("message") or {}
        content = _normalize_message_content(msg_obj.get("content"))
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        completion_tokens = int(usage.get("completion_tokens", 0))

        try:
            parsed = extract_json_object(content)
        except ValueError:
            retry_messages = [
                *messages,
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": "上一条回复不是完整闭合的合法 JSON 对象。请用更简洁的摘要重新仅输出一个严格合法的 JSON 对象，不要包含 Markdown 围栏或多余解释。",
                },
            ]
            retry_payload = {**payload, "messages": retry_messages}
            retry_data = self._post_chat(retry_payload)
            retry_msg = (retry_data.get("choices") or [{}])[0].get("message") or {}
            content = _normalize_message_content(retry_msg.get("content"))
            retry_usage = retry_data.get("usage") or {}
            prompt_tokens += int(retry_usage.get("prompt_tokens", 0))
            completion_tokens += int(retry_usage.get("completion_tokens", 0))
            parsed = extract_json_object(content)

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        record = ProviderRunRecord(
            provider_id=self.spec.id,
            vendor=self.spec.vendor,
            model=self.model,
            duration_ms=elapsed_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            passed=isinstance(parsed, dict),
            raw_content=content,
        )
        return parsed, record

    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], str],
        max_rounds: int = 6,
        temperature: float = 0.1,
        fallback_context_builder: Callable[[], str] | None = None,
    ) -> tuple[dict[str, Any], ProviderRunRecord, list[dict[str, Any]]]:
        """支持 OpenAI Tool-Calling 多轮自主调用，不支持工具调用的中转端点自动退回 chat_json。"""
        if not self.is_configured():
            raise RuntimeError(f"厂商 {self.spec.vendor} 未配置环境变量 {self.spec.env_key} 或中转站 RELAY_API_KEY")

        conv: list[dict[str, Any]] = [dict(m) for m in messages]
        tool_trace: list[dict[str, Any]] = []
        total_prompt = 0
        total_completion = 0
        t0 = time.perf_counter()

        with httpx.Client(timeout=self._http_timeout()) as client:
            for round_idx in range(1, max_rounds + 1):
                payload: dict[str, Any] = {
                    "model": self.model,
                    "messages": conv,
                    "temperature": temperature,
                    "tools": tools,
                    "tool_choice": "auto",
                }
                self._apply_provider_payload_defaults(payload)
                resp = self._post_with_retry(client, payload)
                if resp.status_code in (400, 422):
                    # 部分中转站模型暂未开放 Function Calling，补充必要只读上下文后降级回单轮 JSON 规划
                    fallback_conv = list(conv)
                    if fallback_context_builder is not None and round_idx == 1:
                        extra_ctx = fallback_context_builder()
                        if extra_ctx:
                            fallback_conv.append({"role": "user", "content": extra_ctx})
                    parsed, fallback_rec = self.chat_json(fallback_conv, temperature=temperature)
                    fallback_rec.prompt_tokens += total_prompt
                    fallback_rec.completion_tokens += total_completion
                    fallback_rec.duration_ms = int((time.perf_counter() - t0) * 1000)
                    return parsed, fallback_rec, tool_trace

                resp.raise_for_status()
                data = resp.json()
                usage = data.get("usage") or {}
                total_prompt += int(usage.get("prompt_tokens", 0))
                total_completion += int(usage.get("completion_tokens", 0))

                msg = (data.get("choices") or [{}])[0].get("message") or {}
                tool_calls = msg.get("tool_calls") or []
                content_str = _normalize_message_content(msg.get("content"))

                assistant_msg: dict[str, Any] = {"role": "assistant", "content": content_str}
                if tool_calls:
                    assistant_msg["tool_calls"] = tool_calls
                conv.append(assistant_msg)

                if tool_calls and round_idx < max_rounds:
                    for idx, tc in enumerate(tool_calls):
                        fn = tc.get("function") or {}
                        fn_name = str(fn.get("name") or "")
                        raw_args = fn.get("arguments")
                        if isinstance(raw_args, dict):
                            args_dict = raw_args
                        else:
                            try:
                                args_dict = json.loads(str(raw_args or "{}"))
                                if not isinstance(args_dict, dict):
                                    args_dict = {}
                            except Exception:
                                try:
                                    args_dict = extract_json_object(str(raw_args or "{}"))
                                except Exception:
                                    args_dict = {}

                        result_text = tool_executor(fn_name, args_dict)
                        tool_trace.append(
                            {
                                "round": round_idx,
                                "tool": fn_name,
                                "arguments": args_dict,
                                "result_preview": result_text[:280],
                            }
                        )
                        conv.append(
                            {
                                "role": "tool",
                                "tool_call_id": str(tc.get("id") or f"call_{round_idx}_{idx}"),
                                "content": result_text,
                            }
                        )
                    continue

                if content_str.strip():
                    try:
                        parsed = extract_json_object(content_str)
                        rec = ProviderRunRecord(
                            provider_id=self.spec.id,
                            vendor=self.spec.vendor,
                            model=self.model,
                            duration_ms=int((time.perf_counter() - t0) * 1000),
                            prompt_tokens=total_prompt,
                            completion_tokens=total_completion,
                            passed=True,
                            raw_content=content_str,
                        )
                        return parsed, rec, tool_trace
                    except ValueError:
                        pass
                break

        conv.append({"role": "user", "content": "请基于以上工具查询结果，立即仅输出最终严格的 JSON 对象（不要额外解释）。"})
        parsed, final_rec = self.chat_json(conv, temperature=temperature)
        final_rec.prompt_tokens += total_prompt
        final_rec.completion_tokens += total_completion
        final_rec.duration_ms = int((time.perf_counter() - t0) * 1000)
        return parsed, final_rec, tool_trace

    def probe_connection(self) -> dict[str, Any]:
        """发送低开销最小探测请求，检查 API Key、中转站或本地 Ollama 连通性。"""
        if not self.is_configured():
            return {
                "ok": False,
                "provider_id": self.spec.id,
                "vendor": self.spec.vendor,
                "model": self.model,
                "base_url": self.base_url,
                "uses_relay": self.uses_relay,
                "duration_ms": 0,
                "detail": f"未配置凭据（环境变量 {self.spec.env_key} 或 RELAY_API_KEY）",
            }
        t0 = time.perf_counter()
        try:
            payload = {
                "model": self.model,
                "messages": [{"role": "user", "content": "Reply with OK only."}],
                "max_tokens": 24,
                "temperature": 0,
            }
            with httpx.Client(timeout=min(self.timeout_sec, 20.0)) as client:
                resp = client.post(f"{self.base_url}/chat/completions", headers=self._headers(), json=payload)
                resp.raise_for_status()
                data = resp.json()
            ms = int((time.perf_counter() - t0) * 1000)
            returned_model = str(data.get("model") or self.model)
            msg = _normalize_message_content((data.get("choices") or [{}])[0].get("message", {}).get("content"))
            return {
                "ok": True,
                "provider_id": self.spec.id,
                "vendor": self.spec.vendor,
                "model": self.model,
                "returned_model": returned_model,
                "base_url": self.base_url,
                "uses_relay": self.uses_relay,
                "duration_ms": ms,
                "detail": f"连通成功 ({returned_model}, {ms}ms): {msg.strip()[:40]}",
            }
        except Exception as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": False,
                "provider_id": self.spec.id,
                "vendor": self.spec.vendor,
                "model": self.model,
                "base_url": self.base_url,
                "uses_relay": self.uses_relay,
                "duration_ms": ms,
                "detail": f"连接失败 ({ms}ms): {exc}",
            }

    def semantic_circuit_review(self, circuit_context: dict[str, Any]) -> tuple[dict[str, Any], ProviderRunRecord]:
        """化身资深硬件评审官，针对规则盲区做电路语义、电源热功耗、接口与布局深层审图。"""
        system_prompt = (
            "你是一位有 15 年硬件量产经验的首席硬件评审工程师。静态规则已完成初步 10 项逻辑与 5 项 PCB DFM 检查，"
            "请站在工程语义角度补充规则引擎覆盖不到的深度审图（如电源架构与 LDO 压差发热、充电/定时器件数值合理性、接口 ESD/去耦、跨板布局隐患等）。\n"
            "请严格输出 JSON 对象，必须包含以下字段：\n"
            '  "summary": 一句话总评,\n'
            '  "overall_confidence": "high" | "medium" | "low",\n'
            '  "architecture_notes": ["对供电/核心芯片/接口架构的分析建议", ...],\n'
            '  "semantic_findings": [{"severity": "HIGH"|"MEDIUM"|"INFO", "area": "供电/接口/时钟/工艺", "title": "标题", "detail": "详述与电气依据", "designators": ["U1"], "suggestion": "可执行整改建议"}]\n'
            "严禁捏造工程里不存在的位号或网络名。"
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(circuit_context, ensure_ascii=False)},
        ]
        raw, rec = self.chat_json(messages, temperature=0.15)
        review = {
            "summary": str(raw.get("summary") or "已完成电路语义深度评审"),
            "overall_confidence": str(raw.get("overall_confidence") or "medium"),
            "architecture_notes": [str(x) for x in (raw.get("architecture_notes") or [])],
            "semantic_findings": [
                item for item in (raw.get("semantic_findings") or []) if isinstance(item, dict)
            ],
        }
        return review, rec

    def plan_eco_change(
        self,
        project_summary: dict[str, Any],
        user_request: str,
    ) -> tuple[dict[str, Any], ProviderRunRecord]:
        """单轮 JSON ECO 规划兼容入口。"""
        system_prompt = (
            "你是精通嘉立创 .eprj3 硬件工程的增量改版 (ECO) 规划专家。"
            "请根据给定工程器件/网络摘要和用户改版需求，输出严格 JSON 对象，包含字段："
            "target_designators (字符串数组)、hops (整数，默认0或1)、"
            "summary (中文简述)、reasoning_summary (推导依据)、"
            "actions (增量操作清单)、risk_notes (风险提示数组)。"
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
