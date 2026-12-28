"""文件裡的數和後台手動錄入的不一樣：預覽列出來，由人逐條序列決定保留手填的還是改用文件裡的。"""
from datetime import date, datetime

import pytest
from sqlalchemy import select

from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.ingest import Obs, load_points, write_observations
from crudelab.models import AuditLog, ObservationRevision, ObservationVintage, utcnow

FILE = ["Date,BRENT_M1,WTI_M1", "2026-09-01,70,66", "2026-09-02,71,67", "2026-09-03,72,68"]


def typed(session, points: dict[tuple[str, str], float]) -> None:
    write_observations(session, [Obs(code, date.fromisoformat(day), value, "後台手動錄入")
                                 for (code, day), value in points.items()], "manual")
    session.commit()


def used(session, code, as_of=None) -> dict[str, tuple[float, str]]:
    df = load_points(session, [code], as_of=as_of)
    return {str(r.obs_date): (r.value, r.source_code) for r in df.itertuples()}


def preview(session, settings, lines=FILE, name="r.csv"):
    return preview_file(session, settings, "\n".join(lines).encode(), name, "reuters_xls")


def test_preview_lists_only_the_points_that_differ(session, settings):
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5,        # 和文件不一樣
                    ("BRENT_M1", "2026-09-03"): 72.0,        # 和文件一樣：不算衝突
                    ("BRENT_M1", "2026-08-31"): 69.0,        # 文件裡沒有這天
                    ("WTI_M1", "2026-09-01"): 60.0})
    p = preview(session, settings)
    got = {c["series_code"]: c for c in p["manual_conflicts"]}
    assert set(got) == {"BRENT_M1", "WTI_M1"} and got["BRENT_M1"]["count"] == 1
    assert got["BRENT_M1"]["points"][0] | {"entered_at": None} == {
        "date": "2026-09-02", "manual": 75.5, "file": 71.0, "entered_at": None}
    assert got["BRENT_M1"]["name_zh"] == "布倫特期貨 M1"
    assert any("有 2 個數據點和後台手動錄入的不一樣（2 條序列" in w and "改用文件裡的" in w for w in p["warnings"])
    assert preview(session, settings, ["Date,BRENT_M1", "2026-09-03,72"], "same.csv")["manual_conflicts"] == []


def test_default_keeps_what_was_typed_and_says_so(session, settings):
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5})
    result = commit_batch(session, preview(session, settings)["batch_id"])
    assert (result["manual_kept"], result["manual_replaced"]) == (1, 0)
    assert any("1 個數據點繼續用手動錄入的數（布倫特期貨 M1）" in w for w in result["warnings"])
    assert used(session, "BRENT_M1")["2026-09-02"] == (75.5, "manual")           # 平台用的還是手填的
    assert used(session, "BRENT_M1")["2026-09-01"] == (70.0, "reuters_xls")


def test_choosing_the_file_removes_the_typed_points_and_revert_puts_them_back(session, settings):
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5, ("WTI_M1", "2026-09-01"): 60.0,
                    ("BRENT_M1", "2026-08-31"): 69.0})
    before = utcnow()
    batch = preview(session, settings)["batch_id"]
    result = commit_batch(session, batch, actor="analyst", replace_manual=["BRENT_M1"])
    session.commit()
    assert (result["manual_replaced"], result["manual_kept"]) == (1, 1)
    assert used(session, "BRENT_M1")["2026-09-02"] == (71.0, "reuters_xls")       # 改用文件裡的
    assert used(session, "BRENT_M1")["2026-08-31"] == (69.0, "manual")            # 沒有衝突的手填點不動
    assert used(session, "WTI_M1")["2026-09-01"] == (60.0, "manual")              # 沒選的序列照舊用手填的
    old = session.scalars(select(ObservationRevision).where(ObservationRevision.source_code == "manual")).one()
    assert (old.value, old.replaced_by, str(old.obs_date)) == (75.5, "analyst", "2026-09-02")
    assert used(session, "BRENT_M1", as_of=before)["2026-09-02"] == (75.5, "manual")   # 之前的研究回放時仍看得到手填的
    log = session.scalars(select(AuditLog).where(AuditLog.action == "replace_manual")).one()
    assert log.detail == {"series": ["BRENT_M1"], "points": 1}

    plan = revert_batch(session, batch, dry_run=True)
    assert plan["manual_restored"] == 1
    revert_batch(session, batch, "analyst")
    session.commit()
    assert used(session, "BRENT_M1") == {"2026-08-31": (69.0, "manual"), "2026-09-02": (75.5, "manual")}


def test_reimporting_the_same_file_is_how_you_change_your_mind(session, settings):
    """第一次保留了手填的，之後想改用文件裡的：同一個文件再導入一次，選改用即可，不用先撤銷。"""
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5})
    commit_batch(session, preview(session, settings)["batch_id"])
    again = preview(session, settings, name="again.csv")
    assert again["manual_conflicts"][0]["count"] == 1
    result = commit_batch(session, again["batch_id"], replace_manual=["BRENT_M1"])
    assert (result["manual_replaced"], result["inserted"], result["unchanged"]) == (1, 0, 6)
    assert used(session, "BRENT_M1")["2026-09-02"] == (71.0, "reuters_xls")


def test_revert_leaves_a_point_that_was_typed_again_afterwards(session, settings):
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5})
    batch = preview(session, settings)["batch_id"]
    commit_batch(session, batch, replace_manual=["BRENT_M1"])
    typed(session, {("BRENT_M1", "2026-09-02"): 74.0})                             # 之後又手填了一次
    assert revert_batch(session, batch)["manual_restored"] == 0
    assert used(session, "BRENT_M1")["2026-09-02"] == (74.0, "manual")


def test_series_kept_by_report_issue_lose_the_typed_issues_too(session, settings):
    """按期保存的序列：手填的各期也一起移除，否則按報告期回測還會用到手填的；撤銷時一起放回去。"""
    day = datetime(2026, 11, 20, 9)
    write_observations(session, [Obs("CRUDE_PROD_SAUDI", date(2026, 10, 1), 9000.0)], "manual", now=day)
    session.commit()
    lines = ["Date,CRUDE_PROD_SAUDI", "2026-09-01,9950", "2026-10-01,9980"]
    p = preview_file(session, settings, "\n".join(lines).encode(), "momr.csv", "reuters_xls",
                     vintage=date(2026, 11, 22))
    assert p["manual_conflicts"][0]["points"][0]["manual"] == 9000.0
    commit_batch(session, p["batch_id"], replace_manual=["CRUDE_PROD_SAUDI"])
    assert used(session, "CRUDE_PROD_SAUDI")["2026-10-01"] == (9980.0, "reuters_xls")
    assert session.scalars(select(ObservationVintage.source_code).distinct()).all() == ["reuters_xls"]
    revert_batch(session, p["batch_id"])
    row = session.scalars(select(ObservationVintage)).one()
    assert (row.source_code, row.value, row.vintage) == ("manual", 9000.0, day.date())
    assert used(session, "CRUDE_PROD_SAUDI") == {"2026-10-01": (9000.0, "manual")}


def test_unknown_series_is_refused_and_a_series_without_conflict_is_ignored(session, settings):
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5})
    batch = preview(session, settings)["batch_id"]
    with pytest.raises(ImportFlowError, match="未知的序列代碼：NOPE"):
        commit_batch(session, batch, replace_manual=["NOPE"])
    result = commit_batch(session, batch, replace_manual=["WTI_M1"])              # WTI 沒有衝突：沒有東西可換
    assert (result["manual_replaced"], result["manual_kept"]) == (0, 1)


def test_admin_api_and_inbox(sites, session, settings, cfg):
    import os
    import time

    from crudelab import jobs
    typed(session, {("BRENT_M1", "2026-09-02"): 75.5})
    admin = sites["admin"]
    body = "\n".join(FILE).encode()
    p = admin.post("/api/imports/preview", files={"file": ("r.csv", body, "text/csv")},
                   data={"source_code": "reuters_xls"}).json()
    assert p["manual_conflicts"][0]["series_code"] == "BRENT_M1"

    inbox = settings.data_dir / "inbox"                       # 收件夾沒有人選：保留手填的，結果裡說出來
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / "auto.csv"
    path.write_bytes(body.replace(b"Date", "日期".encode()))     # 路透導出腳本的寫法：收件夾按內容認得出數據源
    old = time.time() - 120
    os.utime(path, (old, old))
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "ok" and "有 1 個數據點和後台手動錄入的不一樣，繼續用手填的" in result["message"]

    r = admin.post(f"/api/imports/{p['batch_id']}/commit", json={"replace_manual": ["BRENT_M1"]}).json()
    assert r["manual_replaced"] == 1 and r["manual_kept"] == 0
    session.expire_all()
    assert used(session, "BRENT_M1")["2026-09-02"] == (71.0, "reuters_xls")
    plan = admin.post(f"/api/imports/{p['batch_id']}/revert?dry_run=true").json()
    assert plan["manual_restored"] == 1


def test_command_line(tmp_path, capsys):
    from crudelab import db
    from crudelab.cli import main
    path = tmp_path / "r.csv"
    path.write_text("\n".join(FILE), encoding="utf-8")
    assert main(["init"]) == 0
    with db.session_scope() as s:
        write_observations(s, [Obs("BRENT_M1", date(2026, 9, 2), 75.5)], "manual")
    capsys.readouterr()
    assert main(["import", str(path), "--source", "reuters_xls"]) == 0
    out = capsys.readouterr().out
    assert "和後台手動錄入的不一樣" in out and "繼續用手動錄入的數" in out and "--replace-manual" in out
    assert main(["import", str(path), "--source", "reuters_xls", "--replace-manual", "all"]) == 0
    assert "手動錄入的 1 個點改用文件裡的" in capsys.readouterr().out
    with db.session_scope() as s:
        assert used(s, "BRENT_M1")["2026-09-02"] == (71.0, "reuters_xls")
    assert main(["revert-import", "2", "--yes"]) == 0 and "放回 1 個手動錄入" in capsys.readouterr().out
