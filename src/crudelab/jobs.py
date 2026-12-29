"""定時任務的執行：各種動作，以及「認領 → 執行 → 記結果」的流程。什麼時候執行由 scheduler.py 決定。

每次執行都記一條 job_run，結果有四種：
  ok        做完了
  skipped   沒有可做的事（收件夾是空的、數據源還沒配密鑰）。不是錯誤
  failed    出錯了。訊息是脫敏過的一句話；意料之外的異常只記類型，原文進服務器日誌
  running   正在執行。進程被殺掉會留下這個狀態，下次啟動時由 scheduler.recover_stale 改成 failed
"""
from __future__ import annotations

import logging
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import credentials, db
from . import reports as report_service
from .config import Config
from .connectors import ConnectorError, ConnectorNotReady, get_connector
from .imports import AUTO, ImportFlowError, UnrecognizedFile, commit_batch, nothing_importable, preview_file
from .ingest import IngestError, write_observations
from .models import AuditLog, JobRun, Series, utcnow
from .schema import JobDef
from .settings import Settings

ACTOR = "scheduler"
IMPORTABLE = (".xlsx", ".xlsm", ".xls", ".csv", ".pdf", ".html", ".htm")
SETTLE_SECONDS = 30           # 文件最後一次修改後過這麼久才導入，避免讀到還沒複製完的文件
log = logging.getLogger("crudelab.jobs")

Result = tuple[str, str, dict]   # (status, message, detail)


class JobError(Exception):
    """任務出錯，訊息可以直接給人看。"""


# ------------------------------ 三種動作 ------------------------------

def _source(job: JobDef) -> str:
    if job.source is None:                      # JobDef 的校驗保證 pull 一定有 source
        raise JobError(f"任務 {job.code} 沒有設定 source")
    return job.source


def _kind(job: JobDef) -> str:
    if job.kind is None:                        # JobDef 的校驗保證 report 一定有 kind
        raise JobError(f"任務 {job.code} 沒有設定 kind")
    return job.kind


def _pull(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    try:
        connector = get_connector(_source(job))
        observations = connector.fetch(list(session.scalars(select(Series).where(Series.active))), None, None)
    except KeyError:
        raise JobError(f"數據源 {job.source} 沒有對應的取數接口") from None
    except ConnectorNotReady as exc:
        return "skipped", str(exc), {}
    except ConnectorError as exc:
        raise JobError(str(exc)) from None
    from .import_checks import screen
    # 和文件導入同一套規則（data_from、bad_days、0 價）：不然配置裡標了錯價的日子，下次拉取又寫回來
    observations, _ = screen(session, observations, _source(job))
    stats = write_observations(session, observations, _source(job), actor=ACTOR)
    session.add(AuditLog(actor=ACTOR, action="pull", entity="data_source", entity_id=job.source, detail=stats))
    return "ok", f"新增 {stats['inserted']}，更新 {stats['updated']}，未變 {stats['unchanged']}", stats


def inbox_dir(settings: Settings, job: JobDef) -> Path:
    return settings.data_dir / job.folder


def _import_folder(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    """把收件夾裡的文件逐個導入（只收按內容認得出數據源的文件，只入庫能自動識別的列），成功的移到 done/，
    失敗的、認不出數據源的移到 failed/。"""
    folder = inbox_dir(settings, job)
    for sub in (folder, folder / "done", folder / "failed"):
        sub.mkdir(parents=True, exist_ok=True)
    # 按文件名的先後導入，但 Kpler 的逐筆清單（一律叫 export.xlsx、export (1).xlsx……）排到最後：
    # 它要和同一次下載的到港表對得上才收，那張表得先入庫
    ready = [p for p in sorted(folder.iterdir(), key=lambda p: (p.name.lower().startswith("export"), p.name))
             if p.is_file() and p.suffix.lower() in IMPORTABLE and time.time() - p.stat().st_mtime >= SETTLE_SECONDS]
    if not ready:
        return "skipped", "收件夾裡沒有待導入的文件", {}
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")

    def attempt(path: Path) -> dict:
        """導入一個文件。回傳它在任務記錄裡的那一項；被拒收（不是出錯）的帶 refused：別的文件入庫之後也許就收了。"""
        entry: dict = {"file": path.name}
        try:
            with session.begin_nested():
                # 數據源按文件內容認（和後台上傳同一套，見 imports.detect_source）。認不出來的不收：這裡沒有人可以問，
                # 原來一律記到任務設定的數據源（路透）名下。記錯數據源不是小事：同一條序列同一天幾個來源按優先級取一個，
                # 別家的數記到路透名下，會蓋住真正的來源以後的更新（OPEC 月報的產量就這樣被蓋過）
                try:
                    preview = preview_file(session, settings, path.read_bytes(), path.name, AUTO, ACTOR)
                except UnrecognizedFile:
                    raise ImportFlowError(
                        "認不出這個文件來自哪個數據源，沒有自動導入。請到後台「數據導入」頁上傳，在「數據源」裡選："
                        "路透上整理出來的表選「路透（Excel 整理）」，自己整理的表選「其他 Excel 導入」") from None
                if (reason := nothing_importable(preview)) is not None:
                    raise ImportFlowError(reason)
                if preview.get("hold"):                 # 沒人看預覽：疑似單位或篩選條件錯了的不自動收
                    raise ImportFlowError("沒有自動導入，請到後台導入頁上傳、看過預覽再決定："
                                          + "；".join(preview["hold"]))
                result = commit_batch(session, preview["batch_id"], actor=ACTOR)
            entry.update(inserted=result["inserted"], updated=result["updated"],
                         unmapped=result["unmapped_columns"], warnings=preview["warnings"],
                         manual_kept=result["manual_kept"], notes=result.get("notes", []))
            # 先提交再移文件：文件進了 done/ 就不會再被導入，數據必須已經真的寫進庫裡。
            # 否則後面的文件或移動出錯、整個任務回滾時，done/ 裡的文件對應的數據就丟了
            session.commit()
        except ImportFlowError as exc:
            entry.update(error=credentials.redact(exc), refused=True)
        except (IngestError, OSError) as exc:
            entry["error"] = credentials.redact(exc)
        except Exception as exc:      # 意料之外：只丟掉這個文件沒提交的部分，其他文件照常導入；原文進日誌（有脫敏）
            session.rollback()
            log.exception("收件夾任務 %s 導入 %s 時發生未預期的錯誤", job.code, path.name)
            entry["error"] = f"未預期的錯誤（{type(exc).__name__}），詳情見服務器日誌"
        return entry

    def settle(path: Path, entry: dict) -> None:
        """導完的文件移走：入了庫的進 done/，沒入庫的進 failed/。"""
        entry.pop("refused", None)
        target = folder / ("failed" if "error" in entry else "done")
        try:
            shutil.move(str(path), str(target / f"{stamp}_{path.name}"))
        except OSError as exc:        # 文件被人移走、沒有權限：只記在這個文件上，後面的文件照常導入
            if "error" not in entry:  # 數據已經入庫、文件卻還留在收件夾：下一輪會再導一遍。算失敗，要有人去看
                entry["stuck"] = True
            entry.setdefault("error", f"文件沒能移走（{type(exc).__name__}）")
            log.warning("收件夾任務 %s：%s 沒能移到 %s（%s）", job.code, path.name, target.name, type(exc).__name__)

    # 被拒收的先不移走：這一輪別的文件入庫之後再試一次。有的文件要等另一個先入庫才收
    # （逐筆清單等同一次下載的到港表、千噸版的到港表等同一天的千桶版），而文件名不一定排得對
    found = {path: attempt(path) for path in ready}
    for path, entry in found.items():
        if not entry.get("refused"):
            settle(path, entry)
    waiting = [path for path, entry in found.items() if entry.get("refused")]
    # 入了庫、只是沒能移走的（stuck）也算有文件入庫：等它的那些文件照樣該再試一次
    if any("error" not in entry or entry.get("stuck") for entry in found.values()):
        for path in waiting:
            found[path] = attempt(path)
    for path in waiting:
        settle(path, found[path])
    files = [found[path] for path in ready]
    stuck = sum(1 for f in files if f.get("stuck"))
    failed = sum(1 for f in files if "error" in f and not f.get("stuck"))
    done = [f for f in files if "error" not in f or f.get("stuck")]
    message = (f"導入 {len(done)} 個文件，新增 {sum(f['inserted'] for f in done)}，"
               f"更新 {sum(f['updated'] for f in done)}")
    unmapped = sum(f["unmapped"] for f in done)
    if unmapped:
        message += f"；有 {unmapped} 列沒有認出來，沒有導入（到「數據導入」頁手動上傳一次並指定對應，之後就能自動識別）"
    kept = sum(f["manual_kept"] for f in done)
    if kept:                # 自動導入沒有人選：一律保留手動錄入的，但要說出來
        message += (f"；有 {kept} 個數據點和後台手動錄入的不一樣，繼續用手填的"
                    "（要改用文件裡的：到「數據導入」頁把文件再上傳一次，在預覽裡選）")
    notes = [note for f in done for note in f.get("notes", [])]
    if notes:               # 逐筆清單：由它算出來的到港拆分更新了沒有、還缺什麼。幾份清單各說一遍的話只留最後一句
        message += "；" + notes[-1]
    if failed:
        message += f"；{failed} 個文件失敗，已移到 failed/"
    if stuck:
        message += (f"；{stuck} 個文件已經入庫，但沒能從收件夾移到 done/（文件被佔用或沒有權限）："
                    "請手動移走，不然下一輪會再導一遍")
    return ("failed" if failed or stuck else "ok"), message, {"files": files}


def _report(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    try:
        report = report_service.generate(session, cfg, _kind(job), actor=ACTOR)
    except report_service.ReportError as exc:
        raise JobError(str(exc)) from None
    message, detail = f"已生成《{report.title}》", {"report_id": report.id}
    if job.narrative:
        from .llm import LLMError, LLMNotConfigured, get_provider
        from .llm.tasks import write_narrative
        # 報告先提交再調大模型：調用的用量記錄是另開連接寫的，這裡還握著沒提交的寫入的話，
        # SQLite 上兩邊互相等到超時，報告也跟著回滾。先提交還保證解讀失敗時報告本身留得住
        session.commit()
        try:
            provider = get_provider("narrative", cfg.llm)
            result = write_narrative(provider, report.markdown, report_service.KINDS[_kind(job)])
            report.narrative, report.narrative_meta = result.pop("text"), result
            session.commit()
            message += "，含大模型解讀" + ("" if result["guard_passed"] else "（數字核對未通過）")
        except LLMNotConfigured:
            message += "；大模型未配置，沒有寫解讀"
        except LLMError as exc:
            message += f"；解讀失敗：{credentials.redact(exc)}"
    return "ok", message, detail


MAX_LISTED = 8


def _check_freshness(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    """有斷更就記為失敗：這樣斷更自動走失敗通知的流程（首次提醒、持續提醒、恢復）。"""
    from . import freshness
    result = freshness.check(session, cfg)
    if result["checked"] == 0:
        return "skipped", "還沒有任何數據，無從檢查", {}
    problems = [r for r in result["rows"] if r["status"] in ("stale", "never")]
    detail = {"stale": [{k: r[k] for k in ("code", "name_zh", "last", "lag", "max_days", "status")} for r in problems],
              "checked": result["checked"]}
    if not problems:
        return "ok", f"檢查了 {result['checked']} 條序列，都在期限內", detail
    lines = [freshness.summary_line(r) for r in problems[:MAX_LISTED]]
    more = f"\n……另有 {len(problems) - MAX_LISTED} 條" if len(problems) > MAX_LISTED else ""
    return "failed", f"{len(problems)} 條序列超過期限沒有更新：\n" + "\n".join(lines) + more, detail


def _check_parameters(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    """手填的參數有到期沒更新的就記為失敗：和斷更一樣走失敗通知的流程（首次提醒、持續提醒、恢復）。

    只為「填過、現在過期了」的發通知。從來沒填過的不算（和斷更檢查不為從沒導入過的序列報警是同一個道理：
    有些數一時拿不到，天天為它發通知只會讓人把通知關掉），結果裡提一句有幾個，頁面上照樣標「待填」。"""
    from . import parameters
    result = parameters.review_status(session, cfg.parameters, timezone=cfg.schedule.timezone)
    if result["checked"] == 0:
        return "skipped", "沒有設了更新期限的參數", {}
    due = [r for r in result["rows"] if r["status"] == "due"]
    missing = [r for r in result["rows"] if r["status"] == "missing"]
    detail = {"due": [{k: r[k] for k in ("key", "name_zh", "status", "last", "text")} for r in due],
              "missing": [r["key"] for r in missing], "checked": result["checked"]}
    unfilled = f"另有 {len(missing)} 個還沒有填過值（在後台「參數」頁標着「待填」），不在這裡提醒" if missing else ""
    if not due:
        tail = f"；{unfilled}" if unfilled else ""
        return "ok", f"檢查了 {result['checked']} 個手填的參數，填過的都在期限內{tail}", detail
    lines = [f"{r['name_zh']}（{r['key']}）：{r['text']}" + (f"。{r['why']}" if r["why"] else "")
             for r in due[:MAX_LISTED]]
    more = f"\n……另有 {len(due) - MAX_LISTED} 個" if len(due) > MAX_LISTED else ""
    return ("failed", f"{len(due)} 個手填的參數該更新了：\n" + "\n".join(lines) + more
            + (f"\n{unfilled}" if unfilled else ""), detail)


def _backup(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    """做一份定時備份並校驗，再按保留策略清理舊的定時備份。"""
    from . import backup
    try:
        made = backup.create(settings, cfg, "scheduled")
        removed = backup.prune(settings, cfg)
    except backup.BackupError as exc:
        raise JobError(str(exc)) from None
    message = f"已備份並校驗：{made['name']}（{made['size'] / 1e6:.1f} MB）"
    if removed:
        message += f"；按保留策略清理了 {len(removed)} 份舊備份"
    if made.get("raw_damaged"):
        message += (f"。注意：data/raw 裡有 {len(made['raw_damaged'])} 個原始文件已損壞"
                    "（內容和文件名裡的校驗碼對不上），"
                    f"例如 {made['raw_damaged'][0]}；" + backup.damaged_note(made))
    if backup.same_disk(settings, cfg):
        message += "。注意：備份和數據在同一塊磁盤上，防不了硬盤損壞（見 backup.yaml）"
    return "ok", message, {"backup": made["name"], "size": made["size"], "removed": removed}


def _jin10(session: Session, cfg: Config, sync) -> tuple[str, str, dict] | dict:
    """跑一個金十同步。沒設 token、本地額度到了都記為「跳過」（明天自動恢復）；接口出錯記為失敗。"""
    from . import jin10
    from .connectors.mcp import MCPError
    try:
        client = jin10.Jin10(cfg)
    except jin10.Jin10NotReady as exc:
        return "skipped", str(exc), {}
    try:
        return sync(session, cfg, client)
    except jin10.Jin10LimitReached as exc:
        return "skipped", str(exc), {}
    except MCPError as exc:
        raise JobError(str(exc)) from None
    finally:
        client.close()


def _calendar(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    from . import jin10
    stats = _jin10(session, cfg, jin10.sync_calendar)
    if isinstance(stats, tuple):
        return stats
    message = f"日曆 {stats['items']} 項：新增 {stats['new']}，更新 {stats['updated']}，新公佈 {stats['released']}"
    if stats["observations"]:
        message += f"，寫入超預期 {stats['observations']} 個"
    return "ok", message, stats


def _news(session: Session, cfg: Config, settings: Settings, job: JobDef) -> Result:
    from . import jin10
    stats = _jin10(session, cfg, jin10.sync_flash)
    if isinstance(stats, tuple):
        return stats
    if not stats["kept"]:
        return "skipped", f"看了 {stats['seen']} 條快訊，沒有新的原油相關內容", stats
    message = f"看了 {stats['seen']} 條快訊，收錄原油相關的 {stats['kept']} 條"
    if stats.get("alerts"):
        session.commit()                 # 通知另開連接寫記錄：先把這一輪收錄的提交，免得 SQLite 上互相等鎖
        message += "；" + _flash_alerts(cfg, job, stats["alerts"])
    return "ok", message, stats


def _flash_alerts(cfg: Config, job: JobDef, alerts: dict[str, list[list[str]]]) -> str:
    """快訊觸發了提醒規則（例如 IEA 月報發佈）：把這一輪命中的快訊原文發給運維。"""
    from . import notifications
    rules = {a.code: a for a in cfg.jin10.flash_alerts}
    default = [c.code for c in cfg.notifications.channels if c.default]
    sent = []
    for code, rows in alerts.items():
        rule = rules.get(code)
        if rule is None:
            continue
        body = "\n".join(f"{stamp}  {text}" for stamp, text in rows)
        targets = list(rule.notify) if rule.notify is not None else default     # 沒指定就只發默認渠道，和任務通知一樣
        if not targets:                         # notify: [] 的規則不發，也不留一條沒有去處的通知記錄
            continue
        results = notifications.send(cfg, f"{rule.name_zh}：金十快訊 {len(rows)} 條", body, event="news",
                                     job_code=job.code, channels=targets)
        ok = sum(1 for r in results.values() if r == "ok")
        sent.append(f"{rule.name_zh} {len(rows)} 條已通知（{ok}/{len(results)} 個渠道成功）" if results
                    else f"{rule.name_zh} {len(rows)} 條（沒有可用的通知渠道）")
    return "，".join(sent)


ACTIONS = {"pull": _pull, "import_folder": _import_folder, "report": _report, "check_freshness": _check_freshness,
           "check_parameters": _check_parameters, "backup": _backup, "calendar": _calendar, "news": _news}


# ------------------------------ 認領與執行 ------------------------------

def find_job(cfg: Config, code: str) -> JobDef:
    for job in cfg.schedule.jobs:
        if job.code == code:
            return job
    raise JobError(f"沒有名為 {code} 的定時任務")


def claim(code: str, slot: datetime, trigger: str, attempt: int = 1, now: datetime | None = None) -> int | None:
    """認領一次執行。這個時點的這次嘗試已經被別的進程認領過就回 None。now 是開始時刻（調度器傳入它的時鐘）。"""
    try:
        with db.session_scope() as session:
            run = JobRun(job_code=code, slot=slot, trigger=trigger, status="running", attempt=attempt,
                         started_at=now or utcnow())
            if attempt > 1:                          # 上一次嘗試從「待重試」變成「已重試」
                previous = session.scalar(select(JobRun).where(JobRun.job_code == code, JobRun.slot == slot,
                                                               JobRun.attempt == attempt - 1))
                if previous is not None and previous.status == "retry":
                    previous.status = "retried"
            session.add(run)
            session.flush()
            return run.id
    except IntegrityError:
        return None


def execute(cfg: Config, settings: Settings, job: JobDef, run_id: int, retries_left: int = 0,
            note: str | None = None) -> dict:
    """執行已認領的任務並記下結果。任何異常都被接住，不會把調度器打掉。

    retries_left > 0 時，失敗記為 retry（失敗，待重試）：不算最終失敗，不發通知。note 加在結果前面（例如依賴沒等到）。
    """
    try:
        with db.session_scope() as session:
            status, message, detail = ACTIONS[job.action](session, cfg, settings, job)
    except JobError as exc:
        status, message, detail = "failed", credentials.redact(exc), {}
    except Exception as exc:      # 意料之外：不把原文給頁面（可能含網址或路徑），詳情進日誌（日誌有脫敏）
        log.exception("定時任務 %s 發生未預期的錯誤", job.code)
        status, message, detail = "failed", f"未預期的錯誤（{type(exc).__name__}），詳情見服務器日誌", {}
    if status == "failed" and retries_left > 0:
        status = "retry"
        message = f"{message}（{job.retry_minutes} 分鐘後自動重試，還剩 {retries_left} 次）"
    if note:
        message = f"{note}；{message}"
    with db.session_scope() as session:
        run = db.require(session, JobRun, run_id)
        run.status, run.message, run.detail, run.finished_at = status, message, detail, utcnow()
        return {"id": run.id, "job": run.job_code, "status": status, "message": message, "attempt": run.attempt}


def latest_attempt(session: Session, code: str, slot: datetime) -> JobRun | None:
    """某個時點最近的一次嘗試。"""
    return session.scalar(select(JobRun).where(JobRun.job_code == code, JobRun.slot == slot)
                          .order_by(JobRun.attempt.desc()).limit(1))


def abandon_retries(code: str, current_slot: datetime | None) -> list[int]:
    """更早時點還掛著「待重試」的（程序關掉了、沒來得及重試，已經到了下一次）：定為失敗，回傳它們的編號。
    不能讓它們一直掛著：那樣既不算失敗，也不會發通知。

    逐條用「狀態仍是 retry 才改」的條件更新：好幾個後台進程同時跑調度時，只有真正改到的那個回傳它，
    通知因此只發一次。"""
    with db.session_scope() as session:
        stmt = select(JobRun.id, JobRun.message).where(JobRun.job_code == code, JobRun.status == "retry")
        if current_slot is not None:
            stmt = stmt.where(JobRun.slot < current_slot)
        candidates = list(session.execute(stmt))
    changed = []
    for run_id, message in candidates:
        with db.session_scope() as session:
            done = session.execute(update(JobRun).where(JobRun.id == run_id, JobRun.status == "retry").values(
                status="failed", message=f"{message}；沒能重試：已經到了下一次執行時間（程序可能關閉過）"))
            if db.rowcount(done) == 1:
                changed.append(run_id)
    return changed


def retry_due(session: Session, job: JobDef, slot: datetime, now: datetime) -> int | None:
    """這個時點該不該重試：上一次是 retry（失敗，待重試），且離它開始已經過了 retry_minutes。回傳下一次的嘗試序號。"""
    last = latest_attempt(session, job.code, slot)
    if last is None or last.status != "retry" or last.attempt > job.retries:
        return None
    if now - last.started_at < timedelta(minutes=job.retry_minutes):
        return None
    return last.attempt + 1


def run_now(cfg: Config, settings: Settings, code: str) -> dict:
    """手動立即執行一個任務（不管它是否啟用、是否到點）。"""
    job = find_job(cfg, code)
    run_id = claim(code, utcnow(), "manual")
    if run_id is None:
        raise JobError("同一時刻已有一次執行，請稍後再試")
    return execute(cfg, settings, job, run_id)


def recent_runs(session: Session, limit: int = 100, code: str | None = None) -> list[JobRun]:
    stmt = select(JobRun).order_by(JobRun.id.desc()).limit(limit)
    if code:
        stmt = stmt.where(JobRun.job_code == code)
    return list(session.scalars(stmt))


SKIPPED_KEEP_DAYS = 30


def prune_history(now: datetime | None = None) -> int:
    """刪掉 30 天前的「跳過」記錄：收件夾任務每 10 分鐘一條，一年五萬條，沒有保留價值。
    完成、失敗的記錄全部保留（它們是執行歷史和通知的依據）。"""
    from .models import UserSession
    cutoff = (now or utcnow()) - timedelta(days=SKIPPED_KEEP_DAYS)
    with db.session_scope() as session:
        result = session.execute(delete(JobRun).where(JobRun.status == "skipped", JobRun.started_at < cutoff))
        # 過期或登出超過 30 天的登錄記錄也沒用了（只存令牌的雜湊）
        session.execute(delete(UserSession).where(UserSession.expires_at < cutoff))
        from .jin10 import prune_flash
        prune_flash(session, now)                                    # 快訊保留 90 天
        return db.rowcount(result)


def recover_stale(older_than: timedelta = timedelta(hours=1), now: datetime | None = None) -> int:
    """把卡在「執行中」太久的記錄改成失敗（通常是執行到一半進程被關掉了）。

    用條件更新（狀態仍是 running 才改）：剛好在這時做完的任務不會被改回失敗。
    注意：好幾個後台進程時，一個進程啟動會把別的進程裡已經跑了超過 older_than 的任務也標成中斷；
    那個任務做完時會照常寫回真正的結果。"""
    now = now or utcnow()
    with db.session_scope() as session:
        done = session.execute(update(JobRun).where(JobRun.status == "running", JobRun.started_at < now - older_than)
                               .values(status="failed", finished_at=now, message="執行中斷：程序在任務完成前被關閉了"))
        return db.rowcount(done)