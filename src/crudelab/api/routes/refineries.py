"""煉廠模型：列表、毛利拆解、情境試算。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ... import parameters as parameter_service
from ...indicators import IndicatorEngine, Scenario
from ...refinery import RefinerySpec, attribution, breakdown, check_feed_mix, crack_table
from ..deps import DB, AppState, get_actor, get_base_engine, get_engine, get_state

router = APIRouter(tags=["refineries"])
admin_router = APIRouter(tags=["refineries-admin"])      # 只在後台：保存進料配比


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
            "margin_lagged": engine.summary(spec.margin_lagged) if spec.margin_lagged else None,
            # 當天口徑之外另算的幾條毛利（按採購時點、換原油基準）
            "variants": [{"code": v.code, "name_zh": v.name_zh, "note": v.note, "summary": engine.summary(v.margin)}
                         for v in spec.variants],
            "has_grades": any(line.grade for line in spec.feeds)}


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
            "history_variants": {v.code: [{"date": ts.date(), "value": float(x)}
                                          for ts, x in engine.compute(v.margin).items()] for v in spec.variants},
            "cracks": crack_table(engine, spec),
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


class FeedMixRequest(BaseModel):
    values: dict[str, Finite]                # 參數 key → 新值（配比、口徑、手填貼水、手填價格）；沒變的可以不給
    valid_from: date | None = None           # 不給 = 更正目前生效的版本
    note: str | None = None


def _mix(engine: IndicatorEngine, spec: RefinerySpec, on: date | None) -> dict:
    """進料配比頁看的那一部分：各原料的設定和成本、三個口徑的毛利。"""
    # 算不出毛利（缺價格數據）時仍按今天列出各原料和現在的設定：頁面上要能先設配比，只是成本和毛利是空的
    b = breakdown(engine, spec, on or engine._today())
    return {"date": b["date"] if on else None, "feeds": b["feeds"], "problems": b["problems"],
            "margin": b["components"][-1]["value"], "feed": engine.value_asof(
                spec.feed, date.fromisoformat(b["date"]), spec.definition.ffill_limit)[0],
            "variants": b["variants"]}


# 後台的「進料配比」頁：路徑不放在 /refineries 下面（那一組是前台研究用的，後台沒有）
@admin_router.get("/feed-mix")
def feed_mix_models(state: AppState = Depends(get_state), engine: IndicatorEngine = Depends(get_base_engine)):
    """能設進料配比的煉廠模型（原料裡有按油種算的），以及現在的設定。"""
    return [{"code": spec.code, "name_zh": spec.definition.name_zh, "unit": spec.definition.unit,
             **_mix(engine, spec, _on(engine, spec, None))}
            for spec in state.cfg.refineries.values() if any(line.grade for line in spec.feeds)]


@admin_router.post("/feed-mix/{code}/preview")
def preview_feed_mix(code: str, body: FeedMixRequest, session: Session = DB, state: AppState = Depends(get_state),
                     base: IndicatorEngine = Depends(get_base_engine)):
    """保存之前先看：改成這一組之後各口徑的毛利是多少。不保存。"""
    spec = _spec(state, code)
    if unknown := [key for key in body.values if key not in spec.feed_params]:
        raise HTTPException(400, f"{'、'.join(unknown)} 不是這個模型的進料參數")
    on = _on(base, spec, None)
    trial = IndicatorEngine(session, state.cfg, as_of=base.as_of, scenario=Scenario(dict(body.values), {}))
    # 和保存時同一個基準日：填了生效日期就按那天的設定比，不然按今天的
    current = {key: base.value_at(key, body.valid_from or date.today()) for key in spec.feed_params}
    return {"base": _mix(base, spec, on), "scenario": _mix(trial, spec, on or _on(trial, spec, None)),
            "problems": check_feed_mix(spec, current, body.values)}


@admin_router.post("/feed-mix/{code}")
def save_feed_mix(code: str, body: FeedMixRequest, session: Session = DB, actor: str = Depends(get_actor),
                  state: AppState = Depends(get_state), engine: IndicatorEngine = Depends(get_base_engine)):
    """保存一組進料配比。整組一起查（配比之和 100%、口徑和價格配套），有問題一個都不存；只寫有變化的參數。"""
    spec = _spec(state, code)
    # 這一組參數是一起生效的，生效日要是同一天。各參數各自已有的版本日不一樣（有的油種從來沒動過），
    # 所以不給生效日期（更正目前的版本）時取整組最近的一個版本日，不能讓每個參數各改各的最新版本
    dates = {key: {v.valid_from for v in parameter_service.effective_versions(session, key)}
             for key in spec.feed_params}
    every = sorted(set().union(*dates.values()))
    on = body.valid_from or max((d for d in every if d <= date.today()), default=parameter_service.EPOCH)
    if engine.as_of is not None:               # 保存是改現在的設定：不能拿某個歷史時點看到的值當「目前的值」去比、去釘
        engine = IndicatorEngine(session, state.cfg)
    current = {key: engine.value_at(key, on) for key in spec.feed_params}
    problems = check_feed_mix(spec, current, body.values)
    if problems:
        raise HTTPException(400, "；".join(problems))
    changed = {key: value for key, value in body.values.items() if current[key] != value}
    # 這一天之後已經另有一組設定時（補錄更早的配比）：這次改的值只管到那一天為止。那一天沒有自己版本的參數
    # 會把新值一直帶下去，和那一天別的參數湊成加不到 100% 的一組，所以在那一天把它原來的值釘住
    later = min((d for d in every if d > on), default=None)
    try:
        for key, value in changed.items():
            if later is not None and later not in dates[key]:
                kept = engine.value_at(key, later)
                if kept is not None and kept != value:
                    parameter_service.set_value(session, key, kept, later, "保持原值（補錄了更早的一組配比）", actor,
                                                cfg=state.cfg)
            parameter_service.set_value(session, key, value, on, body.note, actor, cfg=state.cfg)
    except parameter_service.ParameterError as exc:
        session.rollback()
        raise HTTPException(400, str(exc)) from exc
    return {"code": code, "valid_from": body.valid_from, "effective_from": on, "changed": sorted(changed)}
