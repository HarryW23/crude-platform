"""序列：字典、數據、手動錄入、修訂歷史。"""
from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...data_needs import ric_of
from ...ingest import IngestError, Obs, load_points, load_points_cached, series_coverage, write_observations
from ...models import AuditLog, ObservationRevision
from ..deps import DB, AppState, get_actor, get_as_of, get_state

# 前台不給「一條原始序列的全部歷史」：那等於把庫裡的原始數據一條條交出去（649 條序列逐條取，十幾秒就是全部）。
# 前台頁面畫的是指標，用不到它；序列的數據、修訂歷史只在後台的「序列」頁看。前台的序列字典也只列庫存類
# （平衡表頁的同期圖要選庫存序列），別的序列前台沒有入口
router = APIRouter(tags=["series"])                # 兩個站點都有：序列字典
admin_router = APIRouter(tags=["series-admin"])    # 只在後台：一條序列的數據、修訂歷史、錄入數據


class ManualPoint(BaseModel):
    series_code: str
    obs_date: date
    value: float


class ManualEntry(BaseModel):
    points: list[ManualPoint]


@router.get("/series")
def list_series(session: Session = DB, state: AppState = Depends(get_state)):
    series = state.cfg.series
    if state.site == "front":
        series = {code: s for code, s in series.items() if s.kind == "stock"}
    codes = sorted(state.cfg.series)               # 緩存按全部序列存一份（見下），不跟着這裡列哪些變
    coverage = series_coverage(session, codes)
    # 和指標引擎用同一個緩存、同一份序列清單（緩存只存一份，清單不同會互相擠掉）：數據沒變時不再重讀全部數據點
    points = load_points_cached(session, codes)
    latest = points.sort_values("obs_date").groupby("series_code").last() if not points.empty else None
    out = []
    for s in series.values():
        n, first, last = coverage.get(s.code, (0, None, None))
        out.append({"code": s.code, "name_zh": s.name_zh, "commodity": s.commodity, "location": s.location,
                    "kind": s.kind, "unit": s.unit, "frequency": s.frequency, "module": s.module,
                    "benchmark": s.benchmark, "n": n, "first_date": first, "last_date": last,
                    "ric": ric_of(s), "proxy": s.lseg.proxy if s.lseg else None,
                    "last_value": float(latest.loc[s.code, "value"]) if n and latest is not None else None,
                    "last_source": latest.loc[s.code, "source_code"] if n and latest is not None else None})
    return out


@admin_router.get("/series/{code}/data")
def series_data(code: str, start: date | None = None, end: date | None = None,
                as_of: datetime | None = Depends(get_as_of),
                session: Session = DB, state: AppState = Depends(get_state)):
    if code not in state.cfg.series:
        raise HTTPException(404, f"沒有名為 {code} 的序列")
    df = load_points(session, [code], start, end, as_of=as_of)
    return [{"date": r.obs_date, "value": r.value, "source": r.source_code, "ref": r.source_ref}
            for r in df.itertuples()]


@admin_router.get("/series/{code}/revisions")
def series_revisions(code: str, session: Session = DB, state: AppState = Depends(get_state)):
    if code not in state.cfg.series:
        raise HTTPException(404, f"沒有名為 {code} 的序列")
    rows = session.scalars(select(ObservationRevision).where(ObservationRevision.series_code == code)
                           .order_by(ObservationRevision.id.desc()).limit(500))
    return [{"date": r.obs_date, "source": r.source_code, "old_value": r.value, "old_ref": r.source_ref,
             "recorded_at": r.recorded_at, "replaced_at": r.replaced_at, "replaced_by": r.replaced_by} for r in rows]


@admin_router.post("/observations")
def manual_entry(body: ManualEntry, session: Session = DB, actor: str = Depends(get_actor)):
    try:
        stats = write_observations(
            session, [Obs(p.series_code, p.obs_date, p.value, "後台手動錄入") for p in body.points],
            "manual", actor=actor)
    except IngestError as exc:
        raise HTTPException(400, str(exc)) from exc
    session.add(AuditLog(actor=actor, action="manual_entry", entity="observation",
                         entity_id=",".join(sorted({p.series_code for p in body.points}))[:128], detail=stats))
    return stats
