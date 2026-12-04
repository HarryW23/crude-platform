"""參數服務：讀取當前值、新增版本、標記核對。後台接口和其他入口（命令行、之後的大模型工具）共用。"""
from __future__ import annotations

import calendar
import math
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Parameter, ParameterVersion
from .schema import EPOCH

if TYPE_CHECKING:
    from .config import Config

WEIGHT_GROUP = "信號權重"            # 每個信號的權重參數 W_{code} 的分組（和 config._load_models 生成時寫的一樣）


class ParameterError(ValueError):
    pass


def effective_versions(session: Session, key: str) -> list[ParameterVersion]:
    """目前有效的版本，按生效日期排序（同一生效日期只留最新一條）。"""
    latest: dict[date, ParameterVersion] = {}
    for v in session.scalars(select(ParameterVersion).where(ParameterVersion.key == key)
                             .order_by(ParameterVersion.id)):
        latest[v.valid_from] = v
    return [latest[d] for d in sorted(latest)]


def set_value(session: Session, key: str, value: float, valid_from: date | None = None,
              note: str | None = None, actor: str = "local", cfg: Config | None = None) -> ParameterVersion:
    """新增一個版本。valid_from 不給 = 更正目前生效的那個版本（還沒有任何版本時 = 自始生效）。

    由人設定的值視為已核對。cfg：給了才認得出模組權重（projection.yaml 的 module_weights，key 是配置裡指定的）。
    """
    param = session.get(Parameter, key)
    if param is None or not param.active:
        raise ParameterError(f"沒有名為 {key} 的參數")
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ParameterError("參數值必須是有效數字")
    module_weights = cfg.projection.module_weights.values() if cfg is not None and cfg.projection else ()
    if value < 0 and (param.group == WEIGHT_GROUP or key in module_weights):
        # 負的權重會讓加權平均的分數跑出 −1 到 +1：要讓一個信號反過來看，改它的 direction；不想用它，權重填 0
        raise ParameterError("信號權重不能是負數：不想讓它參與合成請填 0")
    if valid_from is None:
        today = date.today()
        current = [v for v in effective_versions(session, key) if v.valid_from <= today]
        valid_from = current[-1].valid_from if current else EPOCH
    _check_yield_total(session, param, float(value), valid_from)
    version = ParameterVersion(key=key, valid_from=valid_from, value=float(value), note=note, created_by=actor)
    session.add(version)
    param.verified = True
    session.flush()
    return version


def _check_yield_total(session: Session, param: Parameter, value: float, valid_from: date) -> None:
    """煉廠模型的產品收率（RM_{模型}_Y_…）：這個新值生效的那段時間裡，各產品收率之和不能超過 1。

    配置文件載入時查過一次，後台改參數時也要查：超過 1 等於憑空多出產品，毛利會虛高而且看不出來。
    要把一個產品調高，先把另一個調低。
    新值從 valid_from 起生效，到這個參數下一個版本的生效日為止；這段時間裡別的產品每換一次版本都查一次
    （補錄歷史版本時，查的是那段歷史，不是今天）。
    """
    prefix = f"RM_{param.model}_Y_"
    if not param.model or not param.key.startswith(prefix):
        return
    if not 0 <= value <= 1:
        raise ParameterError("收率要在 0 和 1 之間")
    later = [v.valid_from for v in effective_versions(session, param.key) if v.valid_from > valid_from]
    until = min(later) if later else date.max
    others = {key: effective_versions(session, key) for key in session.scalars(
        select(Parameter.key).where(Parameter.model == param.model, Parameter.active,
                                    Parameter.key.startswith(prefix), Parameter.key != param.key))}
    moments = {valid_from} | {v.valid_from for versions in others.values() for v in versions
                              if valid_from < v.valid_from < until}
    for on in sorted(moments):
        total = value
        for versions in others.values():
            current = [v for v in versions if v.valid_from <= on]
            total += current[-1].value if current else 0.0
        if total > 1 + 1e-9:
            when = "" if on == valid_from else f"（{on} 起）"
            raise ParameterError(f"改完之後這個模型各產品的收率之和{when}是 {total:.3f}，超過 1：先把別的產品收率調低")


CONFIRM_NOTE = "確認沒有變化"


def confirm(session: Session, key: str, actor: str = "local") -> ParameterVersion:
    """看過了，數值沒有變：把目前生效的值原樣再記一筆。留下誰、什麼時候確認的，更新提醒從這一天重新算。

    「已核對」的標記不動：確認的是「沒有變化」，不是「這個數有出處」。暫定值確認之後還是暫定值，
    要標成已核對用 set_verified（頁面上是另一個按鈕）。"""
    today = date.today()
    current = [v for v in effective_versions(session, key) if v.valid_from <= today]
    param = session.get(Parameter, key)
    if param is None:
        raise ParameterError(f"沒有名為 {key} 的參數")
    if not current:
        raise ParameterError("這個參數還沒有數值，沒有可以確認的：先填一個值")
    verified = param.verified
    version = set_value(session, key, current[-1].value, current[-1].valid_from, CONFIRM_NOTE, actor)
    param.verified = verified
    session.flush()
    return version


def _yearly_due(rule: str, today: date) -> date:
    """每年 MM-DD 更新的參數：最近一次該更新的日子（今天或之前）。02-29 在平年按 28 日。
    不能只看今年的那一天：7 月 1 日到期、拖到跨年還沒更新的，1 月 1 日不能自己變回「在期限內」。"""
    mm, dd = int(rule[:2]), int(rule[3:])

    def on(year: int) -> date:
        return date(year, mm, min(dd, calendar.monthrange(year, mm)[1]))
    return on(today.year) if today >= on(today.year) else on(today.year - 1)


def review_status(session: Session, definitions: dict, today: date | None = None,
                  timezone: str | None = None) -> dict:
    """手填的參數哪些該更新了。definitions = 配置裡的參數定義（key → ParameterDef），只看寫了 review 的。

    每個參數的狀態：
      ok       還在期限內
      due      到期了：超過 days 沒有更新或確認；或過了 yearly 那天，還沒有當年生效的新版本、之後也沒確認過
      missing  還沒有填過值
    規則寫了 until、今天已經到了那一天：不會再有新值，填過的一律算 ok（row["ended"] = True），沒填過的仍是 missing。
    「上一次」取所有版本裡最晚的錄入時間：改數值、更正、確認沒有變化都算。
    timezone（schedule.yaml 的時區）：錄入時間在庫裡是 UTC，按這個時區換成當地的日子再比，「今天」也按它取；
    不然早上八點前（北京時間）確認的會被算成前一天，到期那天確認了還顯示到期。
    """
    zone = ZoneInfo(timezone) if timezone else None
    today = today or (datetime.now(zone).date() if zone else date.today())
    touched: dict[str, date] = {}
    newest: dict[str, date] = {}
    for v in session.scalars(select(ParameterVersion)):
        day = v.created_at.replace(tzinfo=UTC).astimezone(zone).date() if zone else v.created_at.date()
        touched[v.key] = max(touched.get(v.key, day), day)
        if v.valid_from <= today:
            newest[v.key] = max(newest.get(v.key, v.valid_from), v.valid_from)
    active = set(session.scalars(select(Parameter.key).where(Parameter.active)))
    rows = []
    for key, d in definitions.items():
        rule = d.review
        if rule is None or key not in active:
            continue
        row = {"key": key, "name_zh": d.name_zh, "group": d.group, "why": rule.why, "days": rule.days,
               "yearly": rule.yearly, "until": rule.until.isoformat() if rule.until else None,
               "ended": rule.until is not None and today >= rule.until,
               "last": touched[key].isoformat() if key in touched else None,
               "age": (today - touched[key]).days if key in touched else None, "status": "ok", "text": ""}
        if key not in touched:
            row["status"], row["text"] = "missing", "還沒有填過值"
        elif row["ended"]:
            row["text"] = f"{rule.until} 起不會再有新值，不用更新"
        elif rule.days is not None:
            if row["age"] > rule.days:
                row["status"] = "due"
                row["text"] = f"上次更新或確認是 {row['age']} 天前（{row['last']}），期限 {rule.days} 天"
        else:
            due = _yearly_due(rule.yearly, today)
            if newest.get(key, date.min) < due and touched[key] < due:
                row["status"] = "due"
                row["text"] = f"{due.year} 年的新值（每年 {rule.yearly} 更新）還沒有填"
        rows.append(row)
    order = {"due": 0, "missing": 1, "ok": 2}
    rows.sort(key=lambda r: (order[r["status"]], r["group"], r["key"]))
    problems = [r for r in rows if r["status"] != "ok"]
    return {"today": today.isoformat(), "checked": len(rows), "problems": len(problems),
            "due": sum(r["status"] == "due" for r in rows), "missing": sum(r["status"] == "missing" for r in rows),
            "rows": rows}


def set_verified(session: Session, key: str, verified: bool) -> None:
    param = session.get(Parameter, key)
    if param is None:
        raise ParameterError(f"沒有名為 {key} 的參數")
    param.verified = verified
