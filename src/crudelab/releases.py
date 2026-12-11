"""月度數據的發佈日曆（config/releases.yaml）：一期數據通常什麼時候發佈，現在算「還沒到時間」還是「晚了」。

為什麼要有：月度數據的官方發佈時間本來就不整齊。最新一個月，海關總量出了、分國數據還沒出是常態，
不能當成數據有問題；但過了平時的日子還沒有，就該提醒。日曆上的日子是人寫的（verified 標明核對過沒有），
之後可以拿每期數據實際入庫的日子（observation.created_at）來校準。
"""
from __future__ import annotations

import calendar as _calendar
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import Config
from .models import Observation
from .schema import ReleaseRule

NOT_DUE, DUE, LATE, SKIPPED, UNKNOWN = "not_due", "due", "late", "skipped", "unknown"


@dataclass(frozen=True)
class Status:
    # not_due 還沒到發佈時間 / due 這幾天該出了 / late 比平時晚了 / skipped 這個月本來就不發 / unknown 沒登記
    state: str
    expected: date | None         # 通常哪天發佈
    days_late: int                # 過了寬限期多少天（只有 late 時 > 0）
    text: str                     # 給人看的一句話
    short: str = ""               # 更短的說法，接在序列名後面的括號裡

    def to_dict(self) -> dict:
        return {"state": self.state, "expected": self.expected.isoformat() if self.expected else None,
                "days_late": self.days_late, "text": self.text, "short": self.short}


def month_start(day: date) -> date:
    return date(day.year, day.month, 1)


def add_months(period: date, n: int) -> date:
    index = period.year * 12 + period.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


def label(period: date) -> str:
    return f"{period.year} 年 {period.month} 月"


def rule_for(cfg: Config, code: str) -> ReleaseRule | None:
    return next((r for r in cfg.releases.rules if code in r.series), None)


def expected(rule: ReleaseRule, period: date) -> date | None:
    """period（月份第一天）那一期通常哪天發佈；這個月本來就不發（skip_months）回傳 None。"""
    if period.month in rule.skip_months:
        return None
    target = add_months(period, rule.late_months.get(period.month, rule.months_after))
    return target.replace(day=min(rule.day, _calendar.monthrange(target.year, target.month)[1]))


def status(cfg: Config, code: str, period: date, today: date) -> Status:
    """code 這條序列 period 那一期還沒有數：現在算什麼情況。"""
    rule = rule_for(cfg, code)
    if rule is None:
        return Status(UNKNOWN, None, 0, f"{label(period)}的數還沒有（沒有登記這條數據通常什麼時候發佈）", "還沒有")
    due = expected(rule, period)
    if due is None:
        why = rule.skip_why or f"{period.month} 月的數不單獨發佈"
        return Status(SKIPPED, None, 0, why, why)
    day = f"{due.month} 月 {due.day} 日"
    when = f"通常 {day}前後發佈（{rule.publisher}）"
    if today < due:
        return Status(NOT_DUE, due, 0, f"{label(period)}的數還沒到發佈時間：{when}", f"還沒到發佈時間，通常 {day}前後")
    late = (today - due).days - rule.tolerance_days
    if late <= 0:
        return Status(DUE, due, 0, f"{label(period)}的數這幾天該出了：{when}", f"這幾天該出了，通常 {day}前後")
    return Status(LATE, due, late, f"{label(period)}的數比平時晚了：{when}，已經過了 {(today - due).days} 天",
                  f"比平時晚了，通常 {day}前後，已過 {(today - due).days} 天")


def overdue(cfg: Config, code: str, last_period: date, today: date) -> tuple[date, Status] | None:
    """這條序列有沒有「該出還沒出」的期間：從最新一期往後找第一個不跳過的期間，晚了就回傳（期間, 狀態）。"""
    rule = rule_for(cfg, code)
    if rule is None:
        return None
    period = add_months(month_start(last_period), 1)
    for _ in range(12):
        if period > month_start(today):
            return None
        st = status(cfg, code, period, today)
        if st.state != SKIPPED:
            return (period, st) if st.state == LATE else None
        period = add_months(period, 1)
    return None


def calendar(session: Session, cfg: Config, today: date) -> list[dict]:
    """發佈日曆的現狀：每條登記了規則的序列，最新一期到哪個月、下一期通常哪天出、現在算什麼情況。"""
    codes = [c for r in cfg.releases.rules for c in r.series]
    latest = dict(session.execute(select(Observation.series_code, func.max(Observation.obs_date)).where(
        Observation.series_code.in_(codes), Observation.obs_date <= today).group_by(Observation.series_code)).all())
    rows = []
    for number, rule in enumerate(cfg.releases.rules, 1):
        for code in rule.series:
            last = latest.get(code)
            row = {"code": code, "rule": number, "name_zh": cfg.series[code].name_zh, "publisher": rule.publisher,
                   "verified": rule.verified, "note": rule.note, "last_period": last.isoformat()[:7] if last else None,
                   "next_period": None, "expected": None, "state": None, "text": "還沒有導入過數據"}
            if last is not None:
                period = add_months(month_start(last), 1)
                st = status(cfg, code, period, today)
                for _ in range(12):                                   # 跳過不發佈的月份（連着幾個月不發的一路跳過去：
                    if st.state != SKIPPED:                           # 1 月看統計局的數，下一期是 3 月，不是停在 2 月）
                        break
                    period = add_months(period, 1)
                    st = status(cfg, code, period, today)
                row.update(next_period=period.isoformat()[:7], **st.to_dict())
            rows.append(row)
    order = {LATE: 0, DUE: 1, NOT_DUE: 2, SKIPPED: 3}
    rows.sort(key=lambda r: (order.get(str(r["state"]), 4), str(r["expected"] or "9999"), str(r["code"])))
    return rows
