"""數據層複查修的幾處：撤銷按期保存的批次、入庫時的確認關卡、按時點查詢、收件夾認數據源、別名同步、斷更判斷。"""
import copy
import hashlib
import os
import time
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

import crudelab.ingest as ingest
from crudelab import freshness, jobs
from crudelab.config import normalize_alias
from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, ImportHoldError, commit_batch, make_resolver, preview_file
from crudelab.ingest import IngestError, Obs, load_points, to_series, vintage_points, write_observations
from crudelab.master import sync_to_db
from crudelab.models import ImportBatch, Observation, ObservationVintage, Series, SeriesAlias

SAUDI = "CRUDE_PROD_SAUDI"
H = f"Date,{SAUDI}"


def load(session, settings, lines: list[str], name: str, source="reuters_xls", vintage=None, **commit) -> int:
    preview = preview_file(session, settings, "\n".join(lines).encode(), name, source, vintage=vintage)
    return commit_batch(session, preview["batch_id"], **commit)["batch_id"]


def values(session, code, as_of=None):
    return {str(d.date()): v for d, v in to_series(load_points(session, [code], as_of=as_of), code).items()}


def main_rows(session, code):
    return {str(o.obs_date): (o.value, o.batch_id) for o in session.scalars(
        select(Observation).where(Observation.series_code == code))}


def days(vals):
    return [f"2026-09-{i + 1:02d},{v}" for i, v in enumerate(vals)]


def as_legacy(session, batch_id: int) -> None:
    """模擬記錄寫入時刻（written_at）之前的版本導入的批次。"""
    batch = session.get(ImportBatch, batch_id)
    batch.undo = {k: v for k, v in batch.undo.items() if k != "written_at"}
    flag_modified(batch, "undo")
    session.flush()


# ------------------------------ 撤銷：按期保存的序列 ------------------------------

def test_reverting_the_newer_report_falls_back_to_a_backfilled_older_one(session, settings):
    """先導入 11 月 20 日那一期，再補錄 11 月 12 日那一期（只進按期表，主表不動）。撤銷 20 日那一期：
    主表要換成 12 日那一期的數，不能把點刪掉——按期表裡 12 日那一期還在。"""
    newer = load(session, settings, [H, "2026-09-01,9950", "2026-10-01,9940", "2026-11-01,10010"], "nov20.csv",
                 vintage=date(2026, 11, 20))
    older = load(session, settings, [H, "2026-08-01,9650", "2026-09-01,9950", "2026-10-01,9980"], "nov12.csv",
                 vintage=date(2026, 11, 12))
    assert values(session, SAUDI)["2026-10-01"] == 9940
    plan = revert_batch(session, newer, dry_run=True)
    assert (plan["restored"], plan["removed"]) == (2, 1)            # 9、10 月換成另一期的數，11 月只有這一批有
    done = revert_batch(session, newer)
    session.expire_all()
    assert (done["restored"], done["removed"]) == (2, 1)
    assert main_rows(session, SAUDI) == {"2026-08-01": (9650, older), "2026-09-01": (9950, older),
                                         "2026-10-01": (9980, older)}
    current = vintage_points(session, [SAUDI], date(2026, 12, 1))   # 主表和按期表對得上
    assert dict(zip(map(str, current["obs_date"]), current["value"], strict=True)) == values(session, SAUDI)
    revert_batch(session, older)                                     # 再撤另一期：什麼都不剩
    assert session.scalar(select(func.count()).select_from(Observation)) == 0
    assert session.scalar(select(func.count()).select_from(ObservationVintage)) == 0


def test_reverting_the_first_report_keeps_points_the_next_report_repeated(session, settings):
    """逐月導入，9 月的數兩期一樣（主表那一行仍算第一批的）。撤銷第一批：9 月還有第二批的按期記錄，主表不能刪。"""
    first = load(session, settings, [H, "2026-08-01,9650", "2026-09-01,9950"], "oct.csv", vintage=date(2026, 10, 12))
    second = load(session, settings, [H, "2026-09-01,9950", "2026-10-01,9940"], "nov.csv", vintage=date(2026, 11, 12))
    during = datetime.now() + timedelta(days=1)
    assert revert_batch(session, first, dry_run=True)["removed"] == 1
    revert_batch(session, first)
    session.expire_all()
    assert main_rows(session, SAUDI) == {"2026-09-01": (9950, second), "2026-10-01": (9940, second)}
    assert {str(r.obs_date) for r in session.scalars(select(ObservationVintage))} == {"2026-09-01", "2026-10-01"}
    assert values(session, SAUDI, as_of=during) == values(session, SAUDI)


def test_reverting_many_vintage_rows_at_once(session):
    """一批加了三萬多行按期記錄：查這些行時要分批，SQLite 一條語句帶不了這麼多參數。"""
    batch = ImportBatch(source_code="reuters_xls", filename="big.csv", sha256="0" * 64, stored_path="/nonexistent",
                        status="previewed", created_by="t")
    session.add(batch)
    session.flush()
    codes = [SAUDI, "CRUDE_PROD_IRAQ", "CRUDE_PROD_UAE", "CRUDE_PROD_KUWAIT"]
    points = [Obs(c, date(1990 + i // 12, i % 12 + 1, 1), 1.0 + i, vintage=date(2026, 11, 1))
              for c in codes for i in range(8500)]
    undo: dict = {"written_at": "2026-11-20T09:00:00"}
    write_observations(session, points, "reuters_xls", batch_id=batch.id, now=datetime(2026, 11, 20, 9), undo=undo)
    batch.undo, batch.status = undo, "committed"
    session.flush()
    assert len(undo["vintage_added"]) == 34000
    assert revert_batch(session, batch.id)["vintage_removed"] == 34000
    assert session.scalar(select(func.count()).select_from(ObservationVintage)) == 0


# ------------------------------ 撤銷：沒記寫入時刻的舊批次 ------------------------------

def test_legacy_batch_is_not_reverted_after_a_later_batch_was_reverted(session, settings):
    """舊批次靠「點的更新時間 = 寫入時刻」找被它覆蓋的舊值。撤銷過之後的批次，更新時間就變了：
    照舊做會把 9 月 2 日整個刪掉（應該回到 71）。認不準就拒絕，不亂改。"""
    load(session, settings, ["Date,BRENT_M1", *days([70, 71, 72])], "a.csv")
    b = load(session, settings, ["Date,BRENT_M1", *days([70, 75, 72])], "b.csv")
    c = load(session, settings, ["Date,BRENT_M1", *days([70, 79, 72])], "c.csv")
    as_legacy(session, b)
    revert_batch(session, c)
    session.expire_all()
    for dry_run in (True, False):
        with pytest.raises(ImportFlowError, match="之後又被改寫過.*BRENT_M1 2026-09-02.*重新導入"):
            revert_batch(session, b, dry_run=dry_run)
    assert values(session, "BRENT_M1") == {"2026-09-01": 70, "2026-09-02": 75, "2026-09-03": 72}
    assert session.get(ImportBatch, b).status == "committed"


def test_legacy_batch_is_not_reverted_after_a_config_rescale(session, settings, cfg):
    """舊批次的點之後按配置換算過（0.63 → 63）：更新時間是換算那一刻，照舊做會把換算前的 0.63 當成被覆蓋的舊值
    放回去。"""
    code = "CN_SD_TEAPOT_UTIL"
    session.get(Series, code).rescale = None                        # 回到還沒加換算規則的時候
    session.commit()
    a = load(session, settings, [f"Date,{code}", "2018-06-03,0.63", "2019-06-02,60", "2019-06-09,61"], "a.csv")
    as_legacy(session, a)
    assert sync_to_db(session, cfg)["rescaled_points"] == 1
    session.commit()
    with pytest.raises(ImportFlowError, match="之後又被改寫過"):
        revert_batch(session, a)
    assert values(session, code)["2018-06-03"] == pytest.approx(63)


def test_legacy_batch_that_nothing_touched_still_reverts(session, settings):
    load(session, settings, ["Date,BRENT_M1", *days([70, 71, 72])], "a.csv")
    b = load(session, settings, ["Date,BRENT_M1", *days([70, 75, 72, 73])], "b.csv")
    as_legacy(session, b)
    done = revert_batch(session, b)
    assert (done["restored"], done["removed"]) == (1, 1)
    assert values(session, "BRENT_M1") == {"2026-09-01": 70, "2026-09-02": 71, "2026-09-03": 72}


# ------------------------------ 入庫：確認關卡 ------------------------------

WRONG_UNIT = "\n".join(["Date,My Brent col", *days([7000, 7100, 7200, 7300, 7400])]).encode()


def test_columns_mapped_by_hand_go_through_the_hold_checks(session, settings):
    """表頭認不出來的列，預覽時沒有數據可查（hold 是空的）；入庫時人工指到 BRENT_M1，數值差了 100 倍：
    要像自動認出來的列一樣攔下，確認了才入庫；被攔下時也不記住這個對應。"""
    load(session, settings, ["Date,BRENT_M1", *days([70, 71, 72, 73, 74])], "a.csv")
    preview = preview_file(session, settings, WRONG_UNIT, "c.csv", "reuters_xls")
    key, = [c["key"] for s in preview["sheets"] for c in s["columns"]]
    assert preview["hold"] == []
    with pytest.raises(ImportHoldError, match="單位多半不對") as refused:
        commit_batch(session, preview["batch_id"], mapping={key: "BRENT_M1"})
    assert len(refused.value.hold) == 1 and "BRENT_M1" in refused.value.hold[0]
    assert values(session, "BRENT_M1")["2026-09-01"] == 70
    assert session.scalars(select(SeriesAlias).where(SeriesAlias.origin == "learned")).all() == []
    assert session.get(ImportBatch, preview["batch_id"]).status == "previewed"
    done = commit_batch(session, preview["batch_id"], mapping={key: "BRENT_M1"}, accept_hold=True)
    assert done["updated"] == 5 and done["learned_aliases"] == 1


def test_mapping_that_raises_nothing_new_commits_as_before(session, settings):
    body = "\n".join(["Date,My Brent col", *days([70, 71, 72])]).encode()
    preview = preview_file(session, settings, body, "c.csv", "reuters_xls")
    key, = [c["key"] for s in preview["sheets"] for c in s["columns"]]
    assert commit_batch(session, preview["batch_id"], mapping={key: "BRENT_M1"})["inserted"] == 3


def test_import_page_gets_the_new_hold_items_and_must_confirm_them(sites, session, settings):
    """接口：被攔下時回 400，錯誤裡帶着新查出的問題（頁面列出來）；頁面把列出過的問題傳回來、勾選確認後才入庫。
    之前打的勾不算數：那是對着之前列出的問題打的。"""
    load(session, settings, ["Date,BRENT_M1", *days([70, 71, 72, 73, 74])], "a.csv")
    session.commit()
    admin = sites["admin"]
    preview = admin.post("/api/imports/preview", files={"file": ("c.csv", WRONG_UNIT)},
                         data={"source_code": "reuters_xls"}).json()
    key, = [c["key"] for s in preview["sheets"] for c in s["columns"]]
    url = f"/api/imports/{preview['batch_id']}/commit"
    body = {"mapping": {key: "BRENT_M1"}, "hold_shown": []}
    refused = admin.post(url, json=body)
    assert refused.status_code == 400
    detail = refused.json()["detail"]
    assert "沒有入庫" in detail["message"] and len(detail["hold"]) == 1 and "單位多半不對" in detail["hold"][0]
    assert admin.post(url, json={**body, "accept_hold": True}).status_code == 400       # 勾了，但問題還沒列出過
    done = admin.post(url, json={**body, "accept_hold": True, "hold_shown": detail["hold"]})
    assert done.status_code == 200 and done.json()["updated"] == 5
    assert isinstance(admin.post(url, json=body).json()["detail"], str)                 # 其他錯誤照舊是一句話


def test_only_a_previewed_batch_can_be_committed(session, settings):
    """撤銷過的批次不能原地再入庫：預覽時查出的問題已經清掉，會繞過確認；撤銷的記錄也會被蓋掉。"""
    load(session, settings, ["Date,BRENT_M1", *days([70, 71, 72, 73, 74])], "a.csv")
    wrong = load(session, settings, ["Date,BRENT_M1", *days([7000, 7100, 7200, 7300, 7400])], "b.csv",
                 accept_hold=True)
    with pytest.raises(ImportFlowError, match="已經入庫過"):
        commit_batch(session, wrong)
    revert_batch(session, wrong)
    with pytest.raises(ImportFlowError, match="已經撤銷.*重新上傳、預覽"):
        commit_batch(session, wrong, accept_hold=True)
    session.expire_all()
    assert session.get(ImportBatch, wrong).status == "reverted"
    assert values(session, "BRENT_M1")["2026-09-01"] == 70


# ------------------------------ 按時點查詢 ------------------------------

def test_as_of_does_not_bring_back_a_typed_point_that_was_removed_then(session, settings, monkeypatch):
    """手填的點被導入換掉（T2），撤銷導入時按原來的錄入時間放回去（T4），之後又改了一次（T5）。
    查 T3：當時平台用的是文件裡的數，手填的那個點不存在。"""
    at = lambda hour: datetime(2026, 11, 1, hour)                   # noqa: E731
    clock = {"now": at(1)}
    monkeypatch.setattr(ingest, "utcnow", lambda: clock["now"])
    write_observations(session, [Obs("BRENT_M1", date(2026, 9, 2), 99.0)], "manual", now=at(1))
    clock["now"] = at(2)
    batch = load(session, settings, ["Date,BRENT_M1", *days([70, 71, 72])], "a.csv", replace_manual=["BRENT_M1"])
    session.commit()
    seen_then = values(session, "BRENT_M1", as_of=at(3))
    assert seen_then == {"2026-09-01": 70, "2026-09-02": 71, "2026-09-03": 72}
    clock["now"] = at(4)
    revert_batch(session, batch)
    session.commit()
    assert values(session, "BRENT_M1") == {"2026-09-02": 99}
    assert values(session, "BRENT_M1", as_of=at(3)) == seen_then
    write_observations(session, [Obs("BRENT_M1", date(2026, 9, 2), 98.0)], "manual", now=at(5))
    session.commit()
    assert values(session, "BRENT_M1", as_of=at(3)) == seen_then      # 修之前：9-02 變成手填的 99
    assert values(session, "BRENT_M1", as_of=at(3) - timedelta(hours=2, minutes=-30)) == {"2026-09-02": 99}
    assert values(session, "BRENT_M1", as_of=at(4)) == {"2026-09-02": 99}
    assert values(session, "BRENT_M1") == {"2026-09-02": 98}
    in_range = load_points(session, ["BRENT_M1"], start=date(2026, 9, 2), end=date(2026, 9, 2), as_of=at(3))
    assert list(in_range["value"]) == [71]


def test_report_date_one_day_ahead_of_utc_is_accepted(session):
    """預覽按本機日期放行報告期；東八區凌晨填「今天」，比 UTC 的今天晚一天，入庫不能當成未來拒絕。
    再晚就是真的填錯了。"""
    now = datetime(2026, 12, 3, 17)                                  # 北京時間 12 月 4 日 01:00
    stats = write_observations(session, [Obs(SAUDI, date(2026, 10, 1), 9940.0, vintage=date(2026, 12, 4))],
                               "reuters_xls", now=now)
    assert stats["inserted"] == 1
    assert session.scalars(select(ObservationVintage.vintage)).one() == date(2026, 12, 4)
    with pytest.raises(IngestError, match="晚於今天"):
        write_observations(session, [Obs(SAUDI, date(2026, 10, 1), 9940.0, vintage=date(2026, 12, 5))],
                           "reuters_xls", now=now)
    write_observations(session, [Obs(SAUDI, date(2026, 9, 1), 9950.0)], "reuters_xls", now=now)
    implicit = session.scalars(select(ObservationVintage.vintage).where(
        ObservationVintage.obs_date == date(2026, 9, 1))).one()
    assert implicit == date(2026, 12, 3)                             # 不填報告期時記的日期沒有變


# ------------------------------ 收件夾 ------------------------------

def drop_in_inbox(settings, name: str, body: bytes):
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / name
    path.write_bytes(body)
    old = time.time() - 120
    os.utime(path, (old, old))
    return inbox


def test_opec_template_dropped_into_inbox_is_imported_as_opec_report(session, settings, cfg):
    """平台自己給的月報產量導入模板放進收件夾：按文件內容認成 OPEC 月報，不是拿任務設定的數據源去撞。"""
    import io

    from openpyxl import load_workbook

    from crudelab.templates import opec_production
    assert preview_file(session, settings, opec_production(cfg), "opec_production.xlsx", "auto",
                        fallback_source="reuters_xls")["source_code"] == "opec_momr"
    session.rollback()
    book = load_workbook(io.BytesIO(opec_production(cfg)))
    sheet = book["手填"]
    rows = {sheet.cell(r, 1).value: r for r in range(2, sheet.max_row + 1)}
    for column, value in enumerate([9650, 9950, 9980], start=2):
        sheet.cell(rows["Saudi Arabia"], column, value)
    out = io.BytesIO()
    book.save(out)
    inbox = drop_in_inbox(settings, "opec_production.xlsx", out.getvalue())
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "ok", result
    assert list((inbox / "done").iterdir()) and not list((inbox / "failed").iterdir())
    session.expire_all()
    assert set(session.scalars(select(Observation.source_code))) == {"opec_momr"}


def test_inbox_files_nothing_identifies_are_not_imported(session, settings, cfg):
    """收件夾裡認不出數據源的文件不收，移到 failed/，任務記為失敗並說清楚到哪裡手動上傳。
    原來一律記到任務設定的「路透」名下：別家的數記到路透名下，會蓋住真正的來源以後的更新
    （OPEC 月報的產量就這樣被蓋過）。"""
    inbox = drop_in_inbox(settings, "mine.csv", "\n".join(["Date,BRENT_M1", *days([70, 71, 72])]).encode())
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "failed" and "導入 0 個文件" in result["message"] and "1 個文件失敗" in result["message"]
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Observation)) == 0
    assert not (inbox / "mine.csv").exists()
    assert [p.name.split("_", 1)[1] for p in (inbox / "failed").iterdir()] == ["mine.csv"]
    error = jobs.recent_runs(session, 1)[0].detail["files"][0]["error"]
    assert "認不出這個文件來自哪個數據源，沒有自動導入" in error and "數據導入" in error
    assert next(j for j in cfg.schedule.jobs if j.code == "IMPORT_INBOX").source is None    # 任務不再帶「記在誰名下」
    with pytest.raises(ImportFlowError, match="認不出這個文件來自哪個數據源"):       # 後台選「自動識別」：照舊要人選
        preview_file(session, settings, b"Date,BRENT_M1\n2026-09-01,70\n2026-09-02,71\n", "mine.csv", "auto")
    with pytest.raises(ImportFlowError, match="不能用於文件導入"):
        preview_file(session, settings, b"Date,BRENT_M1\n2026-09-01,70\n2026-09-02,71\n", "mine.csv", "auto",
                     fallback_source="eia_api")


# ------------------------------ 別名同步 ------------------------------

def test_learned_alias_of_a_retired_series_gives_way_to_the_config(session, cfg):
    """導入時記住的對應指向的序列已經從配置裡拿掉：配置裡把同一個表頭給了別的序列，要生效。"""
    norm = normalize_alias("My Old Header")
    session.add(SeriesAlias(alias_norm=norm, alias="My Old Header", series_code="DUBAI_CASH", origin="learned"))
    session.add(SeriesAlias(alias_norm=normalize_alias("Kept"), alias="Kept", series_code="WTI_M1", origin="learned"))
    session.commit()
    changed = copy.copy(cfg)
    changed.series = {code: s for code, s in cfg.series.items() if code != "DUBAI_CASH"}
    brent = cfg.series["BRENT_M1"]
    changed.series["BRENT_M1"] = brent.model_copy(update={"aliases": [*brent.aliases, "My Old Header", "Kept"]})
    sync_to_db(session, changed)
    session.commit()
    alias = session.scalars(select(SeriesAlias).where(SeriesAlias.alias_norm == norm)).one()
    assert (alias.series_code, alias.origin) == ("BRENT_M1", "config")
    assert make_resolver(session)("my old header") == "BRENT_M1"
    assert make_resolver(session)("Kept") == "WTI_M1"                # 指向在用序列的：照舊是記住的對應優先


# ------------------------------ 斷更判斷 ------------------------------

def test_reverting_an_import_does_not_make_a_stale_series_look_fresh(session, settings, cfg, monkeypatch):
    """按「多久沒收到數據」判斷的序列，60 天沒有新數據。導入一個錯的文件再撤銷：撤銷只是把舊值放回去，
    不是收到了新數據，斷更要照樣報。"""
    code = "IEA_WORLD_DEMAND"
    now = datetime(2026, 12, 4, 3)
    clock = {"now": now - timedelta(days=60)}
    monkeypatch.setattr(ingest, "utcnow", lambda: clock["now"])

    def row():
        return next(r for r in freshness.check(session, cfg, now)["rows"] if r["code"] == code)

    lines = [f"Date,{code}", "2026-01-01,104.1", "2026-04-01,104.2", "2026-07-01,104.3"]
    load(session, settings, lines, "a.csv", vintage=date(2026, 10, 1))
    session.commit()
    before = row()
    assert (before["basis"], before["status"], before["last"]) == ("received", "stale", "2026-10-05")
    clock["now"] = now - timedelta(hours=2)
    wrong = load(session, settings, [*lines[:2], "2026-04-01,10420", lines[3]], "bad.csv", vintage=date(2026, 12, 3),
                 accept_hold=True)
    session.commit()
    assert (row()["status"], row()["last"]) == ("fresh", "2026-12-04")       # 真的收到了東西（雖然是錯的）
    clock["now"] = now - timedelta(hours=1)
    revert_batch(session, wrong)
    session.commit()
    assert row() == before


def test_restoring_every_point_goes_back_to_the_earlier_receipt(session, settings, cfg, monkeypatch):
    """撤銷之後整條序列的點都是恢復出來的（更新時間全是撤銷那一刻）：最近收到數據的時間回到被撤銷那一批之前。"""
    code = "GLOBAL_REFINERY_OUTAGES"
    assert freshness.rule_for(cfg, code).basis == "received"
    now = datetime(2026, 12, 4, 3)
    clock = {"now": now - timedelta(days=60)}
    monkeypatch.setattr(ingest, "utcnow", lambda: clock["now"])
    load(session, settings, [f"Date,{code}", "2026-09-01,5.1", "2026-10-01,5.2"], "a.csv")
    clock["now"] = now - timedelta(hours=2)
    wrong = load(session, settings, [f"Date,{code}", "2026-09-01,5.3", "2026-10-01,5.4"], "b.csv")
    clock["now"] = now - timedelta(hours=1)
    revert_batch(session, wrong)
    session.commit()
    row = next(r for r in freshness.check(session, cfg, now)["rows"] if r["code"] == code)
    assert (row["status"], row["last"], row["lag"]) == ("stale", "2026-10-05", 60)


# ------------------------------ 導入預覽 ------------------------------

def test_duplicate_columns_do_not_fake_a_run_of_repeats(session, settings):
    """兩列對到同一條序列，每個日期出現兩次：去重之後再查「連續多天不動」，不然 3 天不動會被數成 6 次。"""
    code = "SD_DIESEL_0_BZ"
    rows = ["2026-11-02,7000", "2026-11-03,7010", "2026-11-04,7010", "2026-11-05,7010", "2026-11-06,7050",
            "2026-11-09,7060"]
    single = preview_file(session, settings, "\n".join([f"Date,{code}", *rows]).encode(), "one.csv", "excel_other")
    doubled = ["{},{}".format(r, r.split(",")[1]) for r in rows]
    twice = preview_file(session, settings, "\n".join([f"Date,{code},{code}", *doubled]).encode(), "two.csv",
                         "excel_other")
    assert not [w for w in single["warnings"] if "相同的值" in w]
    assert not [w for w in twice["warnings"] if "相同的值" in w]
    assert any("被多處對應" in w for w in twice["warnings"])


def test_half_written_raw_file_is_rewritten(session, settings):
    """上一次保存原文件寫到一半斷了（同名、大小不對）：再上傳要重寫，不能一直讀那個殘缺的。寫的時候不留臨時文件。"""
    content = "\n".join(["Date,BRENT_M1", *[f"2026-09-{d:02d},{70 + d}" for d in range(1, 21)]]).encode()
    digest = hashlib.sha256(content).hexdigest()
    stored = settings.raw_dir / digest[:2] / f"{digest[:16]}_a.csv"
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(content[: len(content) // 2])
    assert preview_file(session, settings, content, "a.csv", "reuters_xls")["importable"] == 20
    assert stored.read_bytes() == content
    assert [p.name for p in stored.parent.iterdir()] == [stored.name]
    before = stored.stat().st_mtime_ns
    preview_file(session, settings, content, "a.csv", "reuters_xls")                     # 完整的不重寫
    assert stored.stat().st_mtime_ns == before
