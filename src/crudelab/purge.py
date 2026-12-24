"""清除一個數據源的全部數據。crudelab purge-source 和照台賬重做（ledger.replay）都走這裡。"""
from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import arrivals, ledger
from .models import AuditLog, Observation, ObservationRevision, ObservationVintage, utcnow

# 三張表，按數據源刪：主表、修訂歷史、按期保存的各期記錄
COLUMNS = {"deleted": Observation.source_code, "deleted_revisions": ObservationRevision.source_code,
           "deleted_issues": ObservationVintage.source_code}


def count(session: Session, source_code: str) -> dict[str, int]:
    """這個數據源現在有多少東西（刪之前先告訴用戶）。snapshots：Kpler 的到港 / 逐筆船貨快照，別的數據源是 0。"""
    counts = {name: session.scalar(select(func.count()).where(column == source_code)) or 0
              for name, column in COLUMNS.items()}
    counts["snapshots"] = arrivals.count(session) if source_code == arrivals.SOURCE else 0
    return counts


def purge_source(session: Session, source_code: str, actor: str = "local") -> dict[str, int]:
    """刪除一個數據源的全部數據：主表、修訂歷史、按期保存的各期記錄，在同一個事務裡一起刪，記進操作日誌和導入台賬。
    只刪主表會留下各期記錄，按報告期還原（回測）時還會讀到已刪的數據。回傳各刪了多少。"""
    counts = {name: session.scalar(select(func.count()).where(column == source_code)) or 0
              for name, column in COLUMNS.items()}
    for column in COLUMNS.values():
        session.execute(delete(column.class_).where(column == source_code))
    if source_code == arrivals.SOURCE:               # Kpler 的到港快照也記在這個數據源名下：一起刪
        counts["deleted_arrival_snapshots"] = arrivals.purge(session)
    now = utcnow()                                   # 操作日誌和台賬記同一個時刻：補記台賬時靠它認出這一次已經記過
    session.add(AuditLog(ts=now, actor=actor, action="purge", entity="data_source", entity_id=source_code,
                         detail=counts))
    ledger.record_purge(session, source_code, at=now, actor=actor, counts=counts)
    return counts
