"""參數服務：讀取當前值、新增版本、標記核對。後台接口和其他入口（命令行、之後的大模型工具）共用。"""
from __future__ import annotations

import math
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Parameter, ParameterVersion
from .schema import EPOCH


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
              note: str | None = None, actor: str = "local") -> ParameterVersion:
    """新增一個版本。valid_from 不給 = 更正目前生效的那個版本（還沒有任何版本時 = 自始生效）。

    由人設定的值視為已核對。
    """
    param = session.get(Parameter, key)
    if param is None or not param.active:
        raise ParameterError(f"沒有名為 {key} 的參數")
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ParameterError("參數值必須是有效數字")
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
    """煉廠模型的產品收率（RM_{模型}_Y_…）：改完之後，生效那天各產品收率之和不能超過 1。

    配置文件載入時查過一次，後台改參數時也要查：超過 1 等於憑空多出產品，毛利會虛高而且看不出來。
    要把一個產品調高，先把另一個調低。
    """
    prefix = f"RM_{param.model}_Y_"
    if not param.model or not param.key.startswith(prefix):
        return
    if not 0 <= value <= 1:
        raise ParameterError("收率要在 0 和 1 之間")
    on = max(valid_from, date.today())
    total = value
    others = session.scalars(select(Parameter.key).where(Parameter.model == param.model, Parameter.active,
                                                         Parameter.key.startswith(prefix), Parameter.key != param.key))
    for key in others:
        current = [v for v in effective_versions(session, key) if v.valid_from <= on]
        total += current[-1].value if current else 0.0
    if total > 1 + 1e-9:
        raise ParameterError(f"改完之後這個模型各產品的收率之和是 {total:.3f}，超過 1：先把別的產品收率調低")


def set_verified(session: Session, key: str, verified: bool) -> None:
    param = session.get(Parameter, key)
    if param is None:
        raise ParameterError(f"沒有名為 {key} 的參數")
    param.verified = verified
