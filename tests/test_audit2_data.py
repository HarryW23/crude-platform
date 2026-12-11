"""第二份審計報告（2026-12-11）的回歸測試：數據存儲與導入（#3–#6）。"""
from datetime import date, datetime

import pytest
from sqlalchemy import delete, select, update

from crudelab.ingest import IngestError, Obs, load_points, write_observations
from crudelab.models import ImportBatch, Observation

D1 = date(2026, 9, 1)
T1, T2, T3 = datetime(2026, 9, 3, 8), datetime(2026, 9, 10, 8), datetime(2026, 9, 20, 8)


def _batch(session) -> int:
    batch = ImportBatch(source_code="reuters_xls", filename="a.csv", sha256="0" * 64, stored_path="x",
                        status="committed", created_by="test")
    session.add(batch)
    session.flush()
    return batch.id


def test_as_of_when_the_old_value_had_no_batch(session):
    """#3：舊值是自動拉取 / 手動寫的（沒有批次），後來被文件導入覆蓋。按之前的時點還原要拿回舊值，不能報 TypeError。"""
    write_observations(session, [Obs("BRENT_M1", D1, 70.0)], "reuters_xls", now=T1)
    write_observations(session, [Obs("BRENT_M1", D1, 70.6)], "reuters_xls", now=T3, batch_id=_batch(session))
    session.commit()
    df = load_points(session, ["BRENT_M1"], as_of=T2)
    assert list(df["value"]) == [70.0] and df["batch_id"].isna().all()
    assert list(load_points(session, ["BRENT_M1"])["value"]) == [70.6]


def test_as_of_when_no_revision_explains_a_later_change(session):
    """#3：當前值是 as_of 之後改的、修訂記錄裡卻找不到當時的舊值（空表）：那個點當作缺，不報錯。"""
    write_observations(session, [Obs("BRENT_M1", D1, 70.0)], "reuters_xls", now=T1, batch_id=_batch(session))
    session.execute(update(Observation).values(updated_at=T3))
    session.commit()
    assert load_points(session, ["BRENT_M1"], as_of=T2).empty


def test_revisions_of_a_report_that_is_gone_are_removed(session):
    """#4：庫裡少了一期 IEA 月報（撤銷）後重算，那一期的「修訂」要刪掉，舊值留在修訂記錄裡。"""
    from test_iea_revisions import issue, series

    from crudelab import iea_revisions
    from crudelab.models import ObservationRevision, ObservationVintage
    issue(session, date(2026, 9, 11), [104.4, 99.3, 103.1, 106.4])
    issue(session, date(2026, 10, 14), [104.4, 99.3, 102.7, 106.0])
    issue(session, date(2026, 11, 12), [104.4, 99.3, 102.7, 105.0])
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-10": -0.2, "2026-11": -0.25}
    session.execute(delete(ObservationVintage).where(ObservationVintage.vintage == date(2026, 11, 12)))
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-10": -0.2}
    gone = session.scalars(select(ObservationRevision).where(
        ObservationRevision.series_code == "IEA_REV_DEMAND_CY",
        ObservationRevision.obs_date == date(2026, 11, 1))).one()
    assert gone.value == -0.25


def test_reverting_an_iea_report_recomputes_the_revisions(session, settings, monkeypatch):
    from test_iea_omr import page

    from crudelab import iea_revisions
    from crudelab.import_revert import revert_batch
    from crudelab.imports import commit_batch, preview_file
    preview = preview_file(session, settings, page().encode(), "Oil Market Report.html", "auto")
    commit_batch(session, preview["batch_id"])
    session.commit()
    calls = []
    monkeypatch.setattr(iea_revisions, "refresh", lambda session, actor="local": calls.append(actor) or 0)
    assert revert_batch(session, preview["batch_id"], dry_run=True)["dry_run"] and calls == []
    revert_batch(session, preview["batch_id"], actor="tester")
    assert calls == ["tester"]


def test_osp_from_a_non_reuters_file_is_not_moved_to_the_announcement_month(session):
    """#5：路透的「當期」官價每天一個數，歸到當月 1 日；別的來源給的日期是公佈日，不能跟着歸（會早一個月）。"""
    from crudelab.import_checks import screen
    day = [Obs("ARAB_LIGHT_OSP_ASIA", date(2026, 11, 5), -7.0)]
    assert [o.obs_date for o in screen(session, day, "reuters_xls")[0]] == [date(2026, 11, 1)]
    assert [o.obs_date for o in screen(session, day, "excel_other")[0]] == [date(2026, 11, 5)]   # 入庫時拒絕
    with pytest.raises(IngestError, match="不要用公布日期"):
        write_observations(session, screen(session, day, "excel_other")[0], "excel_other")



def test_american_dates_with_a_time_tail_are_refused_too(tmp_path):
    """#6：「12/25/2026 00:00:00」帶時間尾巴時也要認出是美式寫法，不能靜默把月日對調。"""
    from crudelab.connectors import excel
    path = tmp_path / "us.csv"
    path.write_text("Date,Brent\n12/05/2026 00:00:00,70\n12/25/2026 00:00:00,71\n", encoding="utf-8")
    with pytest.raises(ValueError, match="美式的「月/日/年」寫法（例如 12/25/2026"):
        excel.parse_workbook(path, lambda label: None)
    assert excel.parse_date("2026-12-05T00:00:00Z") == date(2026, 12, 5)
    assert excel.parse_date("2026-12-05 08:30:00+08:00") == date(2026, 12, 5)


def test_scheduled_pulls_go_through_the_same_screen_as_file_imports(session, cfg, settings, monkeypatch):
    """#36：自動取數（EIA / CFTC / 金十）也不收正好是 0 的價格。"""
    from crudelab import jobs

    class Fake:
        def fetch(self, *a):
            return [Obs("BRENT_M1", date(2026, 12, 9), 0.0), Obs("BRENT_M1", date(2026, 12, 10), 71.5)]
    monkeypatch.setattr(jobs, "get_connector", lambda code: Fake())
    result = jobs.run_now(cfg, settings, "PULL_JIN10_QUOTES")
    assert result["status"] == "ok"
    session.expire_all()
    df = load_points(session, ["BRENT_M1"])
    assert list(zip(df["obs_date"], df["value"], strict=True)) == [(date(2026, 12, 10), 71.5)]
