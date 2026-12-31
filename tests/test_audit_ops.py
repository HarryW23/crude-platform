"""審計修復的回歸測試（運維這一塊）：定時任務、日誌脫敏、來源檢查與權限、備份恢復、通知與看門狗、
命令行、調度心跳、配置校驗、幾個接口的小加固。"""
import io
import logging
import os
import shutil
import tempfile
import threading
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from crudelab import auth, backup, credentials, db, jobs, notifications, scheduler, watchdog
from crudelab.api import deps
from crudelab.api.app import create_app
from crudelab.cli import main
from crudelab.config import ConfigError, load_config
from crudelab.ingest import Obs, write_observations
from crudelab.models import (
    BacktestRun,
    ImportBatch,
    JobRun,
    LLMCall,
    Observation,
    Report,
    SchedulerHeartbeat,
    Series,
    utcnow,
)
from crudelab.schema import JobDef
from crudelab.settings import PROJECT_ROOT

PG_ONLY = pytest.mark.skipif(not os.environ.get("CRUDELAB_TEST_PG"), reason="只在 PostgreSQL 上：pg_restore 的行為")
SQLITE_ONLY = pytest.mark.skipif(bool(os.environ.get("CRUDELAB_TEST_PG")), reason="只在 SQLite 上：數據庫是一個文件")
EVIL = {"Origin": "https://evil.example"}
PASSWORD = "correct horse battery"


def count(session, model) -> int:
    session.expire_all()
    return session.scalar(select(func.count()).select_from(model))


def run_cli(capsys, *argv) -> tuple[int, str, str]:
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def drop_engine() -> None:
    assert db._engine is not None
    db._engine.dispose()
    db._engine = db._factory = None


# ------------------------------ 定時任務：帶解讀的報告、收件夾 ------------------------------

def _llm(monkeypatch, post) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k-fake-12345678")
    monkeypatch.setenv("CRUDELAB_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("CRUDELAB_LLM_MODEL", "m")
    monkeypatch.setattr(httpx, "post", post)


def _narrative_job(cfg, settings) -> dict:
    job = JobDef(code="J", name_zh="t", action="report", kind="daily", at="08:00", narrative=True)
    run_id = jobs.claim("J", utcnow(), "manual")
    return jobs.execute(cfg, settings, job, run_id)


def test_report_job_with_narrative_does_not_lock_itself(loaded, settings, cfg, monkeypatch):
    """報告沒提交就調大模型：用量記錄是另一個連接寫的，SQLite 上兩邊互相等到超時，報告也跟着回滾。"""
    def post(url, json=None, **kw):
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices": [{"message": {"content": "市場平穩。"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2}})
    _llm(monkeypatch, post)
    started = time.monotonic()
    result = _narrative_job(cfg, settings)
    assert result["status"] == "ok" and "含大模型解讀" in result["message"], result
    assert time.monotonic() - started < 4                           # 沒有等鎖（等鎖要 5 秒）
    loaded.expire_all()
    report = loaded.scalars(select(Report)).one()
    assert report.narrative == "市場平穩。" and report.narrative_meta
    assert count(loaded, LLMCall) == 1


def test_report_survives_a_failed_narrative(loaded, settings, cfg, monkeypatch):
    def post(url, json=None, **kw):
        raise httpx.ConnectError("network down")
    _llm(monkeypatch, post)
    result = _narrative_job(cfg, settings)
    assert result["status"] == "ok" and "解讀失敗" in result["message"], result
    loaded.expire_all()
    report = loaded.scalars(select(Report)).one()                   # 報告本身留住了，只是沒有解讀
    assert report.narrative is None and report.markdown


def test_inbox_commits_each_file_before_moving_it(session, settings, cfg, monkeypatch):
    """文件進了 done/ 就不會再導入，所以數據必須先提交；一個文件出了意料之外的錯，不能連累已經導入的。"""
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    # 路透導出腳本那種寫法（表頭「日期」加序列代碼）：按內容認得出數據源，收件夾才收
    (inbox / "a_good.csv").write_text("日期,BRENT_M1\n2026-09-01,70\n2026-09-02,71\n", encoding="utf-8")
    (inbox / "b_boom.csv").write_text("Date,LCOc1\n2026-09-01,70\n2026-09-02,71\n", encoding="utf-8")
    old = time.time() - 120
    for p in inbox.iterdir():
        os.utime(p, (old, old))
    real = jobs.preview_file

    def flaky(session, settings, data, name, *args, **kwargs):
        if name.startswith("b_"):
            raise RuntimeError("parser bug")
        return real(session, settings, data, name, *args, **kwargs)
    monkeypatch.setattr(jobs, "preview_file", flaky)
    before = count(session, Observation)
    session.rollback()

    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "failed" and "導入 1 個文件" in result["message"] and "1 個文件失敗" in result["message"]
    assert [p.name.split("_", 1)[1] for p in (inbox / "done").iterdir()] == ["a_good.csv"]
    assert [p.name.split("_", 1)[1] for p in (inbox / "failed").iterdir()] == ["b_boom.csv"]
    assert count(session, Observation) > before                     # done/ 裡的文件，數據真的在庫裡
    assert session.scalar(select(func.count()).select_from(ImportBatch)
                          .where(ImportBatch.status == "committed")) == 1
    detail = session.scalars(select(JobRun).where(JobRun.id == result["id"])).one().detail
    errors = [f["error"] for f in detail["files"] if "error" in f]
    assert errors == ["未預期的錯誤（RuntimeError），詳情見服務器日誌"]      # 原文不給頁面


# ------------------------------ 日誌脫敏 ------------------------------

KEY = "eiaSECRETkey1234567890"


def test_child_logger_records_are_redacted_whenever_the_handler_was_added(monkeypatch, caplog):
    """crudelab.jobs 這類子日誌器的記錄不經過根日誌器的過濾器，後加的 handler 上也沒有過濾器：
    記錄一建立就遮，才和這些都無關。"""
    monkeypatch.setenv("EIA_API_KEY", KEY)
    credentials.install_log_redaction()
    factory = logging.getLogRecordFactory()
    credentials.install_log_redaction()
    assert logging.getLogRecordFactory() is factory                 # 裝兩次不會套兩層
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)                         # 安裝之後才加的 handler，沒有任何過濾器
    for name in ("crudelab.jobs", "sqlalchemy.engine"):
        logger = logging.getLogger(name)
        logger.addHandler(handler)
        try:
            with caplog.at_level(logging.ERROR, logger=name):
                logger.error("GET https://api.eia.gov/v2/x?api_key=%s failed", KEY)
                try:
                    raise RuntimeError(f"boom token {KEY}")
                except RuntimeError:
                    logger.exception("job failed %s", KEY)
        finally:
            logger.removeHandler(handler)
    text = stream.getvalue()
    assert KEY not in text and "***" in text and "boom" in text and "Traceback" in text
    assert KEY not in caplog.text
    for record in caplog.records:
        assert KEY not in record.getMessage() and KEY not in (record.exc_text or "") and record.exc_info is None
    logging.getLogger("crudelab.jobs").error("參數和格式對不上 %s %s", "只有一個")      # 不能讓打日誌的地方報錯


def test_redaction_copes_with_odd_database_urls(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:" + "p%40ssw0rd-long" + "@h/db")
    text = credentials.redact("connect failed for user u, password p@ssw0rd-long / p%40ssw0rd-long")
    assert "ssw0rd" not in text                                     # 轉義前後兩種寫法都遮
    broken = "postgresql://u:" + "pw12345678" + "@[bad/db"
    monkeypatch.setenv("DATABASE_URL", broken)
    assert "pw12345678" not in credentials.redact("cannot parse " + broken)   # 不報錯


# ------------------------------ 來源檢查與權限 ------------------------------

def test_cross_site_writes_are_rejected_without_login_too(loaded, sites):
    """沒開登錄時，瀏覽器裡打開的別的網頁也不能向本機的站點發寫請求（撤銷導入、執行任務……）。"""
    admin, front = sites["admin"], sites["front"]
    batch = loaded.scalar(select(ImportBatch.id).where(ImportBatch.status == "committed"))
    before = count(loaded, Observation)
    loaded.rollback()
    for path in (f"/api/imports/{batch}/revert", "/api/llm/reset", "/api/schedule/CHECK_FRESHNESS/run",
                 "/api/admin/reload-config"):
        response = admin.post(path, headers={**EVIL, "Content-Type": "text/plain"}, content=b"")
        assert response.status_code == 403 and "來源" in response.json()["detail"], path
    assert front.post("/api/scenarios", json={"code": "X1", "name_zh": "x"}, headers=EVIL).status_code == 403
    assert count(loaded, Observation) == before
    assert admin.get("/api/series", headers=EVIL).status_code == 200                    # 只攔寫請求
    assert admin.post("/api/admin/reload-config").status_code == 200                    # 腳本、命令行不帶 Origin
    assert admin.post("/api/admin/reload-config", headers={"Origin": "http://testserver"}).status_code == 200


def test_viewer_can_change_own_password(settings, session):
    auth.create_user(session, "alice", PASSWORD, "admin", actor="setup")       # 開登錄至少要有一個管理員
    auth.create_user(session, "carol", PASSWORD, "viewer", actor="setup")
    session.commit()
    on = replace(settings, auth_enabled=True)
    client = TestClient(create_app(on, "front"))
    assert client.post("/api/auth/login", json={"username": "carol", "password": PASSWORD}).status_code == 200
    body = {"current_password": PASSWORD, "new_password": "another long password"}
    assert client.post("/api/auth/password", json=body).status_code == 200
    assert client.post("/api/scenarios", json={"code": "C", "name_zh": "x"}).status_code == 403     # 別的照舊只讀
    assert TestClient(create_app(on, "front")).post("/api/auth/password", json=body).status_code == 401


# ------------------------------ 備份與恢復 ------------------------------

@SQLITE_ONLY
def test_restore_over_a_corrupt_database_needs_force_and_works(loaded, settings, cfg):
    made = backup.create(settings, cfg, "manual")
    path = backup.directory(settings, cfg) / made["name"]
    before = count(loaded, Observation)
    loaded.close()
    drop_engine()
    live = backup._sqlite_path(settings)
    for suffix in ("-wal", "-shm"):
        Path(str(live) + suffix).unlink(missing_ok=True)
    live.write_bytes(b"garbage, not a database" * 500)
    with pytest.raises(backup.BackupError, match="--force"):        # 說得出原因，不是一屏 sqlite3 的堆棧
        backup.restore(settings, cfg, path)
    result = backup.restore(settings, cfg, path, force=True)
    assert result["safety_backup"] is None                          # 壞庫備份不了，--force 跳過
    check = db.get_session()
    assert count(check, Observation) == before
    check.close()


@SQLITE_ONLY
def test_sqlite_errors_become_backup_errors(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"garbage, not a database" * 500)
    with pytest.raises(backup.BackupError):
        backup._snapshot_sqlite(bad, tmp_path / "copy.db")
    with pytest.raises(backup.BackupError):
        backup._sqlite_facts(bad)


@SQLITE_ONLY
def test_restore_on_a_new_machine_without_data_dir(loaded, settings, cfg, tmp_path):
    made = backup.create(settings, cfg, "manual")
    usb = tmp_path / "usb"
    usb.mkdir()
    copy = usb / made["name"]
    shutil.copy(backup.directory(settings, cfg) / made["name"], copy)
    before = count(loaded, Observation)
    loaded.close()
    drop_engine()
    fresh = tmp_path / "newmachine" / "data"
    new = replace(settings, data_dir=fresh, database_url=f"sqlite:///{fresh / 'crudelab.db'}")
    with pytest.raises(backup.BackupError, match="連同 raw-store 文件夾一起搬"):     # 只拷了 .tar.gz：說清楚少了什麼
        backup.restore(new, cfg, copy)
    assert not (fresh / "crudelab.db").exists()
    shutil.copytree(backup.directory(settings, cfg) / backup.RAW_STORE, usb / backup.RAW_STORE)
    result = backup.restore(new, cfg, copy)
    assert result["safety_backup"] is None and (fresh / "crudelab.db").exists()
    assert result["raw_missing"] == 0 and any(p.is_file() for p in (fresh / "raw").rglob("*"))
    check = db.get_session()
    assert count(check, Observation) == before
    check.close()


def test_restore_backs_up_the_live_database_before_upgrading_it(loaded, settings, cfg, monkeypatch):
    """恢復前那份備份必須是現有庫的原樣：不能在備份之前就被順手升級了表結構。"""
    from alembic import command
    from sqlalchemy import create_engine
    made = backup.create(settings, cfg, "manual")
    path = backup.directory(settings, cfg) / made["name"]
    loaded.close()
    drop_engine()
    engine = create_engine(settings.database_url)
    with engine.begin() as connection:                              # 模擬「舊庫 + 新程序」：把現有庫降一個版本
        old = db.alembic_config()
        old.attributes["connection"] = connection
        command.downgrade(old, "-1")
    older = db.schema_revision(engine)
    engine.dispose()
    assert older != db.head_revision()
    monkeypatch.setattr(db, "_engine", None)                        # 命令行剛啟動：還沒連過數據庫
    monkeypatch.setattr(db, "_factory", None)
    monkeypatch.setenv("DATABASE_URL", settings.database_url)       # 沒給 settings 的地方也只會連到這個庫

    result = backup.restore(settings, cfg, path)
    safety = backup.read_manifest(backup.directory(settings, cfg) / result["safety_backup"])
    assert safety["revision"] == older
    assert db.schema_revision(db._engine) == db.head_revision()     # 恢復完照常升級到最新
    db._engine.dispose()


def test_live_facts_counts_only_tables_that_exist(loaded, settings):
    """PostgreSQL 的備份要數各表行數：表結構還沒升級的舊庫沒有新版本才加的表，不能因此備份不了。"""
    loaded.close()
    with db._engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE login_failure")
    revision, counts = backup._live_facts()
    assert revision == db.head_revision() and "login_failure" not in counts and counts["observation"] > 0


@PG_ONLY
@pytest.mark.empty_db
def test_pg_restore_of_older_backup_leaves_no_newer_tables(settings, cfg):
    """舊表結構的備份恢復到新庫上：pg_restore --clean 只刪備份裡有的表，之後才加的表留在那裡，
    升級表結構時就撞上「表已存在」。恢復前先把現有的表清掉。"""
    from alembic import command
    from sqlalchemy import create_engine, inspect
    engine = create_engine(settings.database_url)
    with engine.begin() as connection:                              # 一個停在舊版本的庫（0020 才加 login_failure 表）
        old = db.alembic_config()
        old.attributes["connection"] = connection
        command.upgrade(old, "0019")
    engine.dispose()
    db.init_engine(settings, upgrade=False, require_current=False)
    made = backup.create(settings, cfg, "manual")
    assert made["revision"] == "0019"
    db.init_engine(settings)                                        # 程序升級了：庫裡多出新版本的表
    assert "login_failure" in inspect(db._engine).get_table_names()
    db._engine.dispose()

    backup.restore(settings, cfg, backup.directory(settings, cfg) / made["name"])
    assert db.schema_revision(db._engine) == db.head_revision()
    assert "login_failure" in inspect(db._engine).get_table_names()
    db._engine.dispose()


def test_verify_works_when_the_backup_folder_is_read_only(loaded, settings, cfg, monkeypatch):
    """備份在只讀的介質上（NAS 快照、寫保護的 U 盤）：旁邊建不了臨時目錄，不能因此把好的備份報成已損壞。"""
    made = backup.create(settings, cfg, "manual")
    path = backup.directory(settings, cfg) / made["name"]
    real = tempfile.TemporaryDirectory

    def read_only_media(*args, dir=None, **kwargs):
        if dir is not None and Path(dir) == path.parent:
            raise PermissionError(30, "Read-only file system")
        return real(*args, dir=dir, **kwargs)
    monkeypatch.setattr(backup.tempfile, "TemporaryDirectory", read_only_media)
    assert backup.verify(path)["ok"] is True


def test_prune_neither_counts_nor_deletes_unreadable_backups(loaded, settings, cfg):
    """讀不出來的備份不佔保留名額（否則幾份壞的會把好的擠出去刪掉），也不自動刪（留給人判斷）。"""
    made = backup.create(settings, cfg, "manual")
    folder = backup.directory(settings, cfg)
    good = (folder / made["name"]).read_bytes()
    base = datetime(2026, 12, 4, 18, tzinfo=UTC)
    total = cfg.backup.keep_daily + 3
    names = [f"crudelab-{base - timedelta(days=i):%Y%m%d-%H%M%S}-scheduled.tar.gz" for i in range(total)]
    for i, name in enumerate(names):
        (folder / name).write_bytes(b"corrupt" if i < 3 else good)              # 最新的三份是壞的
    removed = backup.prune(settings, cfg)
    assert not set(removed) & set(names[:3 + cfg.backup.keep_daily])            # 壞的沒刪；最近 14 份好的都留着
    left = {p.name for p in folder.iterdir()}
    assert set(names[:3 + cfg.backup.keep_daily]) <= left


# ------------------------------ 通知與看門狗 ------------------------------

def test_undelivered_failure_notice_is_sent_again(session, settings, cfg, monkeypatch):
    """第一條失敗通知沒送到任何渠道（當時網絡不通）：等於沒人知道，下一次失敗要再發，不能按「提醒過了」壓住。"""
    monkeypatch.setenv("NOTIFY_WECOM_WEBHOOK", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=canary-11aa22bb33")
    monkeypatch.setenv("EIA_API_KEY", "some-eia-key-123456")
    state = {"up": False}
    attempts: list[bool] = []

    def post(url, json=None, timeout=None):
        attempts.append(state["up"])
        if not state["up"]:
            raise httpx.ConnectError("network down")
        return httpx.Response(200, json={"errcode": 0}, request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)
    from crudelab.connectors.base import ConnectorError

    class Bad:
        code = "eia"

        def fetch(self, *args):
            raise ConnectorError("EIA 回報錯誤 500")
    monkeypatch.setattr(jobs, "get_connector", lambda code: Bad())
    job = replace_job(jobs.find_job(cfg, "PULL_EIA"))
    day = datetime(2026, 11, 10, 23, 30)

    def run(when):
        run_id = jobs.claim(job.code, when, "schedule")
        jobs.execute(cfg, settings, job, run_id)
        return notifications.after_run(cfg, job, run_id)
    assert run(day) == "failure" and attempts == [False]
    state["up"] = True
    assert run(day + timedelta(days=1)) == "failure" and attempts == [False, True]     # 沒送到的那條再發一次
    assert run(day + timedelta(days=2)) is None and len(attempts) == 2                 # 送到了：照常按間隔壓住


def replace_job(job: JobDef) -> JobDef:
    return job.model_copy(update={"retries": 0})        # 不重試：每次執行直接是最終結果


def test_no_channel_configured_still_suppresses(session, settings, cfg, monkeypatch):
    """一個渠道都沒配時通知記錄的 results 是空的：照常按間隔壓住，不是每次失敗都記一條。"""
    from crudelab.connectors.base import ConnectorError

    class Bad:
        code = "eia"

        def fetch(self, *args):
            raise ConnectorError("EIA 回報錯誤 500")
    monkeypatch.setattr(jobs, "get_connector", lambda code: Bad())
    job = replace_job(jobs.find_job(cfg, "PULL_EIA"))
    day = datetime(2026, 11, 10, 23, 30)
    outcomes = []
    for i in range(3):
        run_id = jobs.claim(job.code, day + timedelta(days=i), "schedule")
        jobs.execute(cfg, settings, job, run_id)
        outcomes.append(notifications.after_run(cfg, job, run_id))
    assert outcomes == ["failure", None, None]


@pytest.mark.parametrize("body", ["null", "[]", '"x"', "123"])
def test_watchdog_probe_survives_unexpected_json(monkeypatch, body):
    monkeypatch.setattr(httpx, "get", lambda url, timeout=None: httpx.Response(
        200, content=body, headers={"content-type": "application/json"}, request=httpx.Request("GET", url)))
    result = watchdog.probe("http://127.0.0.1:8949", False)
    assert result.ok is False and "健康檢查回報 200" in result.reason


@pytest.mark.parametrize("value", ["0", "-5", "abc"])
def test_watchdog_loop_must_be_positive(capsys, value):
    with pytest.raises(SystemExit) as exit_info:
        main(["watchdog", "http://127.0.0.1:8949", "--no-notify", "--loop", value])
    assert exit_info.value.code == 2 and "正整數" in capsys.readouterr().err


# ------------------------------ 命令行與設定 ------------------------------

def test_pull_ignores_series_removed_from_config(capsys, monkeypatch):
    """配置裡拿掉的序列（active=False）還在庫裡：取數不能再把它交給接口，否則寫入時整批失敗。"""
    assert run_cli(capsys, "init")[0] == 0

    class Fake:
        code = "eia"

        def fetch(self, series, start, end):
            return [Obs(s.code, date(2026, 11, 27), 100.0) for s in series if (s.external_ids or {}).get("eia")]
    import crudelab.connectors as connectors
    monkeypatch.setattr(connectors, "get_connector", lambda code: Fake())
    with db.session_scope() as session:
        row = session.scalars(select(Series).where(Series.code == "EIA_CRUDE_STOCKS")).one()
        fields = {c.name: getattr(row, c.name) for c in Series.__table__.columns if c.name != "id"}
        session.add(Series(**{**fields, "code": "EIA_OLD_REMOVED", "active": False}))
    code, out, _ = run_cli(capsys, "pull", "eia")
    assert code == 0 and "新增" in out


def test_import_command_explains_bad_input(capsys, tmp_path):
    assert run_cli(capsys, "init")[0] == 0
    code, _, err = run_cli(capsys, "import", str(tmp_path / "nope.xlsx"), "--source", "demo")
    assert code == 1 and "讀不到文件" in err
    sample = tmp_path / "s.xlsx"
    assert run_cli(capsys, "make-sample", str(sample))[0] == 0
    code, _, err = run_cli(capsys, "import", str(sample), "--source", "demo", "--vintage", "2026/11")
    assert code == 1 and "--vintage" in err


@pytest.mark.parametrize("value", ["0", "-3", "abc", "1.5"])
def test_session_hours_must_be_a_positive_integer(capsys, monkeypatch, value):
    monkeypatch.setenv("CRUDELAB_SESSION_HOURS", value)
    code, _, err = run_cli(capsys, "check")
    assert code == 1 and "CRUDELAB_SESSION_HOURS" in err and value in err


def test_local_set_example_names_a_real_setting(capsys):
    from crudelab.settings import LOCAL_SETTINGS
    code, _, err = run_cli(capsys, "local", "set", "CRUDELAB_AUTH")
    assert code == 1
    example = err.split("crudelab local set ")[1].split()[0]
    assert example in LOCAL_SETTINGS


# ------------------------------ 調度心跳 ------------------------------

@pytest.mark.serial
def test_heartbeat_keeps_going_while_a_job_runs(session, settings, cfg, monkeypatch):
    """心跳只在每輪開頭寫一次的話，任務跑過兩分鐘就被當成調度器停了（健康檢查報警、恢復備份不再攔）。"""
    monkeypatch.setattr(scheduler, "HEARTBEAT_SECONDS", 0.05)
    long_ago = utcnow() - timedelta(minutes=10)
    seen = {}

    def slow_job(cfg_, settings_, job, run_id, **kwargs):
        if "beat" not in seen:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with db.session_scope() as s:
                    seen["beat"] = db.require(s, SchedulerHeartbeat, 1).at
                if seen["beat"] > long_ago:
                    break
                time.sleep(0.02)
            seen["restore_sees_service"] = backup._service_running()
        return {"id": run_id, "job": job.code, "status": "ok", "message": "x", "attempt": 1}
    monkeypatch.setattr(jobs, "execute", slow_job)
    scheduler.tick(cfg, settings, now=long_ago)                     # 這一輪是「十分鐘前」開始的，任務到現在還在跑
    assert seen["beat"] > long_ago + timedelta(minutes=9) and seen["restore_sees_service"] is True
    assert not [t for t in threading.enumerate() if t.name == "scheduler-heartbeat"]    # 這一輪結束，線程也停了


# ------------------------------ 接口 ------------------------------

def test_as_of_with_a_utc_offset_means_that_instant(session, sites):
    assert deps.get_as_of(datetime.fromisoformat("2026-11-20T08:00:00+08:00")) == datetime(2026, 11, 20, 0, 0)
    assert deps.get_as_of(datetime(2026, 11, 20, 8, 0)) == datetime(2026, 11, 20, 8, 0)     # 不帶時區的照舊當 UTC
    assert deps.get_as_of(None) is None
    write_observations(session, [Obs("BRENT_M1", date(2026, 11, 19), 70.0)], "manual", now=datetime(2026, 11, 20, 3, 0))
    session.commit()
    admin = sites["admin"]                       # 一條序列的數據只在後台（前台不給原始序列的歷史）

    def points(as_of: str) -> int:
        return len(admin.get("/api/series/BRENT_M1/data", params={"as_of": as_of}).json())
    assert points("2026-11-20T02:00:00Z") == 0 and points("2026-11-20T04:00:00Z") == 1
    assert points("2026-11-20T10:00:00+08:00") == 0                 # 02:00 UTC：那時這個點還沒錄
    assert points("2026-11-20T12:00:00+08:00") == 1


def test_limits_reject_zero_and_negative(sites):
    admin = sites["admin"]
    for path in ("/api/audit", "/api/schedule/runs"):
        for bad in (-1, 0, 100000):
            assert admin.get(path, params={"limit": bad}).status_code == 422, (path, bad)
        assert admin.get(path, params={"limit": 5}).status_code == 200
        assert admin.get(path).status_code == 200


def test_only_one_backtest_at_a_time(sites, session, monkeypatch):
    from crudelab import backtest
    started = []
    monkeypatch.setattr(backtest, "start_in_background", lambda cfg, run_id: started.append(run_id))
    front = sites["front"]
    assert front.post("/api/backtests", json={"mode": "observation"}).status_code == 200
    second = front.post("/api/backtests", json={"mode": "observation"})
    assert second.status_code == 409 and "已經有一個回測在執行" in second.json()["detail"] and len(started) == 1
    row = session.get(BacktestRun, started[0])                      # 進程被關掉留下的「執行中」不擋路
    row.created_at = utcnow() - backtest.STALE_AFTER - timedelta(minutes=1)
    session.commit()
    assert front.post("/api/backtests", json={"mode": "observation"}).status_code == 200


def test_fingerprint_skips_files_that_vanish(tmp_path, settings):
    config = tmp_path / "config"
    shutil.copytree(settings.config_dir, config)
    clean = deps._fingerprint(config)
    os.symlink("user@host.123:456", config / ".#schedule.yaml")     # 編輯器的鎖文件：指向不存在的地方的鏈接
    assert deps._fingerprint(config) == clean


# ------------------------------ 配置校驗 ------------------------------

def _config_copy(tmp_path: Path) -> Path:
    target = tmp_path / "config"
    shutil.copytree(PROJECT_ROOT / "config", target)
    return target


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_two_series_cannot_share_a_ric(tmp_path, cfg):
    by_ric: dict[str, str] = {}
    for s in cfg.series.values():
        if s.lseg:
            by_ric.setdefault(s.lseg.ric, s.code)
    assert len(by_ric) >= 2                                         # 發佈的配置本身沒有衝突（cfg 能載入）
    first, second = sorted(by_ric)[:2]
    config = _config_copy(tmp_path)
    changed = False
    for path in sorted((config / "master" / "series").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        for quoted in (f'ric: "{second}"', f"ric: '{second}'", f"ric: {second}"):
            if quoted in text and not changed:
                path.write_text(text.replace(quoted, f'ric: "{first}"', 1), encoding="utf-8")
                changed = True
    assert changed
    with pytest.raises(ConfigError, match="同時指向"):
        load_config(config)


def test_unknown_provider_is_a_config_error(tmp_path):
    config = _config_copy(tmp_path)
    path = next(p for p in sorted((config / "master" / "series").glob("*.yaml"))
                if "provider: cn_vendor" in p.read_text(encoding="utf-8"))
    _edit(path, "provider: cn_vendor", "provider: cn_vender_typo")
    with pytest.raises(ConfigError, match="provider cn_vender_typo 不認識"):
        load_config(config)


@pytest.mark.parametrize("text", ["- {code: bbl}\n", "hello\n"])
def test_units_file_that_is_not_a_mapping_is_a_config_error(tmp_path, text):
    config = _config_copy(tmp_path)
    (config / "master" / "units.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="units.yaml"):
        load_config(config)
