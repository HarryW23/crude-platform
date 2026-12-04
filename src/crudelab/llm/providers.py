"""各家大模型的接入。都還沒有用真實密鑰調用驗證過。所有調用都經過 limits.py 的限制（registry.get_provider 負責套上）。

DeepSeek 和 OpenAI 用的是同一種接口格式（chat completions），所以共用一個類；
Claude 的接口不同，用 Anthropic 官方 SDK。

原生工具調用（#42，問答用）：
  chat completions  tools=[{type: function, function: {name, description, parameters}}]，回覆的 message.tool_calls
                    裡 arguments 是 JSON 字串；結果用 {role: tool, tool_call_id, content} 交回。
                    思考模式下 DeepSeek 的 reasoning_content 要在同一題的後續請求裡原樣帶回。
  Claude            tools=[{name, description, input_schema}]，回覆裡的 tool_use 塊；結果用 user 消息裡的
                    tool_result 塊交回（同一輪的全部結果放在一條消息裡）。助手這一輪的 content 原樣帶回（含思考塊）。
"""
from __future__ import annotations

import json as jsonlib

import httpx

from .base import LLMError, LLMProvider, ToolCall, ToolSpec, ToolTurn

# 這些 Claude 模型可能因安全策略拒絕請求；按官方建議開啟服務端後備，讓請求自動改由後備模型完成
_CLAUDE_WITH_FALLBACK = ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1",
                         "claude-fable-5-2")


class OpenAICompatibleProvider(LLMProvider):
    """DeepSeek、OpenAI，以及其他兼容 chat completions 格式的服務。"""

    # 思考模式下，思考過程也算在輸出長度裡：在調用方要求的長度上再留出這麼多給思考，免得回覆被截斷
    THINKING_BUDGET = 16000

    def __init__(self, name: str, base_url: str, api_key: str, model: str, timeout: float = 120.0,
                 thinking: bool | None = None):
        self.name, self.model = name, model
        self._base = base_url.rstrip("/")
        self._url = self._base + "/chat/completions"
        self._key, self._timeout = api_key, timeout
        self.thinking = thinking          # None：不發這個參數（不支持思考模式的供應商）

    def _fail(self, exc: httpx.HTTPStatusError):
        # 錯誤訊息只用狀態碼和我們自己的說明：不轉述對方返回的原文，不帶請求內容（裡面有密鑰和發出去的數據）
        code = exc.response.status_code
        hint = {401: "密鑰無效", 403: "密鑰沒有權限", 402: "帳戶餘額不足", 404: "模型名或接口地址不對",
                400: "請求被拒絕（可能是模型名不對、參數不支持或內容審核）", 422: "請求參數不對",
                429: "觸發了頻率或額度限制"}.get(code, "服務端錯誤" if code >= 500 else "請求被拒絕")
        return LLMError(f"{self.name} 回報錯誤 {code}：{hint}", status=code)

    def list_models(self) -> list[str]:
        try:
            response = httpx.get(self._base + "/models", timeout=30.0,
                                 headers={"Authorization": f"Bearer {self._key}"})
            response.raise_for_status()
            return sorted({str(m["id"]) for m in response.json()["data"]})
        except httpx.HTTPStatusError as exc:
            raise self._fail(exc) from None
        except httpx.HTTPError as exc:
            raise LLMError(f"連不上 {self.name}（{type(exc).__name__}）") from None
        except (KeyError, TypeError, ValueError):
            raise LLMError(f"{self.name} 的模型列表格式不符合預期") from None

    def complete(self, system: str, user: str, *, json: bool = False, max_tokens: int = 4000) -> str:
        if self.thinking:
            max_tokens += self.THINKING_BUDGET
        body: dict = {"model": self.model, "max_tokens": max_tokens,
                      "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if json:
            body["response_format"] = {"type": "json_object"}
        if self.thinking is not None:           # 明確發送，不依賴對方的預設值
            body["thinking"] = {"type": "enabled" if self.thinking else "disabled"}
        try:
            response = httpx.post(self._url, json=body, timeout=self._timeout,
                                  headers={"Authorization": f"Bearer {self._key}"})
            response.raise_for_status()
            payload = response.json()
            choice = payload["choices"][0]
            usage = payload.get("usage") or {}
            self.last_usage = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
            # 讀回覆的每一步都放在 try 裡：choices: [null]、message: null 這類畸形回覆一律報「格式不符合預期」
            text, reason = (choice.get("message") or {}).get("content"), choice.get("finish_reason")
            if text is not None and not isinstance(text, str):
                raise TypeError("content 不是文字")
        except httpx.HTTPStatusError as exc:
            raise self._fail(exc) from None
        except httpx.HTTPError as exc:
            raise LLMError(f"連不上 {self.name}（{type(exc).__name__}）") from None
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise LLMError(f"{self.name} 的回覆格式不符合預期", status=200) from None
        # 下面兩種是對方正常應答（HTTP 200）但內容用不了：記 200，不算「連不上」，不觸發連接失敗的自動暫停
        if not text:
            raise LLMError(f"{self.name} 沒有回覆內容（結束原因：{reason}）", status=200)
        if reason == "length":
            raise LLMError(f"{self.name} 的回覆因長度上限被截斷，結果不完整", status=200)
        return text

    supports_tools = True

    def _messages(self, system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant" and "raw" in m:
                out.append(m["raw"])
            elif m["role"] == "assistant":
                out.append({"role": "assistant", "content": m["text"]})
            else:
                out += [{"role": "tool", "tool_call_id": cid, "content": text} for cid, text, _ in m["results"]]
        return out

    def chat_tools(self, system: str, messages: list[dict], tools: list[ToolSpec], *,
                   max_tokens: int = 4000) -> ToolTurn:
        if self.thinking:
            max_tokens += self.THINKING_BUDGET
        body: dict = {"model": self.model, "max_tokens": max_tokens, "messages": self._messages(system, messages),
                      "tools": [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                                  "parameters": t.parameters}} for t in tools],
                      "tool_choice": "auto"}
        if self.thinking is not None:
            body["thinking"] = {"type": "enabled" if self.thinking else "disabled"}
        try:
            response = httpx.post(self._url, json=body, timeout=self._timeout,
                                  headers={"Authorization": f"Bearer {self._key}"})
            response.raise_for_status()
            payload = response.json()
            choice = payload["choices"][0]
            message = choice["message"]
            usage = payload.get("usage") or {}
            self.last_usage = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
            # 讀回覆的每一步都放在 try 裡：message: null、tool_calls: [null] 這類畸形回覆一律報「格式不符合預期」
            reason = choice.get("finish_reason")
            calls = []
            for item in message.get("tool_calls") or []:
                function = item.get("function") or {}
                args, problem = _parse_args(function.get("arguments"))
                calls.append(ToolCall(id=str(item.get("id")), name=str(function.get("name")), args=args,
                                      error=problem))
            text = message.get("content") or ""
            if not isinstance(text, str):
                raise TypeError("content 不是文字")
            raw = {"role": "assistant", "content": message.get("content"), "tool_calls": message.get("tool_calls")}
            if message.get("reasoning_content") is not None:          # DeepSeek 思考模式：同一題內要原樣帶回
                raw["reasoning_content"] = message["reasoning_content"]
        except httpx.HTTPStatusError as exc:
            error = self._fail(exc)
            if exc.response.status_code in (400, 422):
                error = LLMError(f"{error}。如果是這個模型或接口不支持原生工具調用，在 config/llm.yaml "
                                 "設 chat_protocol: json 改用通用協議", status=error.status)
            raise error from None
        except httpx.HTTPError as exc:
            raise LLMError(f"連不上 {self.name}（{type(exc).__name__}）") from None
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise LLMError(f"{self.name} 的回覆格式不符合預期", status=200) from None
        # 對方正常應答（HTTP 200）但內容用不了：記 200，不算「連不上」
        if reason == "length":
            raise LLMError(f"{self.name} 的回覆因長度上限被截斷，結果不完整", status=200)
        if not calls and not text.strip():
            raise LLMError(f"{self.name} 沒有回覆內容（結束原因：{reason}）", status=200)
        return ToolTurn(text=text, calls=calls, raw={k: v for k, v in raw.items() if v is not None})


def _parse_args(raw) -> tuple[dict | None, str | None]:
    if isinstance(raw, dict):
        return raw, None
    try:
        value = jsonlib.loads(raw or "{}")
    except (TypeError, ValueError):
        return None, "參數不是合法的 JSON"
    return (value, None) if isinstance(value, dict) else (None, "參數必須是一個 JSON 對象")


class AnthropicProvider(LLMProvider):
    """Claude。需要另外安裝：pip install -e ".[anthropic]"。"""

    name = "anthropic"

    # 新型號預設會思考，思考也算在輸出長度裡：一般調用至少留這麼多，免得回覆被截斷。
    # 調用方只要很短的回覆（連通測試要 50）時照它給的來：輸出上限只有 4K / 8K 的舊型號不接受 16000。
    MIN_MAX_TOKENS = 16000
    SMALL_REQUEST = 256

    def __init__(self, model: str, api_key: str | None = None, timeout: float | None = None):
        try:
            import anthropic
        except ImportError as exc:
            raise LLMError('沒有安裝 anthropic 套件，請運行 pip install -e ".[anthropic]"') from exc
        self._sdk = anthropic
        # 給了 key 就用它（來自密鑰文件）；沒給則交給 SDK 按自己的順序找（環境變量、ant auth login 的登錄檔）
        # max_retries=0：SDK 預設會自動重試 2 次，和「失敗就停、不自動重試」的規矩相悖（見 limits.py）
        options: dict = {"max_retries": 0}
        if timeout is not None:
            options["timeout"] = timeout
        if api_key:
            options["api_key"] = api_key
        self._client = anthropic.Anthropic(**options)
        self.model = model

    def list_models(self) -> list[str]:
        sdk = self._sdk
        try:
            return sorted(m.id for m in self._client.models.list(limit=100))
        except sdk.AuthenticationError:
            raise LLMError("Claude 的密鑰無效", status=401) from None
        except sdk.APIStatusError as exc:
            raise LLMError(f"Claude 回報錯誤 {exc.status_code}", status=exc.status_code) from None
        except sdk.APIConnectionError:
            raise LLMError("連不上 Claude") from None

    def _create(self, request: dict):
        """發一次請求並檢查結束原因。有服務端後備的型號走 beta 接口（被安全策略拒絕時自動改由後備模型完成）。"""
        sdk = self._sdk
        try:
            if self.model in _CLAUDE_WITH_FALLBACK:
                response = self._client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request)
            else:
                response = self._client.messages.create(**request)
        except sdk.AuthenticationError:
            raise LLMError("Claude 的密鑰無效", status=401) from None
        except sdk.RateLimitError:
            raise LLMError("Claude 觸發了頻率限制，請稍後再試", status=429) from None
        except sdk.APIStatusError as exc:
            raise LLMError(f"Claude 回報錯誤 {exc.status_code}", status=exc.status_code) from None
        except sdk.APIConnectionError:
            raise LLMError("連不上 Claude") from None
        usage = getattr(response, "usage", None)
        self.last_usage = (getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))
        if response.stop_reason == "refusal":
            raise LLMError("Claude 拒絕了這個請求", status=200)        # 對方正常應答：記 200，不算「連不上」
        if response.stop_reason == "max_tokens":
            raise LLMError("Claude 的回覆因長度上限被截斷，結果不完整", status=200)
        return response

    def _max_tokens(self, requested: int) -> int:
        return requested if requested <= self.SMALL_REQUEST else max(requested, self.MIN_MAX_TOKENS)

    def complete(self, system: str, user: str, *, json: bool = False, max_tokens: int = 4000) -> str:
        if json:
            system += "\n\n只輸出一個 JSON 對象，不要加任何說明文字或代碼塊標記。"
        response = self._create(dict(model=self.model, max_tokens=self._max_tokens(max_tokens), system=system,
                                     messages=[{"role": "user", "content": user}]))
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text:
            raise LLMError("Claude 沒有回覆內容", status=200)
        return text

    supports_tools = True

    @staticmethod
    def _messages(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant" and "raw" in m:
                out.append({"role": "assistant", "content": m["raw"]})          # 原樣帶回，含思考塊
            elif m["role"] == "assistant":
                out.append({"role": "assistant", "content": m["text"]})
            else:                                       # 同一輪的全部結果放在一條消息裡
                out.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": cid, "content": text, "is_error": bad}
                    for cid, text, bad in m["results"]]})
        return out

    def chat_tools(self, system: str, messages: list[dict], tools: list[ToolSpec], *,
                   max_tokens: int = 4000) -> ToolTurn:
        # tool_choice 用預設的 auto：新型號不接受強制調用（any / tool 會 400），由系統提示引導
        response = self._create(dict(model=self.model, max_tokens=self._max_tokens(max_tokens), system=system,
                                     messages=self._messages(messages),
                                     tools=[{"name": t.name, "description": t.description,
                                             "input_schema": t.parameters} for t in tools]))
        if response.stop_reason == "pause_turn":
            raise LLMError("Claude 暫停了這一輪（沒有用到服務端工具，不應出現），請重試", status=200)
        calls = []
        for block in response.content:
            if block.type == "tool_use":
                args, error = _parse_args(block.input)
                calls.append(ToolCall(id=block.id, name=block.name, args=args, error=error))
        text = "".join(block.text for block in response.content if block.type == "text")
        if not calls and not text.strip():
            raise LLMError("Claude 沒有回覆內容", status=200)
        return ToolTurn(text=text, calls=calls, raw=response.content)
