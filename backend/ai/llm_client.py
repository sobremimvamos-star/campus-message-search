"""大模型客户端 —— OpenAI 兼容格式。

=====================================================================
为什么用 OpenAI 兼容格式而不是绑定某一家
=====================================================================

目标用户是学生，可能用通义、DeepSeek、Kimi、智谱，或者学校的自建服务。
这些**全部提供 OpenAI 兼容接口**（`/chat/completions`）。

所以只要按这个格式写，用户填不同的 base_url + key + model 就能切换供应商，
不需要改代码、不需要重新打包。

这也是把 LLM 配置放在「设置页」而不是写死在代码里的原因（见 ADR-006）。

=====================================================================
错误分类
=====================================================================

不同错误对用户的含义完全不同，必须区分（和采集层的思路一致）：

    AUTH_ERROR    Key 无效/过期     → 用户需去设置页改
    QUOTA_ERROR   额度不足/欠费     → 用户需充值或换 Key
    RATE_LIMIT    请求过于频繁      → 程序退避重试即可
    TIMEOUT       超时              → 程序重试
    BAD_REQUEST   模型名错误等      → 用户需改配置
    SERVER_ERROR  供应商故障        → 程序重试

统一报"调用失败"会让用户不知道该怎么办 —— 这是本项目反复避免的模式。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any

import httpx


class LLMError(str, Enum):
    """调用失败的分类。"""

    AUTH = "auth"                # Key 无效
    QUOTA = "quota"              # 额度不足
    RATE_LIMIT = "rate_limit"    # 频率限制
    TIMEOUT = "timeout"          # 超时
    BAD_REQUEST = "bad_request"  # 请求本身有问题（如模型名错）
    SERVER = "server"            # 供应商故障
    NETWORK = "network"          # 网络不通
    UNKNOWN = "unknown"

    @property
    def retryable(self) -> bool:
        """是否值得重试。

        认证和配置错误重试没有意义，只会浪费时间和额度。
        """
        return self in (
            LLMError.RATE_LIMIT,
            LLMError.TIMEOUT,
            LLMError.SERVER,
            LLMError.NETWORK,
        )

    @property
    def user_hint(self) -> str:
        """给用户看的中文提示。"""
        return {
            LLMError.AUTH: "API Key 无效或已过期，请到设置页检查",
            LLMError.QUOTA: "API 额度不足或已欠费，请充值或更换 Key",
            LLMError.RATE_LIMIT: "请求过于频繁，稍后会自动重试",
            LLMError.TIMEOUT: "请求超时，稍后会自动重试",
            LLMError.BAD_REQUEST: "请求被拒绝，请检查模型名等配置",
            LLMError.SERVER: "AI 服务暂时故障，稍后会自动重试",
            LLMError.NETWORK: "无法连接 AI 服务，请检查网络",
            LLMError.UNKNOWN: "AI 调用失败",
        }[self]


class LLMCallError(Exception):
    """带分类的调用异常。"""

    def __init__(self, kind: LLMError, message: str, status: int | None = None):
        self.kind = kind
        self.status = status
        super().__init__(message)


@dataclass(slots=True)
class LLMResponse:
    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed_ms: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMClient:
    """OpenAI 兼容的聊天补全客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 60.0,
        max_retries: int = 3,
    ) -> None:
        self.base_url = self._normalize_base(base_url)
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries

    @staticmethod
    def _normalize_base(url: str) -> str:
        """归一化 base_url。

        用户可能填：
            https://api.deepseek.com
            https://api.deepseek.com/
            https://api.deepseek.com/v1
            https://api.deepseek.com/v1/chat/completions   ← 整条粘进来
        统一转成不带尾部 /chat/completions 的形式。
        """
        url = (url or "").strip().rstrip("/")
        for suffix in ("/chat/completions", "/completions"):
            if url.endswith(suffix):
                url = url[: -len(suffix)]
        return url.rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 600,
        json_mode: bool = True,
    ) -> LLMResponse:
        """发起一次对话补全。带退避重试。

        temperature 默认 0.1：分类任务要稳定，不需要创造性。
        """
        if not self.configured:
            raise LLMCallError(LLMError.AUTH, "未配置 API Key / Base URL / 模型名")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            # 部分供应商不支持 response_format，失败时会在下面自动重试去掉它
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"

        last_error: LLMCallError | None = None

        for attempt in range(self.max_retries):
            if attempt:
                # 指数退避：1s, 2s, 4s（封顶 8s）
                time.sleep(min(2 ** (attempt - 1), 8))

            started = time.time()
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException as e:
                last_error = LLMCallError(LLMError.TIMEOUT, f"请求超时：{e}")
                continue
            except httpx.HTTPError as e:
                last_error = LLMCallError(LLMError.NETWORK, f"网络错误：{e}")
                continue

            elapsed_ms = int((time.time() - started) * 1000)

            if resp.status_code == 200:
                try:
                    payload_json = resp.json()
                except ValueError as e:
                    last_error = LLMCallError(
                        LLMError.SERVER, f"响应不是合法 JSON：{str(e)[:120]}"
                    )
                    continue
                return self._parse_response(payload_json, elapsed_ms)

            # ---- 错误分类 ----
            body = resp.text[:400]

            if resp.status_code in (401, 403):
                raise LLMCallError(LLMError.AUTH, f"认证失败：{body}", resp.status_code)

            if resp.status_code == 429:
                last_error = LLMCallError(
                    LLMError.RATE_LIMIT, f"频率限制：{body}", 429
                )
                continue

            if resp.status_code == 402 or "quota" in body.lower() or "欠费" in body:
                raise LLMCallError(LLMError.QUOTA, f"额度不足：{body}", resp.status_code)

            if resp.status_code == 400:
                # 常见：供应商不支持 response_format
                if json_mode and "response_format" in body:
                    payload.pop("response_format", None)
                    json_mode = False
                    last_error = LLMCallError(
                        LLMError.BAD_REQUEST, "供应商不支持 JSON 模式，已降级重试"
                    )
                    continue
                raise LLMCallError(
                    LLMError.BAD_REQUEST, f"请求被拒绝：{body}", 400
                )

            if resp.status_code >= 500:
                last_error = LLMCallError(
                    LLMError.SERVER, f"服务端错误：{body}", resp.status_code
                )
                continue

            raise LLMCallError(
                LLMError.UNKNOWN, f"HTTP {resp.status_code}：{body}", resp.status_code
            )

        raise last_error or LLMCallError(LLMError.UNKNOWN, "调用失败")

    # ------------------------------------------------------------------
    def _parse_response(self, data: dict[str, Any], elapsed_ms: int) -> LLMResponse:
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMCallError(LLMError.SERVER, f"响应格式异常：{str(e)[:150]}") from e

        usage = data.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        return LLMResponse(
            content=content if isinstance(content, str) else str(content or ""),
            model=data.get("model") or self.model,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            elapsed_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    def test_connection(self) -> dict[str, Any]:
        """测试连通性。给设置页的"测试连接"按钮用。

        返回结构化的结果，而不是抛异常 —— 界面要展示具体原因。
        """
        if not self.configured:
            return {
                "ok": False,
                "kind": LLMError.AUTH.value,
                "message": "请先填写 Base URL、API Key 和模型名",
            }

        try:
            resp = self.chat(
                [{"role": "user", "content": "回复两个字：正常"}],
                max_tokens=10,
                json_mode=False,
            )
            return {
                "ok": True,
                "message": "连接正常",
                "model": resp.model,
                "reply": resp.content.strip()[:40],
                "elapsed_ms": resp.elapsed_ms,
            }
        except LLMCallError as e:
            return {
                "ok": False,
                "kind": e.kind.value,
                "message": e.kind.user_hint,
                "detail": str(e)[:300],
                "retryable": e.kind.retryable,
            }

    # ------------------------------------------------------------------
    def list_models(self) -> dict[str, Any]:
        """拉取 OpenAI 兼容接口的可用模型列表（GET /models）。

        若用户填的是不带 /v1 的根地址（如 https://api.siliconflow.cn）且返回 404，
        自动再试一次 {base_url}/v1/models。
        """
        if not self.base_url or not self.api_key:
            return {
                "ok": False,
                "kind": LLMError.AUTH.value,
                "message": "请先填写 Base URL 和 API Key",
                "models": [],
            }

        headers = {"Authorization": f"Bearer {self.api_key}"}
        candidates = [(self.base_url, f"{self.base_url}/models")]
        if not self.base_url.rstrip("/").endswith(("/v1", "/v2", "/v3", "/v4")):
            v1_base = f"{self.base_url}/v1"
            candidates.append((v1_base, f"{v1_base}/models"))

        last_err: dict[str, Any] | None = None
        for resolved_base, url in candidates:
            try:
                with httpx.Client(timeout=min(self.timeout, 20.0)) as client:
                    resp = client.get(url, headers=headers)
            except httpx.TimeoutException as e:
                return {
                    "ok": False,
                    "kind": LLMError.TIMEOUT.value,
                    "message": LLMError.TIMEOUT.user_hint,
                    "detail": str(e)[:240],
                    "models": [],
                }
            except httpx.HTTPError as e:
                return {
                    "ok": False,
                    "kind": LLMError.NETWORK.value,
                    "message": LLMError.NETWORK.user_hint,
                    "detail": str(e)[:240],
                    "models": [],
                }

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as e:
                    return {
                        "ok": False,
                        "kind": LLMError.SERVER.value,
                        "message": "模型列表响应不是合法 JSON",
                        "detail": str(e)[:200],
                        "models": [],
                    }
                raw_items = (
                    data.get("data")
                    if isinstance(data, dict) and isinstance(data.get("data"), list)
                    else (
                        data.get("models")
                        if isinstance(data, dict) and isinstance(data.get("models"), list)
                        else (data if isinstance(data, list) else [])
                    )
                )
                seen: set[str] = set()
                models: list[str] = []
                for item in raw_items:
                    mid = (
                        (item.get("id") or item.get("name"))
                        if isinstance(item, dict)
                        else (item if isinstance(item, str) else None)
                    )
                    if isinstance(mid, str) and mid.strip() and mid.strip() not in seen:
                        clean = mid.strip()
                        seen.add(clean)
                        models.append(clean)
                models.sort(key=str.lower)
                return {
                    "ok": True,
                    "models": models,
                    "count": len(models),
                    "base_url": resolved_base,
                    "message": f"已获取 {len(models)} 个模型" if models else "接口未返回可用模型",
                }

            if resp.status_code == 404 and len(candidates) > 1 and resolved_base == self.base_url:
                last_err = {
                    "ok": False,
                    "kind": LLMError.BAD_REQUEST.value,
                    "message": "未找到模型列表接口，请确认 Base URL（通常需带 /v1）",
                    "detail": resp.text[:240],
                    "models": [],
                }
                continue

            if resp.status_code in (401, 403):
                return {
                    "ok": False,
                    "kind": LLMError.AUTH.value,
                    "message": LLMError.AUTH.user_hint,
                    "detail": resp.text[:240],
                    "models": [],
                }
            if resp.status_code == 429:
                return {
                    "ok": False,
                    "kind": LLMError.RATE_LIMIT.value,
                    "message": LLMError.RATE_LIMIT.user_hint,
                    "detail": resp.text[:240],
                    "models": [],
                }
            if resp.status_code >= 500:
                return {
                    "ok": False,
                    "kind": LLMError.SERVER.value,
                    "message": LLMError.SERVER.user_hint,
                    "detail": resp.text[:240],
                    "models": [],
                }
            return {
                "ok": False,
                "kind": LLMError.BAD_REQUEST.value,
                "message": f"获取模型失败（HTTP {resp.status_code}），可手动填写模型名",
                "detail": resp.text[:240],
                "models": [],
            }

        return last_err or {
            "ok": False,
            "kind": LLMError.UNKNOWN.value,
            "message": "获取模型失败",
            "models": [],
        }


# ======================================================================
# 从数据库设置构造客户端
# ======================================================================
def client_from_settings(get_setting) -> LLMClient | None:
    """从设置读取配置并构造客户端。

    Args:
        get_setting: 形如 f(key) -> value 的读取函数

    Returns:
        配置齐全时返回客户端，否则返回 None（调用方据此降级到规则引擎）
    """
    base_url = get_setting("llm_base_url") or ""
    api_key = get_setting("llm_api_key") or ""
    model = get_setting("llm_model") or ""

    if not (base_url and api_key and model):
        return None

    return LLMClient(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout=float(get_setting("llm_timeout") or 60),
        max_retries=int(get_setting("llm_max_retries") or 3),
    )
