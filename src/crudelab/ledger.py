"""導入台賬：每一次文件入庫、撤銷導入、清除數據源都留一條記錄，數據庫恢復之後照記錄把它們原樣再做一遍。

為什麼要有：原文件一直都留着（data/raw，備份目錄的 raw-store 裡還有一份），每晚也有備份。但數據庫壞了、
恢復到昨晚的備份之後，今天導入、撤銷、清除過什麼只記在壞掉的那個庫裡。台賬把這些記在數據庫之外。

一條台賬（一次操作）記兩處，內容一樣：
  - 數據庫的 import_ledger 表：和這次操作在同一個事務裡寫，操作回滾它也沒有；
  - data/ledger/ 下的一個 JSON 文件（<UTC 時刻到微秒>-<編號>.json，按文件名排就是先後順序）：
    事務真的提交之後才寫（先寫臨時文件再改名），寫了就不改。跟着每天的備份走；恢復備份只覆蓋同名文件、
    不刪多出來的，所以恢復之後，備份之後記的那些還在。
提交了、文件還沒寫進程就沒了的：表裡那一行的 filed 還是 false，下次 sync_files 補寫
（提交之後、crudelab init、備份之前、重做之前都會做）。

台賬裡有什麼（_import_body）：自己的編號（uuid，不是數據庫編號）、操作、當時的時刻、誰做的；入庫的另有原文件
（SHA-256、上傳時的文件名、在 data/raw 下的位置、大小）、數據源、報告期、種類、入庫時的選項、最後用的列對應、
一句給人看的摘要。撤銷的記它撤的是哪一條台賬；清除的記數據源。批次號只供查看，重做不靠它。

重做（replay，命令行 crudelab replay）：文件裡有、數據庫裡沒有的台賬（按編號認），按先後一條一個事務地做：
入庫的從 data/raw 取原文件、核對 SHA-256，走和平時一樣的預覽、入庫；撤銷、清除也走平時的函數。
做的時候時間固定在當時那一刻（clock.at），所以結果和當時一樣，不是「今天才導入」的樣子。
做完按原來的編號和時刻記進表裡，不另寫文件，所以再做一次什麼都不會發生。

管不到的：從接口取的數（定時任務會再取）、後台手動錄入、改參數、記觀點。這些在備份之後做的，要重新做。

有台賬之前入庫的批次：backfill 按批次記錄各補一條（標明是補記的），啟動同步配置時自動做。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
from contextvars import ContextVar
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import event, inspect, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import clock
from .models import AuditLog, ImportBatch, ImportLedger
from .settings import Settings

OPS = ("import", "revert", "purge")
FORMAT = 1                    # 台賬文件的格式版本
FOLDER = "ledger"             # 在數據目錄下
RECONSTRUCTED = ("入庫時還沒有台賬，這一條是後來按批次記錄補記的：時刻取自批次，選項是推出來的"
                 "（不記住新的列名對應，要先核對的問題當作已經確認）")
_NAMESPACE = uuid.UUID("6f1f6c0e-8a53-4f0e-9d0b-2b1c5d7e9a41")   # 補記的編號由批次內容算出：再補一次還是同一個
_PENDING = "ledger_pending"   # 會話上的記號：這個事務裡記了台賬，提交之後要寫文件
_REPLAYING: ContextVar[dict | None] = ContextVar("crudelab_ledger_replaying", default=None)
log = logging.getLogger("crudelab.ledger")


class LedgerError(Exception):
    """台賬讀不出來，或者照台賬重做不下去。訊息可以直接給人看。"""


def directory(settings: Settings) -> Path:
    return settings.data_dir / FOLDER


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds") + "Z"


def _moment(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.removesuffix("Z"))


def _file_name(entry: dict) -> str:
    moment = _moment(entry["at"])
    return f"{moment:%Y%m%dT%H%M%S}{moment.microsecond:06d}Z-{entry['id']}.json"


# ------------------------------ 記一條 ------------------------------

def _add(session: Session, entry_id: str, op: str, at: datetime, actor: str, batch_id: int | None,
         body: dict) -> None:
    payload = {"format": FORMAT, "id": entry_id, "op": op, "at": _stamp(at), "actor": actor, **body}
    session.add(ImportLedger(entry_id=entry_id, op=op, at=at, actor=actor, batch_id=batch_id, payload=payload))
    session.info[_PENDING] = True


def _record(session: Session, op: str, at: datetime, actor: str, batch_id: int | None, body: dict) -> None:
    original = _REPLAYING.get()
    if original is None:
        _add(session, uuid.uuid4().hex, op, at, actor, batch_id, body)
        return
    # 照台賬重做的：按原來的編號、時刻、內容記，文件已經有了（filed），不另寫
    if original["op"] != op:
        raise LedgerError(f"台賬 {original['id']} 記的是 {original['op']}，重做時卻做成了 {op}")
    session.add(ImportLedger(entry_id=original["id"], op=op, at=_moment(original["at"]), actor=original["actor"],
                             batch_id=batch_id, payload=original, filed=True))


def _kind(batch: ImportBatch) -> str:
    from . import arrivals
    from .connectors import kpler_arrivals, kpler_trades
    mark = (batch.mapping or {}).get(arrivals.MARK)
    if not mark:
        return "series"
    return "trades" if mark in (kpler_trades.MARK, kpler_arrivals.OLD_TRADES) else "arrivals"


def _summary(batch: ImportBatch, kind: str, span: tuple[date, date] | None) -> str:
    from . import cargo
    stats = batch.stats or {}
    info = stats.get("arrivals") or {}
    if kind == "trades":
        return f"{batch.filename}：{cargo.label(stats) or 'Kpler 逐筆清單'}"
    if kind == "arrivals":
        return (f"{batch.filename}：Kpler 到港表（{info.get('zone')}，{info.get('split')}，{info.get('unit')}），"
                f"下載日 {info.get('as_of')}，{stats.get('inserted', 0)} 格")
    counts = [stats.get(k, 0) for k in ("inserted", "updated", "unchanged")]
    days = f"，{span[0]} 至 {span[1]}" if span else ""
    return (f"{batch.filename}：{sum(counts)} 個數據點（新增 {counts[0]}、更新 {counts[1]}、未變 {counts[2]}）{days}，"
            f"記在 {batch.source_code} 名下")


def _import_body(batch: ImportBatch, options: dict, span: tuple[date, date] | None = None) -> dict:
    stored = Path(batch.stored_path)
    try:
        size: int | None = stored.stat().st_size
    except OSError:
        size = None
    kind = _kind(batch)
    # 在 data/raw 下的位置（最後兩段：SHA-256 的頭兩位 / 文件名）：數據目錄搬了、換了機器也找得到
    place = "/".join(re.split(r"[\\/]", batch.stored_path)[-2:])
    return {"summary": _summary(batch, kind, span), "kind": kind,
            "file": {"sha256": batch.sha256, "name": batch.filename, "path": place, "size": size},
            "source_code": batch.source_code,
            # 空 = 入庫時沒有報告期：按期保存的序列記成入庫那天（重做時時間固定在當時，還是那一天）
            "vintage": batch.vintage.isoformat() if batch.vintage else None,
            "options": options,           # 入庫時給的：mapping 是人工指定的列對應，其餘同 commit_batch 的參數
            "mapping": batch.mapping,     # 批次上最後用的列對應（每一列）；到港表、逐筆清單這裡是它們的記號
            "batch_id": batch.id}         # 只供查看：換了庫批次號不一樣


def record_import(session: Session, batch: ImportBatch, *, at: datetime, actor: str, options: dict,
                  span: tuple[date, date] | None = None) -> None:
    """記一次入庫（imports.commit_batch 入庫成功後調用）。at：入庫的時刻；span：寫入的數據點的起止日期。"""
    _record(session, "import", at, actor, batch.id, _import_body(batch, options, span))


def _import_entry(session: Session, batch_id: int) -> str | None:
    return session.scalar(select(ImportLedger.entry_id).where(ImportLedger.op == "import",
                                                              ImportLedger.batch_id == batch_id))


def _revert_body(batch: ImportBatch, target: str | None) -> dict:
    return {"summary": f"撤銷導入：{batch.filename}（當時的批次 {batch.id}）", "target": target, "batch_id": batch.id}


def record_revert(session: Session, batch: ImportBatch, *, at: datetime, actor: str) -> None:
    """記一次撤銷（import_revert.revert_batch 撤銷成功後調用）。記的是它撤的那次入庫的台賬編號。"""
    target = _import_entry(session, batch.id)
    if target is None and _REPLAYING.get() is None:
        backfill(session)                 # 有台賬之前入庫、還沒補記過的批次：連同這次撤銷一起補記
        return
    _record(session, "revert", at, actor, batch.id, _revert_body(batch, target))


def record_purge(session: Session, source_code: str, *, at: datetime, actor: str, counts: dict) -> None:
    """記一次清除數據源（purge.purge_source 調用）。"""
    _record(session, "purge", at, actor, None, _purge_body(source_code, counts))


def _purge_body(source_code: str, counts: dict | None) -> dict:
    counts = counts or {}
    return {"summary": f"清除數據源 {source_code} 的全部數據（{counts.get('deleted', 0)} 個數據點）",
            "source_code": source_code, "counts": counts}


# ------------------------------ 補記有台賬之前的 ------------------------------

def _derived_id(*parts: str) -> str:
    return uuid.uuid5(_NAMESPACE, "|".join(parts)).hex


def backfill(session: Session) -> int:
    """有台賬之前就入庫的批次、它們的撤銷、清除過的數據源，各補一條台賬（標明是補記的），回傳補了幾條。

    每次啟動同步配置時調用（master.sync_to_db）：已經有台賬的不再補，平時就是兩三個查不到東西的查詢。
    先後按當時的時刻排：入庫取批次記下的寫入時刻（沒記的舊批次取建立時間），撤銷取撤銷時間，清除取操作日誌的時間。
    編號由批次本身算出（文件的 SHA-256、建立時間…），不是隨機的：恢復了一份更早的備份、再補一次，
    得到的還是同一個編號，和 data/ledger 裡已有的文件對得上，不會被當成沒做過的再做一遍。"""
    session.flush()
    imported = select(ImportLedger.batch_id).where(ImportLedger.op == "import", ImportLedger.batch_id.is_not(None))
    reverted = select(ImportLedger.batch_id).where(ImportLedger.op == "revert", ImportLedger.batch_id.is_not(None))
    events: list[tuple[datetime, int, int, str, ImportBatch | AuditLog]] = []
    for batch in session.scalars(select(ImportBatch).where(ImportBatch.status.in_(("committed", "reverted")),
                                                           ImportBatch.id.not_in(imported))):
        written = (batch.undo or {}).get("written_at")
        events.append((datetime.fromisoformat(written) if written else batch.created_at, 0, batch.id, "import", batch))
    for batch in session.scalars(select(ImportBatch).where(ImportBatch.status == "reverted",
                                                           ImportBatch.id.not_in(reverted))):
        events.append((batch.reverted_at or batch.created_at, 1, batch.id, "revert", batch))
    purged = set(session.scalars(select(ImportLedger.at).where(ImportLedger.op == "purge")))
    for audit in session.scalars(select(AuditLog).where(AuditLog.action == "purge",
                                                        AuditLog.entity == "data_source")):
        if audit.ts not in purged:
            events.append((audit.ts, 2, audit.id, "purge", audit))
    ids: dict[int, str] = {}                       # 這一輪補記的入庫：批次 → 台賬編號（撤銷要指向它）
    for at, _, _, op, row in sorted(events, key=lambda e: e[:3]):
        if isinstance(row, AuditLog):
            body = _purge_body(row.entity_id, row.detail)
            entry_id, actor, batch_id = _derived_id("purge", row.entity_id, at.isoformat()), row.actor, None
        elif op == "import":
            replaced = sorted({m["series_code"] for m in (row.undo or {}).get("manual_removed", [])})
            body = _import_body(row, {"mapping": {}, "learn": False, "replace_manual": replaced, "accept_hold": True})
            entry_id = _derived_id("import", row.sha256, row.created_at.isoformat(), row.filename)
            ids[row.id] = entry_id
            actor, batch_id = row.created_by, row.id
        else:
            target = ids.get(row.id) or _import_entry(session, row.id)
            body = _revert_body(row, target)
            entry_id = _derived_id("revert", str(target), at.isoformat())
            actor, batch_id = row.reverted_by or "local", row.id
        body = {**body, "summary": "（補記）" + body["summary"], "reconstructed": True, "note": RECONSTRUCTED}
        _add(session, entry_id, op, at, actor, batch_id, body)
    session.flush()
    return len(events)


# ------------------------------ 寫文件 ------------------------------

def _write(folder: Path, entry: dict) -> None:
    path = folder / _file_name(entry)
    if path.exists():                     # 寫過的不改
        return
    # 臨時文件的名字是備份會跳過的那一種（backup.collect_files：.upload-*.tmp）
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".upload-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(entry, handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def sync_files(engine: Engine, folder: Path) -> int:
    """把表裡還沒寫成文件的台賬寫出來，回傳寫了幾條。另開一個連接讀：只看得到已經提交的行，
    所以沒提交、回滾了的操作不會有文件。兩個進程同時做也沒關係：內容一樣，文件是整個換上去的。"""
    with engine.connect() as conn:
        rows = conn.execute(select(ImportLedger.id, ImportLedger.payload).where(ImportLedger.filed.is_(False))
                            .order_by(ImportLedger.id)).all()
        if not rows:
            return 0
        folder.mkdir(parents=True, exist_ok=True)
        for _, payload in rows:
            _write(folder, payload)
        conn.execute(update(ImportLedger).where(ImportLedger.id.in_([row_id for row_id, _ in rows]))
                     .values(filed=True))
        conn.commit()
    return len(rows)


def sync(settings: Settings) -> int:
    """補寫台賬文件：crudelab init、備份之前、重做之前調用。數據庫還沒連上、表還沒建（升級前的舊庫）時不做；
    寫不成只記日誌，不擋住調用它的事（備份照做），下次再補。"""
    from . import db
    engine = db._engine
    if engine is None:
        return 0
    try:
        if not inspect(engine).has_table(ImportLedger.__tablename__):
            return 0
        return sync_files(engine, directory(settings))
    except (SQLAlchemyError, OSError) as exc:
        log.warning("導入台賬的文件沒有寫成（%s），下次再補", type(exc).__name__)
        return 0


@event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    """事務真的提交之後寫文件。保存點（begin_nested）放掉時也會走到這裡，那時還沒提交：等外層提交。
    會話不是 db.init_engine 配的（沒有 data_dir）就不寫，留給 sync 補。"""
    if not session.info.get(_PENDING) or session.in_nested_transaction():
        return
    del session.info[_PENDING]
    data_dir = session.info.get("data_dir")
    if data_dir is None:
        return
    try:
        sync_files(session.get_bind().engine, Path(data_dir) / FOLDER)
    except Exception as exc:      # 數據已經提交了：文件寫不成不能讓調用方以為入庫失敗，留給下次 sync 補
        log.warning("導入台賬的文件沒有寫成（%s），下次再補", type(exc).__name__)


# ------------------------------ 照台賬重做 ------------------------------

def read_entries(folder: Path) -> list[dict]:
    """data/ledger 裡的全部台賬，按先後（文件名）。有讀不出來的文件就拋 LedgerError：少了一條，後面的不能照做。"""
    entries = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(entry, dict) or entry.get("op") not in OPS or not isinstance(entry.get("id"), str):
                raise ValueError
            _moment(entry["at"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise LedgerError(f"台賬文件 {path.name} 讀不出來（損壞或被改過）。從備份裡把它放回 {folder}，"
                              "或者確定不要這一條就把它移到別處，再重試") from None
        if entry.get("format", FORMAT) > FORMAT:
            raise LedgerError(f"台賬文件 {path.name} 是更新版本的程序寫的，請先升級程序")
        entries.append(entry)
    return entries


def pending(session: Session, folder: Path) -> list[dict]:
    """文件裡有、這個數據庫裡沒有的台賬（按編號認），按先後。"""
    known = set(session.scalars(select(ImportLedger.entry_id)))
    return [entry for entry in read_entries(folder) if entry["id"] not in known]


def _replay_import(session: Session, settings: Settings, entry: dict) -> None:
    from .imports import AUTO, commit_batch, preview_file
    info = entry["file"]
    path = settings.raw_dir / info["path"]
    try:
        content: bytes | None = path.read_bytes()
    except OSError:
        content = None
    if content is None or hashlib.sha256(content).hexdigest() != info["sha256"]:
        state = "不在了" if content is None else "已損壞（內容和當時的 SHA-256 對不上）"
        raise LedgerError(f"原文件 {info['name']} {state}：{path}。要從備份目錄的 raw-store/{info['path']} "
                          f"放回 data/raw/{info['path']}，再重試")
    source = entry["source_code"]
    vintage = date.fromisoformat(entry["vintage"]) if entry.get("vintage") else None
    # 數據源先照平時那樣按文件內容認（認不出就用當時的）；認出來的和當時不一樣，說明當時是人指定的：照當時的
    preview = preview_file(session, settings, content, info["name"], AUTO, entry["actor"], vintage,
                           fallback_source=source)
    if preview["source_code"] != source:
        preview = preview_file(session, settings, content, info["name"], source, entry["actor"], vintage)
    options = entry.get("options") or {}
    chosen = options.get("mapping") or {}                 # 當時人指定的那幾列
    mapping = chosen
    if entry.get("kind") == "series" and isinstance(entry.get("mapping"), dict):
        mapping = entry["mapping"]        # 當時每一列最後對到哪條序列：照它來，不靠現在庫裡的別名再認一遍
    # 要先核對的問題當時已經確認過；別名只記當時讓記、而且是人指定的那幾列（explicit）
    commit_batch(session, preview["batch_id"], mapping=mapping, learn=bool(options.get("learn")), actor=entry["actor"],
                 replace_manual=options.get("replace_manual") or [], accept_hold=True, explicit=chosen)


def apply(session: Session, settings: Settings, entry: dict) -> None:
    """照一條台賬把那次操作再做一遍，時間固定在當時那一刻。事務由調用方管（做完提交，出錯回滾）。"""
    from . import purge
    from .import_revert import revert_batch
    token = _REPLAYING.set(entry)
    try:
        with clock.at(_moment(entry["at"])):
            if entry["op"] == "import":
                _replay_import(session, settings, entry)
            elif entry["op"] == "revert":
                batch_id = session.scalar(select(ImportLedger.batch_id).where(
                    ImportLedger.entry_id == entry.get("target")))
                if batch_id is None:
                    raise LedgerError(f"它要撤銷的那次入庫（台賬 {entry.get('target')}）在數據庫裡沒有："
                                      "先把那一條重做成功")
                revert_batch(session, batch_id, entry["actor"])
            else:
                purge.purge_source(session, entry["source_code"], entry["actor"])
            session.flush()               # 還沒寫出去的行在這裡寫：它們的時間也要落在當時那一刻
    finally:
        _REPLAYING.reset(token)
    if session.scalar(select(ImportLedger.id).where(ImportLedger.entry_id == entry["id"])) is None:
        raise LedgerError("做完了卻沒有記進台賬表，已回滾")


def replay(settings: Settings, *, dry_run: bool = False, skip_failed: bool = False) -> dict:
    """把數據庫裡沒有的台賬按先後重做，一條一個事務。回傳 {"pending": 要做的, "applied": 做成的,
    "failed": [(台賬, 原因)]}。dry_run：只列出要做的，什麼都不改。
    預設做到第一條不成的就停（後面的可能要靠它，例如逐筆清單要先有到港表）；skip_failed：跳過它接着做。"""
    from . import db
    from .imports import ImportFlowError
    from .ingest import IngestError
    sync(settings)
    with db.session_scope() as session:
        todo = pending(session, directory(settings))
    result: dict = {"pending": todo, "applied": [], "failed": []}
    if dry_run:
        return result
    for entry in todo:
        try:
            with db.session_scope() as session:
                apply(session, settings, entry)
        except (LedgerError, ImportFlowError, IngestError) as exc:
            result["failed"].append((entry, str(exc)))
        except Exception as exc:          # 意料之外的：照樣說是哪一條，原文進日誌
            log.exception("照台賬 %s 重做時發生未預期的錯誤", entry["id"])
            result["failed"].append((entry, f"未預期的錯誤（{type(exc).__name__}），詳情見日誌"))
        else:
            result["applied"].append(entry)
            continue
        if not skip_failed:
            break
    return result
