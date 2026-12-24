"""把校驗過的 Config 同步到數據庫的主數據表。

config/ 是主數據的唯一來源，數據庫裡的主數據表只是它的鏡像（為了外鍵約束和查詢方便）。
同步規則：
  字典類（單位、地區、品種、數據源、序列、參數說明）  以配置為準覆蓋；配置裡刪掉的序列和參數置為 inactive，數據保留
  參數數值    配置只提供初始值：參數還沒有任何版本時寫入；之後一律以後台為準，不覆蓋
  參數核對狀態  只在新建時取配置值；之後以後台為準
  不用的數據點  序列的 data_from 之前、bad_days 裡的、絕對價格正好是 0 的：已經入庫的移除
              （舊值進修訂記錄），手動錄入的不動
  別名        配置來的別名（origin=config）以配置為準：新增、改指向、配置裡刪掉的也刪掉；
              後台學到的別名（origin=learned）是人工確認過的，不動，同名時優先於配置
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import false, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from . import iea_revisions, ledger
from .config import Config, normalize_alias
from .models import (
    AuditLog,
    Commodity,
    DataSource,
    Location,
    Observation,
    ObservationRevision,
    Parameter,
    ParameterVersion,
    Series,
    SeriesAlias,
    Unit,
    utcnow,
)
from .schema import PRICE_KINDS, RescaleRule

SYSTEM_ACTOR = "config"
ALIAS_MAX = 128               # series_alias 兩個字段的長度上限（PostgreSQL 會嚴格檢查）


def _mirror(session: Session, model: type[Any], pk: str, rows: list[dict]) -> None:
    existing: dict = {getattr(obj, pk): obj for obj in session.scalars(select(model))}
    for values in rows:
        obj = existing.get(values[pk])
        if obj is None:
            session.add(model(**values))
        else:
            for column, value in values.items():
                setattr(obj, column, value)


def sync_to_db(session: Session, cfg: Config) -> dict[str, int]:
    _mirror(session, Unit, "code", [u.model_dump() for u in cfg.units.values()])
    _mirror(session, Location, "code", [loc.model_dump() for loc in cfg.locations.values()])
    _mirror(session, Commodity, "code", [c.model_dump() for c in cfg.commodities.values()])
    _mirror(session, DataSource, "code", [s.model_dump() for s in cfg.sources.values()])
    session.flush()

    rules_before = {code: rules or [] for code, rules in session.execute(select(Series.code, Series.rescale))}
    _mirror(session, Series, "code", [dict(
        code=s.code, name_zh=s.name_zh, commodity_code=s.commodity, location_code=s.location, kind=s.kind,
        unit_code=s.unit, frequency=s.frequency, valid_days=s.resolved_valid_days, contract=s.contract,
        benchmark=s.benchmark, module=s.module, external_ids={**({"eia": s.eia_id} if s.eia_id else {}),
                      **({"cftc": s.cftc.model_dump()} if s.cftc else {}),
                      **({"jin10": s.jin10} if s.jin10 else {}),
                      **({"lseg_period": s.lseg.period} if s.lseg and s.lseg.period else {})},
        notes=s.notes, active=True, within_period=s.within_period,
        vintaged=s.vintaged, data_from=s.data_from,
        bad_days=[d.isoformat() for d in sorted(s.bad_days)] or None,
        rescale=[r.stored() for r in s.rescale] or None) for s in cfg.series.values()])
    session.flush()
    for stale in session.scalars(select(Series).where(Series.code.not_in(list(cfg.series)))):
        stale.active = False

    wanted: dict[str, tuple[str, str]] = {}               # 規範化別名 → (原文, 序列)
    for s in cfg.series.values():
        for alias in (s.code, s.name_zh, *s.aliases, *([s.lseg.alias] if s.lseg and s.lseg.alias else [])):
            norm = normalize_alias(alias)
            if norm and len(norm) <= ALIAS_MAX:
                wanted.setdefault(norm, (alias[:ALIAS_MAX], s.code))
    current = {a.alias_norm: a for a in session.scalars(select(SeriesAlias))}
    new_aliases = 0
    for norm, entry in current.items():
        if entry.origin != "config":
            # 導入時記住的對應（learned）優先於配置裡的別名；但它指向的序列已經不在配置裡時是失效的，
            # 不能再擋住配置裡同名的別名：改指配置裡的序列
            if norm in wanted and entry.series_code not in cfg.series:
                entry.alias, entry.series_code = wanted[norm]
                entry.origin = "config"
            continue
        if norm not in wanted:
            session.delete(entry)                           # 配置裡已經沒有這個別名
        else:
            entry.alias, entry.series_code = wanted[norm]     # 配置改了指向
    for norm, (alias, code) in wanted.items():
        if norm not in current:
            session.add(SeriesAlias(alias_norm=norm, alias=alias, series_code=code, origin="config"))
            new_aliases += 1

    removed = _drop_unusable(session, cfg)
    rescaled = _rescale_stored(session, cfg, rules_before)

    existing = {p.key: p for p in session.scalars(select(Parameter))}
    has_versions = set(session.scalars(select(ParameterVersion.key).distinct()))
    seeded = 0
    for p in cfg.parameters.values():
        param = existing.get(p.key)
        if param is None:
            param = Parameter(key=p.key, verified=p.verified)
            session.add(param)
        param.name_zh, param.unit, param.group = p.name_zh, p.unit, p.group
        param.description, param.model, param.active = p.description, p.model, True
        if p.key not in has_versions:
            session.flush()
            for v in p.seed_versions:
                session.add(ParameterVersion(key=p.key, valid_from=v.valid_from, value=v.value,
                                             note=v.note or "配置初始值", created_by=SYSTEM_ACTOR))
                seeded += 1
    for key, param in existing.items():
        if key not in cfg.parameters:
            param.active = False

    derived = 0
    if all(code in cfg.series for code in iea_revisions.SERIES):
        # IEA 各期之間的修訂是從已經入庫的各期報告算出來的：啟動時補算一次。只在導入時算的話，
        # 這個功能上線以前導入的報告（或換了算法之後）要等下一次導入 IEA 月報才有數
        session.flush()
        derived = iea_revisions.refresh(session, SYSTEM_ACTOR)
    # 有導入台賬之前入庫的批次（和它們的撤銷、清除）補記進台賬：補過的不再補，平時是 0（見 ledger.backfill）
    backfilled = ledger.backfill(session)
    return {"series": len(cfg.series), "parameters": len(cfg.parameters), "indicators": len(cfg.indicators),
            "refinery_models": len(cfg.refineries), "balances": len(cfg.balances),
            "new_aliases": new_aliases, "seeded_parameter_versions": seeded, "removed_points": removed,
            "rescaled_points": rescaled, "derived_points": derived, "ledger_backfilled": backfilled}


def _drop_unusable(session: Session, cfg: Config) -> int:
    """導入時會跳過的數據點（data_from 之前、bad_days、絕對價格正好是 0，見 import_checks.screen），
    在規則加上之前已經入庫的，這裡移除：舊值記進修訂記錄，可以追溯。
    後台手動錄入的（數據源類型 manual）是人工確認過的，不動。"""
    manual = set(session.scalars(select(DataSource.code).where(DataSource.kind == "manual")))
    now = utcnow()
    removed = 0
    for s in cfg.series.values():
        priced = s.kind in PRICE_KINDS
        if s.data_from is None and not s.bad_days and not priced:
            continue
        unusable: ColumnElement[bool] = Observation.obs_date.in_(s.bad_days) if s.bad_days else false()
        if priced:
            unusable = or_(unusable, Observation.value == 0)
        if s.data_from is not None:
            unusable = or_(unusable, Observation.obs_date < s.data_from)
        rows = list(session.scalars(select(Observation).where(
            Observation.series_code == s.code, Observation.source_code.not_in(manual), unusable)))
        for obs in rows:
            session.add(ObservationRevision(
                series_code=obs.series_code, obs_date=obs.obs_date, source_code=obs.source_code, value=obs.value,
                batch_id=obs.batch_id, source_ref=obs.source_ref, recorded_at=obs.updated_at,
                replaced_at=now, replaced_by=SYSTEM_ACTOR))
            session.delete(obs)
        if rows:
            session.add(AuditLog(actor=SYSTEM_ACTOR, action="remove_points", entity="series", entity_id=s.code,
                                 detail={"dates": sorted(o.obs_date.isoformat() for o in rows),
                                         "reason": "data_from 之前 / bad_days / 價格正好是 0"}))
            removed += len(rows)
    return removed


def _rescale_stored(session: Session, cfg: Config, rules_before: dict[str, list]) -> int:
    """換算規則（SeriesDef.rescale）加上之前已經入庫的數據點，這裡換算一次：舊值記進修訂記錄，可以追溯。

    只處理這次同步新出現的規則：規則已經在庫裡時，導入的點入庫前就換算過了，不能再乘一次。
    後台手動錄入的是人填的數，不動。"""
    manual = set(session.scalars(select(DataSource.code).where(DataSource.kind == "manual")))
    now = utcnow()
    changed = 0
    for s in cfg.series.values():
        known = {RescaleRule.identity(r) for r in rules_before.get(s.code, [])}
        fresh = [r for r in s.rescale if RescaleRule.identity(r.stored()) not in known]
        for rule in fresh:
            rows = [obs for obs in session.scalars(select(Observation).where(
                Observation.series_code == s.code, Observation.source_code.not_in(manual),
                Observation.obs_date >= rule.from_, Observation.obs_date <= rule.to))
                if rule.applies(obs.obs_date, obs.value)]
            for obs in rows:
                session.add(ObservationRevision(
                    series_code=obs.series_code, obs_date=obs.obs_date, source_code=obs.source_code, value=obs.value,
                    batch_id=obs.batch_id, source_ref=obs.source_ref, recorded_at=obs.updated_at,
                    replaced_at=now, replaced_by=SYSTEM_ACTOR))
                obs.value, obs.updated_at = obs.value * rule.factor, now
            if rows:
                session.add(AuditLog(actor=SYSTEM_ACTOR, action="rescale_points", entity="series", entity_id=s.code,
                                     detail={"dates": sorted(o.obs_date.isoformat() for o in rows),
                                             "factor": rule.factor, "reason": rule.why}))
                changed += len(rows)
    return changed
