"""赴華到港：Kpler 到港表（connectors/kpler_arrivals.py）的入庫、撤銷，和給頁面用的匯總。

口徑（2026-12-14 和倉庫主人定的）：
  - 已到港 = 下載日之前的日子；在途 = 下載日當天和之後（Kpler 預測的到港日）。
  - 在途只把未來 4 周（TRANSIT_DAYS 天）當正式數字：更遠的船多數還沒裝貨或目的地沒定，Kpler 排不進來，
    量明顯偏低，另外列出、不計入在途合計。
  - 品質分類、油種名照 Kpler 的原樣（Unknown、ME / Crude 這類泛稱不攤到別的類裡）。
  - 每次下載各存一份快照，不覆蓋。同一個卸貨地、同一種拆分，頁面看下載日最新的一份（同一天下了幾次看最後導入的），
    並和上一個下載日的那份比。
不進序列、指標和信號。
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from .connectors.kpler_arrivals import SPLIT_NAMES, ArrivalFile
from .models import ImportBatch, KplerArrival, KplerArrivalSnapshot

SOURCE = "kpler_xls"
TRANSIT_DAYS = 28             # 在途的正式窗口：下載日起這麼多天
SPLIT_ORDER = ("crude_quality", "grade", "destination_port", "destination_installation", "origin_country")


def _split_name(split: str) -> str:
    return SPLIT_NAMES.get(split, split.replace("_", " "))


def describe(session: Session, parsed: ArrivalFile) -> tuple[dict, list[str]]:
    """預覽用：這份表的概況，和要提醒的事。"""
    end = parsed.as_of + timedelta(days=TRANSIT_DAYS)
    past_days = (parsed.as_of - parsed.first_date).days
    arrived, transit, beyond = parsed.total(end=parsed.as_of), parsed.total(parsed.as_of, end), parsed.total(start=end)
    info = {"zone": parsed.zone, "split": parsed.split, "split_name": parsed.split_name,
            "as_of": parsed.as_of.isoformat(), "downloaded": parsed.downloaded,
            "first_date": parsed.first_date.isoformat(), "last_date": parsed.last_date.isoformat(),
            "keys": len(parsed.keys), "points": len(parsed.points), "past_days": past_days,
            "arrived_kb": arrived, "transit_kb": transit, "beyond_kb": beyond}
    notes = [f"Kpler 到港表：卸貨地 {parsed.zone}，按{parsed.split_name}拆分（{len(parsed.keys)} 列），"
             f"{parsed.first_date} 至 {parsed.last_date}，下載時間 {parsed.downloaded}（下載那台電腦的當地時間）。"
             f"下載日之前 {past_days} 天已到港 {arrived / 10:,.0f} 萬桶"
             + (f"（日均 {arrived / past_days:,.0f} 千桶/日）" if past_days else "")
             + f"；在途未來 {TRANSIT_DAYS} 天 {transit / 10:,.0f} 萬桶，"
             f"更遠的 {beyond / 10:,.0f} 萬桶（不全，僅供參考）。"
             "這種表另存一份快照，不進序列，在前台「赴華到港」頁看"]
    same = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.zone == parsed.zone, KplerArrivalSnapshot.split == parsed.split,
        KplerArrivalSnapshot.as_of == parsed.as_of)).all()
    if same:
        notes.append(f"{parsed.as_of} 這一天已經導入過 {parsed.zone} 按{parsed.split_name}的表"
                     f"（批次 {', '.join(str(s.batch_id) for s in same)}）：再導入會另存一份，頁面看最後導入的這一份")
    return info, notes


def store(session: Session, batch: ImportBatch, parsed: ArrivalFile) -> dict:
    """入庫：一份快照加它的每一格。回傳批次的統計（和一般導入的鍵一樣，導入記錄的表才畫得出來）。"""
    snapshot = KplerArrivalSnapshot(batch_id=batch.id, zone=parsed.zone, split=parsed.split, as_of=parsed.as_of,
                                    downloaded=parsed.downloaded, first_date=parsed.first_date,
                                    last_date=parsed.last_date)
    session.add(snapshot)
    session.flush()
    if parsed.points:
        session.execute(insert(KplerArrival), [
            {"snapshot_id": snapshot.id, "arrival_date": day, "key": key, "kb": value}
            for day, key, value in parsed.points])
    return {"inserted": len(parsed.points), "updated": 0, "unchanged": 0, "skipped": 0, "learned_aliases": 0,
            "unmapped_columns": 0, "manual_replaced": 0, "manual_kept": 0,
            "arrivals": {"snapshot_id": snapshot.id, "zone": parsed.zone, "split": parsed.split,
                         "as_of": parsed.as_of.isoformat()}}


MARK = "__arrivals__"          # 預覽時記在批次的 mapping 裡：入庫、撤銷時據此走這裡，不走序列那一套


def is_arrival_batch(batch: ImportBatch) -> bool:
    return bool((batch.mapping or {}).get(MARK))


def revert(session: Session, batch: ImportBatch, dry_run: bool) -> dict:
    """撤銷：這一批存的那份快照整份刪掉（快照之間互不覆蓋，不用恢復什麼）。回傳刪了多少格。"""
    ids = list(session.scalars(select(KplerArrivalSnapshot.id).where(KplerArrivalSnapshot.batch_id == batch.id)))
    cells = session.scalar(select(func.count()).select_from(KplerArrival).where(
        KplerArrival.snapshot_id.in_(ids))) if ids else 0
    if not dry_run and ids:
        session.execute(delete(KplerArrival).where(KplerArrival.snapshot_id.in_(ids)),
                        execution_options={"synchronize_session": False})
        session.execute(delete(KplerArrivalSnapshot).where(KplerArrivalSnapshot.id.in_(ids)),
                        execution_options={"synchronize_session": False})
    return {"arrival_snapshots": len(ids), "arrival_cells": int(cells or 0)}


def purge(session: Session) -> int:
    """刪掉全部到港快照（crudelab purge-source kpler_xls 用）。回傳刪了幾份。"""
    n = session.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) or 0
    session.execute(delete(KplerArrival), execution_options={"synchronize_session": False})
    session.execute(delete(KplerArrivalSnapshot), execution_options={"synchronize_session": False})
    return int(n)


# ------------------------------ 給頁面的匯總 ------------------------------

def _latest(session: Session, zone: str, split: str, before: date | None = None) -> KplerArrivalSnapshot | None:
    query = select(KplerArrivalSnapshot).where(KplerArrivalSnapshot.zone == zone, KplerArrivalSnapshot.split == split)
    if before is not None:
        query = query.where(KplerArrivalSnapshot.as_of < before)
    return session.scalars(query.order_by(KplerArrivalSnapshot.as_of.desc(), KplerArrivalSnapshot.id.desc())).first()


def _cells(session: Session, snapshot_id: int) -> list[tuple[date, str, float]]:
    return [(d, k, v) for d, k, v in session.execute(select(
        KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(KplerArrival.snapshot_id == snapshot_id))]


def zones(session: Session) -> list[dict]:
    """有數據的卸貨地，各有哪些拆分、最新下載日。China 排最前。"""
    found: dict[str, dict] = {}
    for zone, split, as_of in session.execute(select(
            KplerArrivalSnapshot.zone, KplerArrivalSnapshot.split, func.max(KplerArrivalSnapshot.as_of)).group_by(
            KplerArrivalSnapshot.zone, KplerArrivalSnapshot.split)):
        entry = found.setdefault(zone, {"zone": zone, "splits": [], "as_of": as_of})
        entry["splits"].append(split)
        entry["as_of"] = max(entry["as_of"], as_of)
    out = sorted(found.values(), key=lambda z: (z["zone"].lower() != "china", z["zone"].lower()))
    for z in out:
        z["splits"].sort(key=lambda s: (SPLIT_ORDER.index(s) if s in SPLIT_ORDER else len(SPLIT_ORDER), s))
        z["as_of"] = z["as_of"].isoformat()
    return out


def _split_summary(session: Session, snapshot: KplerArrivalSnapshot) -> dict:
    as_of, end = snapshot.as_of, snapshot.as_of + timedelta(days=TRANSIT_DAYS)
    cells = _cells(session, snapshot.id)
    rows: dict[str, dict[str, float]] = {}
    daily: dict[date, float] = {}
    for day, key, kb in cells:
        phase = "arrived" if day < as_of else "transit" if day < end else "beyond"
        row = rows.setdefault(key, {"arrived": 0.0, "transit": 0.0, "beyond": 0.0})
        row[phase] += kb
        daily[day] = daily.get(day, 0.0) + kb
    totals = {p: sum(r[p] for r in rows.values()) for p in ("arrived", "transit", "beyond")}
    past_days = (as_of - snapshot.first_date).days
    transit_days = min(TRANSIT_DAYS, (snapshot.last_date - as_of).days + 1)

    # 和上一個下載日的那份比：同一段到港日（這次的在途窗口裡、上次的表也覆蓋到的日子），上次看是多少、現在是多少
    previous = _latest(session, snapshot.zone, snapshot.split, before=as_of)
    compare = None
    before: dict[str, float] = {}
    if previous is not None:
        # 兩份表都排到的日子才能比：哪一份排得短就到哪天為止。只看上一份的話，這次的表排得短時
        # 會拿這次的十天去減上次的四周，算出一個假的大跌
        window_end = end - timedelta(days=1)
        last = min(snapshot.last_date, previous.last_date, window_end)
        if last >= as_of:
            for day, key, kb in _cells(session, previous.id):
                if as_of <= day <= last:
                    before[key] = before.get(key, 0.0) + kb
            now: dict[str, float] = {}
            for day, key, kb in cells:
                if as_of <= day <= last:
                    now[key] = now.get(key, 0.0) + kb
            compare = {"as_of": previous.as_of.isoformat(), "downloaded": previous.downloaded,
                       "from": as_of.isoformat(), "to": last.isoformat(),
                       "now_kb": sum(now.values()), "before_kb": sum(before.values()),
                       "full_window": last == window_end,
                       # 沒比滿整個在途窗口時，是哪一份表排得短
                       "cut_by": None if last == window_end else
                       "now" if snapshot.last_date <= previous.last_date else "before"}
            for key in set(now) | set(before):
                rows.setdefault(key, {"arrived": 0.0, "transit": 0.0, "beyond": 0.0})
                rows[key]["change"] = now.get(key, 0.0) - before.get(key, 0.0)

    def share(value: float, total: float) -> float | None:
        return value / total if total > 0 else None

    order = sorted(rows, key=lambda k: -(rows[k]["arrived"] + rows[k]["transit"]))
    table = [{"key": key, "arrived_kb": r["arrived"], "arrived_share": share(r["arrived"], totals["arrived"]),
              "transit_kb": r["transit"], "transit_share": share(r["transit"], totals["transit"]),
              "beyond_kb": r["beyond"], "change_kb": r.get("change") if compare else None}
             for key, r in ((k, rows[k]) for k in order)]
    days = [snapshot.first_date + timedelta(days=i) for i in range((snapshot.last_date - snapshot.first_date).days + 1)]
    return {"split": snapshot.split, "split_name": _split_name(snapshot.split), "batch_id": snapshot.batch_id,
            "as_of": as_of.isoformat(), "downloaded": snapshot.downloaded,
            "first_date": snapshot.first_date.isoformat(), "last_date": snapshot.last_date.isoformat(),
            "past_days": past_days, "transit_days": transit_days,
            "arrived_kb": totals["arrived"], "arrived_kbd": totals["arrived"] / past_days if past_days else None,
            "transit_kb": totals["transit"],
            "transit_kbd": totals["transit"] / transit_days if transit_days > 0 else None,
            "beyond_kb": totals["beyond"], "compare": compare, "rows": table,
            "daily": [{"date": d.isoformat(), "kb": daily.get(d, 0.0),
                       "phase": "arrived" if d < as_of else "transit" if d < end else "beyond"} for d in days]}


def summary(session: Session, zone: str | None = None) -> dict:
    """頁面的全部內容：有哪些卸貨地；選中的那個卸貨地，每種拆分最新一份快照的已到港 / 在途 / 更遠。"""
    available = zones(session)
    if not available:
        return {"zones": [], "zone": None, "transit_window_days": TRANSIT_DAYS, "splits": []}
    chosen = next((z for z in available if z["zone"] == zone), available[0])
    splits = []
    for split in chosen["splits"]:
        snapshot = _latest(session, chosen["zone"], split)
        if snapshot is not None:
            splits.append(_split_summary(session, snapshot))
    if not splits:                                  # 剛列出來就被撤銷了（查詢和撤銷同時發生）：當作沒有數據
        return {"zones": available, "zone": chosen["zone"], "transit_window_days": TRANSIT_DAYS, "splits": []}
    newest = max(s["as_of"] for s in splits)
    for s in splits:
        s["stale"] = s["as_of"] < newest            # 這種拆分的表沒有跟着最新那天一起下載：頁面要標出來，免得混着看
    return {"zones": available, "zone": chosen["zone"], "transit_window_days": TRANSIT_DAYS, "splits": splits}


def read_stored(batch: ImportBatch) -> ArrivalFile | None:
    from .connectors.kpler_arrivals import read
    return read(Path(batch.stored_path), batch.filename)
