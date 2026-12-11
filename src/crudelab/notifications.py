"""通知：定時任務失敗、持續失敗、恢復時，發到群機器人或郵箱。

什麼時候發（只看定時觸發的執行；手動點的當場就看到結果了，不發）：
  failure    這次失敗，而上一次有結果的執行不是失敗 —— 剛出問題
  reminder   連續失敗，且距上次為這個任務發通知已超過 repeat_hours —— 提醒還沒好，但不轟炸
  recovery   這次成功，而上一次有結果的執行是失敗 —— 好了
「跳過」（沒有可做的事）不算有結果，判斷時略過。

安全：
  - 群機器人的地址本身就是密鑰（拿到地址就能往群裡發消息），和 API key 一樣從 credentials 取，不寫進配置。
  - 通知內容發出前過一遍脫敏；發送失敗時只記狀態碼或異常類型，不記地址。
  - 地址必須是 https（本機地址除外，測試用）。
每次通知和各渠道的發送結果記在 notification 表。發送失敗不會影響任務本身，也不會重試。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import smtplib
import ssl
import time
from datetime import timedelta
from email.message import EmailMessage
from urllib.parse import quote_plus, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import credentials, db, switches
from .config import Config
from .models import JobRun, Notification, utcnow
from .schema import CHANNEL_CREDENTIALS, ChannelDef, JobDef

TYPE_NAMES = {"wecom": "企業微信群機器人", "dingtalk": "釘釘群機器人", "feishu": "飛書群機器人", "slack": "Slack",
              "webhook": "自定義地址", "email": "郵件"}
PREFIX = "【crudelab】"       # 釘釘機器人如果設了「自定義關鍵詞」安全設置，把關鍵詞設成 crudelab 即可
TIMEOUT = 15.0
log = logging.getLogger("crudelab.notifications")


def credential_name(channel: ChannelDef) -> str:
    return channel.credential or CHANNEL_CREDENTIALS[channel.type]


def job_channels(cfg: Config, job: JobDef) -> list[str]:
    """這個任務的通知發到哪些渠道：notify 寫了就按它，沒寫就是 default 為 true 的渠道。"""
    if job.notify is not None:
        return list(job.notify)
    return default_channels(cfg)


def default_channels(cfg: Config) -> list[str]:
    """沒指定渠道時發到哪裡：default 為 true 的渠道。"""
    return [c.code for c in cfg.notifications.channels if c.default]


def dingtalk_secret_name(channel: ChannelDef) -> str:
    """釘釘「加簽」密鑰的名字，跟著地址的名字走：NOTIFY_DINGTALK_WEBHOOK_OPS → NOTIFY_DINGTALK_SECRET_OPS。"""
    return credential_name(channel).replace("NOTIFY_DINGTALK_WEBHOOK", "NOTIFY_DINGTALK_SECRET", 1)


def dingtalk_signed(url: str, secret: str, now_ms: int | None = None) -> str:
    """釘釘機器人的「加簽」：地址後面加 timestamp（毫秒）和 sign = base64(HMAC-SHA256(密鑰, "時間戳\n密鑰"))。
    簽名一小時內有效，所以每次發送時現算。"""
    stamp = str(now_ms if now_ms is not None else int(time.time() * 1000))
    digest = hmac.new(secret.encode(), f"{stamp}\n{secret}".encode(), hashlib.sha256).digest()
    joiner = "&" if "?" in url else "?"
    return f"{url}{joiner}timestamp={stamp}&sign={quote_plus(base64.b64encode(digest).decode())}"


# 釘釘回 200 但拒收時的錯誤碼。310000 是安全設置沒通過（關鍵詞、加簽、IP 白名單三種之一，errmsg 會說是哪種）
DINGTALK_ERRORS = {310000: "釘釘的安全設置沒通過", 300001: "釘釘說機器人地址（access_token）不對",
                   130101: "發得太快，釘釘每個機器人每分鐘最多 20 條"}


def is_configured(channel: ChannelDef) -> bool:
    return bool(credentials.get(credential_name(channel)))


# ------------------------------ 發送 ------------------------------

def _payload(kind: str, title: str, body: str, extra: dict) -> dict:
    text = f"{PREFIX}{title}\n{body}"
    if kind in ("wecom", "dingtalk"):
        return {"msgtype": "text", "text": {"content": text}}
    if kind == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if kind == "slack":
        return {"text": text}
    return {"source": "crudelab", "title": title, "text": body, **extra}


def _send_webhook(channel: ChannelDef, title: str, body: str, extra: dict) -> str:
    url = credentials.get(credential_name(channel))
    if not url:
        return "還沒有設定地址"
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
        return "地址必須以 https:// 開頭"
    if channel.type == "dingtalk":
        secret = credentials.get(dingtalk_secret_name(channel))
        if secret:
            url = dingtalk_signed(url, secret)
    try:
        response = httpx.post(url, json=_payload(channel.type, title, body, extra), timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        return f"發送失敗（{type(exc).__name__}）"          # 不記異常原文：裡面有地址
    if response.status_code != 200:
        return f"對方回報 {response.status_code}"
    try:    # 企業微信 / 釘釘 / 飛書：狀態碼 200 也可能是失敗，要看回覆裡的 errcode / code
        reply = response.json()
        code = reply.get("errcode", reply.get("code", 0)) if isinstance(reply, dict) else 0
        why = str(reply.get("errmsg") or reply.get("msg") or "")[:120] if isinstance(reply, dict) else ""
    except ValueError:
        code, why = 0, ""
    if code in (0, None):
        return "ok"
    known = DINGTALK_ERRORS.get(code) if channel.type == "dingtalk" else None
    detail = f"：{credentials.redact(why)}" if why else ""
    return f"{known}（錯誤碼 {code}{detail}）" if known else f"對方拒絕了這條消息（錯誤碼 {code}{detail}）"


def _send_email(channel: ChannelDef, title: str, body: str) -> str:
    password = credentials.get(credential_name(channel))
    if not password:
        return f"還沒有設定 {credential_name(channel)}"
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = PREFIX + title, channel.mail_from, ", ".join(channel.mail_to)
    message.set_content(body)
    context = ssl.create_default_context()
    # email 渠道的校驗保證 smtp_host 和 mail_from 都有
    host, user = channel.smtp_host or "", channel.smtp_username or channel.mail_from or ""
    try:
        server: smtplib.SMTP
        if channel.smtp_security == "ssl":
            server = smtplib.SMTP_SSL(host, channel.smtp_port, timeout=TIMEOUT, context=context)
        else:
            server = smtplib.SMTP(host, channel.smtp_port, timeout=TIMEOUT)
        with server:                                     # starttls 失敗時連接也要關掉
            if channel.smtp_security != "ssl":
                server.starttls(context=context)
            server.login(user, password)
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        return "郵箱拒絕登錄：用戶名或密碼（授權碼）不對"
    except (smtplib.SMTPException, OSError) as exc:
        return f"發送失敗（{type(exc).__name__}）"
    return "ok"


def _deliver_one(channel: ChannelDef, title: str, body: str, extra: dict) -> str:
    try:
        return (_send_email(channel, title, body) if channel.type == "email"
                else _send_webhook(channel, title, body, extra))
    except Exception as exc:                                # 通知出錯不能影響調用方
        log.exception("通知渠道 %s 出錯", channel.code)
        return f"發送失敗（{type(exc).__name__}）"


def deliver(cfg: Config, title: str, body: str, *, event: str, channels: list[str] | None = None) -> dict[str, str]:
    """不碰數據庫地直接發：給 crudelab watchdog 用。它在另一台機器上，被監控的數據庫連不上也要能發。

    channels 不給就發到所有 default 為 true、enabled 為 true、已配置地址的渠道；後台的開關存在被監控那台的數據庫裡，
    這裡讀不到，所以以配置文件為準。"""
    title, body = credentials.redact(title)[:200], credentials.redact(body)[:3000]
    results = {}
    for channel in cfg.notifications.channels:
        if channels is not None and channel.code not in channels:
            continue
        if channels is None and not (channel.default and channel.enabled):
            continue
        if not is_configured(channel):
            results[channel.code] = f"還沒有設定 {credential_name(channel)}" if channels is not None else "未配置，跳過"
            continue
        results[channel.code] = _deliver_one(channel, title, body, {"event": event})
    return results


def send(cfg: Config, title: str, body: str, *, event: str, job_code: str | None = None,
         only: str | None = None, channels: list[str] | None = None,
         ignore_switches: bool = False) -> dict[str, str]:
    """發一條通知到開著且已配置的渠道，並記錄。回傳 {渠道代碼: "ok" 或原因}。

    channels 限定發到哪些渠道（任務的 notify）；only 指定只發某一個渠道；ignore_switches 用於「發送測試」。
    """
    title, body = credentials.redact(title)[:200], credentials.redact(body)[:3000]
    with db.session_scope() as session:
        state = switches.load(session, cfg)
    results: dict[str, str] = {}
    if ignore_switches or state[switches.NOTIFY]:
        for channel in cfg.notifications.channels:
            if (only and channel.code != only) or (channels is not None and channel.code not in channels):
                continue
            if not ignore_switches and not state[switches.channel_key(channel.code)]:
                continue
            if not ignore_switches and not is_configured(channel):
                continue                                    # 沒配置的渠道平時不算失敗，只是不發
            results[channel.code] = _deliver_one(channel, title, body, {"event": event, "job": job_code})
    with db.session_scope() as session:
        session.add(Notification(job_code=job_code, event=event, title=title, body=body, results=results))
    return results


# ------------------------------ 什麼時候發 ------------------------------

def _previous_outcome(session: Session, job_code: str, before_id: int) -> str | None:
    """這次之前，最近一次有結果（不是跳過、不是執行中）的定時執行。"""
    return session.scalar(select(JobRun.status).where(
        JobRun.job_code == job_code, JobRun.id < before_id, JobRun.trigger == "schedule",
        JobRun.status.in_(("ok", "failed"))).order_by(JobRun.id.desc()).limit(1))


def decide(session: Session, cfg: Config, run: JobRun) -> str | None:
    """這次執行要不要發通知、發哪一種。純判斷，不發送。"""
    rules = cfg.notifications
    if run.trigger != "schedule" or run.status not in ("ok", "failed"):
        return None
    previous = _previous_outcome(session, run.job_code, run.id)
    if run.status == "ok":
        return "recovery" if previous == "failed" and rules.on_recovery else None
    if not rules.on_failure:
        return None
    if previous != "failed":
        return "failure"
    last = session.execute(select(Notification.created_at, Notification.results, Notification.event).where(
        Notification.job_code == run.job_code, Notification.event.in_(("failure", "reminder")))
        .order_by(Notification.id.desc()).limit(1)).first()
    if last is None:
        return "reminder"
    if last.results and not any(v == "ok" for v in last.results.values()):
        # 上一條試着發了、但一個渠道都沒送到（網絡斷了、對方接口出錯）：等於沒人收到，不能按「已經提醒過」
        # 壓住後面的。沒有任何渠道可發（results 是空的）不算，照常按間隔，否則每次失敗都白記一條
        return last.event
    if utcnow() - last.created_at >= timedelta(hours=rules.repeat_hours):
        return "reminder"
    return None


def after_run(cfg: Config, job: JobDef, run_id: int) -> str | None:
    """任務執行完後調用：按規則決定是否通知並發出。回傳發了哪一種，沒發回 None。"""
    with db.session_scope() as session:
        run = db.require(session, JobRun, run_id)
        event = decide(session, cfg, run)
        message = run.message or ""
    if event is None:
        return None
    if job.action == "check_freshness":
        title = {"failure": "數據斷更", "reminder": "數據仍未更新", "recovery": "數據已恢復更新"}[event]
        tail = "" if event == "recovery" else "\n到後台的「序列」頁查看全部序列的更新狀態。"
        body = f"{message}{tail}"
    elif job.action == "check_parameters":
        title = {"failure": "參數該更新了", "reminder": "參數仍未更新", "recovery": "參數已更新"}[event]
        tail = "" if event == "recovery" else "\n到後台的「參數」頁更新；數值沒有變的，點「沒有變化，確認」。"
        body = f"{message}{tail}"
    else:
        title = {"failure": f"定時任務失敗：{job.name_zh}", "reminder": f"定時任務仍在失敗：{job.name_zh}",
                 "recovery": f"定時任務已恢復：{job.name_zh}"}[event]
        tail = "" if event == "recovery" else "\n到後台的「定時任務」頁查看詳情。"
        body = f"任務：{job.name_zh}（{job.code}）\n結果：{message}{tail}"
    targets = job_channels(cfg, job)
    if not targets:                                     # notify: [] 的任務不發通知
        return None
    send(cfg, title, body, event=event, job_code=job.code, channels=targets)
    return event


def recent(session: Session, limit: int = 50) -> list[Notification]:
    return list(session.scalars(select(Notification).order_by(Notification.id.desc()).limit(limit)))
