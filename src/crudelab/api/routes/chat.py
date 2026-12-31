"""對話式查詢。"""
from __future__ import annotations

import asyncio
import json
import logging
import threading

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ... import credentials, db
from ...llm import LLMError, LLMNotConfigured, get_provider
from ...llm import chat as chat_service
from ...llm.base import LLMCancelled
from ...models import AuditLog
from ..deps import DB, AppState, get_actor, get_state

logger = logging.getLogger(__name__)
HEARTBEAT = 15.0        # 這麼多秒沒有進度就發一行註釋：模型想得久的時候，中間的代理不會以為連接斷了

router = APIRouter(tags=["chat"])


class Turn(BaseModel):
    role: str = Field(max_length=16)
    content: str = Field(max_length=8000)       # 限長：歷史由頁面帶上，不能讓它變成一次發出大量 token 的口子


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    history: list[Turn] = Field(default=[], max_length=40)    # 之前的問答（只要文字），由頁面保存並帶上
    effort: str | None = Field(default=None, max_length=16)   # 這一題的思考強度（只有 Claude 用）；不給就用後台存的


@router.get("/chat/tools")
def tools():
    """問答能用的工具清單。全部唯讀。"""
    return [{"name": name, "usage": doc} for name, (_, doc) in chat_service.TOOLS.items()]


@router.post("/chat")
def chat(body: ChatRequest, session: Session = DB, state: AppState = Depends(get_state),
         actor: str = Depends(get_actor)):
    """回答一個問題。回傳回答、完整的取數過程（steps），以及數字核對的結果。問答不會修改任何數據。"""
    try:
        result = chat_service.answer(get_provider("chat", state.cfg.llm, effort=body.effort), session, state.cfg,
                                     body.question,
                                     [t.model_dump() for t in body.history], protocol=state.cfg.llm.chat_protocol)
    except LLMNotConfigured as exc:
        raise HTTPException(409, str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    session.add(_audit(actor, body.question, result))
    return result


def _audit(actor: str, question: str, result: dict) -> AuditLog:
    return AuditLog(actor=actor, action="chat", entity="llm", entity_id=f"{result['provider']}/{result['model']}"[:128],
                    detail={"question": question[:300], "tools": [s["tool"] for s in result["steps"]],
                            "guard_passed": result["guard_passed"], "effort": result.get("effort")})


@router.post("/chat/stream")
def chat_stream(body: ChatRequest, state: AppState = Depends(get_state), actor: str = Depends(get_actor)):
    """和 POST /chat 一樣回答一個問題，但邊做邊推送進度（text/event-stream，每行 data: 後面是一個 JSON）：
    round / text / step（見 llm/chat.py 開頭），最後一條是 {"type": "done", "result": …} 或
    {"type": "error", "message": …}。
    頁面關掉或按了停止（連接斷開）之後，這一題在下一次有進度時中止，不再往下查。"""
    try:
        provider = get_provider("chat", state.cfg.llm, effort=body.effort)
    except LLMNotConfigured as exc:
        raise HTTPException(409, str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    cfg, protocol, history = state.cfg, state.cfg.llm.chat_protocol, [t.model_dump() for t in body.history]

    async def stream():
        # 幹活的線程把進度交給這個協程往外推。寫成協程是為了連接一斷（頁面關掉、按了停止）這裡馬上知道：
        # 請求被取消時 finally 立刻執行，不用等垃圾回收
        loop = asyncio.get_running_loop()
        events: asyncio.Queue = asyncio.Queue()
        stopped = threading.Event()

        def push(event: dict | None) -> None:
            try:
                loop.call_soon_threadsafe(events.put_nowait, event)
            except RuntimeError:        # 服務正在關閉，事件循環已經沒了
                pass

        def progress(event: dict) -> None:
            if stopped.is_set():
                raise LLMCancelled()
            push(event)

        def work() -> None:
            # 另開線程和數據庫會話：這個請求自己的會話在開始推送之前就交還了
            try:
                with db.session_scope() as session:
                    result = chat_service.answer(provider, session, cfg, body.question, history, protocol=protocol,
                                                 on_event=progress, should_stop=stopped.is_set)
                    session.add(_audit(actor, body.question, result))
                push({"type": "done", "result": result})
            except LLMCancelled:
                pass
            except LLMError as exc:             # 推送的內容不經過全局的錯誤處理：這裡自己脫敏
                push({"type": "error", "message": credentials.redact(exc)})
            except Exception as exc:            # 不把內部的錯誤原文推給頁面（裡面可能有 SQL、路徑）：只說類型
                logger.exception("問答出錯")
                push({"type": "error", "message": f"服務器出錯（{type(exc).__name__}），詳情見服務器日誌"})
            finally:
                push(None)

        threading.Thread(target=work, daemon=True, name="chat-stream").start()
        try:
            while True:
                try:
                    event = await asyncio.wait_for(events.get(), HEARTBEAT)
                except TimeoutError:
                    yield ": 還在進行\n\n"
                    continue
                if event is None:
                    return
                yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
        finally:
            stopped.set()               # 頁面那邊斷開了（或已經推完）：告訴幹活的線程別再往下做
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
