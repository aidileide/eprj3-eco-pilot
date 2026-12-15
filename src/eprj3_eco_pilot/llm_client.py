"""统一多模型适配层：支持多家厂商、单中转站多模型路由、.env 加载、Tool-Calling 与 AI 语义审图。"""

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
        id="scnet",
        vendor="SCNet · 按量服务",
        base_url="https://api.scnet.ai/api/llm/v1",
        env_key="SCNET_API_KEY",
        default_model="Qwen3-30B-A3B",
        notes="自研服务端请填通用密钥与模型 ID。Token Plan 请在受支持的客户端中通过 MCP 使用。",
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
    if not explicit and os.environ.get("ECO_NO_DOTENV") == "1":
        return None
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


def _mask_sensitive_text(
    text: str,
    *,
    api_key: str = "",
    base_url: str = "",
    mask_base_url: bool = False,
) -> str:
    """对错误日志或探活详情中的密钥与私有中转站地址进行脱敏处理。"""
    out = str(text or "")
    if api_key and len(api_key.strip()) >= 4:
        out = out.replace(api_key.strip(), "***")
    if mask_base_url and base_url:
        out = out.replace(base_url.rstrip("/"), "relay://***")
        host = re.sub(r"^https?://", "", base_url.rstrip("/")).split("/", 1)[0]
        if host:
            out = out.replace(host, "***")
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{6,}", r"\1***", out)
    out = re.sub(r"\bsk-[A-Za-z0-9._\-]{6,}\b", "sk-***", out)
    return out


def _safe_int(val: Any, default: int = 0) -> int:
    """将模型返回的可空/字符串整数安全转为 int。"""
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _ensure_str_list(val: Any) -> list[str]:
    """容错归一化模型返回的列表字段：防止单字符串被按字符拆解成单字数组。"""
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip()
        return [s] if s else []
    if isinstance(val, (list, tuple, set)):
        return [str(x) for x in val if x is not None and str(x).strip()]
    return [str(val)]


def _ensure_dict_list(val: Any) -> list[dict[str, Any]]:
    """容错归一化模型返回的对象数组：单个 dict 自动包装为单元素列表。"""
    if isinstance(val, dict):
        return [val]
    if isinstance(val, (list, tuple)):
        return [item for item in val if isinstance(item, dict)]
    return []


def _safe_choice_message(data: Any) -> dict[str, Any]:
    """安全提取 OpenAI 兼容响应中的 choices[0].message，兼容空 choices / null 元素。"""
    if not isinstance(data, dict):
        return {}
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return {}
    first = choices[0]
    if not isinstance(first, dict):
        return {}
    msg = first.get("message")
    reason = first.get("finish_reason")
    if data.get("error") is not None or reason not in (None, "stop", "tool_calls"):
        kind = reason if reason in ("length", "content_filter") else "error"
        raise RuntimeError(f"模型未正常完成响应（{kind}），本轮结果已丢弃")
    if reason == "tool_calls" and not (isinstance(msg, dict) and msg.get("tool_calls")):
        raise RuntimeError("模型声明调用工具，但没有完整调用")
    return msg if isinstance(msg, dict) else {}


def _flatten_tool_messages_for_json_only(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """当最终请求不携带 tools 定义时，将历史 tool_calls/role:tool 安全折叠为纯文本上下文避免 400。"""
    has_tool_proto = any(m.get("role") == "tool" or m.get("tool_calls") for m in messages)
    if not has_tool_proto:
        return messages
    flattened: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            tc_id = str(m.get("tool_call_id") or "")
            body = _normalize_message_content(m.get("content"))
            flattened.append(
                {
                    "role": "user",
                    "content": f"[工具返回 {tc_id}]: {body}",
                }
            )
        elif role == "assistant" and m.get("tool_calls"):
            tcs = m.get("tool_calls") or []
            calls_desc: list[str] = []
            for tc in tcs:
                if isinstance(tc, dict):
                    fn = tc.get("function") or {}
                    calls_desc.append(f"{fn.get('name', 'tool')}({fn.get('arguments', '{}')})")
            content_txt = _normalize_message_content(m.get("content")).strip()
            merged = "\n".join(p for p in [content_txt, f"[已调用工具: {', '.join(calls_desc)}]"] if p)
            flattened.append({"role": "assistant", "content": merged})
        else:
            flattened.append({"role": role, "content": _normalize_message_content(m.get("content"))})
    return flattened


def _strip_json_comments_and_trailing_commas(raw: str) -> str:
    """字符串感知地移除非标准 JSON 中的单行/块注释与尾随逗号。"""
    out: list[str] = []
    n = len(raw)
    i = 0
    in_str = False
    escaped = False
    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and raw[i + 1] == "/":
            i += 2
            while i < n and raw[i] not in ("\n", "\r"):
                i += 1
            continue
        if ch == "/" and i + 1 < n and raw[i + 1] == "*":
            i += 2
            while i + 1 < n and not (raw[i] == "*" and raw[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    no_comments = "".join(out)
    # 仅在字符串外移除闭合括号前的尾随逗号
    res: list[str] = []
    m = len(no_comments)
    j = 0
    in_str = False
    escaped = False
    while j < m:
        ch = no_comments[j]
        if in_str:
            res.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            j += 1
            continue
        if ch == '"':
            in_str = True
            res.append(ch)
            j += 1
            continue
        if ch == ",":
            k = j + 1
            while k < m and no_comments[k] in " \t\r\n":
                k += 1
            if k < m and no_comments[k] in "}]":
                j += 1
                continue
        res.append(ch)
        j += 1
    return "".join(res)


def _try_parse_json_dict(raw: str) -> dict[str, Any] | None:
    """尝试以严格、非严格及去注释/尾随逗号模式解析单个 JSON 对象。"""
    for candidate in (raw, _strip_json_comments_and_trailing_commas(raw)):
        for strict in (True, False):
            try:
                parsed = json.loads(candidate, strict=strict)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    return None


def _extract_balanced_json_dicts(text: str) -> list[dict[str, Any]]:
    """通过感知字符串转义的括号匹配提取文本中全部顶层合法 JSON 对象。"""
    found: list[dict[str, Any]] = []
    n = len(text)
    idx = 0
    while idx < n:
        start = text.find("{", idx)
        if start == -1:
            break
        depth = 0
        in_str = False
        escaped = False
        matched_end = -1
        for pos in range(start, n):
            ch = text[pos]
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
                        snippet = text[start : pos + 1]
                        obj = _try_parse_json_dict(snippet)
                        if obj is not None:
                            found.append(obj)
                            matched_end = pos + 1
                        break
        idx = matched_end if matched_end > start else start + 1
    return found


def extract_json_object(text: str) -> dict[str, Any]:
    """容错提取模型回复中的 JSON 对象（自动剥离 <think> 思维链、Markdown 围栏、注释与尾随逗号）。"""
    raw_text = text or ""
    cleaned = _THINK_TAG_RE.sub("", raw_text).strip()
    has_unclosed_think = bool(re.search(r"<think>", cleaned, re.I))
    if has_unclosed_think:
        cleaned = re.sub(r"</?think>", "", cleaned, flags=re.I).strip()

    fenced_objs: list[dict[str, Any]] = []
    for m in _FENCE_RE.finditer(cleaned):
        candidate = m.group(1).strip()
        if candidate.startswith("{"):
            parsed = _try_parse_json_dict(candidate)
            if parsed is not None:
                fenced_objs.append(parsed)
    if fenced_objs:
        return fenced_objs[-1]

    parsed = _try_parse_json_dict(cleaned)
    if parsed is not None:
        return parsed

    objs = _extract_balanced_json_dicts(cleaned)
    if objs:
        # 若正文前有草稿/示例小花括号或未闭合 <think> 草稿，优先选取最后一个完整顶层对象
        return objs[-1]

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


def _stream_collect_chat_completion(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> httpx.Response:
    """使用 SSE stream=True 流式接收长思维链模型响应并无损聚合为标准 chat.completion JSON Response。

    解决重型推理大模型（思考 >60s）在反向代理/中转网关非流式模式下因长时间无首字节被掐断超时的问题。
    """
    stream_payload = {**payload, "stream": True}
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tc_by_index: dict[int, dict[str, Any]] = {}
    usage_obj: dict[str, Any] = {}
    model_name = str(payload.get("model") or "")
    resp_id = "stream-collected"

    with client.stream("POST", url, headers=headers, json=stream_payload) as sr:
        if sr.status_code >= 400:
            body_bytes = sr.read()
            return httpx.Response(sr.status_code, content=body_bytes, headers=sr.headers, request=sr.request)
        req_ref = sr.request
        reason = None
        done = False
        for raw_line in sr.iter_lines():
            if not raw_line:
                continue
            line = raw_line.strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                done = True
                break
            if not data_str:
                continue
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                raise RuntimeError("流式响应含损坏的 JSON 分片") from None
            if not isinstance(chunk, dict) or chunk.get("error") is not None:
                raise RuntimeError("流式响应报告错误，本轮结果已丢弃")
            if chunk.get("id"):
                resp_id = str(chunk["id"])
            if chunk.get("model"):
                model_name = str(chunk["model"])
            if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                usage_obj = dict(chunk["usage"])
            choices = chunk.get("choices")
            if choices == [] or (choices is None and "usage" in chunk):
                continue
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise RuntimeError("流式响应的候选分片无效")
            first = choices[0]
            delta = first.get("delta") or {}
            if not isinstance(delta, dict):
                raise RuntimeError("流式响应增量格式无效")
            next_reason = first.get("finish_reason")
            if reason is not None:
                has_payload = bool(
                    delta.get("content")
                    or delta.get("reasoning_content")
                    or delta.get("tool_calls")
                )
                if next_reason is None and not has_payload:
                    continue
                raise RuntimeError("流式响应结束后仍有内容")
            reason = next_reason
            if isinstance(delta.get("content"), str) and delta["content"]:
                content_parts.append(delta["content"])
            if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
                reasoning_parts.append(delta["reasoning_content"])
            raw_tcs = delta.get("tool_calls")
            if raw_tcs is not None:
                if not isinstance(raw_tcs, list):
                    raise RuntimeError("流式工具列表无效")
                for tc_delta in raw_tcs:
                    idx = tc_delta.get("index") if isinstance(tc_delta, dict) else None
                    if type(idx) is not int or idx < 0:
                        raise RuntimeError("流式工具缺少有效索引")
                    slot = tc_by_index.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc_delta.get("id"):
                        if slot["id"] and slot["id"] != tc_delta["id"]:
                            raise RuntimeError("同一流式索引对应多个工具调用")
                        slot["id"] = str(tc_delta["id"])
                    if tc_delta.get("type"):
                        slot["type"] = str(tc_delta["type"])
                    fn_d = tc_delta.get("function")
                    if fn_d is not None and not isinstance(fn_d, dict):
                        raise RuntimeError("流式工具函数格式无效")
                    if isinstance(fn_d, dict):
                        if fn_d.get("arguments") is not None and not isinstance(fn_d["arguments"], str):
                            raise RuntimeError("流式工具参数分片格式无效")
                        if fn_d.get("name"):
                            slot["function"]["name"] += str(fn_d["name"])
                        if isinstance(fn_d.get("arguments"), str):
                            slot["function"]["arguments"] += fn_d["arguments"]

    if not done and reason is None:
        raise RuntimeError("流式响应提前断开，缺少结束标志")
    if tc_by_index and sorted(tc_by_index) != list(range(len(tc_by_index))):
        raise RuntimeError("流式工具调用索引不连续")
    # 部分兼容网关只发送 [DONE]。服务端显式给出的结束原因优先。
    if reason is None:
        reason = "tool_calls" if tc_by_index else "stop"
    message_out: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts),
    }
    if reasoning_parts:
        message_out["reasoning_content"] = "".join(reasoning_parts)
    if tc_by_index:
        ordered_tcs: list[dict[str, Any]] = []
        for idx in sorted(tc_by_index):
            item = tc_by_index[idx]
            if not item["id"]:
                item["id"] = f"call_stream_{idx}"
            ordered_tcs.append(item)
        message_out["tool_calls"] = ordered_tcs

    assembled = {
        "id": resp_id,
        "object": "chat.completion",
        "model": model_name,
        "choices": [{"index": 0, "message": message_out, "finish_reason": reason}],
        "usage": usage_obj,
    }
    return httpx.Response(
        200,
        content=json.dumps(assembled, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        request=req_ref,
    )


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("字段重复")
    return obj


def _validate_argument(value: Any, schema: dict) -> None:
    """检查本项目工具声明使用的类型、必填字段、数组元素和枚举。"""
    kind = schema.get("type")
    valid = {"object": dict, "array": list, "string": str, "integer": int,
             "number": (int, float), "boolean": bool, "null": type(None)}
    if isinstance(kind, list):
        if not any(
            k in valid and isinstance(value, valid[k]) and not (isinstance(value, bool) and k != "boolean")
            for k in kind
        ):
            raise ValueError("参数类型不符")
    elif kind and (kind not in valid or not isinstance(value, valid[kind])
                   or (isinstance(value, bool) and kind != "boolean")):
        raise ValueError("参数类型不符")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("枚举值无效")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        if any(k not in value for k in schema.get("required", [])):
            raise ValueError("缺少必填参数")
        for key, item in value.items():
            if key not in props and schema.get("additionalProperties", "properties" not in schema) is False:
                raise ValueError("未声明的参数")
            _validate_argument(item, props.get(key, {}))
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            raise ValueError("参数列表过短")
        for item in value:
            _validate_argument(item, schema.get("items", {}))


def _checked_calls(calls: list[dict], tools: list[dict]) -> list[tuple[str, dict]]:
    """整批预检。第二个调用无效时，第一个也不应产生副作用。"""
    specs = {t["function"]["name"]: t["function"].get("parameters", {}) for t in tools}
    result = []
    ids = set()
    for call in calls:
        fn = call.get("function")
        name = fn.get("name") if isinstance(fn, dict) else None
        if call.get("type", "function") != "function" or not isinstance(name, str) or name not in specs:
            raise RuntimeError("模型请求了未声明的工具")
        if not isinstance(call["id"], str) or call["id"] in ids:
            raise RuntimeError("工具调用标识无效或重复")
        ids.add(call["id"])
        raw = fn.get("arguments")
        try:
            args = json.loads(raw, object_pairs_hook=_unique_fields) if isinstance(raw, str) else raw
            if not isinstance(args, dict):
                raise ValueError("需要参数对象")
            json.dumps(args, allow_nan=False)
            _validate_argument(args, specs[name])
        except (ValueError, TypeError, RecursionError):
            raise RuntimeError(f"工具 {name} 的参数无效，本轮未执行任何工具") from None
        result.append((name, args))
    return result


class UnifiedLLMClient:
    """统一 OpenAI-compatible 推理客户端，支持跨厂商、中转站自动映射、Tool-Calling 与语义审图。"""

    def __init__(
        self,
        provider_id: str = "deepseek",
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_sec: float | None = None,
    ) -> None:
        load_dotenv_if_present()
        self.no_proxy_removed = sanitize_no_proxy()
        if provider_id not in PROVIDERS_BY_ID:
            valid = ", ".join(PROVIDERS_BY_ID.keys())
            raise ValueError(f"未知厂商 ID '{provider_id}'，可选值: {valid}")
        self.spec = PROVIDERS_BY_ID[provider_id]
        if timeout_sec is None:
            env_to = os.environ.get("ECO_LLM_TIMEOUT_SEC", "").strip()
            try:
                timeout_sec = float(env_to) if env_to else 90.0
            except ValueError:
                timeout_sec = 90.0
        self.timeout_sec = timeout_sec
        self.uses_relay = False
        self._force_temperature_one = False
        self._prefer_streaming = os.environ.get("ECO_LLM_PREFER_STREAM", "").strip() == "1"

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
        explicit_key = (api_key or "").strip()
        resolved_key = explicit_key or env_key

        # 单中转站多厂商映射：若该厂商未配独立密钥且配置了 RELAY_BASE_URL + RELAY_API_KEY，自动接管路由
        relay_url = os.environ.get("RELAY_BASE_URL", "").strip()
        relay_key = os.environ.get("RELAY_API_KEY", "").strip()
        if provider_id != "scnet" and not explicit_key and not resolved_key and relay_url and relay_key:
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
        if provider_id == "scnet":
            if base_url and base_url.strip().rstrip("/") != self.spec.base_url:
                raise ValueError("SCNet 仅支持官方服务地址")
            self.base_url = self.spec.base_url
        # 即使误选其他厂商，也不能将套餐密钥发给第三方。
        if explicit_key.startswith("sk-tp-"):
            raise ValueError("请在受支持的客户端中使用 Token Plan 密钥，工作台直连需要通用密钥")
        self.api_key = resolved_key

    def is_configured(self) -> bool:
        """检查当前厂商是否具备可调用的凭据（本地 Ollama 无需密钥；拦截误把 URL 填入 API Key 的情况）。"""
        if self.api_key.startswith("sk-tp-") or (self.spec.id == "scnet" and not self.model):
            return False
        if not self.spec.requires_api_key:
            return True
        key = self.api_key.strip()
        if not key:
            return False
        if key.lower().startswith(("http://", "https://")):
            return False
        return True

    def _headers(self) -> dict[str, str]:
        if self.api_key.startswith("sk-tp-"):
            raise ValueError("Token Plan 密钥不可用于工作台直连")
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
        """对瞬态网络/TLS 握手超时或 429/502/503/504 网关抖动自动执行退避重试；非流式长思考超时自动无缝降级 SSE 流式聚合。"""
        url = f"{self.base_url}/chat/completions"
        can_stream = callable(getattr(type(client), "stream", None)) and type(client) is httpx.Client
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                if self._prefer_streaming and can_stream:
                    resp = _stream_collect_chat_completion(client, url, self._headers(), payload)
                else:
                    resp = client.post(url, headers=self._headers(), json=payload)
                if resp.status_code in (429, 502, 503, 504) and attempt < max_attempts:
                    time.sleep(2.0 * attempt)
                    continue
                return resp
            except (httpx.ReadTimeout, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                if can_stream:
                    try:
                        self._prefer_streaming = True
                        resp = _stream_collect_chat_completion(client, url, self._headers(), payload)
                        if resp.status_code in (429, 502, 503, 504) and attempt < max_attempts:
                            time.sleep(2.0 * attempt)
                            continue
                        return resp
                    except (httpx.TransportError, TimeoutError) as stream_exc:
                        last_exc = stream_exc
                if attempt >= max_attempts:
                    raise last_exc
                time.sleep(2.0 * attempt)
            except (httpx.TransportError, TimeoutError) as exc:
                last_exc = exc
                if attempt >= max_attempts:
                    raise
                time.sleep(2.0 * attempt)
        assert last_exc is not None
        raise last_exc

    def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=self._http_timeout()) as client:
            cur_payload = dict(payload)
            if self._force_temperature_one and cur_payload.get("temperature") != 1.0:
                cur_payload["temperature"] = 1.0
            resp = self._post_with_retry(client, cur_payload)
            if resp.status_code in (400, 422) and "response_format" in cur_payload:
                cur_payload = {k: v for k, v in cur_payload.items() if k != "response_format"}
                resp = self._post_with_retry(client, cur_payload)
            if resp.status_code in (400, 422) and cur_payload.get("temperature") != 1.0:
                # 兼容强制要求 temperature=1.0 的高阶推理大模型（如 Kimi-K3.1-Pro / K2.5 / o-series）
                cur_payload = {**cur_payload, "temperature": 1.0}
                resp = self._post_with_retry(client, cur_payload)
                if resp.status_code < 400:
                    self._force_temperature_one = True
            resp.raise_for_status()
            try:
                data = resp.json()
            except Exception as exc:
                preview = _mask_sensitive_text(
                    (getattr(resp, "text", "") or "")[:200],
                    api_key=self.api_key,
                    base_url=self.base_url,
                    mask_base_url=self.uses_relay,
                )
                raise RuntimeError(f"LLM 网关返回非合法 JSON (HTTP {resp.status_code}): {preview}") from exc
            if not isinstance(data, dict):
                raise RuntimeError(f"LLM 网关返回顶层结构非 JSON 对象: {type(data).__name__}")
            return data

    def _apply_provider_payload_defaults(self, payload: dict[str, Any]) -> None:
        """为特定厂商与推理模型补充兼容参数（如 max_tokens 或强制 temperature=1.0）。"""
        if self.spec.id == "scnet" and self.model.startswith("Qwen3-"):
            payload.setdefault("enable_thinking", False)
        if self.spec.id == "anthropic-compat" or "claude" in self.model.lower():
            payload.setdefault("max_tokens", 4096)
        if self._force_temperature_one:
            payload["temperature"] = 1.0

    def chat_json(
        self,
        messages: list[dict[str, Any]],
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.1,
    ) -> tuple[dict[str, Any], ProviderRunRecord]:
        """发送对话请求并稳健提取 JSON 对象（首轮截断/残缺自动自修复重试 1 次），同时返回 Token 与耗时。"""
        if not self.is_configured():
            raise RuntimeError(f"厂商 {self.spec.vendor} 未配置环境变量 {self.spec.env_key} 或中转站 RELAY_API_KEY")

        safe_messages = _flatten_tool_messages_for_json_only(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": safe_messages,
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
        msg_obj = _safe_choice_message(data)
        content = _normalize_message_content(msg_obj.get("content"))
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt_tokens = _safe_int(usage.get("prompt_tokens"), 0)
        completion_tokens = _safe_int(usage.get("completion_tokens"), 0)

        try:
            parsed = extract_json_object(content)
        except ValueError:
            retry_messages = [
                *safe_messages,
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": "上一条回复不是完整闭合的合法 JSON 对象。请用更简洁的摘要重新仅输出一个严格合法的 JSON 对象，不要包含 Markdown 围栏或多余解释。",
                },
            ]
            retry_payload = {**payload, "messages": retry_messages}
            retry_data = self._post_chat(retry_payload)
            retry_msg = _safe_choice_message(retry_data)
            content = _normalize_message_content(retry_msg.get("content"))
            retry_usage = retry_data.get("usage") if isinstance(retry_data.get("usage"), dict) else {}
            prompt_tokens += _safe_int(retry_usage.get("prompt_tokens"), 0)
            completion_tokens += _safe_int(retry_usage.get("completion_tokens"), 0)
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
                if resp.status_code in (400, 422) and payload.get("temperature") != 1.0:
                    # 优先协商强制要求 temperature=1.0 的推理模型（如 Kimi-K3.1-Pro / K2.5），保住完整 Function Calling 能力
                    retry_temp_payload = {**payload, "temperature": 1.0}
                    resp_t1 = self._post_with_retry(client, retry_temp_payload)
                    if resp_t1.status_code < 400:
                        self._force_temperature_one = True
                        resp = resp_t1
                    else:
                        resp = resp_t1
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
                try:
                    data = resp.json()
                except Exception as exc:
                    preview = _mask_sensitive_text(
                        (getattr(resp, "text", "") or "")[:200],
                        api_key=self.api_key,
                        base_url=self.base_url,
                        mask_base_url=self.uses_relay,
                    )
                    raise RuntimeError(f"LLM 网关返回非合法 JSON (HTTP {resp.status_code}): {preview}") from exc
                if not isinstance(data, dict):
                    raise RuntimeError(f"LLM 网关返回顶层结构非 JSON 对象: {type(data).__name__}")
                usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                total_prompt += _safe_int(usage.get("prompt_tokens"), 0)
                total_completion += _safe_int(usage.get("completion_tokens"), 0)

                msg = _safe_choice_message(data)
                raw_tool_calls = msg.get("tool_calls")
                tool_calls: list[dict[str, Any]] = []
                if raw_tool_calls is not None:
                    if not isinstance(raw_tool_calls, list):
                        raise RuntimeError("工具调用列表格式无效")
                    for idx, tc in enumerate(raw_tool_calls):
                        if not isinstance(tc, dict):
                            raise RuntimeError("工具调用格式无效")
                        tc_copy = dict(tc)
                        if not tc_copy.get("id"):
                            tc_copy["id"] = f"call_{round_idx}_{idx}"
                        tool_calls.append(tc_copy)
                content_str = _normalize_message_content(msg.get("content"))

                assistant_msg: dict[str, Any] = {"role": "assistant", "content": content_str}
                if isinstance(msg.get("reasoning_content"), str) and msg["reasoning_content"]:
                    assistant_msg["reasoning_content"] = msg["reasoning_content"]
                if tool_calls:
                    assistant_msg["tool_calls"] = tool_calls
                conv.append(assistant_msg)

                if tool_calls:
                    checked = _checked_calls(tool_calls, tools)
                    for tc, (fn_name, args_dict) in zip(tool_calls, checked, strict=True):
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
                                "tool_call_id": str(tc["id"]),
                                "content": result_text,
                            }
                        )
                    if round_idx < max_rounds:
                        continue
                    break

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
                        # 首轮模型若仅输出纯文本计划而未调工具/未输出 JSON，给一次继续调工具的机会而非直接剥夺
                        if round_idx == 1 and round_idx < max_rounds:
                            conv.append(
                                {
                                    "role": "user",
                                    "content": "请先调用所需工具核实工程事实，或直接输出最终严格合法的 JSON 对象（不要仅输出纯文本说明）。",
                                }
                            )
                            continue
                break

        conv.append({"role": "user", "content": "请基于以上工具查询结果，立即仅输出最终严格的 JSON 对象（不要额外解释）。"})
        parsed, final_rec = self.chat_json(conv, temperature=temperature)
        final_rec.prompt_tokens += total_prompt
        final_rec.completion_tokens += total_completion
        final_rec.duration_ms = int((time.perf_counter() - t0) * 1000)
        return parsed, final_rec, tool_trace

    def probe_connection(self) -> dict[str, Any]:
        """发送低开销最小探测请求，检查 API Key、中转站或本地 Ollama 连通性。"""
        safe_base_url = "relay://***" if self.uses_relay else self.base_url
        if not self.is_configured():
            return {
                "ok": False,
                "provider_id": self.spec.id,
                "vendor": self.spec.vendor,
                "model": self.model,
                "base_url": safe_base_url,
                "uses_relay": self.uses_relay,
                "duration_ms": 0,
                "detail": ("请配置 SCNET_MODEL 和 SCNET_API_KEY（通用密钥）" if self.spec.id == "scnet"
                           else f"未配置凭据（环境变量 {self.spec.env_key} 或 RELAY_API_KEY）"),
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
            if not isinstance(data, dict):
                raise RuntimeError(f"探活响应结构非 JSON 对象: {type(data).__name__}")
            ms = int((time.perf_counter() - t0) * 1000)
            returned_model = str(data.get("model") or self.model)
            msg = _normalize_message_content(_safe_choice_message(data).get("content"))
            return {
                "ok": True,
                "provider_id": self.spec.id,
                "vendor": self.spec.vendor,
                "model": self.model,
                "returned_model": returned_model,
                "base_url": safe_base_url,
                "uses_relay": self.uses_relay,
                "duration_ms": ms,
                "detail": f"连通成功 ({returned_model}, {ms}ms): {msg.strip()[:40]}",
            }
        except Exception as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            safe_err = _mask_sensitive_text(
                str(exc),
                api_key=self.api_key,
                base_url=self.base_url,
                mask_base_url=True,
            )
            return {
                "ok": False,
                "provider_id": self.spec.id,
                "vendor": self.spec.vendor,
                "model": self.model,
                "base_url": safe_base_url,
                "uses_relay": self.uses_relay,
                "duration_ms": ms,
                "detail": f"连接失败 ({ms}ms): {safe_err}",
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
            "architecture_notes": _ensure_str_list(raw.get("architecture_notes")),
            "semantic_findings": _ensure_dict_list(raw.get("semantic_findings")),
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
