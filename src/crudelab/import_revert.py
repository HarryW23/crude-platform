"""撤銷導入：一批導入整批撤回（見 revert_batch）。後台導入記錄的「撤銷」按鈕和 crudelab revert-import 用。"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from .imports import ImportFlowError
from .models import AuditLog, ImportBatch

REVERT_ACTOR = "revert:{id}"


def _later_changes(session: Session, batch: ImportBatch) -> list[str]:
    """之後有沒有別的批次（或定時取數）改過這一批寫的數據點。有的話不能直接撤銷：
    要先撤銷之後的那一批（後進先出），否則不知道該恢復成哪個數。"""
    from .models import Observation, ObservationRevision
    replaced = session.execute(select(ObservationRevision.series_code, ObservationRevision.obs_date,
                                      ObservationRevision.source_code, ObservationRevision.replaced_by).where(
        ObservationRevision.batch_id == batch.id)).all()
    blockers: dict[str, str] = {}
    for code, day, source, by in replaced:
        if by == "config" or by.startswith("revert:"):         # 按配置清理掉的、之前撤銷時記的：不算之後的改動
            continue
        row = session.scalars(select(Observation).where(
            Observation.series_code == code, Observation.obs_date == day, Observation.source_code == source)).first()
        if row is not None and row.batch_id == batch.id:        # 改過、但那一批已經撤銷，又回到這一批的數
            continue
        if row is None or row.batch_id is None:
            label = "定時取數，或之後被刪除"
        else:
            later = session.get(ImportBatch, row.batch_id)
            label = f"#{row.batch_id}（{later.filename}）" if later else f"#{row.batch_id}"
        blockers.setdefault(label, f"{code} {day}")
    mine = set((batch.undo or {}).get("vintage_added", [])) | {m["id"] for m in (batch.undo or {}).get(
        "vintage_modified", [])}
    owned: set[tuple[str, date]] | None = None             # 現在還算這一批的數據點（用到時才查）
    for later in session.scalars(select(ImportBatch).where(ImportBatch.id > batch.id,
                                                           ImportBatch.status == "committed")):
        label = f"#{later.id}（{later.filename}）"
        touched = {m["id"] for m in (later.undo or {}).get("vintage_modified", [])}
        if touched & mine:
            blockers.setdefault(label, "按期保存的數據")
        # 之後的批次選了「改用文件裡的」、把手填的數換成了這一批的數（文件一樣時，數據點仍算這一批的）：
        # 先撤這一批的話，文件的數刪了、手填的又不在，那幾天就沒有數了。手填的要靠撤銷之後那一批放回來
        replaced_manual = (later.undo or {}).get("manual_removed", [])
        if replaced_manual:
            if owned is None:
                owned = {(code, day) for code, day in session.execute(select(
                    Observation.series_code, Observation.obs_date).where(Observation.batch_id == batch.id))}
            hit = next((m for m in replaced_manual
                        if (m["series_code"], date.fromisoformat(m["obs_date"])) in owned), None)
            if hit is not None:
                blockers.setdefault(label, f"{hit['series_code']} {hit['obs_date']}：那一批用這裡的數換掉了手動錄入的")
    return [f"{who}（例如 {what}）" for who, what in blockers.items()]


def revert_batch(session: Session, batch_id: int, actor: str = "local", dry_run: bool = False) -> dict:
    """撤銷一次導入：這一批新加的數據點刪掉，它覆蓋掉的舊值恢復回來，按期保存的記錄也還原。

    入庫時選了「改用文件裡的」而移除的手動錄入，也原樣放回去（之後又手填過的不動）。
    全程留記錄、可以追溯：被撤銷的值記進修訂記錄（replaced_by = revert:批次號），按時點（as_of）查詢
    撤銷之前的那段時間，仍然看得到當時用的數；操作日誌記一條 revert_import；批次標成 reverted，原文件保留。
    之後有別的批次改過同樣的數據點時拒絕（要先撤銷之後的那一批），不猜該恢復成哪個數。
    dry_run：只回傳會改動多少，不改。"""
    from .ingest import utcnow
    from .models import Observation, ObservationRevision, ObservationVintage, Series
    from .schema import RescaleRule
    batch = session.get(ImportBatch, batch_id)
    if batch is None:
        raise ImportFlowError(f"找不到導入批次 {batch_id}")
    if batch.status == "reverted":
        raise ImportFlowError(f"批次 {batch_id} 已經在 {batch.reverted_at:%Y-%m-%d %H:%M} 撤銷過")
    if batch.status != "committed":
        raise ImportFlowError(f"批次 {batch_id} 還沒有入庫（只預覽過），不用撤銷")
    vintage_rows = session.scalar(select(func.count()).select_from(ObservationVintage).where(
        ObservationVintage.batch_id == batch_id))
    if batch.undo is None and vintage_rows:
        raise ImportFlowError(f"批次 {batch_id} 是在有撤銷功能之前導入的，按期保存的數據（{vintage_rows} 行）"
                              "沒有撤銷記錄，沒辦法準確還原；請用正確的文件重新導入來改正")
    blockers = _later_changes(session, batch)
    if blockers:
        raise ImportFlowError(f"批次 {batch_id} 寫的數據之後又被改過：{'；'.join(blockers[:3])}"
                              f"{' 等' if len(blockers) > 3 else ''}。要先撤銷之後的那一批（後進先出），"
                              "否則不知道該恢復成哪個數")
    current = list(session.scalars(select(Observation).where(Observation.batch_id == batch_id)))
    undo = batch.undo or {}
    added_ids = undo.get("vintage_added", [])
    modified = undo.get("vintage_modified", [])
    manual_gone = undo.get("manual_removed", [])           # 這一批入庫時選了「改用文件裡的」而移除的手動錄入
    back = [m for m in manual_gone if session.scalars(select(Observation.id).where(
        Observation.series_code == m["series_code"], Observation.obs_date == date.fromisoformat(m["obs_date"]),
        Observation.source_code == m["source_code"])).first() is None]      # 之後又手填過的不動
    counts = {"restored": 0, "removed": 0, "vintage_removed": 0, "vintage_restored": len(modified),
              "manual_restored": len(back)}
    # 這一批寫入時覆蓋掉的舊值：修訂記錄裡在這一批寫入的那一刻被取代的那條（不是撤銷時記的）。
    # 寫入時刻用批次記下的；之前的版本沒記，用各點的更新時間（沒被撤銷恢復過時就是寫入時刻）。一次查完
    written = datetime.fromisoformat(undo["written_at"]) if undo.get("written_at") else None
    moments = {written} if written else {o.updated_at for o in current}
    overwritten: dict[tuple, ObservationRevision] = {}
    for rev in session.scalars(select(ObservationRevision).where(
            ObservationRevision.replaced_at.in_(moments), ObservationRevision.replaced_by.not_like("revert:%"),
            ObservationRevision.series_code.in_({o.series_code for o in current}))) if current else []:
        overwritten.setdefault((rev.series_code, rev.obs_date, rev.source_code, rev.replaced_at), rev)
    previous: dict[int, ObservationRevision | None] = {}
    for obs in current:
        previous[obs.id] = overwritten.get((obs.series_code, obs.obs_date, obs.source_code, written or obs.updated_at))
        counts["restored" if previous[obs.id] is not None else "removed"] += 1
    rows = list(session.scalars(select(ObservationVintage).where(ObservationVintage.id.in_(added_ids)))) \
        if added_ids else []
    counts["vintage_removed"] = len(rows)
    plan: dict = {**counts, "series": sorted({o.series_code for o in current})}
    if dry_run:
        return {"batch_id": batch_id, "filename": batch.filename, "dry_run": True, **plan}

    now = utcnow()
    who = REVERT_ACTOR.format(id=batch_id)
    if current:             # 被撤銷的值記進修訂記錄（批量寫：一批可能有二十多萬個點）
        session.execute(insert(ObservationRevision), [
            {"series_code": o.series_code, "obs_date": o.obs_date, "source_code": o.source_code, "value": o.value,
             "batch_id": o.batch_id, "source_ref": o.source_ref, "recorded_at": o.updated_at, "replaced_at": now,
             "replaced_by": who} for o in current])
    gone = [obs.id for obs in current if previous[obs.id] is None]           # 這一批新加的點
    # 恢復的舊值可能是換算規則（rescale）加上之前入庫的原始值：規則只在新加時換算一次已入庫的點，
    # 這裡放回去的要再過一遍規則，不然百分數序列裡會留下一個 0.63
    rules = {code: [RescaleRule(**r) for r in stored] for code, stored in session.execute(select(
        Series.code, Series.rescale).where(Series.code.in_({o.series_code for o in current}))) if stored} \
        if current else {}
    for obs in current:
        old = previous[obs.id]
        if old is not None:                                  # 這一批覆蓋掉的舊值
            value = old.value
            for rule in rules.get(obs.series_code, []):
                if rule.applies(obs.obs_date, value):
                    value *= rule.factor
                    break
            obs.value, obs.batch_id, obs.source_ref, obs.updated_at = value, old.batch_id, old.source_ref, now
    session.flush()
    for i in range(0, len(gone), 5000):
        session.execute(delete(Observation).where(Observation.id.in_(gone[i:i + 5000])),
                        execution_options={"synchronize_session": False})
    vintage_gone = [r.id for r in rows]
    for i in range(0, len(vintage_gone), 5000):
        session.execute(delete(ObservationVintage).where(ObservationVintage.id.in_(vintage_gone[i:i + 5000])),
                        execution_options={"synchronize_session": False})
    session.expire_all()
    for m in back:                                           # 手動錄入的放回去（錄入時間照舊，更新時間是現在）
        session.add(Observation(series_code=m["series_code"], obs_date=date.fromisoformat(m["obs_date"]),
                                source_code=m["source_code"], value=m["value"], source_ref=m["source_ref"],
                                created_at=datetime.fromisoformat(m["created_at"]), updated_at=now))
    restored_keys = {(m["series_code"], m["obs_date"], m["source_code"]) for m in back}
    for v in undo.get("manual_vintage_removed", []):
        if (v["series_code"], v["obs_date"], v["source_code"]) in restored_keys:
            session.add(ObservationVintage(
                series_code=v["series_code"], obs_date=date.fromisoformat(v["obs_date"]), source_code=v["source_code"],
                vintage=date.fromisoformat(v["vintage"]), value=v["value"], source_ref=v["source_ref"],
                created_at=datetime.fromisoformat(v["created_at"]),
                confirmed_at=date.fromisoformat(v["confirmed_at"]) if v["confirmed_at"] else None))
    for m in modified:
        kept = session.get(ObservationVintage, m["id"])
        if kept is not None:
            kept.value, kept.batch_id, kept.source_ref = m["value"], m["batch_id"], m["source_ref"]
            kept.confirmed_at = date.fromisoformat(m["confirmed_at"]) if m["confirmed_at"] else None
    batch.status, batch.reverted_at, batch.reverted_by = "reverted", now, actor
    batch.stats = {**(batch.stats or {}), "reverted": counts}
    session.add(AuditLog(actor=actor, action="revert_import", entity="import_batch", entity_id=str(batch_id),
                         detail={"filename": batch.filename, **plan}))
    session.flush()
    return {"batch_id": batch_id, "filename": batch.filename, "dry_run": False, **plan}
