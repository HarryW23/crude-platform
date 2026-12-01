"""數據商在一段時間裡寫錯了單位（百分數寫成小數）：按序列配置的 rescale 換算後使用，不丟掉那段數據。"""
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from crudelab.imports import commit_batch, preview_file
from crudelab.ingest import Obs, load_points, to_series, write_observations
from crudelab.master import sync_to_db
from crudelab.models import AuditLog, ObservationRevision, Series, utcnow
from crudelab.schema import RescaleRule, SeriesDef

CODE = "CN_SD_TEAPOT_UTIL"


def values(session, as_of=None) -> dict[str, float]:
    points = to_series(load_points(session, [CODE], as_of=as_of), CODE)
    return {str(d.date()): round(float(v), 6) for d, v in points.items()}


def test_the_shandong_run_rate_has_the_rule(cfg):
    rule, = cfg.series[CODE].rescale
    assert (rule.from_, rule.to, rule.factor, rule.below) == (date(2018, 1, 7), date(2019, 4, 7), 100, 5)
    assert not cfg.series[CODE].bad_days and cfg.series[CODE].data_from is None      # 那段數據換算後照用，不丟


def test_import_converts_the_mislabelled_weeks_and_says_so(session, settings):
    lines = [f"Date,{CODE}", "2017-12-31,64.98",      # 之前：正常的百分數
             "2018-01-07,0.65", "2018-06-03,0.56",    # 這段時間寫成了小數
             "2019-01-06,64.1",                       # 這段時間裡寫對了的那一周：不動
             "2019-04-07,0.63", "2019-04-14,61.2"]    # 之後恢復正常
    preview = preview_file(session, settings, "\n".join(lines).encode(), "r.csv", "reuters_xls")
    note = next(w for w in preview["warnings"] if w.startswith(CODE))
    assert "2018-01-07 至 2019-04-07 的 3 個值乘以 100 後導入" in note and "百分數寫成了小數" in note
    assert preview["hold"] == []
    commit_batch(session, preview["batch_id"])
    assert values(session) == {"2017-12-31": 64.98, "2018-01-07": 65.0, "2018-06-03": 56.0, "2019-01-06": 64.1,
                               "2019-04-07": 63.0, "2019-04-14": 61.2}
    again = preview_file(session, settings, "\n".join(lines).encode(), "again.csv", "reuters_xls")
    assert commit_batch(session, again["batch_id"])["unchanged"] == 6                # 再導入一次：不會再乘一次


def test_points_stored_before_the_rule_are_converted_once(session, cfg):
    """規則加上之前已經入庫的點：同步配置時換算一次，舊值留在修訂記錄裡；之後再同步不會再乘。"""
    row = session.get(Series, CODE)
    row.rescale = None                                                               # 這個庫還沒有這條規則
    session.flush()
    write_observations(session, [Obs(CODE, date(2018, 3, 4), 0.6), Obs(CODE, date(2019, 1, 6), 64.1),
                                 Obs(CODE, date(2019, 6, 2), 60.0)], "reuters_xls")
    write_observations(session, [Obs(CODE, date(2018, 3, 11), 0.61)], "manual")       # 人手填的不換算
    session.commit()
    before = utcnow()

    assert sync_to_db(session, cfg)["rescaled_points"] == 1
    session.commit()
    assert values(session) == {"2018-03-04": 60.0, "2018-03-11": 0.61, "2019-01-06": 64.1, "2019-06-02": 60.0}
    old = session.scalars(select(ObservationRevision).where(ObservationRevision.series_code == CODE)).one()
    assert (old.value, old.replaced_by) == (0.6, "config")
    assert values(session, as_of=before)["2018-03-04"] == 0.6           # 之前的研究回放時看到的還是當時的數
    log = session.scalars(select(AuditLog).where(AuditLog.action == "rescale_points")).one()
    assert log.detail["dates"] == ["2018-03-04"] and log.detail["factor"] == 100

    assert sync_to_db(session, cfg)["rescaled_points"] == 0                           # 規則已經在庫裡：不再換算
    session.commit()
    assert values(session)["2018-03-04"] == 60.0


def test_rule_needs_a_condition_that_tells_wrong_from_right():
    base = {"from": "2018-01-07", "to": "2019-04-07", "factor": 100, "why": "百分數寫成了小數"}
    assert RescaleRule(**base, below=5).applies(date(2018, 6, 3), 0.56)
    assert not RescaleRule(**base, below=5).applies(date(2018, 6, 3), 56.0)
    assert not RescaleRule(**base, below=5).applies(date(2019, 4, 8), 0.56)
    for bad in ({}, {"below": 5, "above": 1}, {"above": 50}):           # 沒條件 / 兩個都寫 / 放大卻寫 above
        with pytest.raises(ValidationError):
            RescaleRule(**base, **bad)
    with pytest.raises(ValidationError):
        RescaleRule(**{**base, "factor": 0.01}, below=5)
    with pytest.raises(ValidationError):
        RescaleRule(**{**base, "to": "2017-01-01"}, below=5)
    with pytest.raises(ValidationError, match="按報告期保存的序列不用 bad_days / data_from / rescale"):
        SeriesDef(code="X_PROD", name_zh="x", commodity="CRUDE_SUPPLY", location="SAUDI", kind="flow", unit="kb/d",
                  frequency="monthly", vintaged=True, rescale=[{**base, "below": 5}])
