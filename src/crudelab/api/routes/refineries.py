"""煉廠模型：列表、毛利拆解、情境試算。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...indicators import IndicatorEngine, Scenario
from ...refinery import RefinerySpec, attribution, breakdown
from ..deps import DB, AppState, get_base_engine, get_engine, get_state

router = APIRouter(tags=["refineries"])


Finite = Annotated[float, Field(allow_inf_nan=False)]      # inf、nan 不是能試算的數：擋在入口，不讓它算到一半出錯


class ScenarioRequest(BaseModel):
    on: date | None = None
    parameters: dict[str, Finite] = {}       # 參數 key → 試算值
    shifts: dict[str, Finite] = {}           # 序列或指標代碼 → 在其值上加的數


def _spec(state: AppState, code: str) -> RefinerySpec:
    if code not in state.cfg.refineries:
        raise HTTPException(404, f"沒有名為 {code} 的煉廠模型")
    return state.cfg.refineries[code]


def _info(spec: RefinerySpec, engine: IndicatorEngine) -> dict:
    d = spec.definition
    return {"code": d.code, "name_zh": d.name_zh, "kind": d.kind, "location": d.location, "unit": d.unit,
            "notes": d.notes, "has_tax": d.tax is not None, "margin": engine.summary(spec.margin),
            "feed_lag": d.feed_lag,
            "reference": {"code": d.reference, "name_zh": engine.cfg.indicators[d.reference].name_zh,
                          "note": d.reference_note, "summary": engine.summary(d.reference)} if d.reference else None,
            "margin_lagged": engine.summary(spec.margin_lagged) if spec.margin_lagged else None}


def _on(engine: IndicatorEngine, spec: RefinerySpec, on: date | None) -> date | None:
    if on is not None:
        return on
    values = engine.compute(spec.margin)
    return values.index[-1].date() if len(values) else None


@router.get("/refineries")
def list_models(state: AppState = Depends(get_state), engine: IndicatorEngine = Depends(get_engine)):
    return [_info(spec, engine) for spec in state.cfg.refineries.values()]


@router.get("/refineries/{code}")
def model_detail(code: str, on: date | None = None, state: AppState = Depends(get_state),
                 engine: IndicatorEngine = Depends(get_engine)):
    spec = _spec(state, code)
    on = _on(engine, spec, on)
    series, params = engine.dependencies(spec.margin)
    reference = spec.definition.reference
    return {**_info(spec, engine),
            "history": [{"date": ts.date(), "value": float(v)} for ts, v in engine.compute(spec.margin).items()],
            "history_lagged": [{"date": ts.date(), "value": float(v)}
                               for ts, v in engine.compute(spec.margin_lagged).items()] if spec.margin_lagged else [],
            "history_reference": [{"date": ts.date(), "value": float(v)}
                                  for ts, v in engine.compute(reference).items()] if reference else [],
            "breakdown": breakdown(engine, spec, on) if on else None,
            "inputs": {"series": series, "parameters": params}}


@router.get("/refineries/{code}/attribution")
def model_attribution(code: str, days: int = 30, end: date | None = None, state: AppState = Depends(get_state),
                      engine: IndicatorEngine = Depends(get_engine)):
    """毛利變動歸因：end（預設最新一天）和它 days 天之前最近一個有毛利的日子相比，各項各貢獻多少。"""
    spec = _spec(state, code)
    if not 1 <= days <= 3700:
        raise HTTPException(400, "days 要在 1 到 3700 之間")
    dates = [ts.date() for ts in engine.compute(spec.margin).index]
    last = [d for d in dates if end is None or d <= end]
    if not last:
        raise HTTPException(400, "這個模型目前算不出毛利，無法歸因")
    earlier = [d for d in dates if d <= last[-1] - timedelta(days=days)]
    if not earlier:
        raise HTTPException(400, f"毛利的歷史不夠 {days} 天（最早是 {dates[0]}）")
    return attribution(engine, spec, earlier[-1], last[-1])


@router.post("/refineries/{code}/scenario")
def model_scenario(code: str, body: ScenarioRequest, session: Session = DB,
                   state: AppState = Depends(get_state), base: IndicatorEngine = Depends(get_base_engine)):
    """用臨時的參數值或價格平移重算毛利，不保存。回傳基準和情境兩套拆解。"""
    spec = _spec(state, code)
    try:
        scenario = IndicatorEngine(session, state.cfg, as_of=base.as_of,
                                   scenario=Scenario(body.parameters, body.shifts))
    except KeyError as exc:
        raise HTTPException(400, str(exc.args[0])) from exc
    on = _on(base, spec, body.on) or _on(scenario, spec, None)
    if on is None:
        raise HTTPException(400, "這個模型目前算不出結果，無法試算")
    return {"date": on, "base": breakdown(base, spec, on), "scenario": breakdown(scenario, spec, on)}
