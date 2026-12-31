"""前台防批量取數：按帳號限速、限每天看多少個不同的指標，並記下每個帳號取了多少。

為什麼要有：前台要把數字交給瀏覽器畫圖，登錄的人看得到的數他總能抄走，這個擋不住。能做的是
  - 沒有「一次全拿」的口子：原始序列的歷史接口只在後台（routes/series.py）；
  - 取得慢：一個帳號一分鐘的請求數、一天能看的不同指標數都有上限（config/access.yaml）；
  - 有記錄、追得到人：每個帳號每天一行記在 front_usage 表，後台「帳號」頁看；被拒絕時另記一條操作日誌。

只在開了登錄時起作用（沒開登錄只能本機自己用，見 cli.cmd_serve）；只管前台站點；管理員不受限，但照樣記。

怎麼算
  每分鐘：最近 60 秒裡這個帳號發的請求數（被拒絕的不算進去，不然一直試就一直被拒）。
  每天：看過歷史數據的「不同的」指標 / 庫存序列（/api/indicators/{code}/data 和 /api/seasonal/{name}）。
        同一個當天看過的再看不算；滿了以後看過的照樣能看，新的拒絕。「一天」按服務器的日期。
  計數放在內存裡，每隔一會兒（FLUSH_SECONDS）和被拒絕時寫進數據庫；重啟以後當天的計數從庫裡接上。
  前台、後台兩個站點在同一個進程裡時共用這一份；分成兩個進程部署時，後台看到的是前台最近一次寫進庫裡的數。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from . import db
from .models import AuditLog, FrontUsage, utcnow
from .schema import AccessSettings

log = logging.getLogger(__name__)
WINDOW_SECONDS = 60.0
FLUSH_SECONDS = 15.0
# 回一個指標（或庫存序列）全部歷史的兩個接口：代碼在第 1 或第 2 組
HISTORY = re.compile(r"^/api/(?:indicators/([^/]+)/data|seasonal/([^/]+))$")
KINDS = {"minute": "每分鐘的請求數", "day": "每天看的指標數"}


class Limited(Exception):
    """超過上限。kind：minute / day；message：給人看的那一句。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


@dataclass
class _Usage:
    day: date
    requests: int = 0
    histories: set[str] = field(default_factory=set)
    limited: int = 0
    reported: set[str] = field(default_factory=set)      # 今天已經記過操作日誌的那幾種上限（一種一天只記一條）
    dirty: bool = False
    flushed: float = 0.0


class Tracker:
    """一個進程一份。clock：單調時鐘（測試裡換掉）；today：今天是哪天。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic, today: Callable[[], date] = date.today):
        self._clock, self._today = clock, today
        self._lock = threading.Lock()
        self._recent: dict[str, deque[float]] = {}
        self._usage: dict[str, _Usage] = {}

    def check(self, actor: str, path: str, limits: AccessSettings, limited: bool = True) -> None:
        """記一次請求；超過上限時拋 Limited（那一次不算數）。limited=False：只記不限（管理員）。"""
        now, today = self._clock(), self._today()
        refused: Limited | None = None
        report = False
        # 要寫進數據庫的在鎖外面寫：別的進程正佔着數據庫的寫鎖時，不讓所有前台請求陪着等
        saves: list[tuple] = []
        with self._lock:
            usage = self._usage.get(actor)
            if usage is None or usage.day != today:
                if usage is not None and usage.dirty:
                    saves.append(self._snapshot(usage))          # 跨了一天：昨天的先寫掉
                usage = self._usage[actor] = self._load(actor, today)
                usage.flushed = now
            recent = self._recent.setdefault(actor, deque())
            while recent and now - recent[0] >= WINDOW_SECONDS:
                recent.popleft()
            match = HISTORY.match(path)
            code = (match.group(1) or match.group(2)) if match else None
            if limited and limits.requests_per_minute and len(recent) >= limits.requests_per_minute:
                refused = Limited(
                    "minute", f"操作太頻繁：一分鐘最多 {limits.requests_per_minute} 個請求，請稍等一下再試")
            elif (limited and code is not None and limits.histories_per_day and code not in usage.histories
                  and len(usage.histories) >= limits.histories_per_day):
                refused = Limited(
                    "day", f"今天已經看了 {limits.histories_per_day} 個不同指標的歷史數據，到了每天的上限。"
                           "看過的可以繼續看；要看更多請等明天，或聯繫管理員")
            if refused is None:
                recent.append(now)
                usage.requests += 1
                if code is not None:
                    usage.histories.add(code)
            else:
                usage.limited += 1
                report = refused.kind not in usage.reported
                usage.reported.add(refused.kind)
            usage.dirty = True
            if refused is not None or now - usage.flushed >= FLUSH_SECONDS:
                saves.append(self._snapshot(usage))
                usage.flushed, usage.dirty = now, False
        for snapshot in saves:
            if not self._save(actor, snapshot):
                with self._lock:                                # 沒寫成（數據庫正忙）：下一次再寫
                    if (current := self._usage.get(actor)) is not None and current.day == snapshot[0]:
                        current.dirty = True
        if refused is not None:
            if report:
                self._report(actor, refused, limits)
            raise refused

    def flush(self) -> None:
        """把還沒寫的都寫進數據庫（後台要看記錄之前、測試裡用）。"""
        with self._lock:
            saves = [(actor, self._snapshot(usage)) for actor, usage in self._usage.items() if usage.dirty]
            for usage in self._usage.values():
                usage.dirty, usage.flushed = False, self._clock()
        for actor, snapshot in saves:
            self._save(actor, snapshot)

    @staticmethod
    def _snapshot(usage: _Usage) -> tuple:
        return usage.day, usage.requests, sorted(usage.histories), usage.limited

    # 下面三個各開一個很短的會話，自己提交：不佔用、也不依賴這次請求自己的會話。
    # 記錄寫不進去（數據庫正被別的進程佔着寫）不能讓前台的請求跟着失敗：記一行日誌，下一次再寫
    @staticmethod
    def _load(actor: str, today: date) -> _Usage:
        try:
            with db.session_scope() as session:
                row = session.scalar(select(FrontUsage).where(FrontUsage.day == today, FrontUsage.actor == actor))
                if row is not None:
                    return _Usage(day=today, requests=row.requests, histories=set(row.histories or []),
                                  limited=row.limited)
        except SQLAlchemyError:
            log.exception("讀前台取數記錄失敗，當天的計數從 0 算起")
        return _Usage(day=today)

    @staticmethod
    def _save(actor: str, snapshot: tuple) -> bool:
        day, requests, histories, limited = snapshot
        try:
            with db.session_scope() as session:
                row = session.scalar(select(FrontUsage).where(FrontUsage.day == day, FrontUsage.actor == actor))
                if row is None:
                    row = FrontUsage(day=day, actor=actor)
                    session.add(row)
                row.requests, row.histories, row.limited, row.updated_at = requests, histories, limited, utcnow()
            return True
        except SQLAlchemyError:
            log.warning("前台取數記錄這一次沒寫進去（數據庫正忙？），稍後再寫", exc_info=True)
            return False

    @staticmethod
    def _report(actor: str, refused: Limited, limits: AccessSettings) -> None:
        try:
            with db.session_scope() as session:
                session.add(AuditLog(actor=actor, action="front_limit", entity="access", entity_id=refused.kind,
                                     detail={"limit": KINDS[refused.kind],
                                             "requests_per_minute": limits.requests_per_minute,
                                             "histories_per_day": limits.histories_per_day}))
        except SQLAlchemyError:
            log.warning("前台超過上限的操作日誌沒寫進去", exc_info=True)


tracker = Tracker()


def recent_usage(session, days: int = 14) -> list[dict]:
    """最近幾天每個帳號的取數記錄，新的在前。調用前先 tracker.flush()。"""
    since = date.today() - timedelta(days=days - 1)
    rows = session.scalars(select(FrontUsage).where(FrontUsage.day >= since)
                           .order_by(FrontUsage.day.desc(), FrontUsage.requests.desc()))
    return [{"day": r.day, "actor": r.actor, "requests": r.requests, "histories": len(r.histories or []),
             "limited": r.limited, "updated_at": r.updated_at} for r in rows]
