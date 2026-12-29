"""導入台賬：每一次文件入庫、撤銷導入、清除數據源都留一條記錄，數據庫恢復之後照記錄把它們原樣再做一遍。

為什麼要有：原文件一直都留着（data/raw，備份目錄的 raw-store 裡還有一份），每晚也有備份。但數據庫壞了、
恢復到昨晚的備份之後，今天導入、撤銷、清除過什麼只記在壞掉的那個庫裡。台賬把這些記在數據庫之外。

一條台賬（一次操作）記兩處，內容一樣：
  - 數據庫的 import_ledger 表：和這次操作在同一個事務裡寫，操作回滾它也沒有；
  - data/ledger/ 下的一個 JSON 文件（<UTC 時刻到微秒>-<編號>.json，按文件名排就是先後順序）：
    事務真的提交之後才寫（先寫臨時文件再改名），寫了就不改。跟着每天的備份走；恢復備份只覆蓋同名文件、
    不刪多出來的，所以恢復之後，備份之後記的那些還在。
提交了、文件還沒寫進程就沒了的：表裡那一行的 filed 還是 false，下次 sync_files 補寫
（提交之後、crudelab init、備份之前、重做之前都會做）。後三處還把每一行和它的文件對一遍：文件不在了、
讀不出來、被改過的，照表裡的內容重寫。

先後只看記下的時刻（moment）：記的時候保證比表裡最新的一條晚，所以時鐘被調回去、兩次讀到同一刻也分得出先後。

台賬裡有什麼（_import_body）：自己的編號（uuid，不是數據庫編號）、操作、當時的時刻、誰做的；入庫的另有原文件
（SHA-256、上傳時的文件名、在 data/raw 下的位置、大小）、數據源、報告期、種類、入庫時的選項、最後用的列對應、
一句給人看的摘要。撤銷的記它撤的是哪一條台賬；清除的記數據源。批次號只供查看，重做不靠它。

重做（replay，命令行 crudelab replay）：文件裡有、數據庫裡沒有的台賬（按編號認），按先後一條一個事務地做：
入庫的從 data/raw 取原文件、核對 SHA-256，走和平時一樣的預覽、入庫；撤銷、清除也走平時的函數。
做的時候時間固定在當時那一刻（clock.at），所以結果和當時一樣，不是「今天才導入」的樣子。
做完按原來的編號和時刻記進表裡，不另寫文件，所以再做一次什麼都不會發生。

只補比庫裡最新一條還晚的（pending 的 later）：恢復到昨晚的備份之後，缺的正是這些。庫裡沒有、卻比庫裡最新一條早的
（older）預設不補：庫裡已經有更新的操作，它們多半是之前恢復備份時有意丟掉的（導錯的文件、清錯的數據源），
或者上次跳過沒做成的；現在補會蓋掉之後的數。它們只列出來，由人決定：移到 data/ledger/discarded/（discard_older；
留着不刪，重做不再讀），或者明確要求一起補。空庫一條都沒有，全算 later，所以從頭重建照舊。

和當時不一樣的一處：批次號。當時是預覽時編的，重做時預覽、入庫連着做，所以按入庫的先後編。兩個文件預覽和入庫的
先後交叉過（先預覽的後入庫）時，按批次號大小判斷先後的地方結果會不同：import_revert._later_changes
（當時放行的撤銷，重做時可能被擋住，replay 會停在那一條並說明）、cargo.plan（兩份清單算出的拆分記在哪一份名下）。

管不到的：從接口取的數（定時任務會再取）、後台手動錄入、改參數、記觀點。這些在備份之後做的，要重新做。

有台賬之前入庫的批次：backfill 按批次記錄各補一條（標明是補記的），啟動同步配置時自動做。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Sequence
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import event, func, inspect, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import clock
from .models import AuditLog, ImportBatch, ImportLedger
from .settings import Settings

OPS = ("import", "revert", "purge")
FORMAT = 1                    # 台賬文件的格式版本
FOLDER = "ledger"             # 在數據目錄下
DISCARDED = "discarded"       # data/ledger/discarded/：確定不補的台賬移到這裡，留着不刪（跟着備份走），重做不讀
OP_NAMES = {"import": "入庫", "revert": "撤銷", "purge": "清除"}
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

def moment(session: Session, now: datetime) -> datetime:
    """這次操作記在台賬上的時刻（入庫的話，也是寫到數據點上的入庫時刻）。平時就是 now。
    先後全靠這個時刻（文件的順序、重做的順序、「比庫裡最新的一條晚不晚」），所以絕不記一個不比表裡最新一條晚的時刻：
    時鐘被調回去了、兩次讀到同一刻時，取最新一條之後一微秒。照台賬重做時不動：那時用的就是當時的時刻。"""
    if _REPLAYING.get() is not None:
        return now
    newest = session.scalar(select(func.max(ImportLedger.at)))
    return now if newest is None or now > newest else newest + timedelta(microseconds=1)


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
        from . import arrivals
        # 寫給人看的叫法，不寫代碼（trade_status、kb）。沒記單位的舊批次都是千桶
        split = arrivals.SPLIT_NAMES.get(str(info.get("split")), info.get("split"))
        unit = arrivals.UNIT_NAMES.get(info.get("unit") or "kb", ("", info.get("unit")))[1]
        return (f"{batch.filename}：Kpler 到港表（{info.get('zone')}，按{split}拆分，{unit}），"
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


def _on_file(session: Session) -> dict[tuple, list[dict]]:
    """data/ledger 裡已有、這個數據庫裡沒有的台賬，按「是哪一次操作」歸好：入庫按（SHA-256, 文件名），
    撤銷按它撤的那一條，清除按（數據源, 時刻）。補記時先在這裡找（見 backfill）。"""
    found: dict[tuple, list[dict]] = {}
    data_dir = session.info.get("data_dir")
    if data_dir is None:
        return found
    known = set(session.scalars(select(ImportLedger.entry_id)))
    for entry in _scan(Path(data_dir) / FOLDER)[0]:
        if entry["id"] in known:
            continue
        if entry["op"] == "import":
            info = entry.get("file") or {}
            key: tuple = ("import", info.get("sha256"), info.get("name"))
        elif entry["op"] == "revert":
            key = ("revert", entry.get("target"))
        else:
            key = ("purge", entry.get("source_code"), entry["at"])
        found.setdefault(key, []).append(entry)
    return found


def backfill(session: Session) -> int:
    """有台賬之前就入庫的批次、它們的撤銷、清除過的數據源，各補一條台賬（標明是補記的），回傳補了幾條。

    每次啟動同步配置時調用（master.sync_to_db）：已經有台賬的不再補，平時就是兩三個查不到東西的查詢。
    先後按當時的時刻排：入庫取批次記下的寫入時刻（沒記的舊批次取建立時間），撤銷取撤銷時間，清除取操作日誌的時間。
    同一次操作在 data/ledger 裡已經有文件的（表被刪過又建回來：降級再升級；恢復了一份更早的備份），用那個文件的
    編號和內容，不另起一條：不然原來的文件成了「庫裡沒有的」，重做時會把同一個文件再導一遍。
    沒有文件的，編號由批次本身算出（入庫：文件的 SHA-256、建立時間、文件名；撤銷：它撤的那一條——一個批次只能撤銷
    一次，不看撤銷時間；清除：數據源、時刻），不是隨機的：再補一次得到的還是同一個編號。"""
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
    on_file = _on_file(session) if events else {}
    taken: set[str] = set()                        # 這一輪已經認領的文件
    ids: dict[int, str] = {}                       # 這一輪補記的入庫：批次 → 台賬編號（撤銷要指向它）
    for at, _, _, op, row in sorted(events, key=lambda e: e[:3]):
        if isinstance(row, AuditLog):
            body = _purge_body(row.entity_id, row.detail)
            entry_id, actor, batch_id = _derived_id("purge", row.entity_id, at.isoformat()), row.actor, None
            same = on_file.get(("purge", row.entity_id, _stamp(at)), [])
        elif op == "import":
            replaced = sorted({m["series_code"] for m in (row.undo or {}).get("manual_removed", [])})
            body = _import_body(row, {"mapping": {}, "learn": False, "replace_manual": replaced, "accept_hold": True})
            entry_id = _derived_id("import", row.sha256, row.created_at.isoformat(), row.filename)
            actor, batch_id = row.created_by, row.id
            # 同一個文件的台賬：時刻一樣的就是它；批次上沒記寫入時刻的（到港表、逐筆清單、很舊的批次）只知道
            # 入庫不早於預覽，取預覽之後最早的那一條
            exact = (row.undo or {}).get("written_at") is not None
            same = sorted((e for e in on_file.get(("import", row.sha256, row.filename), [])
                           if e["at"] == _stamp(at) or (not exact and _moment(e["at"]) >= row.created_at)),
                          key=lambda e: (e["at"] != _stamp(at), e["at"]))
        else:
            target = ids.get(row.id) or _import_entry(session, row.id)
            body = _revert_body(row, target)
            entry_id = _derived_id("revert", str(target))
            actor, batch_id = row.reverted_by or "local", row.id
            same = on_file.get(("revert", target), [])
        found = next((e for e in same if e["id"] not in taken), None)
        if found is not None:                      # 已經有文件：按它記，文件不動
            taken.add(found["id"])
            entry_id = found["id"]
            session.add(ImportLedger(entry_id=entry_id, op=op, at=_moment(found["at"]), actor=found["actor"],
                                     batch_id=batch_id, payload=found, filed=True))
        else:
            body = {**body, "summary": "（補記）" + body["summary"], "reconstructed": True, "note": RECONSTRUCTED}
            _add(session, entry_id, op, at, actor, batch_id, body)
        if op == "import":
            ids[row.id] = entry_id
    session.flush()
    return len(events)


# ------------------------------ 寫文件 ------------------------------

def _intact(path: Path, entry: dict) -> bool:
    try:
        return json.loads(path.read_text(encoding="utf-8")) == entry
    except (OSError, ValueError):
        return False


def _write(folder: Path, entry: dict) -> None:
    path = folder / _file_name(entry)
    if _intact(path, entry):              # 寫過、內容也對的不動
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
    try:                                  # 改名也要落盤：不然斷電之後表裡記着寫過了，文件卻不在
        handle_dir = os.open(folder, os.O_RDONLY)
    except OSError:                       # Windows 打不開文件夾：那裡做不到，也不需要
        return
    try:
        os.fsync(handle_dir)
    except OSError:
        pass
    finally:
        os.close(handle_dir)


def sync_files(engine: Engine, folder: Path, check: bool = False) -> int:
    """把表裡還沒寫成文件的台賬寫出來，回傳寫了幾條。另開一個連接讀：只看得到已經提交的行，
    所以沒提交、回滾了的操作不會有文件。兩個進程同時做也沒關係：內容一樣，文件是整個換上去的。
    check：記着寫過了的也逐個對一遍，文件不在了（文件夾丟了）、讀不出來、和表裡不一樣的，照表裡的內容重寫。
    要把每個文件讀一遍，所以每次提交之後不做，只在 sync 裡做。"""
    with engine.connect() as conn:
        query = select(ImportLedger.id, ImportLedger.payload, ImportLedger.filed).order_by(ImportLedger.id)
        if not check:
            query = query.where(ImportLedger.filed.is_(False))
        rows = [row for row in conn.execute(query)
                if not (row.filed and _intact(folder / _file_name(row.payload), row.payload))]
        if not rows:
            return 0
        folder.mkdir(parents=True, exist_ok=True)
        for row in rows:
            _write(folder, row.payload)
        conn.execute(update(ImportLedger).where(ImportLedger.id.in_([row.id for row in rows]))
                     .values(filed=True))
        conn.commit()
    return len(rows)


def sync(settings: Settings) -> int:
    """補寫台賬文件，連寫過的也核對一遍（見 sync_files 的 check）：crudelab init、備份之前、重做之前調用。
    數據庫還沒連上、表還沒建（升級前的舊庫）時不做；寫不成只記日誌，不擋住調用它的事（備份照做），下次再補。"""
    from . import db
    engine = db._engine
    if engine is None:
        return 0
    try:
        if not inspect(engine).has_table(ImportLedger.__tablename__):
            return 0
        return sync_files(engine, directory(settings), check=True)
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

def _scan(folder: Path) -> tuple[list[dict], list[str]]:
    """data/ledger 裡的台賬，按先後（記下的時刻；同一刻的按編號，記的時候已經保證不會同一刻）；另回傳有問題的文件
    各一句說明。同一條有兩個文件（被人複製過一份）只算一次；discarded/ 裡有同名文件的不算（確定不補的，
    恢復備份時又被放了回來）。"""
    entries: dict[str, dict] = {}
    problems: list[str] = []
    gone = {p.name for p in (folder / DISCARDED).glob("*.json")}
    for path in sorted(folder.glob("*.json")):
        if path.name in gone:
            continue
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(entry, dict) or entry.get("op") not in OPS or not isinstance(entry.get("id"), str):
                raise ValueError
            _moment(entry["at"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            problems.append(f"台賬文件 {path.name} 讀不出來（損壞或被改過）。從備份裡把它放回 {folder}，"
                            "或者確定不要這一條就把它移到別處，再重試")
            continue
        if entry.get("format", FORMAT) > FORMAT:
            problems.append(f"台賬文件 {path.name} 是更新版本的程序寫的，請先升級程序")
            continue
        entries.setdefault(entry["id"], entry)
    return sorted(entries.values(), key=lambda e: (_moment(e["at"]), e["id"])), problems


def read_entries(folder: Path) -> list[dict]:
    """data/ledger 裡的全部台賬，按先後。有讀不出來的文件就拋 LedgerError：少了一條，後面的不能照做。
    （庫裡有的那些，壞了的文件 sync 會先照庫重寫；到這裡還讀不出來的，是庫裡沒有的。）"""
    entries, problems = _scan(folder)
    if problems:
        raise LedgerError(problems[0])
    return entries


def pending(session: Session, folder: Path) -> tuple[list[dict], list[dict]]:
    """文件裡有、這個數據庫裡沒有的台賬（按編號認），各按先後，分兩組回傳（later, older）：
    later：比庫裡最新的一條還晚。恢復到備份之後，備份之後做的就是這些，重做補的是它們；空庫全算這一組。
    older：不比庫裡最新的一條晚。庫裡已經有更新的操作，它們卻不在：之前恢復備份時有意丟掉的，或者上次跳過的。"""
    known = set(session.scalars(select(ImportLedger.entry_id)))
    newest = session.scalar(select(func.max(ImportLedger.at)))
    lacking = [entry for entry in read_entries(folder) if entry["id"] not in known]
    cut = next((i for i, entry in enumerate(lacking) if newest is None or _moment(entry["at"]) > newest),
               len(lacking))
    return lacking[cut:], lacking[:cut]


def discard_older(settings: Settings, *, dry_run: bool = False) -> tuple[list[dict], list[dict]]:
    """庫裡沒有、卻比庫裡最新一條早的台賬（見 pending 的 older）確定不補：文件移到 discarded/。留着不刪，
    跟着備份走，重做不再讀，以後恢復哪一份備份都不會再補。回傳（移走的, 比庫裡最新一條晚、還沒補的）。
    只歸檔，什麼都不重做：比庫裡最新一條晚的那些不動（它們要不要補，是 replay 的事）。dry_run：只看，不移。"""
    from . import db
    sync(settings)
    folder = directory(settings)
    with db.session_scope() as session:
        later, early = pending(session, folder)
    for entry in [] if dry_run else early:
        (folder / DISCARDED).mkdir(parents=True, exist_ok=True)
        for path in folder.glob(f"*{entry['id']}*.json"):      # 被人複製過的那一份也一起移走
            os.replace(path, folder / DISCARDED / path.name)
    return early, later


def _clear_inbox(entry: dict, inboxes: Sequence[Path]) -> None:
    """重做了一次入庫之後，收件夾裡內容一樣的文件移到 done/。恢復備份時，做備份那一刻還在收件夾裡等着的文件
    也放回了收件夾；它後來入過庫（剛剛照台賬重做了），留在那裡的話服務一開收件夾任務會把它再導一遍，
    排在所有重做的後面，蓋掉之後的文件改過的數。"""
    for folder in inboxes:
        for path in sorted(folder.iterdir()) if folder.is_dir() else []:
            try:
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != entry["file"]["sha256"]:
                    continue
                (folder / "done").mkdir(exist_ok=True)
                shutil.move(str(path), str(folder / "done" / f"{_moment(entry['at']):%Y%m%d-%H%M%S}_{path.name}"))
            except OSError as exc:        # 移不走：數據已經重做好了，只提醒
                log.warning("收件夾裡的 %s 已經照台賬重做過，但沒能移到 done/（%s）：請手動移走，不然會再導一遍",
                            path.name, type(exc).__name__)


def _replay_import(session: Session, settings: Settings, entry: dict) -> list[str]:
    """照台賬把一次入庫再做一遍。回傳當時有、現在已經停用（或改了名）的序列：那幾列這次沒有導。"""
    from .imports import AUTO, commit_batch, preview_file
    from .models import Series
    info = entry["file"]
    path = settings.raw_dir / info["path"]
    try:
        content: bytes | None = path.read_bytes()
    except OSError:
        content = None
    if content is None or hashlib.sha256(content).hexdigest() != info["sha256"]:
        state = "不在了" if content is None else "已損壞（內容和當時的 SHA-256 對不上）"
        raise LedgerError(f"原文件 {info['name']} {state}：{path}。備份目錄的 raw-store/{info['path']} 有這個文件的話，"
                          f"把它放回 data/raw/{info['path']}；那裡沒有（上一次備份之後才導入的文件還沒抄過去）就找到"
                          "當初導入的那個文件，原樣放到這個位置（內容會按 SHA-256 核對）。放好再重試")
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
    replace = options.get("replace_manual") or []
    # 當時對到的序列，有的後來在配置裡停用或改了名：那幾列不導，其餘照做。平時導入遇到停用的序列也是略過那一列
    # （imports.make_resolver）；這裡不略過的話，commit_batch 會因為這一條「未知的序列代碼」把整個文件拒掉，
    # 後面的台賬也都停在它這裡——過上幾個月，配置總會改，台賬就重做不完了
    active = set(session.scalars(select(Series.code).where(Series.active)))
    gone = sorted({code for code in [*mapping.values(), *chosen.values(), *replace] if code and code not in active})
    if gone:
        mapping = {label: code if code in active else None for label, code in mapping.items()}
        chosen = {label: code if code in active else None for label, code in chosen.items()}
        replace = [code for code in replace if code in active]
        log.warning("照台賬重做 %s：%s 現在已經停用或改了名，那幾列沒有導", info["name"], "、".join(gone))
    # 要先核對的問題當時已經確認過；別名只記當時讓記、而且是人指定的那幾列（explicit）
    commit_batch(session, preview["batch_id"], mapping=mapping, learn=bool(options.get("learn")), actor=entry["actor"],
                 replace_manual=replace, accept_hold=True, explicit=chosen)
    return gone


def apply(session: Session, settings: Settings, entry: dict) -> list[str]:
    """照一條台賬把那次操作再做一遍，時間固定在當時那一刻。事務由調用方管（做完提交，出錯回滾）。
    回傳這一條裡因為序列已經停用而沒有導的那幾條序列（見 _replay_import）；沒有就是空的。"""
    gone: list[str] = []
    from . import purge
    from .import_revert import revert_batch
    token = _REPLAYING.set(entry)
    try:
        with clock.at(_moment(entry["at"])):
            if entry["op"] == "import":
                gone = _replay_import(session, settings, entry)
            elif entry["op"] == "revert":
                batch = session.scalar(select(ImportBatch).join(ImportLedger, ImportLedger.batch_id == ImportBatch.id)
                                       .where(ImportLedger.entry_id == entry.get("target")))
                if batch is None:
                    raise LedgerError(f"它要撤銷的那次入庫（台賬 {entry.get('target')}）在數據庫裡沒有："
                                      "先把那一條重做成功")
                if batch.status == "reverted":        # 庫裡這一批已經是撤銷了的：結果就是這一條要的，只把它記上
                    _record(session, "revert", _moment(entry["at"]), entry["actor"], batch.id, {})
                else:
                    revert_batch(session, batch.id, entry["actor"])
            else:
                purge.purge_source(session, entry["source_code"], entry["actor"])
            session.flush()               # 還沒寫出去的行在這裡寫：它們的時間也要落在當時那一刻
    finally:
        _REPLAYING.reset(token)
    if session.scalar(select(ImportLedger.id).where(ImportLedger.entry_id == entry["id"])) is None:
        raise LedgerError("做完了卻沒有記進台賬表，已回滾")
    return gone


def replay(settings: Settings, *, dry_run: bool = False, skip_failed: bool = False, include_older: bool = False,
           inboxes: Sequence[Path] = ()) -> dict:
    """把數據庫裡沒有、比庫裡最新一條還晚的台賬按先後重做，一條一個事務。回傳 {"pending": 這次要做的,
    "applied": 做成的, "failed": [(台賬, 原因)], "older": 庫裡沒有、卻比庫裡最新一條早、這次沒有補的}。
    dry_run：只列出，什麼都不改。
    當時導入的序列有的現在已經停用時，回傳裡多一項 "retired"：{台賬編號: 那幾條序列}（那幾列沒有導，其餘照做）。
    預設做到第一條不成的就停（後面的可能要靠它，例如逐筆清單要先有到港表）；skip_failed：跳過它接着做。
    include_older：比庫裡最新一條早的那些（見 pending）也和其餘的一起按先後補（同一個數據點之後又導入過的，
    會被它蓋回舊的數）。預設不補，只在 older 裡列出；確定不要它們用 discard_older。
    inboxes：收件夾。重做了入庫的文件，收件夾裡還有同樣內容的就移到 done/（見 _clear_inbox）。"""
    from . import db
    from .imports import ImportFlowError
    from .ingest import IngestError
    sync(settings)
    with db.session_scope() as session:
        later, early = pending(session, directory(settings))
    todo = early + later if include_older else later
    result: dict = {"pending": todo, "applied": [], "failed": [], "older": [] if include_older else early}
    if dry_run:
        return result
    for entry in todo:
        try:
            with db.session_scope() as session:
                gone = apply(session, settings, entry)
        except (LedgerError, ImportFlowError, IngestError) as exc:
            result["failed"].append((entry, str(exc)))
        except Exception as exc:          # 意料之外的：照樣說是哪一條，原文進日誌
            log.exception("照台賬 %s 重做時發生未預期的錯誤", entry["id"])
            result["failed"].append((entry, f"未預期的錯誤（{type(exc).__name__}），詳情見日誌"))
        else:
            result["applied"].append(entry)
            if gone:      # 有才帶這一項：台賬編號 → 重做時因為已經停用（或改了名）而沒有導的序列
                result.setdefault("retired", {})[entry["id"]] = gone
            if entry["op"] == "import":
                _clear_inbox(entry, inboxes)
            continue
        if not skip_failed:
            break
    return result
