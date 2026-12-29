"""導入台賬：每次文件入庫、撤銷、清除各記一條（表裡一行、提交之後一個文件）；數據庫恢復之後照台賬重做，
結果和當時一樣；有台賬之前的批次補記；台賬文件跟着備份走，恢復不刪備份之後記的。

文件都是測試裡編出來的（到港表、逐筆清單借 test_kpler_arrivals / test_kpler_trades 的做法）。
要固定時間的地方用 clock.at 把「當時」定在 2026-12-15，重做發生在真正的今天：兩邊結果一樣，才說明重做用的是當時的時間。
"""
import json
import os
import re
import shutil
import stat
import time
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from test_kpler import kpler_file
from test_kpler_arrivals import QUALITY, QUALITY_KT, QUALITY_KT_NAME, QUALITY_NAME
from test_kpler_trades import export, fleet, name_of, quarter, status_table

from crudelab import backup, clock, db, ledger, purge
from crudelab.config import normalize_alias
from crudelab.import_revert import revert_batch
from crudelab.imports import commit_batch, preview_file
from crudelab.ingest import Obs, write_observations
from crudelab.master import sync_to_db
from crudelab.models import (
    AuditLog,
    ImportBatch,
    ImportLedger,
    KplerArrival,
    KplerArrivalSnapshot,
    KplerCargo,
    KplerTradeList,
    Observation,
    ObservationRevision,
    ObservationVintage,
    SeriesAlias,
)

THEN = datetime(2026, 12, 15, 10, 0, 0, 123456)       # 「當時」：周二，ISO 第 51 周
sqlite_only = pytest.mark.skipif(bool(os.environ.get("CRUDELAB_TEST_PG")), reason="把 SQLite 的庫文件抄走再放回來")
INVENTORIES = kpler_file("World weekly inventories including commodities-on-water",
                         ["Level (Kb)", "Onshore", "Oil in Transit on Ships", "Floating Storage", "Revisit Rate"],
                         [["2026-W48", 4615842.5, 3375302.7, 1146813.5, 93726.3, 0.67],
                          ["2026-W49", 4605316.5, 3399249.8, 1109027.1, 97039.6, 0.71],
                          ["2026-W50", 4553562.3, 3393204.3, 1067677.3, 92680.7, 0.7],
                          ["2026-W51", 4500000.0, 3390000.0, 1020000.0, 90000.0, 0.2]])
INVENTORIES_NAME = "World_weekly_inventories_including_commodities-on-water_by_onshore_offshore_status.xlsx"


def csv(*lines: str) -> bytes:
    return "\n".join(lines).encode()


def two_days(code: str, value: float, day: int = 1) -> bytes:
    """最小的能導入的表：一條序列、連着兩天（少於兩個日期的表認不出日期列）。"""
    return csv(f"Date,{code}", f"2026-09-{day:02d},{value:g}", f"2026-09-{day + 1:02d},{value + 1:g}")


def load(session, settings, content: bytes, name: str, source: str = "auto", minute: int | None = None, **options):
    """預覽加入庫，回傳批次號。minute：把時間固定在「當時」之後第幾分鐘（每次操作各用一個，先後才分得清）。"""
    def run() -> int:
        preview = preview_file(session, settings, content, name, source)
        return commit_batch(session, preview["batch_id"], **options)["batch_id"]
    if minute is None:
        return run()
    with clock.at(THEN + timedelta(minutes=minute)):
        return run()


def files(settings) -> list[dict]:
    return ledger.read_entries(ledger.directory(settings))


def rows(session) -> list[ImportLedger]:
    session.flush()
    session.expire_all()
    return list(session.scalars(select(ImportLedger).order_by(ImportLedger.id)))


def state(session, times: bool = True) -> dict:
    """庫裡導入留下的東西，不帶數據庫編號（重做之後批次號可以不一樣）：數據點、修訂記錄、按期記錄、到港快照、
    逐筆清單、批次狀態。times：連入庫時間一起比。"""
    session.flush()
    session.expire_all()
    names = {b.id: b.filename for b in session.scalars(select(ImportBatch))}

    def when(*moments):
        return moments if times else ()
    cells: dict[int, list] = {}
    for snapshot_id, day, key, kb in session.execute(select(
            KplerArrival.snapshot_id, KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb)):
        cells.setdefault(snapshot_id, []).append((day, key, round(kb, 6)))
    cargoes = dict(session.execute(select(KplerCargo.batch_id, func.count()).group_by(KplerCargo.batch_id)).all())
    return {
        "observations": sorted((o.series_code, o.obs_date, o.source_code, o.value, names.get(o.batch_id),
                                *when(o.created_at, o.updated_at)) for o in session.scalars(select(Observation))),
        "revisions": sorted((r.series_code, r.obs_date, r.source_code, r.value, names.get(r.batch_id),
                             r.replaced_by.split(":")[0], *when(r.recorded_at, r.replaced_at))
                            for r in session.scalars(select(ObservationRevision))),
        "vintages": sorted((v.series_code, v.obs_date, v.source_code, v.vintage, v.value, v.confirmed_at,
                            names.get(v.batch_id), *when(v.created_at))
                           for v in session.scalars(select(ObservationVintage))),
        "snapshots": sorted((s.zone, s.split, s.unit, s.as_of, s.downloaded, s.first_date, s.last_date,
                             s.derived_from is not None, names.get(s.batch_id), tuple(sorted(cells.get(s.id, []))),
                             *when(s.created_at)) for s in session.scalars(select(KplerArrivalSnapshot))),
        "trade_lists": sorted((t.zone, t.as_of, t.downloaded, t.first_date, t.last_date, t.cargoes, t.dropped,
                               names.get(t.batch_id), cargoes.get(t.batch_id, 0), *when(t.created_at))
                              for t in session.scalars(select(KplerTradeList))),
        "batches": sorted((b.filename, b.status, b.source_code, b.vintage, b.reverted_by,
                           *when(b.reverted_at, (b.undo or {}).get("written_at")))
                          for b in session.scalars(select(ImportBatch).where(ImportBatch.status != "previewed"))),
    }


def keep_database(settings, tmp_path) -> None:
    """「昨晚的備份」：把現在的庫文件抄一份。"""
    backup._snapshot_sqlite(settings.data_dir / "test.db", tmp_path / "last-night.db")


def put_back(settings, source) -> None:
    """數據庫壞了、換回另一份：關掉連接，庫文件整個換掉，重新連上。"""
    db._engine.dispose()
    target = settings.data_dir / "test.db"
    for suffix in ("-wal", "-shm"):
        target.with_name(target.name + suffix).unlink(missing_ok=True)
    shutil.copyfile(source, target)
    db.init_engine(settings)


# ------------------------------ 記下來 ------------------------------

def test_series_import_is_recorded_once_and_filed_after_the_commit(session, settings):
    content = csv("Date,BRENT_M1,我的列", "2026-09-01,70,60", "2026-09-02,71,61")
    preview = preview_file(session, settings, content, "prices 9月.csv", "reuters_xls", actor="amy")
    session.commit()
    assert rows(session) == [] and files(settings) == []                      # 只預覽：什麼都不記
    column = next(c for c in preview["sheets"][0]["columns"] if c["label"] == "我的列")
    commit_batch(session, preview["batch_id"], mapping={column["key"]: "WTI_M1"}, learn=False, actor="amy")
    row, = rows(session)                                                      # 和入庫在同一個事務裡
    assert files(settings) == [] and row.filed is False                       # 還沒提交：沒有文件
    session.commit()
    entry, = files(settings)
    batch = session.get(ImportBatch, preview["batch_id"])
    assert entry == row.payload and rows(session)[0].filed is True
    assert len(entry["id"]) == 32 and int(entry["id"], 16) and entry["id"] == row.entry_id
    assert (entry["op"], entry["kind"], entry["actor"]) == ("import", "series", "amy")
    assert entry["source_code"] == "reuters_xls"
    assert entry["at"] == batch.undo["written_at"] + "Z" and len(entry["at"]) == 27      # UTC，到微秒
    assert row.at == datetime.fromisoformat(batch.undo["written_at"])
    raw = settings.raw_dir / entry["file"]["path"]
    assert raw.read_bytes() == content and not os.path.isabs(entry["file"]["path"])
    assert entry["file"] == {"sha256": batch.sha256, "name": "prices 9月.csv", "path": entry["file"]["path"],
                             "size": len(content)}
    assert entry["options"] == {"mapping": {column["key"]: "WTI_M1"}, "learn": False, "replace_manual": [],
                                "accept_hold": False}
    assert entry["mapping"] == batch.mapping and set(entry["mapping"].values()) == {"BRENT_M1", "WTI_M1"}
    assert entry["vintage"] is None and entry["batch_id"] == batch.id and "reconstructed" not in entry
    assert "prices 9月.csv" in entry["summary"] and "4 個數據點" in entry["summary"]
    assert "2026-09-01 至 2026-09-02" in entry["summary"]
    name, = [p.name for p in ledger.directory(settings).iterdir()]            # 沒有留下臨時文件
    stamp = entry["at"][:19].replace("-", "").replace(":", "") + entry["at"][20:26]      # 20261224T031522123456
    assert name == f"{stamp}Z-{entry['id']}.json" and not backup.SECRET_LIKE.search(name)
    assert session.scalar(select(func.count()).select_from(SeriesAlias).where(SeriesAlias.origin == "learned")) == 0


def test_arrival_table_trade_list_revert_and_purge_are_recorded(session, settings):
    cargoes = fleet()
    table = load(session, settings, status_table(cargoes), name_of("trade status"))
    trades = load(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx")
    session.commit()
    assert [(e["kind"], "reconstructed" in e) for e in files(settings)] == [("arrivals", False), ("trades", False)]
    revert_batch(session, trades, "amy", dry_run=True)                         # 只看會改多少：不記
    revert_batch(session, trades, "amy")
    other = load(session, settings, two_days("BRENT_M1", 70), "mine.csv", "excel_other")
    counts = purge.purge_source(session, "excel_other", "amy")
    session.commit()
    entries = files(settings)
    assert [(e["op"], e.get("kind")) for e in entries] == [
        ("import", "arrivals"), ("import", "trades"), ("revert", None), ("import", "series"), ("purge", None)]
    assert [r.batch_id for r in rows(session)] == [table, trades, trades, other, None]
    arrival, listed, reverted, _, purged = entries
    assert "Kpler 到港表（China，按船貨狀態拆分，千桶），下載日 2026-12-14" in arrival["summary"]   # 不寫代碼
    assert "逐筆清單 · China" in listed["summary"] and listed["file"]["name"] == "export.xlsx"
    assert arrival["source_code"] == listed["source_code"] == "kpler_xls" and arrival["vintage"] is None
    assert reverted["target"] == listed["id"] and reverted["actor"] == "amy" and "export.xlsx" in reverted["summary"]
    assert reverted["at"] == session.get(ImportBatch, trades).reverted_at.isoformat(timespec="microseconds") + "Z"
    assert (purged["source_code"], purged["counts"], counts["deleted"]) == ("excel_other", counts, 2)
    audit = session.scalars(select(AuditLog).where(AuditLog.action == "purge")).one()
    assert purged["at"] == audit.ts.isoformat(timespec="microseconds") + "Z"
    assert sorted(e["at"] for e in entries) == [e["at"] for e in entries]      # 文件名的順序就是先後


def test_admin_page_import_and_revert_are_recorded(admin, session, settings):
    """後台頁面走的接口：預覽不記；入庫、撤銷各記一條，回應回來時文件已經寫好。"""
    preview = admin.post("/api/imports/preview", files={"file": ("page.csv", two_days("BRENT_M1", 70))},
                         data={"source_code": "reuters_xls"}).json()
    assert files(settings) == []
    done = admin.post(f"/api/imports/{preview['batch_id']}/commit", json={"learn": False})
    assert done.status_code == 200 and [e["file"]["name"] for e in files(settings)] == ["page.csv"]
    assert admin.post(f"/api/imports/{preview['batch_id']}/revert?dry_run=true").status_code == 200
    assert admin.post(f"/api/imports/{preview['batch_id']}/revert").status_code == 200
    imported, reverted = files(settings)
    assert (reverted["op"], reverted["target"], imported["options"]["learn"]) == ("revert", imported["id"], False)
    assert [r.filed for r in rows(session)] == [True, True]


def test_rolled_back_work_leaves_no_entry(session, settings):
    preview = preview_file(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    session.commit()
    commit_batch(session, preview["batch_id"])
    session.rollback()                                                         # 入庫了但整個事務回滾
    assert rows(session) == [] and session.get(ImportBatch, preview["batch_id"]).status == "previewed"
    session.add(AuditLog(actor="t", action="x", entity="y", entity_id="z"))
    session.commit()                                                           # 之後別的提交不會把它寫成文件
    assert files(settings) == [] and not ledger.directory(settings).exists()


def test_savepoints_file_only_after_the_outer_commit(session, settings, cfg):
    """收件夾任務的寫法：每個文件包在保存點裡，一個文件提交一次。保存點放掉不算提交，回滾掉的不留。"""
    session.add(AuditLog(actor="t", action="x", entity="y", entity_id="z"))
    session.flush()
    with session.begin_nested():
        load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    assert len(rows(session)) == 1 and files(settings) == []
    session.commit()
    assert [e["file"]["name"] for e in files(settings)] == ["a.csv"]
    session.add(AuditLog(actor="t", action="x", entity="y", entity_id="z"))
    session.flush()
    with pytest.raises(RuntimeError), session.begin_nested():
        load(session, settings, two_days("BRENT_M1", 72, 3), "b.csv", "reuters_xls")
        raise RuntimeError
    session.commit()
    assert [e["file"]["name"] for e in files(settings)] == ["a.csv"] and len(rows(session)) == 1

    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    for name, day in (("c.csv", 5), ("d.csv", 7)):       # 表頭「日期」：路透導出腳本的寫法，收件夾按內容認得出
        (inbox / name).write_bytes(two_days("BRENT_M1", 73, day).replace(b"Date", "日期".encode()))
        os.utime(inbox / name, (time.time() - 120,) * 2)
    done = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert done["status"] == "ok", done
    entries = files(settings)
    assert [(e["file"]["name"], e["actor"]) for e in entries[1:]] == [("c.csv", "scheduler"), ("d.csv", "scheduler")]
    assert all(r.filed for r in rows(session))


def test_a_missed_file_is_written_by_the_next_sync(session, settings, monkeypatch):
    """提交了、文件沒寫成（進程中途沒了、盤滿）：入庫照樣算數，表裡那一行記着還沒寫，下次同步補上。"""
    with monkeypatch.context() as broken:
        broken.setattr(ledger, "_write", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        batch = load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
        session.commit()                                                       # 不報錯：數據已經提交了
    assert session.get(ImportBatch, batch).status == "committed"
    assert [r.filed for r in rows(session)] == [False] and files(settings) == []
    names = []
    with monkeypatch.context() as watched:                                     # 臨時文件的名字是備份會跳過的那一種
        replace = os.replace
        watched.setattr(ledger.os, "replace", lambda src, dst: (names.append(os.path.basename(src)), replace(src, dst)))
        assert ledger.sync(settings) == 1 and ledger.sync(settings) == 0
    assert len(names) == 1 and names[0].startswith(".upload-") and names[0].endswith(".tmp")
    entry, = files(settings)
    assert entry == rows(session)[0].payload and rows(session)[0].filed is True
    path, = ledger.directory(settings).iterdir()                               # 文件寫了、表裡還沒標上：補標，文件不動
    before = path.stat().st_mtime_ns
    session.execute(update(ImportLedger).values(filed=False))
    session.commit()
    assert ledger.sync(settings) == 1 and path.stat().st_mtime_ns == before


# ------------------------------ 照台賬重做 ------------------------------

@sqlite_only
def test_replay_after_putting_back_last_nights_database_gives_the_same_data(session, settings, tmp_path):
    """昨晚的庫放回去之後重做：數據點（值、入庫時間、期號）、到港快照、逐筆清單、批次狀態都和出事之前一樣。
    「當時」定在 2026-12-15：沒給報告期的按期序列記成那一天、Kpler 周度表裡第 51 周算還沒結束——重做時也一樣。"""
    cargoes = fleet()
    write_observations(session, [Obs("BRENT_M1", date(2026, 9, 20), 99.0, "後台手動錄入")], "manual", actor="amy")
    load(session, settings, csv("Date,WTI_M1", *(f"2026-09-{d},{d + 50}" for d in range(10, 14))), "base.csv",
         "reuters_xls", minute=-1)
    load(session, settings, csv("Date,BRENT_M1", "2026-09-01,70", "2026-09-02,71", "2026-09-03,72"), "a.csv",
         "reuters_xls", minute=0)
    session.commit()
    keep_database(settings, tmp_path)

    preview_file(session, settings, two_days("BRENT_M1", 99, 9), "looked-at.csv", "reuters_xls")
    session.commit()                                                           # 只預覽過的批次：重做時批次號會錯開
    wrong = load(session, settings, csv("Date,BRENT_M1", "2026-09-02,710", "2026-09-04,730"), "b.csv",
                 "reuters_xls", minute=1)
    load(session, settings, csv("Date,CRUDE_PROD_SAUDI", "2026-09-01,9950", "2026-10-01,9980"), "saudi.csv",
         "reuters_xls", minute=2)                                              # 按期保存，沒給報告期
    load(session, settings, INVENTORIES, INVENTORIES_NAME, minute=3)           # 文件名裡沒有下載日期：看當時是哪一周
    load(session, settings, QUALITY, QUALITY_NAME, minute=4)
    tonnes = load(session, settings, QUALITY_KT, QUALITY_KT_NAME, minute=5)    # 千噸版：靠同一天的千桶版核對
    load(session, settings, status_table(cargoes), name_of("trade status"), minute=6)
    load(session, settings, export(quarter(cargoes, 2026, 4)), "export-q4.xlsx", minute=7)
    load(session, settings, export(quarter(cargoes, 2027, 1)), "export-q1.xlsx", minute=8)
    with clock.at(THEN + timedelta(minutes=9)):
        revert_batch(session, wrong, "amy")
    load(session, settings, two_days("WTI_M1", 65), "mine.csv", "excel_other", minute=10)
    with clock.at(THEN + timedelta(minutes=11)):
        purge.purge_source(session, "excel_other")
    with clock.at(THEN + timedelta(minutes=12)):
        revert_batch(session, tonnes, "amy")
    # 和後台手動錄入的不一樣、當時選了「改用文件裡的」
    load(session, settings, two_days("BRENT_M1", 70, 20), "manual.csv", "reuters_xls", minute=13,
         replace_manual=["BRENT_M1"])
    # 要先核對的問題（量級差了一千倍）當時確認過
    scaled = csv("Date,WTI_M1", *(f"2026-09-{d},{d + 50}000" for d in range(10, 14)))
    assert preview_file(session, settings, scaled, "looked-at-2.csv", "reuters_xls")["hold"]
    load(session, settings, scaled, "scaled.csv", "reuters_xls", minute=14, accept_hold=True)
    # 數據源是人指定的，和按文件內容認出來的不一樣
    chosen = csv("日期,BRENT_M1", "2026-09-25,80", "2026-09-26,81")
    assert preview_file(session, settings, chosen, "looked-at-3.csv", "auto")["source_code"] != "excel_other"
    load(session, settings, chosen, "chosen.csv", "excel_other", minute=15)
    session.commit()
    before = state(session)
    assert ("BRENT_M1", date(2026, 9, 20), "reuters_xls", 70.0, "manual.csv") in {o[:5] for o in before["observations"]}
    assert "manual" not in {o[2] for o in before["observations"]}             # 手填的那個點換成了文件裡的
    assert ("WTI_M1", date(2026, 9, 10), "reuters_xls", 60000.0) in {o[:4] for o in before["observations"]}
    assert ("BRENT_M1", date(2026, 9, 25), "excel_other", 80.0) in {o[:4] for o in before["observations"]}
    assert {v[3] for v in before["vintages"]} == {THEN.date()}                 # 期號是當時那一天
    weeks = sorted(o[1] for o in before["observations"] if o[0] == "KPLER_INV_WORLD")
    assert weeks == [date(2026, 11, 23), date(2026, 11, 30), date(2026, 12, 7)]          # 第 51 周當時還沒結束
    assert sum(s[7] for s in before["snapshots"]) >= 4 and len(before["trade_lists"]) == 2      # 有由清單算出來的
    assert {s[2] for s in before["snapshots"] if not s[7]} == {"kb"}           # 千噸版撤銷了
    assert ("b.csv", "reverted") in {b[:2] for b in before["batches"]}
    assert len(files(settings)) == 17
    session.close()

    put_back(settings, tmp_path / "last-night.db")
    check = db.get_session()
    assert len(rows(check)) == 2 and state(check) != before                    # 回到昨晚：之後做的都不在
    check.close()
    listed = ledger.replay(settings, dry_run=True)
    assert len(listed["pending"]) == 15 and listed["applied"] == [] and listed["older"] == []
    result = ledger.replay(settings)
    assert len(result["applied"]) == 15 and result["failed"] == [] and result["older"] == []
    check = db.get_session()
    assert state(check) == before
    assert [r.entry_id for r in rows(check)] == [e["id"] for e in files(settings)]       # 按原來的編號記
    assert [r.at for r in rows(check)] == [THEN + timedelta(minutes=n) for n in range(-1, 16)]
    assert all(r.filed for r in rows(check)) and len(files(settings)) == 17    # 不另寫文件
    # 只預覽過的不重做；數據源是人指定的那一份重做時多預覽了一次（先按內容認，認出來的不對才照當時的）
    assert check.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.status == "previewed")) == 1
    check.close()

    again = ledger.replay(settings)                                            # 再做一次：什麼都不發生
    assert again == {"pending": [], "applied": [], "failed": [], "older": []}
    check = db.get_session()
    assert state(check) == before and len(rows(check)) == 17 and len(files(settings)) == 17
    check.close()


@sqlite_only
def test_replay_gives_back_the_real_commit_times_and_only_the_aliases_learned_then(session, settings, tmp_path):
    """不固定時間、照平時那樣導入：重做之後數據點的入庫時間、撤銷時間還是當時的，不是重做的那一刻。
    當時讓平台記住的列名對應照樣記住，當時沒讓記的不記。"""
    keep_database(settings, tmp_path)
    content = csv("Date,價格甲,價格乙", "2026-09-01,70,60", "2026-09-02,71,61")
    for name, target, learn in (("learn.csv", "價格甲", True), ("keep.csv", "價格乙", False)):
        preview = preview_file(session, settings, content + name.encode(), name, "reuters_xls")
        column = next(c for c in preview["sheets"][0]["columns"] if c["label"] == target)
        commit_batch(session, preview["batch_id"], mapping={column["key"]: "BRENT_M1"}, learn=learn)
        session.commit()
    undone = session.scalar(select(ImportBatch.id).where(ImportBatch.filename == "keep.csv"))
    revert_batch(session, undone)
    # 當時靠一個別名自動認出來的列（這個別名重做時已經不在了）：照台賬裡記的列對應入庫，也不把它記成新別名
    session.add(SeriesAlias(alias_norm=normalize_alias("價格丙"), alias="價格丙", series_code="WTI_M1",
                            origin="config"))
    load(session, settings, csv("Date,價格丙", "2026-09-01,65", "2026-09-02,66"), "auto.csv", "reuters_xls")
    session.commit()
    before = state(session)
    assert {o[0] for o in before["observations"]} == {"BRENT_M1", "WTI_M1"}
    assert files(settings)[-1]["options"]["mapping"] == {} and "WTI_M1" in files(settings)[-1]["mapping"].values()
    learned = sorted(session.scalars(select(SeriesAlias.alias).where(SeriesAlias.origin == "learned")))
    assert learned == ["價格甲"]
    session.close()
    put_back(settings, tmp_path / "last-night.db")
    last = datetime.fromisoformat(max(f["at"] for f in files(settings)).removesuffix("Z"))
    assert len(ledger.replay(settings)["applied"]) == 4
    check = db.get_session()
    assert state(check) == before                                              # 連入庫時間、撤銷時間都一樣
    assert all(o[-1] <= last for o in state(check)["observations"])            # 是當時的時刻，不是重做的這一刻
    assert check.scalar(select(func.count()).select_from(SeriesAlias).where(SeriesAlias.alias == "價格丙")) == 0
    assert sorted(check.scalars(select(SeriesAlias.alias).where(SeriesAlias.origin == "learned"))) == learned
    check.close()


@sqlite_only
def test_replay_stops_at_a_missing_raw_file_and_can_skip_it(session, settings, tmp_path):
    keep_database(settings, tmp_path)
    load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls", minute=0)
    load(session, settings, two_days("WTI_M1", 65), "b.csv", "reuters_xls", minute=1)
    session.commit()
    before = state(session)
    first = files(settings)[0]
    raw = settings.raw_dir / first["file"]["path"]
    good = raw.read_bytes()
    session.close()
    put_back(settings, tmp_path / "last-night.db")

    raw.write_bytes(good[:-1] + b"9")                                          # 內容壞了
    result = ledger.replay(settings)
    assert result["applied"] == [] and len(result["failed"]) == 1              # 停在這一條，後面的不做
    entry, reason = result["failed"][0]
    assert entry["id"] == first["id"] and "a.csv 已損壞" in reason and f"raw-store/{first['file']['path']}" in reason
    raw.unlink()                                                               # 乾脆不在了
    result = ledger.replay(settings, skip_failed=True)
    assert [e["file"]["name"] for e in result["applied"]] == ["b.csv"]         # 跳過它，後面的照做
    reason = result["failed"][0][1]
    assert "a.csv 不在了" in reason and f"放回 data/raw/{first['file']['path']}" in reason
    assert "那裡沒有（上一次備份之後才導入的文件還沒抄過去）就找到當初導入的那個文件" in reason     # 未必在 raw-store
    check = db.get_session()
    assert {o[0] for o in state(check)["observations"]} == {"WTI_M1"}
    check.close()

    raw.write_bytes(good)                                                      # 文件放回來了
    result = ledger.replay(settings)                                           # 它已經比庫裡最新的一條早：不自動補
    assert result["applied"] == [] and [e["file"]["name"] for e in result["older"]] == ["a.csv"]
    result = ledger.replay(settings, include_older=True)                          # 明說要補才補
    assert [e["file"]["name"] for e in result["applied"]] == ["a.csv"] and result["failed"] == []
    check = db.get_session()
    assert state(check) == before
    check.close()

    (ledger.directory(settings) / "20261216T000000000000Z-broken.json").write_text("{", encoding="utf-8")
    with pytest.raises(ledger.LedgerError, match="broken.json 讀不出來"):
        ledger.replay(settings)


# ------------------------------ 有台賬之前的批次 ------------------------------

def before_the_ledger(session, settings) -> None:
    """模擬有台賬之前的庫：導入、撤銷、清除都做過，台賬的行和文件一條都沒有。"""
    session.commit()
    session.execute(ImportLedger.__table__.delete())
    session.commit()
    shutil.rmtree(ledger.directory(settings), ignore_errors=True)


@sqlite_only
@sqlite_only
def test_replay_leaves_out_columns_whose_series_has_been_retired_since(session, settings, tmp_path, capsys):
    """當時導入的一條序列後來在配置裡停用（或改了名）：重做時那一列不導，其餘照做，後面的台賬接着做。
    原來整個文件被「未知的序列代碼」拒掉，重做就停在它這裡（第八輪審計）。平時導入遇到停用的序列也是略過那一列。"""
    from crudelab.models import Series
    keep_database(settings, tmp_path)
    load(session, settings, csv("Date,BRENT_M1,WTI_M1", "2026-09-01,70,66", "2026-09-02,71,67"), "two.csv",
         "reuters_xls", minute=0)
    load(session, settings, two_days("WTI_M1", 65, 5), "only-the-retired.csv", "reuters_xls", minute=1)
    load(session, settings, two_days("DUBAI_CASH", 72), "after.csv", "reuters_xls", minute=2)
    session.commit()
    session.close()
    put_back(settings, tmp_path / "last-night.db")
    check = db.get_session()
    check.execute(update(Series).where(Series.code == "WTI_M1").values(active=False))
    check.commit()

    result = ledger.replay(settings)
    assert [e["file"]["name"] for e in result["applied"]] == ["two.csv", "only-the-retired.csv", "after.csv"]
    assert result["failed"] == [] and sorted(result["retired"].values()) == [["WTI_M1"], ["WTI_M1"]]
    assert {o[0] for o in state(check)["observations"]} == {"BRENT_M1", "DUBAI_CASH"}
    assert ledger.pending(check, ledger.directory(settings)) == ([], [])     # 三條都算做過了，下次不再試
    check.close()


def test_batches_from_before_the_ledger_are_backfilled_once_and_can_be_replayed(session, settings, cfg, templates):
    load(session, settings, csv("Date,BRENT_M1", "2026-09-01,70", "2026-09-02,71"), "a.csv", "reuters_xls")
    wrong = load(session, settings, csv("Date,BRENT_M1", "2026-09-02,710", "2026-09-04,730"), "b.csv", "reuters_xls")
    load(session, settings, QUALITY, QUALITY_NAME)
    revert_batch(session, wrong, "amy")
    load(session, settings, two_days("WTI_M1", 65), "mine.csv", "excel_other")
    purge.purge_source(session, "excel_other", "amy")
    preview = preview_file(session, settings, csv("Date,CRUDE_PROD_SAUDI", "2026-09-01,9950", "2026-10-01,9980"),
                           "saudi.csv", "reuters_xls", vintage=date(2026, 11, 12))
    commit_batch(session, preview["batch_id"])
    before_the_ledger(session, settings)
    before = state(session, times=False)

    assert sync_to_db(session, cfg)["ledger_backfilled"] == 7                  # 啟動同步配置時自動補記
    session.commit()
    entries = files(settings)
    assert [(e["op"], e.get("file", {}).get("name")) for e in entries] == [
        ("import", "a.csv"), ("import", "b.csv"), ("import", QUALITY_NAME), ("revert", None),
        ("import", "mine.csv"), ("purge", None), ("import", "saudi.csv")]
    assert all(e["reconstructed"] is True and "補記" in e["note"] and e["summary"].startswith("（補記）")
               for e in entries)
    batches = {b.filename: b for b in session.scalars(select(ImportBatch))}
    first, second, arrival, reverted, _, purged, dated = entries
    assert first["at"] == batches["a.csv"].undo["written_at"] + "Z"            # 時刻取自批次
    assert arrival["at"] == batches[QUALITY_NAME].created_at.isoformat(timespec="microseconds") + "Z"
    assert reverted["at"] == batches["b.csv"].reverted_at.isoformat(timespec="microseconds") + "Z"
    assert (reverted["target"], reverted["actor"]) == (second["id"], "amy")
    assert (purged["source_code"], purged["actor"]) == ("excel_other", "amy")
    assert first["options"] == {"mapping": {}, "learn": False, "replace_manual": [], "accept_hold": True}
    assert first["mapping"] == batches["a.csv"].mapping and dated["vintage"] == "2026-11-12"
    assert (arrival["kind"], first["file"]["sha256"]) == ("arrivals", batches["a.csv"].sha256)
    assert sync_to_db(session, cfg)["ledger_backfilled"] == 0 and len(rows(session)) == 7      # 補過的不再補

    # 恢復了一份有台賬之前的備份、再補一次：編號和原來的一樣，和已有的文件對得上，沒有要重做的
    session.execute(ImportLedger.__table__.delete())
    session.commit()
    assert ledger.backfill(session) == 7
    session.commit()
    assert [r.entry_id for r in rows(session)] == [e["id"] for e in entries] and len(files(settings)) == 7
    assert ledger.pending(session, ledger.directory(settings)) == ([], [])
    session.close()

    put_back(settings, templates["base"][0] / "test.db")                       # 空庫（表結構最新、配置同步過）
    result = ledger.replay(settings)
    assert len(result["applied"]) == 7 and result["failed"] == []
    check = db.get_session()
    assert state(check, times=False) == before
    assert [(v.vintage, v.value) for v in check.scalars(select(ObservationVintage).order_by(
        ObservationVintage.obs_date))] == [(date(2026, 11, 12), 9950.0), (date(2026, 11, 12), 9980.0)]
    assert sync_to_db(check, cfg)["ledger_backfilled"] == 0                    # 重做出來的批次已經有台賬
    check.close()


def test_reverting_a_batch_that_was_never_backfilled_records_both(session, settings):
    batch = load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    before_the_ledger(session, settings)
    revert_batch(session, batch, "amy")
    session.commit()
    imported, reverted = files(settings)
    assert (imported["op"], reverted["op"], reverted["target"]) == ("import", "revert", imported["id"])
    assert imported["reconstructed"] and reverted["reconstructed"]


# ------------------------------ 備份、恢復、命令行 ------------------------------

def test_backup_carries_the_ledger_and_restore_keeps_newer_entries(session, settings, cfg):
    load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    session.commit()
    with_file = backup.create(settings, cfg, "manual", now=datetime(2026, 12, 1).astimezone())
    first, = sorted(p.name for p in ledger.directory(settings).iterdir())
    path = backup.directory(settings, cfg) / with_file["name"]
    import tarfile
    with tarfile.open(path, "r:gz") as tar:
        assert f"data/ledger/{first}" in tar.getnames()
    load(session, settings, two_days("WTI_M1", 65), "b.csv", "reuters_xls")
    session.commit()
    before = state(session)
    session.close()

    backup.restore(settings, cfg, path)
    names = sorted(p.name for p in ledger.directory(settings).iterdir())
    assert len(names) == 2 and names[0] == first                              # 備份之後記的那一條還在
    check = db.get_session()
    assert len(rows(check)) == 1
    later, older = ledger.pending(check, ledger.directory(settings))
    assert [e["file"]["name"] for e in later] == ["b.csv"] and older == []
    if os.name != "nt":                                                        # 放回來的台賬文件還是只有本人能讀
        assert {stat.S_IMODE(p.stat().st_mode) for p in ledger.directory(settings).iterdir()} == {0o600}
    check.close()
    folder = ledger.directory(settings)                                        # 有人把台賬文件複製了一份：還是只做一次
    shutil.copyfile(folder / names[1], folder / names[1].replace(".json", " - Copy.json"))
    result = ledger.replay(settings)
    assert len(result["applied"]) == 1 and result["failed"] == []
    check = db.get_session()
    assert state(check) == before
    check.close()


def test_command_line_restore_says_how_many_entries_to_replay(tmp_path, capsys):
    from crudelab.cli import main
    from crudelab.settings import get_settings

    def run(*argv) -> tuple[int, str, str]:
        code = main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err
    for name, day in (("a.csv", 1), ("b.csv", 3), ("c.csv", 5)):
        (tmp_path / name).write_bytes(two_days("BRENT_M1", 70 + day, day))
    folder = ledger.directory(get_settings())
    assert run("init")[0] == 0
    assert run("import", str(tmp_path / "a.csv"), "--source", "reuters_xls", "--dry-run")[0] == 0
    assert not folder.exists()                                                 # --dry-run 不記
    assert run("import", str(tmp_path / "a.csv"), "--source", "reuters_xls")[0] == 0
    code, out, _ = run("backup")
    name = out.split("：", 1)[1].split("（", 1)[0].strip().rsplit("/", 1)[-1]
    assert run("import", str(tmp_path / "b.csv"), "--source", "reuters_xls")[0] == 0
    assert run("import", str(tmp_path / "c.csv"), "--source", "excel_other")[0] == 0
    assert run("purge-source", "excel_other", "--yes")[0] == 0
    assert len(list(folder.iterdir())) == 4
    code, out, _ = run("replay")
    assert code == 0 and "沒有要重做的" in out

    db._engine = None
    code, out, _ = run("restore", name, "--yes", "--force")
    assert code == 0 and "導入台賬裡有 3 條文件入庫、撤銷、清除比恢復出來的數據庫新" in out
    assert "\n  crudelab replay\n" in out and "比庫裡最新的記錄還早" not in out.split("crudelab replay\n")[0]
    code, out, _ = run("replay", "--dry-run")
    listed = re.findall(r"^  \d{4}-\d\d-\d\d \d\d:\d\d:\d\d  (入庫|清除)  ", out, re.M)      # 一條一行，不看是哪一年
    assert code == 0 and listed == ["入庫", "入庫", "清除"] and "b.csv" in out and "清除數據源 excel_other" in out
    raw = next(p for p in get_settings().raw_dir.rglob("*_c.csv"))
    hidden = raw.with_name("moved-away")
    raw.rename(hidden)
    code, out, err = run("replay")                                             # 停在缺原文件的那一條
    assert code == 1 and "已重做" in out and "b.csv" in out and "重做了 1 條，1 條沒做成，後面還有 1 條沒有做" in out
    assert "c.csv 不在了" in err and "raw-store" in err and "--skip-failed" in err
    hidden.rename(raw)
    code, out, _ = run("replay")
    assert code == 0 and "重做了 2 條" in out
    with db.session_scope() as s:
        assert [o.value for o in s.scalars(select(Observation).order_by(Observation.obs_date))] == [71, 72, 73, 74]
        assert s.scalar(select(func.count()).select_from(ImportLedger)) == 4
    code, out, _ = run("replay")
    assert code == 0 and "沒有要重做的" in out
    assert json.loads(sorted(folder.iterdir())[0].read_text(encoding="utf-8"))["file"]["name"] == "a.csv"


# ------------------------------ 先後：只看記下的時刻 ------------------------------

def test_same_instant_or_a_clock_set_back_still_gives_an_order(session, settings):
    """兩次入庫讀到同一刻、時鐘被調回去：記下的時刻照樣一條比一條晚（後一條取前一條之後一微秒），
    文件的順序就是入庫的順序，寫入時刻（撤銷靠它）也各不相同。"""
    with clock.at(THEN):
        first = load(session, settings, two_days("BRENT_M1", 70), "first.csv", "reuters_xls")
        second = load(session, settings, two_days("BRENT_M1", 700), "second.csv", "reuters_xls")
    with clock.at(THEN - timedelta(hours=1)):                                  # 時鐘調回去了一小時
        revert_batch(session, second, "amy")
        purge.purge_source(session, "excel_other")
    session.commit()
    moments = [r.at for r in rows(session)]
    assert moments == [THEN + timedelta(microseconds=n) for n in range(4)]
    assert [e.get("file", {}).get("name") or e["op"] for e in files(settings)] == [
        "first.csv", "second.csv", "revert", "purge"]
    written = [session.get(ImportBatch, b).undo["written_at"] for b in (first, second)]
    assert written == [m.isoformat() for m in moments[:2]]
    assert session.get(ImportBatch, second).reverted_at == moments[2]
    assert [o.value for o in session.scalars(select(Observation).order_by(Observation.obs_date))] == [70, 71]


# ------------------------------ 恢復備份是為了丟掉某些操作 ------------------------------

@sqlite_only
def test_an_import_dropped_by_restoring_is_not_brought_back_later(session, settings, tmp_path):
    """導錯了文件，恢復到之前的備份把它丟掉（不重做），接着導了對的。以後數據庫真的壞了、恢復再重做：
    只補備份之後做的；那個導錯的文件比庫裡最新的記錄早，不補，只列出來，--discard-older 把它歸檔。"""
    load(session, settings, two_days("BRENT_M1", 70), "good.csv", "reuters_xls", minute=0)
    session.commit()
    keep_database(settings, tmp_path)
    load(session, settings, two_days("BRENT_M1", 7000), "wrong.csv", "reuters_xls", minute=1)
    session.commit()
    session.close()
    put_back(settings, tmp_path / "last-night.db")                             # 有意退回去：不重做
    check = db.get_session()
    later, older = ledger.pending(check, ledger.directory(settings))
    assert [e["file"]["name"] for e in later] == ["wrong.csv"] and older == []          # 這時它還算「備份之後做的」
    load(check, settings, two_days("BRENT_M1", 72), "right.csv", "reuters_xls", minute=2)
    check.commit()
    later, older = ledger.pending(check, ledger.directory(settings))
    assert later == [] and [e["file"]["name"] for e in older] == ["wrong.csv"]          # 庫裡有更新的了：不再補
    backup._snapshot_sqlite(settings.data_dir / "test.db", tmp_path / "tonight.db")
    load(check, settings, two_days("WTI_M1", 65), "more.csv", "reuters_xls", minute=3)
    check.commit()
    before = state(check)
    check.close()

    put_back(settings, tmp_path / "tonight.db")                                # 這回是真的壞了
    listed = ledger.replay(settings, dry_run=True)
    assert [e["file"]["name"] for e in listed["pending"]] == ["more.csv"]
    assert [e["file"]["name"] for e in listed["older"]] == ["wrong.csv"]
    result = ledger.replay(settings)
    assert [e["file"]["name"] for e in result["applied"]] == ["more.csv"] and result["failed"] == []
    assert [e["file"]["name"] for e in result["older"]] == ["wrong.csv"]
    check = db.get_session()
    assert state(check) == before                                              # 對的數還在，沒有被導錯的文件蓋掉
    assert [o.value for o in check.scalars(select(Observation).where(Observation.series_code == "BRENT_M1")
                                           .order_by(Observation.obs_date))] == [72, 73]
    check.close()

    folder = ledger.directory(settings)
    name, = [p.name for p in folder.glob("*.json") if "wrong.csv" in p.read_text(encoding="utf-8")]
    moved, later = ledger.discard_older(settings, dry_run=True)
    assert [e["file"]["name"] for e in moved] == ["wrong.csv"] and later == [] and (folder / name).exists()
    moved, later = ledger.discard_older(settings)                              # 歸檔：文件移走，留着不刪
    assert [e["file"]["name"] for e in moved] == ["wrong.csv"] and later == []
    assert not (folder / name).exists() and (folder / ledger.DISCARDED / name).exists()
    assert ledger.replay(settings) == {"pending": [], "applied": [], "failed": [], "older": []}
    shutil.copyfile(folder / ledger.DISCARDED / name, folder / name)           # 恢復備份又把它放了回來：還是不算
    assert len(files(settings)) == 3
    put_back(settings, tmp_path / "last-night.db")                             # 退回到最早那一份：歸檔了的也不補
    moved, later = ledger.discard_older(settings)                              # 歸檔只動比庫裡最新的早的：這時不動
    assert moved == [] and [e["file"]["name"] for e in later] == ["right.csv", "more.csv"]
    assert len(files(settings)) == 3
    assert [e["file"]["name"] for e in ledger.replay(settings)["applied"]] == ["right.csv", "more.csv"]
    check = db.get_session()
    assert state(check) == before
    check.close()


@sqlite_only
def test_a_mistaken_purge_undone_by_restoring_is_not_done_again(session, settings, tmp_path):
    """清錯了數據源，恢復備份救回來。之後數據庫壞了、恢復再重做：那次清除不會被再做一遍。"""
    load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls", minute=0)
    session.commit()
    keep_database(settings, tmp_path)
    with clock.at(THEN + timedelta(minutes=1)):
        purge.purge_source(session, "reuters_xls")                             # 清錯了
    session.commit()
    session.close()
    put_back(settings, tmp_path / "last-night.db")                             # 恢復備份救回來，不重做
    check = db.get_session()
    load(check, settings, two_days("BRENT_M1", 72, 3), "b.csv", "reuters_xls", minute=2)
    check.commit()
    backup._snapshot_sqlite(settings.data_dir / "test.db", tmp_path / "tonight.db")
    load(check, settings, two_days("BRENT_M1", 74, 5), "d.csv", "reuters_xls", minute=3)
    check.commit()
    before = state(check)
    check.close()
    put_back(settings, tmp_path / "tonight.db")
    result = ledger.replay(settings)
    assert [e["file"]["name"] for e in result["applied"]] == ["d.csv"]
    assert [(e["op"], e["source_code"]) for e in result["older"]] == [("purge", "reuters_xls")]
    check = db.get_session()
    assert state(check) == before and len(before["observations"]) == 6        # 三個文件的數都在
    check.close()


@sqlite_only
def test_older_entries_are_applied_only_when_asked(session, settings, tmp_path):
    """恢復之後沒重做就先導了新文件：備份之後的那些已經比庫裡最新的記錄早，重做不自動補（會蓋掉新導的數）；
    --include-older 才按當時的先後一起補。平時（恢復完馬上重做）不受影響，見上面幾個測試。"""
    keep_database(settings, tmp_path)
    load(session, settings, two_days("BRENT_M1", 70), "monday.csv", "reuters_xls", minute=0)
    load(session, settings, two_days("WTI_M1", 65), "tuesday.csv", "reuters_xls", minute=1)
    session.commit()
    session.close()
    put_back(settings, tmp_path / "last-night.db")
    check = db.get_session()
    load(check, settings, two_days("BRENT_M1", 72), "today.csv", "reuters_xls", minute=2)       # 改正了周一的數
    check.commit()
    check.close()
    result = ledger.replay(settings)
    assert result["pending"] == [] and [e["file"]["name"] for e in result["older"]] == ["monday.csv", "tuesday.csv"]
    check = db.get_session()
    assert [o.value for o in check.scalars(select(Observation).order_by(Observation.obs_date))] == [72, 73]
    check.close()
    listed = ledger.replay(settings, dry_run=True, include_older=True)
    assert [e["file"]["name"] for e in listed["pending"]] == ["monday.csv", "tuesday.csv"] and listed["older"] == []
    result = ledger.replay(settings, include_older=True)
    assert [e["file"]["name"] for e in result["applied"]] == ["monday.csv", "tuesday.csv"] and result["failed"] == []
    check = db.get_session()
    assert {o.series_code for o in check.scalars(select(Observation))} == {"BRENT_M1", "WTI_M1"}
    assert [r.at for r in rows(check)] == [THEN + timedelta(minutes=n) for n in (2, 0, 1)]     # 按當時的時刻記
    assert ledger.pending(check, ledger.directory(settings)) == ([], [])
    check.close()


def test_command_line_after_a_restore_meant_to_drop_an_import(tmp_path, capsys):
    """命令行走一遍：恢復之後說清兩種台賬（備份之後做的 / 比庫裡最新的還早的），replay 只補前一種，
    --discard-older 歸檔後一種；收件夾裡已經重做過的文件移到 done/。"""
    from crudelab.cli import main
    from crudelab.config import load_config
    from crudelab.settings import get_settings

    def run(*argv) -> tuple[int, str, str]:
        code = main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err
    for name, value, day in (("good.csv", 70, 1), ("wrong.csv", 7000, 1), ("right.csv", 72, 1), ("more.csv", 80, 5)):
        (tmp_path / name).write_bytes(two_days("BRENT_M1", value, day))
    settings = get_settings()
    cfg = load_config(settings.config_dir)
    assert run("init")[0] == 0
    assert run("import", str(tmp_path / "good.csv"), "--source", "reuters_xls")[0] == 0
    first = backup.create(settings, cfg, "manual", now=datetime(2026, 12, 1).astimezone())["name"]
    assert run("import", str(tmp_path / "wrong.csv"), "--source", "reuters_xls")[0] == 0
    db._engine = None
    code, out, _ = run("restore", first, "--yes", "--force")                   # 有意退回去，丟掉 wrong.csv
    assert code == 0 and "導入台賬裡有 1 條文件入庫、撤銷、清除比恢復出來的數據庫新" in out
    assert "這次恢復就是為了丟掉這些操作" in out and "不要運行 crudelab replay" in out
    assert "crudelab replay --discard-older" in out and "還早，沒有補" not in out
    code, out, _ = run("replay", "--discard-older")                            # 太早運行歸檔：什麼都不動，更不會補
    assert code == 0 and "沒有要歸檔的" in out and "另有 1 條比庫裡最新的記錄晚" in out and "wrong.csv" in out
    with db.session_scope() as s:
        assert [o.value for o in s.scalars(select(Observation).order_by(Observation.obs_date))] == [70, 71]
    assert len(list(ledger.directory(settings).glob("*.json"))) == 2
    assert run("import", str(tmp_path / "right.csv"), "--source", "reuters_xls")[0] == 0
    second = backup.create(settings, cfg, "manual", now=datetime(2026, 12, 2).astimezone())["name"]
    assert run("import", str(tmp_path / "more.csv"), "--source", "reuters_xls")[0] == 0

    db._engine = None
    code, out, _ = run("restore", second, "--yes", "--force")                  # 這回是數據庫壞了
    assert code == 0 and "導入台賬裡有 1 條文件入庫、撤銷、清除比恢復出來的數據庫新" in out
    assert "另有 1 條比庫裡最新的記錄還早，沒有補：多半是之前恢復備份時有意丟掉的操作" in out
    early = out.split("還早，沒有補")[1]
    assert re.search(r"^  \d{4}-\d\d-\d\d \d\d:\d\d:\d\d  入庫  wrong\.csv：", early, re.M) and "more.csv" not in early
    assert "crudelab replay --discard-older" in early and "crudelab replay --include-older" in early
    code, out, _ = run("replay", "--dry-run")
    todo, early = out.split("另有 1 條比庫裡最新的記錄還早，沒有補")
    assert code == 0 and "要照台賬重做的有 1 條" in todo and "more.csv" in todo and "wrong.csv" not in todo
    assert "入庫  wrong.csv" in early and "--discard-older" in early and "--include-older" in early
    inbox = settings.data_dir / "inbox"                                        # 備份時還在收件夾裡的，恢復時放了回來
    inbox.mkdir(exist_ok=True)
    shutil.copyfile(tmp_path / "more.csv", inbox / "more.csv")
    shutil.copyfile(tmp_path / "wrong.csv", inbox / "other.csv")
    code, out, _ = run("replay")
    assert code == 0 and "已重做" in out and "重做了 1 條" in out and "另有 1 條比庫裡最新的記錄還早，沒有補" in out
    assert not (inbox / "more.csv").exists() and len(list((inbox / "done").glob("*_more.csv"))) == 1
    assert (inbox / "other.csv").exists()                                      # 沒重做的不動
    with db.session_scope() as s:
        assert [o.value for o in s.scalars(select(Observation).order_by(Observation.obs_date))] == [72, 73, 80, 81]
    code, out, _ = run("replay", "--discard-older", "--dry-run")
    assert code == 0 and "會移到 data/ledger/discarded/" in out and "wrong.csv" in out
    code, out, _ = run("replay", "--discard-older")
    assert code == 0 and "已移到" in out and "wrong.csv" in out
    folder = ledger.directory(settings)
    assert len(list(folder.glob("*.json"))) == 3 and len(list((folder / ledger.DISCARDED).glob("*.json"))) == 1
    code, out, _ = run("replay")
    assert code == 0 and "沒有要重做的" in out and "還早" not in out
    with pytest.raises(SystemExit):                                            # 兩個只能選一個
        main(["replay", "--discard-older", "--include-older"])
    capsys.readouterr()


# ------------------------------ 表和文件對不上的時候 ------------------------------

def test_sync_rewrites_lost_damaged_and_edited_files_from_the_table(session, settings, cfg):
    """表裡記着寫過了，文件卻不在了（文件夾丟了）、壞了、被改過：init、備份之前、重做之前都照表裡的內容重寫。
    同一條被人複製了一份也不礙事。"""
    load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    load(session, settings, two_days("WTI_M1", 65), "b.csv", "reuters_xls")
    session.commit()
    folder = ledger.directory(settings)
    whole = {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()}
    first, second = sorted(whole)

    def intact() -> bool:
        return {p.name: p.read_text(encoding="utf-8") for p in folder.glob("*.json")} == whole
    shutil.rmtree(folder)                                                      # 整個文件夾丟了
    assert ledger.sync(settings) == 2 and intact() and ledger.sync(settings) == 0
    (folder / first).write_text(whole[first][:40], encoding="utf-8")           # 一個文件只剩半截
    backup.create(settings, cfg, "manual", now=datetime(2026, 12, 1).astimezone())       # 備份之前
    assert intact()
    (folder / second).write_text(whole[second].replace("b.csv", "c.csv"), encoding="utf-8")      # 被人改過
    (folder / first).unlink()
    shutil.copyfile(folder / second, folder / second.replace(".json", " - Copy.json"))            # 還複製了一份
    assert ledger.replay(settings) == {"pending": [], "applied": [], "failed": [], "older": []}
    (folder / second.replace(".json", " - Copy.json")).unlink()
    assert intact()                                                            # 重做之前
    session.execute(update(ImportLedger).values(filed=False))
    session.commit()
    shutil.rmtree(folder)
    assert backup.create(settings, cfg, "manual", now=datetime(2026, 12, 2).astimezone()) and intact()
    session.execute(update(ImportLedger).values(filed=False))                  # 提交了、文件沒寫成：重做之前也補
    session.commit()
    shutil.rmtree(folder)
    ledger.replay(settings, dry_run=True)
    assert intact() and all(r.filed for r in rows(session))


def test_crudelab_init_writes_missed_files_and_retries_when_another_process_got_there_first(monkeypatch, capsys):
    from sqlalchemy.exc import IntegrityError

    from crudelab import master
    from crudelab.cli import main
    from crudelab.settings import get_settings
    settings = get_settings()
    assert main(["init"]) == 0
    with db.session_scope() as s:
        load(s, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    with db.session_scope() as s:
        s.execute(update(ImportLedger).values(filed=False))
    shutil.rmtree(ledger.directory(settings))
    real, calls = master.sync_to_db, []

    def racing(session, cfg):
        """另一個進程搶先補記了同一批台賬：這邊第一次撞上唯一鍵。"""
        calls.append(1)
        if len(calls) == 1:
            raise IntegrityError("INSERT INTO import_ledger", {}, Exception("UNIQUE constraint failed"))
        return real(session, cfg)
    monkeypatch.setattr(master, "sync_to_db", racing)
    monkeypatch.setattr("time.sleep", lambda _: None)
    assert main(["init"]) == 0 and len(calls) == 2
    assert [e["file"]["name"] for e in files(settings)] == ["a.csv"]           # init 補寫了沒寫成的文件
    capsys.readouterr()


def test_backup_without_a_database_still_fails_and_creates_nothing(capsys):
    """還沒初始化過（或數據目錄指錯了）就備份：照舊報錯，不會順手建出一個空庫再把它當成一份好備份。"""
    from crudelab.cli import main
    from crudelab.settings import get_settings
    settings = get_settings()
    assert main(["backup"]) == 1
    assert "還沒有初始化過" in capsys.readouterr().err
    assert not list(settings.data_dir.rglob("*.db")) and not list(settings.data_dir.rglob("*.tar.gz"))


# ------------------------------ 補記：已有文件的、撤銷時間變了的 ------------------------------

def test_backfill_takes_over_existing_files_instead_of_writing_second_ones(session, settings):
    """表被刪過又建回來（表結構降級再升級）：平時記的台賬文件還在。補記時認出同一次操作的文件，按它的編號記，
    不另寫一份——不然原來的文件成了「庫裡沒有的」，重做會把每個文件再導一遍。"""
    load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    again = load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")      # 同一個文件導了兩次
    table = load(session, settings, QUALITY, QUALITY_NAME)                     # 到港表：批次上沒記寫入時刻
    revert_batch(session, again, "amy")
    load(session, settings, two_days("WTI_M1", 65), "mine.csv", "excel_other")
    purge.purge_source(session, "excel_other", "amy")
    session.commit()
    entries = files(settings)
    assert len(entries) == 6 and not any("reconstructed" in e for e in entries)
    session.execute(ImportLedger.__table__.delete())                           # 表沒了，文件還在
    session.commit()
    assert ledger.backfill(session) == 6
    session.commit()
    assert files(settings) == entries                                          # 沒有多寫文件
    assert [(r.entry_id, r.payload, r.filed) for r in rows(session)] == [(e["id"], e, True) for e in entries]
    assert [r.batch_id for r in rows(session)][:3] == [again - 1, again, table]
    assert ledger.pending(session, ledger.directory(settings)) == ([], [])


def test_backfilled_revert_keeps_its_id_and_an_already_reverted_batch_does_not_stop_replay(session, settings):
    """補記的撤銷，編號只看它撤的是哪一條：撤銷時間變了（遷移 0038 把舊模板的批次標成撤銷，時間是遷移那一刻；
    恢復更早的備份會再跑一次）再補，還是同一個編號。庫裡那一批已經是撤銷了的，重做到撤銷它的台賬時只記上，不停下。"""
    batch = load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    revert_batch(session, batch, "amy")
    before_the_ledger(session, settings)
    assert ledger.backfill(session) == 2
    session.commit()
    imported, reverted = files(settings)
    before_the_ledger(session, settings)                                       # 表和文件都沒了，撤銷時間也變了
    session.get(ImportBatch, batch).reverted_at += timedelta(hours=3)
    session.commit()
    assert ledger.backfill(session) == 2
    session.commit()
    assert [r.entry_id for r in rows(session)] == [imported["id"], reverted["id"]]
    assert [e["id"] for e in files(settings)] == [imported["id"], reverted["id"]]
    reverted = files(settings)[1]
    assert ledger.pending(session, ledger.directory(settings)) == ([], [])

    other = {**reverted, "id": "0" * 32, "at": "2099-01-01T00:00:00.000000Z"}  # 另一個編號的台賬撤的是同一批
    (ledger.directory(settings) / ledger._file_name(other)).write_text(json.dumps(other), encoding="utf-8")
    session.close()
    result = ledger.replay(settings)
    assert [e["id"] for e in result["applied"]] == ["0" * 32] and result["failed"] == []
    assert session.get(ImportBatch, batch).status == "reverted"


def test_backfill_works_out_replace_manual_and_names_old_arrival_tables_properly(session, settings):
    write_observations(session, [Obs("BRENT_M1", date(2026, 9, 1), 99.0, "後台手動錄入")], "manual", actor="amy")
    load(session, settings, two_days("BRENT_M1", 70), "m.csv", "reuters_xls", replace_manual=["BRENT_M1"])
    table = session.get(ImportBatch, load(session, settings, QUALITY, QUALITY_NAME))
    table.stats = {**table.stats, "arrivals": {k: v for k, v in table.stats["arrivals"].items() if k != "unit"}}
    before_the_ledger(session, settings)                                       # 很早的到港表批次沒記單位
    assert ledger.backfill(session) == 2
    session.commit()
    series, arrival = files(settings)
    assert series["options"] == {"mapping": {}, "learn": False, "replace_manual": ["BRENT_M1"], "accept_hold": True}
    assert "Kpler 到港表（China，按品質拆分，千桶）" in arrival["summary"] and "None" not in arrival["summary"]


def test_restoring_a_backup_from_before_the_ledger_backfills_it(session, settings, cfg):
    """恢復一份有台賬之前做的備份：裡面的批次當場補記（編號和當初補記的一樣），所以分得出哪些是備份之後做的。"""
    load(session, settings, two_days("BRENT_M1", 70), "a.csv", "reuters_xls")
    before_the_ledger(session, settings)
    made = backup.create(settings, cfg, "manual", now=datetime(2026, 12, 1).astimezone())
    assert sync_to_db(session, cfg)["ledger_backfilled"] == 1                  # 更新之後第一次啟動
    load(session, settings, two_days("WTI_M1", 65), "b.csv", "reuters_xls")
    session.commit()
    session.close()
    backup.restore(settings, cfg, backup.directory(settings, cfg) / made["name"])
    check = db.get_session()
    assert [r.entry_id for r in rows(check)] == [files(settings)[0]["id"]]
    later, older = ledger.pending(check, ledger.directory(settings))
    assert [e["file"]["name"] for e in later] == ["b.csv"] and older == []
    check.close()
