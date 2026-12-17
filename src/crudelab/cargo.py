"""赴華逐筆船貨清單（connectors/china_trades.py）的快照：每導入一份存一批，互不覆蓋；頁面看快照時間最新的那一批，
和上一批逐筆對比（狀態、日期、港口……變了什麼，哪些是新出現的、哪些不見了）。

只比逐筆的數據：不和到港表（Flows 的按日匯總，arrivals.py）相加，也不按 Flows 的比例去推算分貨。
頁面怎麼拼在 arrivals.summary；省份歸類也在那邊加（碼頭 → 省的表在 arrivals.PROVINCES）。
"""
from __future__ import annotations

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from .connectors.china_trades import STATES, TradeFile
from .models import ImportBatch, KplerCargo


def describe(trades: TradeFile) -> tuple[dict, list[str]]:
    """預覽用：這份清單的概況（各狀態多少桶），和要提醒的事。"""
    totals = {state: sum(p["barrels"] for p in trades.points if p["status"] == state) for state in STATES}
    summary = "、".join(f"{key} {v / 10000:,.2f} 萬桶" for key, v in totals.items())
    clock = ("文件裡沒有快照時間，按平台首次預覽這個文件的時間排先後；補傳舊文件會排到新的後面，先後就不對了。"
             if trades.platform_time else "快照時間用文件裡寫的（UTC）。")
    return {"split": trades.split, "zone": "China", "barrels": totals}, [
        f"自動識別：{trades.source}。{clock}",
        f"赴華船貨 {trades.captured} UTC，{len(trades.points)} 筆分貨。{summary}。",
        "請確認這是一份完整的清單。前台只顯示快照時間最新的一批，不和前一批相加，也不和到港表（Flows）相加；"
        "快照時間一樣的取最後導入的一批。"]


def store(session: Session, batch: ImportBatch, trades: TradeFile) -> dict:
    """入庫：整份清單存成這一批的快照。回傳批次的統計（鍵和一般導入的一樣，頁面共用）。"""
    session.execute(insert(KplerCargo), [dict(p, batch_id=batch.id, captured=trades.captured) for p in trades.points])
    return {"inserted": len(trades.points), "updated": 0, "unchanged": 0, "skipped": 0, "learned_aliases": 0,
            "unmapped_columns": 0, "manual_replaced": 0, "manual_kept": 0,
            "arrivals": {"split": trades.split, "captured": trades.captured.isoformat() + "Z"}}


def revert(session: Session, batch: ImportBatch, dry_run: bool) -> dict:
    """撤銷：這一批的快照整份刪掉。回傳的鍵和 arrivals.revert 一樣（撤銷頁共用）。"""
    match = KplerCargo.batch_id == batch.id
    n = session.scalar(select(func.count()).select_from(KplerCargo).where(match)) or 0
    if not dry_run:
        session.execute(delete(KplerCargo).where(match))
    return {"arrival_snapshots": int(bool(n)), "arrival_cells": n}


def count(session: Session) -> int:
    """逐筆快照一共幾批。"""
    return int(session.scalar(select(func.count(func.distinct(KplerCargo.batch_id)))) or 0)


def purge(session: Session) -> int:
    """刪掉全部逐筆快照（crudelab purge-source kpler_xls 用，見 arrivals.purge）。回傳刪了幾批。"""
    n = count(session)
    session.execute(delete(KplerCargo), execution_options={"synchronize_session": False})
    return int(n)


def has_snapshot(session: Session, batch: ImportBatch) -> bool:
    """這一批存的是不是逐筆快照。"""
    return session.scalar(select(KplerCargo.id).where(KplerCargo.batch_id == batch.id).limit(1)) is not None


def _records(session: Session, batch_id: int) -> dict[str, dict]:
    """一批裡的分貨，按貨號。順序照原表的行號。"""
    rows = session.scalars(select(KplerCargo).where(KplerCargo.batch_id == batch_id).order_by(KplerCargo.source_row))
    return {r.cargo_id: {
        "id": r.cargo_id, "vessel": r.vessel, "imo": r.imo, "status": r.status, "barrels": r.barrels,
        "grade": r.grade, "quality": r.quality, "origin": r.origin, "port": r.port, "terminal": r.terminal,
        "refinery": r.refinery, "row": r.source_row,
        "day": r.destination_date.isoformat() if r.destination_date else None,
    } for r in rows}


def summary(session: Session) -> dict | None:
    """頁面用：快照時間最新的一批（rows），和上一批比每筆變了什麼（before、new），上一批有而這一批沒有的（missing）。
    一份都沒有回傳 None。快照時間一樣的幾批取最後導入的。"""
    snapshots = session.execute(select(KplerCargo.captured, func.max(KplerCargo.batch_id))
                                .group_by(KplerCargo.captured).order_by(KplerCargo.captured.desc()).limit(2)).all()
    if not snapshots:
        return None
    captured, batch_id = snapshots[0]
    now = _records(session, batch_id)
    previous = _records(session, snapshots[1][1]) if len(snapshots) > 1 else {}
    fields = ("status", "day", "port", "terminal", "barrels", "grade", "quality", "refinery", "vessel", "imo", "origin")
    for key, row in now.items():
        old = previous.pop(key, None)
        row["new"] = old is None and len(snapshots) > 1
        row["before"] = {f: old[f] for f in fields if row[f] != old[f]} if old else {}
    batch = session.get(ImportBatch, batch_id)
    received = bool(batch and (batch.mapping or {}).get("received_utc"))
    return {"received": received, "captured": captured.isoformat() + "Z", "batch": batch_id, "rows": list(now.values()),
            "previous": snapshots[1][0].isoformat() + "Z" if len(snapshots) > 1 else None,
            "previous_batch": snapshots[1][1] if len(snapshots) > 1 else None, "missing": list(previous.values())}

