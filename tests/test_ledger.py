"""導入台賬：每次文件入庫、撤銷、清除各記一條（表裡一行、提交之後一個文件）；數據庫恢復之後照台賬重做，
結果和當時一樣；有台賬之前的批次補記；台賬文件跟着備份走，恢復不刪備份之後記的。

文件都是測試裡編出來的（到港表、逐筆清單借 test_kpler_arrivals / test_kpler_trades 的做法）。
要固定時間的地方用 clock.at 把「當時」定在 2026-12-15，重做發生在真正的今天：兩邊結果一樣，才說明重做用的是當時的時間。
"""
import json
import os
import shutil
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
    assert "Kpler 到港表（China，trade_status，kb），下載日 2026-12-14" in arrival["summary"]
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
    for name, day in (("c.csv", 5), ("d.csv", 7)):
        (inbox / name).write_bytes(two_days("BRENT_M1", 73, day))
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
    assert ledger.sync(settings) == 1 and ledger.sync(settings) == 0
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
    session.commit()
    before = state(session)
    assert {v[3] for v in before["vintages"]} == {THEN.date()}                 # 期號是當時那一天
    weeks = sorted(o[1] for o in before["observations"] if o[0] == "KPLER_INV_WORLD")
    assert weeks == [date(2026, 11, 23), date(2026, 11, 30), date(2026, 12, 7)]          # 第 51 周當時還沒結束
    assert sum(s[7] for s in before["snapshots"]) >= 4 and len(before["trade_lists"]) == 2      # 有由清單算出來的
    assert {s[2] for s in before["snapshots"] if not s[7]} == {"kb"}           # 千噸版撤銷了
    assert ("b.csv", "reverted") in {b[:2] for b in before["batches"]}
    assert len(files(settings)) == 13
    session.close()

    put_back(settings, tmp_path / "last-night.db")
    check = db.get_session()
    assert len(rows(check)) == 1 and state(check) != before                    # 回到昨晚：之後做的都不在
    check.close()
    listed = ledger.replay(settings, dry_run=True)
    assert len(listed["pending"]) == 12 and listed["applied"] == []
    result = ledger.replay(settings)
    assert len(result["applied"]) == 12 and result["failed"] == []
    check = db.get_session()
    assert state(check) == before
    assert [r.entry_id for r in rows(check)] == [e["id"] for e in files(settings)]       # 按原來的編號記
    assert [r.at for r in rows(check)] == [THEN + timedelta(minutes=n) for n in range(13)]
    assert all(r.filed for r in rows(check)) and len(files(settings)) == 13    # 不另寫文件
    assert check.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.status == "previewed")) == 0
    check.close()

    again = ledger.replay(settings)                                            # 再做一次：什麼都不發生
    assert again == {"pending": [], "applied": [], "failed": []}
    check = db.get_session()
    assert state(check) == before and len(rows(check)) == 13 and len(files(settings)) == 13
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
    assert "a.csv 不在了" in result["failed"][0][1] and "放回 data/raw/" in result["failed"][0][1]
    check = db.get_session()
    assert {o[0] for o in state(check)["observations"]} == {"WTI_M1"}
    check.close()

    raw.write_bytes(good)                                                      # 從 raw-store 放回來之後再做
    result = ledger.replay(settings)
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
    assert ledger.pending(session, ledger.directory(settings)) == []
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
    newer, = ledger.pending(check, ledger.directory(settings))
    assert newer["file"]["name"] == "b.csv"
    check.close()
    assert len(ledger.replay(settings)["applied"]) == 1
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
    assert code == 0 and "導入台賬裡有 3 條是這份備份之後做的" in out and "\n  crudelab replay\n" in out
    code, out, _ = run("replay", "--dry-run")
    assert code == 0 and out.count("\n  2026-") == 3 and "b.csv" in out and "清除數據源 excel_other" in out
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
