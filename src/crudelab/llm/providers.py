"""各家大模型的接入。都還沒有用真實密鑰調用驗證過。所有調用都經過 limits.py 的限制（registry.get_provider 負責套上）。

DeepSeek 和 OpenAI 用的是同一種接口格式（chat completions），所以共用一個類；
Claude 的接口不同，用 Anthropic 官方 SDK。

原生工具調用（#42，問答用）：
  chat completions  tools=[{type: function, function: {name, description, parameters}}]，回覆的 message.tool_calls
                    裡 arguments 是 JSON 字串；結果用 {role: tool, tool_call_id, content} 交回。
                    思考模式下 DeepSeek 的 reasoning_content 要在同一題的後續請求裡原樣帶回。
  Claude            tools=[{name, description, input_schema}]，回覆裡的 tool_use 塊；結果用 user 消息裡的
                    tool_result 塊交回（同一輪的全部結果放在一條消息裡）。助手這一輪的 content 原樣帶回（含思考塊）。

Claude 的請求（2026-12-23 按官方文檔補全，原來只有最基本的一問一答）：
  思考強度  選了才發：thinking={type: adaptive} 加 output_config={effort}。不選就兩個都不發，用模型自己的預設
            （Opus 5.6 的預設是 medium，而且思考關不掉）。不按型號寫死「誰支持什麼」：不支持的型號會回 400，訊息裡說明。
  流式      一律用流式接收再拼成完整回覆：高強度思考一輪可以好幾分鐘，不流式會被 HTTP 超時切斷。
  緩存      系統提示（和它前面的工具定義）標成可緩存，頂層的 cache_control 再讓逐輪變長的對話也緩存：
            問答一題要來回好幾輪，每輪都帶着前面的全部內容，緩存命中的部分按原價的 5%–10% 計費。
  後備      見 _CLAUDE_WITH_FALLBACK。中途換過模型的回覆帶回時要去掉被拒絕那個模型的思考塊和工具調用（_echo）。
  聯網搜索  後台開了才帶上 web_search 這個服務端工具（只在問答裡）。搜索在對方的服務器上跑，結果是加密的，
            原樣帶回就行；我們只取「搜了什麼、搜到哪些網頁、回答引用了哪幾段」給頁面和數字核對用。
            對方可能把一輪暫停（pause_turn）：原樣帶回再問一次。回覆帶 container 時後面的請求都要帶上它的 id。
"""
from __future__ import annotations

import json as jsonlib
import socket
import threading
import time
from typing import Any

import httpx

from .base import LLMCancelled, LLMError, LLMNotConfigured, LLMProvider, ToolCall, ToolSpec, ToolTurn

# 這些 Claude 模型可能因安全策略拒絕請求；按官方建議開啟服務端後備，讓請求自動改由後備模型完成
_CLAUDE_WITH_FALLBACK = ("claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-6",
                         "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2")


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

    def _post(self, body: dict) -> httpx.Response:
        """發請求、等完整的回覆（這種接口不是流式的）。問答頁按了停止時不再等下去：請求放在另一個線程裡，
        這邊隔一會兒看一眼「停了沒有」，停了就丟下它不管（那個請求自己會結束，結果不要了）。
        不然停掉的這一題要等對方回完才算結束，思考模式下可以好幾分鐘，期間一直佔着並發名額。"""
        def send() -> httpx.Response:
            return httpx.post(self._url, json=body, timeout=self._timeout,
                              headers={"Authorization": f"Bearer {self._key}"})
        if self.should_stop is None:
            return send()
        box: dict = {}

        def run() -> None:
            try:
                box["response"] = send()
            except BaseException as exc:    # 原樣帶回等待的那一邊去處理
                box["error"] = exc
        worker = threading.Thread(target=run, daemon=True, name="llm-request")
        worker.start()
        while worker.is_alive():
            worker.join(0.25)
            if worker.is_alive() and self.should_stop is not None and self.should_stop():
                raise LLMCancelled()
        if "error" in box:
            raise box["error"]
        return box["response"]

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
            response = self._post(body)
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
            response = self._post(body)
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
    """Claude。用 Anthropic 官方 SDK（和其他依賴一起安裝）。"""

    name = "anthropic"
    # 問答的額度比別家大：一輪能同時查好幾個數（所以次數給多，輪數不變），上下文 100 萬 token（所以單次結果給長）
    chat_steps = 24
    chat_result_chars = 20000

    # 思考也算在輸出長度裡（不管返不返回），留得不夠回覆會被截斷。按思考強度留；None 是沒選（用模型的預設強度）
    MAX_TOKENS = {None: 16000, "low": 16000, "medium": 16000, "high": 32000, "xhigh": 64000, "max": 64000}
    # 調用方只要很短的回覆（連通測試要 50）時不留那麼多，但也不能照 50 給：思考關不掉的型號會先把這 50 用完
    SMALL_REQUEST, SMALL_MAX_TOKENS = 256, 4000
    TURN_LIMIT = 900.0          # 一次請求從發出到收完最長等這麼多秒（流式的每個事件都會重置讀取超時，所以另外設總時限）
    WEB_SEARCH = "web_search_20260318"      # 聯網搜索工具的版本（Claude 4.6 以後的型號；更早的型號會回 400）
    WEB_MAX_USES = 6                        # 一個問題最多搜幾次（按次收費，結果也算輸入 token）

    def __init__(self, model: str, api_key: str | None = None, timeout: float | None = None,
                 effort: str | None = None, web: bool = False):
        try:
            import anthropic
        except ImportError as exc:
            raise LLMError("沒有安裝 anthropic 套件：更新一下平台（雙擊更新腳本）會自動裝上") from exc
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
        self.effort = effort or None
        self.web = bool(web)
        # 一個問題用一個對象（registry.get_provider 每次新建），所以這兩樣可以記在對象上：
        self._container: str | None = None      # 對方給的容器（聯網搜索篩結果時用）：之後的請求都要帶上
        self._searching: dict[str, str] = {}    # 已經發出、結果還沒回來的搜索：id → 關鍵詞（結果可能在下一輪才到）

    @staticmethod
    def _no_credentials(exc: Exception) -> LLMNotConfigured | None:
        """密鑰文件裡沒有，SDK 自己也沒找到別的憑證（環境變量、ant auth login 的登錄檔）：它要到發請求時才拋 TypeError。
        這是「還沒配置」，不是對方出錯：照沒配置報（409），不計入「連不上」的自動暫停。"""
        if isinstance(exc, TypeError) and "authentication" in str(exc).lower():
            return LLMNotConfigured(
                "還沒有設定 ANTHROPIC_API_KEY（在服務器上運行 crudelab secret set ANTHROPIC_API_KEY）", status=409)
        return None

    def list_models(self) -> list[str]:
        sdk = self._sdk
        try:
            return sorted(m.id for m in self._client.models.list(limit=100))
        except TypeError as exc:
            missing = self._no_credentials(exc)
            if missing is None:
                raise
            raise missing from None
        except sdk.AuthenticationError:
            raise LLMError("Claude 的密鑰無效", status=401) from None
        except sdk.APIStatusError as exc:
            raise LLMError(f"Claude 回報錯誤 {exc.status_code}", status=exc.status_code) from None
        except sdk.APIConnectionError:
            raise LLMError("連不上 Claude") from None

    def _max_tokens(self, requested: int) -> int:
        if requested <= self.SMALL_REQUEST:
            return self.SMALL_MAX_TOKENS
        return max(requested, self.MAX_TOKENS.get(self.effort, 16000))

    def _request(self, max_tokens: int, system: str, messages: list[dict], tools: list[dict] | None = None) -> dict:
        request: dict = {
            "model": self.model, "max_tokens": self._max_tokens(max_tokens),
            # 系統提示這一塊的標記：它和它前面的工具定義每一輪都一樣，有一個固定的緩存讀取點；
            # 頂層的 cache_control：自動標在最後一塊上，隨着對話變長往後移，前面幾輪的內容也讀緩存
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "cache_control": {"type": "ephemeral"},
            "messages": messages}
        if tools:
            # 不開 eager_input_streaming：工具參數只是幾個短字段，沒有要邊生成邊看的大段內容；
            # 開了之後接口不再替我們校驗參數是不是完整的 JSON
            request["tools"] = tools
        if self.effort:
            request["thinking"] = {"type": "adaptive"}
            request["output_config"] = {"effort": self.effort}
        return request

    GUARD_SECONDS = 0.25        # 看門的線程多久看一次「使用者停了沒有、超過時限沒有」

    def _create(self, request: dict):
        """發一次請求（流式接收，拼成完整回覆）並檢查結束原因。
        有服務端後備的型號走 beta 接口（被安全策略拒絕時自動改由後備模型完成）。

        另有一個看門的線程：思考期間對方只發心跳，接收的循環收不到任何事件，使用者按了停止、或者超過總時限，
        都由它把連接關掉（原來只在收到文字時才檢查，思考的幾分鐘裡停不下來，那一路調用一直佔着並發名額）。
        中途斷開的也記下已經用掉的 token（開頭那條事件裡就有輸入的數）：不然停掉的、斷掉的都不計入每日上限。"""
        deadline = time.monotonic() + self.TURN_LIMIT
        why: list[str] = []         # 看門的線程為什麼關了連接：stop（使用者停了）/ deadline（超過時限）
        finished = threading.Event()
        used: tuple[int | None, int | None] = (None, None)
        response = None
        manager: Any            # 兩個接口返回的類型不同，用法一樣

        def guard(stream) -> None:
            while not finished.wait(self.GUARD_SECONDS):
                if self.should_stop is not None and self.should_stop():
                    why.append("stop")
                elif time.monotonic() > deadline:
                    why.append("deadline")
                else:
                    continue
                _hang_up(stream)
                return

        try:
            if self.model in _CLAUDE_WITH_FALLBACK:
                manager = self._client.beta.messages.stream(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request)
            else:
                manager = self._client.messages.stream(**request)
            with manager as stream:
                threading.Thread(target=guard, args=(stream,), daemon=True, name="claude-guard").start()
                try:
                    for event in stream:
                        if why:
                            break
                        if self.on_text is not None and event.type == "text":       # 回答文字的增量：轉給問答頁
                            self.on_text(event.text)
                    if not why:
                        response = stream.get_final_message()
                finally:
                    finished.set()
                    used = _usage_so_far(stream)
        except LLMError:                # on_text 那邊拋的（使用者停了）
            self.last_usage = used
            raise
        except Exception as exc:
            self.last_usage = used
            if not why:                 # 看門的線程關的連接會在這裡冒出各種錯：那不是對方的問題，按下面的原因報
                raise self._translate(exc, request) from None
        if why:
            self.last_usage = used
            if why[0] == "stop":
                raise LLMCancelled()
            raise LLMError(f"Claude 這一輪超過 {int(self.TURN_LIMIT // 60)} 分鐘還沒有答完，已中止。"
                           "可以把思考強度調低一檔再試", status=200)
        if response is None or response.stop_reason is None:
            # 對方沒發結束事件連接就正常關了（中間的代理提前收線）：手上只有半截回覆，不能當成完整的答案
            self.last_usage = used
            raise LLMError("和 Claude 的連接提前結束，回覆沒有收完，請重試")
        self.last_usage = _claude_usage(getattr(response, "usage", None))
        if response.stop_reason == "refusal":
            raise LLMError("Claude 拒絕了這個請求", status=200)        # 對方正常應答：記 200，不算「連不上」
        if response.stop_reason == "max_tokens":
            raise LLMError("Claude 的回覆因長度上限被截斷，結果不完整"
                           + ("（思考用掉了大部分長度：把思考強度調低一檔再試）" if self.effort else ""), status=200)
        return response

    def _translate(self, exc: Exception, request: dict) -> LLMError:
        """把 SDK 和網絡層的錯誤換成我們自己的說明。錯誤訊息只用狀態碼和我們的話：不轉述對方返回的原文。"""
        sdk = self._sdk
        missing = self._no_credentials(exc)
        if missing is not None:
            return missing
        if isinstance(exc, sdk.AuthenticationError):
            return LLMError("Claude 的密鑰無效", status=401)
        if isinstance(exc, sdk.PermissionDeniedError):
            return LLMError("Claude 回報錯誤 403：這個密鑰沒有權限用這個模型", status=403)
        if isinstance(exc, sdk.NotFoundError):
            return LLMError(f"Claude 回報錯誤 404：沒有 {self.model} 這個模型（型號名以「查可用的模型」為準）",
                            status=404)
        if isinstance(exc, sdk.BadRequestError):
            why = (f"這個型號可能不支持思考強度「{self.effort}」，在後台改成「預設」再試；" if self.effort else "")
            if "tools" in request and any(t.get("name") == "web_search" for t in request["tools"]):
                why += "聯網搜索可能被帳戶管理員在 Claude Console 關掉了、或這個型號不支持，在後台關掉聯網搜索再試；"
            return LLMError(f"Claude 回報錯誤 400：請求被拒絕（{why}也可能是模型名不對、"
                            "帳戶的數據保留設置不符合這個型號的要求，或內容審核）", status=400)
        if isinstance(exc, sdk.RateLimitError):
            return LLMError("Claude 觸發了頻率限制，請稍後再試", status=429)
        if isinstance(exc, sdk.APIStatusError):
            # 流式接收到一半時對方報錯（多半是過載）：HTTP 狀態碼已經是 200，按服務端錯誤記
            code = exc.status_code if exc.status_code >= 400 else 500
            return LLMError(f"Claude 回報錯誤 {code}" + ("（對方服務出錯或過載，請稍後再試）" if code >= 500 else ""),
                            status=code)
        if isinstance(exc, sdk.APITimeoutError) or "Timeout" in type(exc).__name__:
            return LLMError("等 Claude 回覆超時")
        if isinstance(exc, sdk.APIConnectionError):
            return LLMError("連不上 Claude")
        # 已經開始收了才斷的：SDK 只在發請求時把網絡錯誤包成它自己的類型，收到一半斷線、讀超時是網絡庫的原始錯誤
        return LLMError(f"和 Claude 的連接中途斷了，回覆沒有收完，請重試（{type(exc).__name__}）")

    def complete(self, system: str, user: str, *, json: bool = False, max_tokens: int = 4000) -> str:
        if json:
            system += "\n\n只輸出一個 JSON 對象，不要加任何說明文字或代碼塊標記。"
        response = self._create(self._request(max_tokens, system, [{"role": "user", "content": user}]))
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
        defs: list[dict] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                            for t in tools]
        if self.web:                                    # 放在最後：前面的工具定義不變，緩存照樣命中
            defs.append({"type": self.WEB_SEARCH, "name": "web_search", "max_uses": self.WEB_MAX_USES})
        request = self._request(max_tokens, system, self._messages(messages), tools=defs)
        if self._container:
            request["container"] = self._container
        response = self._create(request)
        container = getattr(getattr(response, "container", None), "id", None)
        if container:
            self._container = container
        content = _echo(response.content)
        searched, sources = self._web(content)
        if response.stop_reason == "pause_turn":
            if not self.web:
                raise LLMError("Claude 暫停了這一輪（沒有用到服務端工具，不應出現），請重試", status=200)
            said = "".join(block.text for block in content if block.type == "text")
            return ToolTurn(text=said, raw=content, paused=True, web=searched, sources=sources)
        calls = []
        if response.stop_reason == "tool_use":      # 只有因為要調工具而停下時才執行：其他原因停下的，調用可能不完整
            for block in content:
                if block.type == "tool_use":
                    args, error = _parse_args(block.input)
                    calls.append(ToolCall(id=block.id, name=block.name, args=args, error=error))
        text = "".join(block.text for block in content if block.type == "text")
        if not calls and not text.strip():
            raise LLMError("Claude 沒有回覆內容", status=200)
        return ToolTurn(text=text, calls=calls, raw=content, web=searched, sources=sources)

    def _web(self, content: list) -> tuple[list[dict], list[dict]]:
        """從一輪回覆裡取出聯網搜索的痕跡：搜了什麼、搜到哪些網頁（給頁面的「依據」），回答引用了哪幾段（給數字核對）。
        搜索結果的正文是加密的，我們讀不到；讀得到的是標題、網址，和回答引用的那一小段原文（cited_text）。"""
        searched: list[dict] = []
        sources: list[dict] = []
        for block in content:
            if block.type == "server_tool_use" and block.name == "web_search":
                query = block.input.get("query") if isinstance(block.input, dict) else None
                self._searching[block.id] = str(query or "")
            elif block.type == "web_search_tool_result":
                found = block.content
                if isinstance(found, list):             # 成功是一個列表（可以是空的）；出錯是一個帶 error_code 的對象
                    result: dict = {"pages": [{"title": page.title, "url": page.url, "page_age": page.page_age}
                                              for page in found]}
                else:
                    result = {"error": f"搜索沒有成功（{getattr(found, 'error_code', '原因不明')}）"}
                searched.append({"query": self._searching.pop(block.tool_use_id, ""), "result": result})
            elif block.type == "text":
                for cite in getattr(block, "citations", None) or []:
                    if cite.type == "web_search_result_location":
                        sources.append({"url": cite.url, "title": cite.title, "cited_text": cite.cited_text})
        return searched, sources


def _hang_up(stream) -> None:
    """把正在接收的連接掐斷，讓卡在讀取裡的那個線程馬上出來。
    光關閉不行：那個線程正停在系統的讀取調用裡，關掉連接叫不醒它，要等對方下一次發數據（思考時可能十幾秒才一個心跳）；
    對套接字做 shutdown 才會立刻返回。拿不到套接字（換了網絡庫的實現）就退回關閉，下一個事件到了循環自己會停。"""
    try:
        network = stream.response.extensions.get("network_stream")
        sock = network.get_extra_info("socket") if network is not None else None
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
            return
    except Exception:
        pass
    try:
        stream.close()
    except Exception:
        pass


def _usage_so_far(stream) -> tuple[int | None, int | None]:
    """流還沒收完時已經知道用了多少 token（開頭的事件給輸入的數；輸出的數要到結束事件才準，中途只有個起始值）。"""
    try:
        return _claude_usage(stream.current_message_snapshot.usage)
    except Exception:                   # 連開頭的事件都沒收到
        return (None, None)


def _echo(content: list) -> list:
    """下一輪要帶回的助手內容。一般是原樣（思考塊不能動，空的也要留）。
    中途換過後備模型時內容裡有 fallback 塊：最後一個 fallback 塊之前的思考塊和工具調用是被拒絕的那個模型留下的，
    按官方要求不帶回（也就不執行）；它前面的文字和 fallback 塊本身留在原位。"""
    last = max((i for i, block in enumerate(content) if block.type == "fallback"), default=-1)
    # 服務端工具（聯網搜索）成對的調用和結果可以留；只有調用、結果還沒回來的不留
    answered = {getattr(block, "tool_use_id", None) for block in content[:max(last, 0)]
                if block.type.endswith("_tool_result")}

    def keep(block) -> bool:
        return (block.type in ("text", "fallback") or block.type.endswith("_tool_result")
                or (block.type == "server_tool_use" and block.id in answered))
    return [block for i, block in enumerate(content) if i >= last or keep(block)]


def _claude_usage(usage) -> tuple[int | None, int | None]:
    """（輸入, 輸出）token 數。輸入包含寫入緩存和從緩存讀的：都是這次請求處理的 token，用量上限按它算
    （緩存讀取實際便宜得多，所以按這個數估的花費是上限）。換過後備模型時頂層的 usage 只算最後作答的那一次，
    iterations 裡才是每一次嘗試的明細。"""
    if usage is None:
        return None, None
    parts = getattr(usage, "iterations", None) or [usage]

    def total(*fields: str) -> int:
        return sum(int(getattr(part, f, 0) or 0) for part in parts for f in fields)
    return total("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"), total("output_tokens")
