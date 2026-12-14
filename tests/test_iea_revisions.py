"""IEA 月報的修訂（iea_revisions.py）：這一期比上一期把數改了多少，由各期報告的記錄算出來。"""
from datetime import date

from crudelab import iea_revisions
from crudelab.ingest import Obs, load_points, to_series, write_observations

Q = [date(2026, m, 1) for m in (1, 4, 7, 10)]
NEXT = [date(2027, m, 1) for m in (1, 4, 7, 10)]


def issue(session, vintage, demand, supply=None, non_opec=None, stocks=None, demand_next=None):
    points = [Obs("IEA_WORLD_DEMAND", d, v, vintage=vintage) for d, v in zip(Q, demand, strict=True)]
    points += [Obs("IEA_WORLD_DEMAND", d, v, vintage=vintage) for d, v in zip(NEXT, demand_next or [], strict=False)]
    points += [Obs("IEA_WORLD_SUPPLY", d, v, vintage=vintage) for d, v in zip(Q, supply or [], strict=False)]
    points += [Obs("IEA_SUP_NON_OPEC", d, v, vintage=vintage) for d, v in zip(Q, non_opec or [], strict=False)]
    points += [Obs("IEA_STK_OECD_TOTAL", d, v, vintage=vintage) for d, v in (stocks or {}).items()]
    write_observations(session, points, "iea_omr")
    session.commit()


def series(session, code):
    return {str(d.date())[:7]: round(v, 4) for d, v in to_series(load_points(session, [code]), code).items()}


def test_revisions_between_consecutive_reports(session):
    """需求、供應：當年各季度修訂的平均（只算兩期都有數的季度）；平衡 = 供應的修訂 − 需求的修訂；
    庫存：上一期最新那個月的數這一期改了多少。記在報告發佈那個月的 1 日。數字取自 2026 年 4–6 月的真實報告。"""
    issue(session, date(2026, 4, 14), [104.3, 102.1, 104.9, 105.6], supply=[103.6], non_opec=[75.8, 76.0, 76.4, 76.9],
          stocks={date(2026, 1, 1): 2820.1, date(2026, 2, 1): 2833.5}, demand_next=[105.0, 104.0, 106.0, 106.5])
    issue(session, date(2026, 5, 13), [104.4, 101.3, 104.4, 105.7], supply=[103.6, 97.0],
          non_opec=[75.9, 76.1, 76.4, 76.8],
          stocks={date(2026, 2, 1): 2835.0, date(2026, 3, 1): 2808.8}, demand_next=[105.2, 104.2, 106.0, 106.5])
    issue(session, date(2026, 6, 17), [104.4, 98.7, 102.5, 106.6], supply=[103.7, 96.5],
          stocks={date(2026, 3, 1): 2808.8, date(2026, 4, 1): 2757.6})
    assert iea_revisions.refresh(session) > 0
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-05": round((0.1 - 0.8 - 0.5 + 0.1) / 4, 4),
                                                    "2026-06": round((0 - 2.6 - 1.9 + 0.9) / 4, 4)}
    assert series(session, "IEA_REV_DEMAND_NY") == {"2026-05": 0.1}                # 6 月那期沒給下一年：沒有
    assert series(session, "IEA_REV_SUPPLY_CY") == {"2026-05": 0.0, "2026-06": round((0.1 - 0.5) / 2, 4)}
    assert series(session, "IEA_REV_NONOPEC_CY") == {"2026-05": round((0.1 + 0.1 + 0 - 0.1) / 4, 4)}
    assert series(session, "IEA_REV_BALANCE_CY") == {"2026-05": -0.1,             # 一季度：供應沒改，需求上修 0.1
                                                     "2026-06": round(((0.1 - 0) + (-0.5 + 2.6)) / 2, 4)}
    assert series(session, "IEA_REV_OECD_STOCKS") == {"2026-05": 1.5, "2026-06": 0.0}   # 2 月庫存 2833.5 → 2835.0
    # 6 月那期阿聯酋的產量改歸非 OPEC（+4 左右）：是改歸類，這一期的非 OPEC 修訂不算
    issue(session, date(2026, 6, 18), [104.4, 98.7, 102.5, 106.6], non_opec=[80.0, 80.3, 80.6, 81.0])
    issue(session, date(2026, 7, 10), [104.4, 98.7, 102.5, 106.6], non_opec=[80.0, 80.3, 80.8, 81.0])
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_NONOPEC_CY") == {"2026-05": 0.025, "2026-07": 0.05}


def test_revisions_skip_a_missing_report_and_do_not_depend_on_upload_order(session):
    """中間缺了一期（隔了 45 天以上）不算，免得把兩個月的修訂算在一期頭上；後補上那一期，前後兩個月都補出來。"""
    issue(session, date(2026, 6, 17), [104.4, 98.7, 102.5, 106.6])
    issue(session, date(2026, 4, 14), [104.3, 102.1, 104.9, 105.6])
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {}                              # 4 月到 6 月隔了一期
    issue(session, date(2026, 5, 13), [104.4, 101.3, 104.4, 105.7])               # 後補 5 月那期
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-05": -0.275, "2026-06": -0.9}


def test_importing_an_iea_report_refreshes_the_revision_series(session, settings, cfg):
    """導入任何一期 IEA 月報都會重算修訂；修訂指標直接取這些序列。"""
    from test_iea_omr import page

    from crudelab.imports import commit_batch, preview_file
    from crudelab.indicators import IndicatorEngine
    issue(session, date(2026, 9, 11), [104.4, 99.3, 103.1, 106.4])
    issue(session, date(2026, 10, 14), [104.4, 99.3, 102.7, 106.0])
    preview = preview_file(session, settings, page().encode(), "Oil Market Report.html", "auto")
    commit_batch(session, preview["batch_id"])
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-10": -0.2}
    engine = IndicatorEngine(session, cfg)
    assert {str(d.date()): v for d, v in engine.compute("IEA_REVISION_DEMAND").items()} == {"2026-10-01": -0.2}
    assert not [s.code for s in cfg.signals.values() if s.input.startswith("IEA_REV")]      # 不進信號


def test_revisions_that_can_no_longer_be_computed_are_removed(session, settings, monkeypatch):
    """某一期報告撤銷後：它自己的修訂、以及因此接不上的下一期的修訂都要從主表拿掉（舊值留在修訂記錄裡），
    不能留着算不出來的數。撤銷 IEA 月報的導入會觸發重算。"""
    from sqlalchemy import delete, func, select
    from test_iea_omr import page

    from crudelab.import_revert import revert_batch
    from crudelab.imports import commit_batch, preview_file
    from crudelab.models import ObservationRevision, ObservationVintage
    issue(session, date(2026, 4, 14), [104.3, 102.1, 104.9, 105.6])
    issue(session, date(2026, 5, 13), [104.4, 101.3, 104.4, 105.7])
    issue(session, date(2026, 6, 17), [104.4, 98.7, 102.5, 106.6])
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-05": -0.275, "2026-06": -0.9}
    session.execute(delete(ObservationVintage).where(ObservationVintage.vintage == date(2026, 5, 13)))
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {}
    assert session.scalar(select(func.count()).select_from(ObservationRevision).where(
        ObservationRevision.series_code == "IEA_REV_DEMAND_CY")) == 2

    calls = []
    monkeypatch.setattr(iea_revisions, "refresh", lambda s, actor="local": calls.append(actor) or 0)
    preview = preview_file(session, settings, page().encode(), "Oil Market Report.html", "auto")
    commit_batch(session, preview["batch_id"])
    revert_batch(session, preview["batch_id"], actor="ops")
    assert calls == ["local", "ops"]


def test_revisions_are_filled_in_when_the_platform_starts(session, cfg):
    """修訂序列在啟動（同步配置）時補算：這個功能上線以前就導入的報告，不用再導一次才有數。"""
    from crudelab.master import sync_to_db
    issue(session, date(2026, 4, 14), [104.3, 102.1, 104.9, 105.6])
    issue(session, date(2026, 5, 13), [104.4, 101.3, 104.4, 105.7])
    assert series(session, "IEA_REV_DEMAND_CY") == {}
    stats = sync_to_db(session, cfg)
    session.commit()
    assert stats["derived_points"] >= 1 and series(session, "IEA_REV_DEMAND_CY") == {"2026-05": -0.275}
    assert sync_to_db(session, cfg)["derived_points"] == stats["derived_points"]          # 再同步：結果一樣，不重複寫
