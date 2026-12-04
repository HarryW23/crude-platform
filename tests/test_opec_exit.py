"""退出 OPEC+ 的國家（阿聯酋，2026-05-01）：產量和產能照樣跟蹤，不再計入超產合計和協議內的閒置產能，配額不再催更新。"""
from datetime import date, datetime

from sqlalchemy import select

from crudelab import parameters
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.models import ParameterVersion

MEMBERS = ("SAUDI", "IRAQ", "UAE", "KUWAIT", "RUSSIA", "KAZAKHSTAN", "ALGERIA", "OMAN")
APRIL, MAY, JUNE = date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)


def fill(session) -> None:
    """每國配額 1000、產量 1100（都超產 100）；阿聯酋 6 月增產到 1500。海灣四國產能 2000。"""
    for country in MEMBERS:
        parameters.set_value(session, f"OPEC_QUOTA_{country}", 1000, date(2026, 1, 1))
    for country in ("SAUDI", "IRAQ", "UAE", "KUWAIT"):
        parameters.set_value(session, f"OPEC_CAPACITY_{country}", 2000, date(2026, 1, 1))
    obs = [Obs(f"CRUDE_PROD_{country}", month, 1100) for country in MEMBERS for month in (APRIL, MAY, JUNE)]
    write_observations(session, [o for o in obs if (o.series_code, o.obs_date) != ("CRUDE_PROD_UAE", JUNE)]
                       + [Obs("CRUDE_PROD_UAE", JUNE, 1500)], "manual")
    session.commit()


def test_membership_is_a_dated_parameter(cfg):
    versions = [(v.valid_from, v.value) for v in cfg.parameters["OPEC_IN_DEAL_UAE"].seed_versions]
    assert versions == [(date(1900, 1, 1), 1), (MAY, 0)]
    assert cfg.parameters["OPEC_IN_DEAL_UAE"].review is None                       # 不是要定期更新的數
    assert cfg.parameters["OPEC_QUOTA_UAE"].review.until == MAY
    assert cfg.parameters["OPEC_QUOTA_SAUDI"].review.until is None


def test_after_the_exit_it_no_longer_counts_towards_overproduction(session, cfg):
    fill(session)
    engine = IndicatorEngine(session, cfg)
    total, uae = engine.compute("OPEC_OVER_TOTAL"), engine.compute("OPEC_OVER_UAE")
    at = {d: (float(total[str(d)]), float(uae[str(d)])) for d in (APRIL, MAY, JUNE)}
    assert at[APRIL] == (800.0, 100.0)             # 退出前：八國
    assert at[MAY] == (700.0, 100.0)               # 退出後：七國；阿聯酋那條照算，只是不進合計
    assert at[JUNE] == (700.0, 500.0)              # 它增產 400：合計不動，「比最後一期配額多產」看得到


def test_spare_capacity_inside_the_deal_drops_it_too(session, cfg):
    fill(session)
    engine = IndicatorEngine(session, cfg)
    gulf, deal, own = (engine.compute(c) for c in ("OPEC_SPARE_GULF", "OPEC_SPARE_DEAL", "OPEC_SPARE_UAE"))
    assert (float(gulf[str(APRIL)]), float(deal[str(APRIL)])) == (3600.0, 3600.0)
    assert (float(gulf[str(JUNE)]), float(deal[str(JUNE)]), float(own[str(JUNE)])) == (3200.0, 2700.0, 500.0)


def test_quota_of_a_country_that_left_is_not_chased(session, cfg):
    """退出前和別的配額一樣 35 天催一次；退出那天起不催。從沒填過的仍然標待填（最後一期配額還是要填）。"""
    def row(day):
        rows = parameters.review_status(session, cfg.parameters, day)["rows"]
        return next(r for r in rows if r["key"] == "OPEC_QUOTA_UAE")
    assert (row(date(2026, 12, 1))["status"], row(date(2026, 12, 1))["ended"]) == ("missing", True)
    parameters.set_value(session, "OPEC_QUOTA_UAE", 3429, date(2026, 4, 1))
    for v in session.scalars(select(ParameterVersion).where(ParameterVersion.key == "OPEC_QUOTA_UAE")):
        v.created_at = datetime(2026, 3, 2, 9)
    session.flush()
    before = row(date(2026, 4, 30))
    assert (before["status"], before["ended"]) == ("due", False)                   # 還在協議裡：照常催
    after = row(date(2026, 12, 1))
    assert (after["status"], after["ended"], after["until"]) == ("ok", True, "2026-05-01")
    assert after["text"] == "2026-05-01 起不會再有新值，不用更新"


def test_totals_survive_once_the_report_stops_listing_the_country(session, cfg):
    """退出之後 OPEC 月報遲早不再列它：那一項沒有數，合計照樣出（gate 在開關是 0 的月份記 0）。
    退出之前缺數的月份，合計還是沒有值（那時它算在裡面）。"""
    for country in MEMBERS:
        parameters.set_value(session, f"OPEC_QUOTA_{country}", 1000, date(2026, 1, 1))
    march = date(2026, 3, 1)
    obs = [Obs(f"CRUDE_PROD_{c}", m, 1100) for c in MEMBERS for m in (march, APRIL, MAY, JUNE)
           if not (c == "UAE" and m != APRIL)]                         # 阿聯酋只有 4 月有數
    write_observations(session, obs, "manual")
    session.commit()
    total = IndicatorEngine(session, cfg).compute("OPEC_OVER_TOTAL")
    assert {str(d.date()): float(v) for d, v in total.items()} == {"2026-04-01": 800.0, "2026-05-01": 700.0,
                                                                   "2026-06-01": 700.0}
