"""數據新鮮度：哪些序列超過期限沒有更新。

斷更比報錯更隱蔽：取數任務每次都「跳過」、收件夾一直是空的，系統裡不會有任何錯誤，數字卻在悄悄變舊。
這裡按 config/freshness.yaml 的規則逐條序列檢查，結果有四種：
  fresh     在期限內
  stale     超過期限；或最新的值已經連續很多天沒變（重複報價，數據商在沿用舊值，見 repeats.py）
  never     從沒有過數據（只對 required 裡的序列報）
  ignored   在 ignore 裡，不檢查
登記了發佈日曆的月度序列（config/releases.yaml）不按「多少天沒更新」判斷，而是看下一期過了平時的發佈日（加寬限）
還沒出才算斷更：官方發佈本來就有早有晚，1–2 月合併發佈之類的月份也不該報。
「今天」按 schedule.yaml 的時區算。
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import releases, repeats
from .calendars import WEEKDAYS, Calendar
from .config import Config
from .models import Observation, ObservationRevision
from .schema import FreshnessRule

REPEAT_LOOKBACK_DAYS = 400          # 重複報價最多往回看多久（再長也只會報「至少這麼久」）
FREQUENCY_NAMES = {"daily": "日度", "weekly": "周度", "monthly": "月度", "quarterly": "季度"}


def today_in(cfg: Config, now: datetime | None = None) -> date:
    now = (now or datetime.now(UTC).replace(tzinfo=None)).replace(tzinfo=UTC)
    return now.astimezone(ZoneInfo(cfg.schedule.timezone)).date()


def rule_for(cfg: Config, code: str) -> FreshnessRule:
    for override in cfg.freshness.overrides:
        if override.series == code:
            return override
    return cfg.freshness.defaults[cfg.series[code].frequency]


def lag(rule: FreshnessRule, last: date, today: date, calendar: Calendar = WEEKDAYS) -> int:
    """從 last 到 today 隔了多少天（按規則數工作日或日曆天）。last 當天不算，today 當天算。
    數工作日時跳過這條序列所在市場的假期（交易日曆），長假不會誤報斷更。"""
    if last >= today:
        return 0
    if rule.count == "weekdays":
        return calendar.business_days_between(last, today)
    return (today - last).days


def describe_rule(rule: FreshnessRule) -> str:
    unit = " 個工作日" if rule.count == "weekdays" else " 天"
    what = "沒有新的數據日期" if rule.basis == "observed" else "沒有收到新數據"
    return f"超過 {rule.max_days}{unit}{what}"


def _genuine_receipts(session: Session, received: dict[str, datetime]) -> dict[str, datetime]:
    """最近一次「收到新數據」的時間不能算撤銷導入、按配置換算那一刻：那只是平台自己改寫了已有的點，
    數據商並沒有送來新數。否則撤銷一次錯的導入，斷更很久的序列就變成「剛更新」了。
    只回傳最新更新時間正好是這種改寫時刻的序列：它們改用再之前真正收到數據的時間。"""
    own_writes = or_(ObservationRevision.replaced_by == "config", ObservationRevision.replaced_by.like("revert:%"))
    moments: dict[str, set[datetime]] = {}
    for code, at in session.execute(select(ObservationRevision.series_code, ObservationRevision.replaced_at)
                                    .where(own_writes).distinct()):
        moments.setdefault(code, set()).add(at)
    out = {}
    for code in [c for c, at in received.items() if at in moments.get(c, ())]:
        stamps = set(session.scalars(select(Observation.updated_at).where(Observation.series_code == code).distinct()))
        left = stamps - moments[code]
        if not left:
            # 每個點都被改寫過（整條序列換算了一遍、或都是撤銷恢復的）：看被取代的那些值當初是什麼時候記下的。
            # 被撤銷的那些值不算（它們已經不作數了）
            left = set(session.scalars(select(ObservationRevision.recorded_at).where(
                ObservationRevision.series_code == code,
                ObservationRevision.replaced_by.not_like("revert:%")).distinct())) - moments[code]
        if left:
            out[code] = max(left)
    return out


def check(session: Session, cfg: Config, now: datetime | None = None) -> dict:
    today = today_in(cfg, now)
    observed = dict(session.execute(select(Observation.series_code, func.max(Observation.obs_date))
                                    .where(Observation.obs_date <= today).group_by(Observation.series_code)).all())
    received = dict(session.execute(select(Observation.series_code, func.max(Observation.updated_at))
                                    .group_by(Observation.series_code)).all())
    genuine = _genuine_receipts(session, received)
    fr = cfg.freshness
    trailing = _trailing_repeats(session, cfg, [c for c in cfg.series if c in received and c not in fr.ignore], today)
    rows = []
    for code, s in cfg.series.items():
        has_data = code in received
        if code in fr.ignore:
            status: str | None = "ignored"
            rule = None
        elif not has_data and not (fr.watch == "all" or code in fr.required):
            continue                                  # 從沒導入過、也沒被要求的序列：不打擾
        else:
            rule = rule_for(cfg, code)
            status = "never" if not has_data else None
        row: dict[str, Any] = {"code": code, "name_zh": s.name_zh, "frequency": s.frequency,
               "frequency_name": FREQUENCY_NAMES[s.frequency], "status": status,
               "rule": describe_rule(rule) if rule else None,
               "basis": rule.basis if rule else None, "max_days": rule.max_days if rule else None,
               "last": None, "lag": None, "required": code in fr.required}
        release = releases.rule_for(cfg, code) if rule is not None and has_data else None
        if release is not None:
            last = observed.get(code)
            row.update(basis="release", max_days=None, last=last.isoformat() if last else None,
                       rule=(f"按發佈日曆：{release.publisher}，通常每月 {release.day} 日前後發佈，"
                             f"過 {release.tolerance_days} 天還沒有才算晚"))
            late = releases.overdue(cfg, code, last, today) if last else None
            row["status"] = "stale" if last is None or late else "fresh"
            if late:
                row["release"] = {"period": late[0].isoformat(), **late[1].to_dict()}
        elif rule is not None and has_data:
            if rule.basis == "observed":
                last = observed.get(code)            # 只有未來日期的數據（純預測）時為 None
            else:
                receipt = genuine.get(code, received[code])
                last = receipt.replace(tzinfo=UTC).astimezone(ZoneInfo(cfg.schedule.timezone)).date()
            row["last"] = last.isoformat() if last else None
            if last is None:
                row["status"] = "stale"
            else:
                row["lag"] = lag(rule, last, today, cfg.calendar_of(code))
                row["status"] = "stale" if row["lag"] > rule.max_days else "fresh"
            run = trailing.get(code)
            if run is not None and run.n >= fr.repeats.limit(code):
                row["repeat"] = {"since": run.start.isoformat(), "n": run.n, "value": run.value,
                                 "text": repeats.describe(run)}
                row["status"] = "stale"
        rows.append(row)
    order = {"stale": 0, "never": 1, "fresh": 2, "ignored": 3}
    rows.sort(key=lambda r: (order[r["status"]], -(r["lag"] or 0), r["code"]))
    counts = {k: sum(r["status"] == k for r in rows) for k in order}
    return {"today": today.isoformat(), "checked": counts["stale"] + counts["never"] + counts["fresh"],
            "problems": counts["stale"] + counts["never"], **counts, "rows": rows}


def _trailing_repeats(session: Session, cfg: Config, codes: list[str], today: date) -> dict[str, repeats.Run]:
    """要做重複報價檢查的序列：最新的值已經連續出現了幾次。同一天有幾個來源時按優先級取一個（和頁面上看到的一樣）。"""
    from .ingest import load_points
    watched = [c for c in codes if repeats.watched(cfg, c)]
    if not watched:
        return {}
    points = load_points(session, watched, start=today - timedelta(days=REPEAT_LOOKBACK_DAYS), end=today)
    out = {}
    for code, part in points.groupby("series_code"):
        ordered = part.sort_values("obs_date")
        run = repeats.trailing(list(zip(ordered["obs_date"], ordered["value"].astype(float), strict=True)))
        if run is not None:
            out[str(code)] = run
    return out


def summary_line(row: dict) -> str:
    if row["status"] == "never":
        return f"{row['name_zh']}：從沒有過數據"
    if row.get("repeat"):
        return f"{row['name_zh']}：{row['repeat']['text']}，多半是數據商在沿用舊值，不是新報價"
    if row.get("release"):
        return f"{row['name_zh']}：{row['release']['text']}"
    if row["lag"] is None:
        return f"{row['name_zh']}：只有未來日期的數據"
    unit = " 個工作日" if "工作日" in (row["rule"] or "") else " 天"
    what = "最新數據" if row["basis"] == "observed" else "最近收到"
    return f"{row['name_zh']}：{what} {row['last']}，已 {row['lag']}{unit}（期限 {row['max_days']}）"
