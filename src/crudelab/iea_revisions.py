"""IEA 月報的修訂：這一期報告比上一期把數改了多少。由各期報告的記錄（observation_vintage）算出來，存成普通序列。

IEA 每期報告都重給一遍歷史和預測。同一個季度的需求、同一個月的庫存，各期給的數不一樣：差額就是修訂。
連續上修需求、下修庫存，說明市場比 IEA 上個月以為的緊；反過來就是鬆。這是每期報告真正的新信息。

每條序列一個月一個數，記在報告發佈那個月的 1 日：
    IEA_REV_DEMAND_CY    當年全球需求：這一期 − 上一期（當年各季度的平均）
    IEA_REV_DEMAND_NY    下一年全球需求，同上
    IEA_REV_SUPPLY_CY    當年全球供應（兩期都有數的季度）
    IEA_REV_NONOPEC_CY   當年非 OPEC 供應
    IEA_REV_BALANCE_CY   當年平衡（供應 − 需求）的修訂：正 = 比上期看得更寬鬆
    IEA_REV_OECD_STOCKS  上一期報告裡最新那個月的 OECD 商業庫存，這一期改了多少（初值修訂）
「當年」是報告發佈的那一年。上一期指緊挨著的前一期：中間缺了報告（隔了 45 天以上）就不算，
免得把兩三個月的修訂算在一期頭上。

每次導入 IEA 月報後全部重算（refresh）：結果只取決於庫裡有哪些期的報告，和先導哪一期無關；後補的舊報告會把
它前後兩期的修訂補出來。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .ingest import Obs, write_observations
from .models import Observation, ObservationRevision, ObservationVintage, utcnow

SOURCE = "iea_omr"
MAX_GAP_DAYS = 45
DEMAND, SUPPLY, NON_OPEC, STOCKS = "IEA_WORLD_DEMAND", "IEA_WORLD_SUPPLY", "IEA_SUP_NON_OPEC", "IEA_STK_OECD_TOTAL"
SERIES = ("IEA_REV_DEMAND_CY", "IEA_REV_DEMAND_NY", "IEA_REV_SUPPLY_CY", "IEA_REV_NONOPEC_CY", "IEA_REV_BALANCE_CY",
          "IEA_REV_OECD_STOCKS")
Points = dict[date, float]
# 成員國退出 OPEC 後，它的產量從這一期報告起算進非 OPEC：
# 那一期非 OPEC 供應的「修訂」是改歸類（+1.4、+4.3），不是 IEA 改了看法
RECLASSIFIED = {date(2024, 1, 1): "安哥拉退出 OPEC", date(2026, 6, 1): "阿聯酋退出 OPEC"}


def _year_mean(now: Points, before: Points, year: int) -> float | None:
    """這一年裡兩期都有數的季度，修訂的平均。"""
    common = [d for d in now if d.year == year and d in before]
    return sum(now[d] - before[d] for d in common) / len(common) if common else None


def compute(session: Session) -> list[Obs]:
    issues: dict[str, dict[date, Points]] = defaultdict(lambda: defaultdict(dict))
    for row in session.scalars(select(ObservationVintage).where(
            ObservationVintage.series_code.in_((DEMAND, SUPPLY, NON_OPEC, STOCKS)),
            ObservationVintage.source_code == SOURCE)):
        issues[row.series_code][row.vintage][row.obs_date] = row.value
    out: dict[tuple[str, date], float] = {}

    def pairs(code: str):
        dates = sorted(issues[code])
        for before, now in zip(dates, dates[1:], strict=False):
            if (now - before).days <= MAX_GAP_DAYS:
                yield now, issues[code][now], issues[code][before]

    for code, name in ((DEMAND, "IEA_REV_DEMAND"), (SUPPLY, "IEA_REV_SUPPLY"), (NON_OPEC, "IEA_REV_NONOPEC")):
        for issue, now, before in pairs(code):
            month = issue.replace(day=1)
            current = _year_mean(now, before, issue.year)
            if code == NON_OPEC and month in RECLASSIFIED:
                continue
            if current is not None:
                out[f"{name}_CY", month] = current
            following = _year_mean(now, before, issue.year + 1) if code == DEMAND else None
            if following is not None:
                out["IEA_REV_DEMAND_NY", month] = following
    for issue, demand, demand_before in pairs(DEMAND):
        supply, supply_before = issues[SUPPLY].get(issue), None
        earlier = [d for d in issues[SUPPLY] if d < issue]
        if supply is None or not earlier or (issue - max(earlier)).days > MAX_GAP_DAYS:
            continue
        supply_before = issues[SUPPLY][max(earlier)]
        common = [d for d in demand
                  if d.year == issue.year and d in demand_before and d in supply and d in supply_before]
        if common:
            out["IEA_REV_BALANCE_CY", issue.replace(day=1)] = sum(
                (supply[d] - supply_before[d]) - (demand[d] - demand_before[d]) for d in common) / len(common)
    for issue, now, before in pairs(STOCKS):
        latest = max(before)
        if latest in now:
            out["IEA_REV_OECD_STOCKS", issue.replace(day=1)] = now[latest] - before[latest]
    return [Obs(code, month, round(value, 4)) for (code, month), value in sorted(out.items())]


def refresh(session: Session, actor: str = "local") -> int:
    """重算並寫入全部修訂序列，回傳寫了多少個點。

    算不出來了的月份刪掉（舊值記進修訂記錄）：撤銷了某一期報告後，那一期和被它隔開的下一期的修訂
    不能留在庫裡當真數。"""
    session.flush()
    observations = compute(session)
    wanted = {(o.series_code, o.obs_date) for o in observations}
    now = utcnow()
    for obs in session.scalars(select(Observation).where(Observation.series_code.in_(SERIES),
                                                         Observation.source_code == SOURCE)):
        if (obs.series_code, obs.obs_date) not in wanted:
            session.add(ObservationRevision(
                series_code=obs.series_code, obs_date=obs.obs_date, source_code=obs.source_code, value=obs.value,
                batch_id=obs.batch_id, source_ref=obs.source_ref, recorded_at=obs.updated_at,
                replaced_at=now, replaced_by=actor))
            session.delete(obs)
    session.flush()
    if observations:
        write_observations(session, observations, SOURCE, actor=actor)
    return len(observations)
