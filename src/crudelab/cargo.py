"""赴華船貨全量快照。只比較逐筆資料，不按 Flows 比例推算分貨。"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from .connectors.china_trades import STATES, TradeFile
from .models import ImportBatch, KplerCargo


def describe(trades: TradeFile) -> tuple[dict, list[str]]:
    totals = {state: sum(p["barrels"] for p in trades.points if p["status"] == state) for state in STATES}
    summary = "、".join(f"{key} {v / 10000:,.2f} 萬桶" for key, v in totals.items())
    clock = ("缺少來源快照時間，以本平台首次預覽時間排列，舊表補傳可能影響先後順序。"
             if trades.received else "採用來源 UTC 快照時間。")
    return {"split": trades.split, "zone": "China", "barrels": totals}, [
        f"自動識別：{trades.source}。{clock}",
        f"赴華船貨 {trades.captured} UTC，{len(trades.points)} 筆分貨。{summary}。",
        "請確認這是完整快照。前台顯示快照時間最新的一批，不會和前一批或 Flows 相加。同一時刻取最後導入的一批。"]


def store(session: Session, batch: ImportBatch, trades: TradeFile) -> dict:
    session.execute(insert(KplerCargo), [dict(p, batch_id=batch.id, captured=trades.captured) for p in trades.points])
    return {"inserted": len(trades.points), "updated": 0, "unchanged": 0, "skipped": 0, "learned_aliases": 0,
            "unmapped_columns": 0, "manual_replaced": 0, "manual_kept": 0,
            "arrivals": {"split": trades.split, "captured": trades.captured.isoformat() + "Z"}}


def revert(session: Session, batch: ImportBatch, dry_run: bool) -> dict:
    match = KplerCargo.batch_id == batch.id
    n = session.scalar(select(func.count()).select_from(KplerCargo).where(match)) or 0
    if not dry_run:
        session.execute(delete(KplerCargo).where(match))
    return {"arrival_snapshots": int(bool(n)), "arrival_cells": n}


def _records(session: Session, batch_id: int) -> dict[str, dict]:
    from .arrivals import NO_PROVINCE, PROVINCE_OF
    rows = session.scalars(select(KplerCargo).where(KplerCargo.batch_id == batch_id).order_by(KplerCargo.source_row))
    result = {}
    for r in rows:
        place = r.terminal if r.terminal.lower() not in ("", "unknown") else r.port
        result[r.cargo_id] = {
            "id": r.cargo_id, "vessel": r.vessel, "imo": r.imo, "status": r.status, "barrels": r.barrels,
            "grade": r.grade, "quality": r.quality, "origin": r.origin, "port": r.port, "terminal": r.terminal,
            "province": PROVINCE_OF.get(place, NO_PROVINCE), "refinery": r.refinery, "row": r.source_row,
            "day": r.destination_date.isoformat() if r.destination_date else None,
        }
    return result


def summary(session: Session) -> dict | None:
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


def shandong(session: Session) -> dict:
    """山東終端按到港日統計。只比較完整七天，周度指標按各自的觀測日對比，缺值留空。"""
    from .arrivals import PROVINCE_OF, _cells, _latest
    from .ingest import load_points, to_series
    codes = ("CN_SD_TEAPOT_RUNS", "CN_SD_TEAPOT_UTIL", "CN_SD_MAJOR_UTIL", "CN_PORT_CRUDE_SD", "CN_SD_TEAPOT_TANK")
    observations = load_points(session, list(codes))
    metrics = {}
    for code in codes:
        series = to_series(observations, code)
        if not series.empty:
            at = series.index[-1]
            prior = series.get(at - timedelta(days=7))
            metrics[code] = {"date": at.date().isoformat(), "value": float(series.iloc[-1]),
                             "prior": float(prior) if prior is not None else None}
    snapshot = _latest(session, "China", "destination_installation")
    if snapshot is None:
        return {"metrics": metrics, "supply": None}
    cells = _cells(session, snapshot.id)
    windows = []
    for offset in (-14, -7, 0, 7):
        start = snapshot.as_of + timedelta(days=offset)
        end = start + timedelta(days=6)
        if start < snapshot.first_date or end > snapshot.last_date:
            continue
        span = [(PROVINCE_OF.get(key), v) for day, key, v in cells if start <= day <= end]
        windows.append({"start": start.isoformat(), "end": end.isoformat(), "forecast": offset >= 0,
                        "sd": sum(v for region, v in span if region == "山東"),
                        "unmapped": sum(v for region, v in span if not region), "total": sum(v for _, v in span)})
    return {"metrics": metrics, "supply": {"downloaded": snapshot.downloaded, "batch": snapshot.batch_id,
                                          "windows": windows}}
