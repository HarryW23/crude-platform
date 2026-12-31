"""文件導入服務：保存原文件 → 預覽 → 確認後入庫。後台和命令行共用。"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, ledger
from .config import normalize_alias
from .connectors.excel import SheetPreview, parse_workbook
from .import_checks import consistency_warnings, quality_warnings, scale_warnings, screen
from .ingest import Obs, write_observations
from .models import (
    AuditLog,
    DataSource,
    ImportBatch,
    KplerTradeList,
    Observation,
    ObservationRevision,
    ObservationVintage,
    Series,
    SeriesAlias,
)
from .settings import Settings


class ImportFlowError(ValueError):
    pass


class ImportHoldError(ImportFlowError):
    """入庫時才查出來的要先核對的問題（人工指定了列的對應，預覽時這些列還沒有數據可查）。
    hold：這些問題，頁面據此列出來、要求勾選確認。"""

    def __init__(self, message: str, hold: list[str]):
        super().__init__(message)
        self.hold = hold


class UnrecognizedFile(ImportFlowError):
    """數據源寫「自動識別」，文件內容卻看不出來自哪個數據源。頁面上讓人選；收件夾沒人可問，不收
    （見 jobs._import_folder）。"""


CONTRACTS_HEADER = "日期,序列代碼,RIC,到期日,合約月"      # scripts/lseg_export.py 寫的合約對照文件的表頭
AUTO = "auto"                 # 數據源寫 auto：按文件內容認（見 detect_source）
REUTERS, MOMR, OTHER = "reuters_xls", "opec_momr", "excel_other"
MOMR_TEMPLATE_SHEETS = {"貼上", "手填"}                # 平台給的 OPEC 月報產量導入模板的兩張工作表
LSEG_CODE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
OTHER_SOURCE_MIN = 3          # 這麼多條以上的序列以前都記在別的數據源名下、又佔這個文件的一半以上：多半是數據源選錯了


def is_lseg_export(content: bytes, filename: str) -> bool:
    """路透導出腳本（scripts/lseg_export.py）寫的 CSV：表頭第一格是「日期」，其餘每一格都是序列代碼的寫法。"""
    if not filename.lower().endswith(".csv"):
        return False
    head = content.lstrip(b"\xef\xbb\xbf").split(b"\n", 1)[0].decode("utf-8", "replace").strip().split(",")
    return len(head) >= 2 and head[0].strip() == "日期" and all(LSEG_CODE.match(c.strip()) for c in head[1:])


def detect_source(stored: Path, content: bytes, filename: str, previews: list[SheetPreview]) -> str | None:
    """文件本身看得出來自哪個數據源的：鋼聯終端導出的表（左上角「钢联数据」）、Kpler 終端下載的表（工作表名）、
    OPEC 月報 PDF 和導入模板、路透導出腳本寫的 CSV。看不出來的（自己整理的 Excel）回傳 None。"""
    from .connectors import mysteel
    from .connectors.kpler import is_sheet as is_kpler_sheet
    if mysteel.is_export(stored):
        return mysteel.SOURCE
    if any(is_kpler_sheet(p.name) for p in previews):
        return "kpler_xls"
    from .connectors import iea_omr
    if iea_omr.is_omr_page(stored) or iea_omr.is_omr_pdf(stored):
        return iea_omr.SOURCE
    if stored.suffix.lower() == ".pdf" or MOMR_TEMPLATE_SHEETS <= {p.name.strip() for p in previews}:
        return MOMR                                  # 月報 PDF，或者平台給的月報產量導入模板（工作表「貼上」「手填」）
    if is_lseg_export(content, filename):
        return REUTERS
    return None


def _known_workbook(stored: Path) -> bool:
    """Excel 文件本身看得出是鋼聯導出、Kpler 的表或 OPEC 月報產量模板（和 detect_source 同一套規則，
    只是不用先把整個文件讀出來）。這些文件的附表、備註裡碰巧有船名、狀態之類的表頭，也不拿去認赴華逐筆清單。"""
    if stored.suffix.lower() not in (".xlsx", ".xlsm"):
        return False
    from openpyxl import load_workbook

    from .connectors import mysteel
    from .connectors.kpler import is_sheet as is_kpler_sheet
    try:
        wb = load_workbook(stored, read_only=True)
    except Exception:                 # 打不開的文件交給一般的導入流程去報錯
        return False
    try:
        names = {ws.title.strip() for ws in wb.worksheets}
    finally:
        wb.close()
    return (any(is_kpler_sheet(n) for n in names) or MOMR_TEMPLATE_SHEETS <= names
            or mysteel.is_export(stored))


def _read_snapshot(stored: Path, content: bytes, filename: str):
    """不進序列、另存快照的兩種文件：Kpler 到港表（按日匯總）和 Kpler 逐筆清單。都不是回傳 None，走一般的導入流程。
    先按原有的規則認已知的數據源（路透導出、到港表、鋼聯、Kpler 的表、OPEC 模板），都不是才按表頭去認逐筆清單。
    是、但內容不能用的拋 ArrivalFileError。"""
    from .connectors import kpler_arrivals, kpler_trades
    if is_lseg_export(content, filename):
        return None
    arrival = kpler_arrivals.read(stored, filename)
    if arrival is not None or _known_workbook(stored):
        return arrival
    return kpler_trades.read(stored)


def _check_source(chosen: str, detected: str | None) -> None:
    """選的數據源和文件對不上就拒絕：記錯數據源不是小事——同一條序列同一天，幾個來源按優先級取一個，
    路透的文件記到鋼聯名下會蓋住路透以後的更新，還憑空多出一套數據。"""
    if detected == chosen:
        return
    if detected == REUTERS and chosen in (OTHER, "demo"):
        # 表頭是「日期」加序列代碼的 CSV 不一定是路透導出的（自己照代碼整理的表也長這樣）：明確選了「其他 Excel」或
        # 演示數據就照辦。真是路透的文件，下面「以前都記在別的數據源名下」那一關會攔住
        return
    wrong = {
        "mysteel_xls": "這是鋼聯數據終端導出的表，數據源要選「鋼聯數據（Excel 導出）」",
        "kpler_xls": "這是 Kpler 終端下載的表，數據源要選「Kpler（終端下載）」",
        MOMR: "這是 OPEC 月報（PDF 或平台的月報產量導入模板），數據源要選「OPEC 月報（二手來源）」",
        REUTERS: "這是路透導出腳本寫的文件（表頭是「日期」加序列代碼），數據源要選「路透（Excel 整理）」",
        "iea_omr": "這是 IEA 月報（官網頁或完整 PDF），數據源要選「IEA 月報（官網公開頁）」",
    }
    if detected is not None:
        raise ImportFlowError(wrong[detected])
    if chosen == "mysteel_xls":
        raise ImportFlowError("數據源選了「鋼聯數據（Excel 導出）」，但這個文件不是鋼聯數據終端導出的表"
                              "（導出的表左上角是「钢联数据」；文件不要改，原樣上傳）")
    if chosen == "kpler_xls":
        raise ImportFlowError("數據源選了「Kpler（終端下載）」，但這個文件不是 Kpler 終端下載的表（工作表名應該像 "
                              "World monthly exports (Crude-Co… 或 SoH Crossing，文件名不要改）")


def _stale_export(session: Session, content: bytes) -> list[str]:
    """路透導出的文件裡有平台已經改名或刪掉的序列代碼：導出那台機器上的 lseg_rics.txt 是舊的。
    要提醒：代碼沒變、只換了 RIC 的序列（例如換成不複權的連續合約），舊清單取到的還是舊 RIC 的數，平台看不出來。"""
    head = content.lstrip(b"\xef\xbb\xbf").split(b"\n", 1)[0].decode("utf-8", "replace").strip().split(",")
    active = set(session.scalars(select(Series.code).where(Series.active)))
    stale = [c.strip() for c in head[1:] if c.strip() not in active]
    if not stale:
        return []
    shown = "、".join(stale[:4]) + (f" 等 {len(stale)} 個" if len(stale) > 4 else "")
    return [f"這個文件是用舊的序列清單導出的：{shown} 在平台裡已經改名或刪掉了。把倉庫裡最新的 scripts/lseg_rics.txt "
            "拷到導出那台機器再導；不換的話，代碼沒變但 RIC 換過的序列取到的還是舊 RIC 的數"]


def _other_source_hold(session: Session, source_code: str, observations: list[Obs]) -> list[str]:
    """這個文件裡的序列，以前的數據都記在別的文件數據源名下、這個數據源名下一個點都沒有：多半是數據源選錯了。
    序列第一次有數據、或者只有零星幾條是這樣（同一條數據兩個數據商都有）不算。"""
    codes = {o.series_code for o in observations}
    if not codes:
        return []
    files = {s.code: s.name for s in session.scalars(select(DataSource).where(DataSource.kind == "excel"))
             if s.code != "demo"}
    seen: dict[str, set[str]] = {}
    for code, source in session.execute(select(Observation.series_code, Observation.source_code).where(
            Observation.series_code.in_(codes)).distinct()):
        seen.setdefault(code, set()).add(source)
    moved = sorted(c for c, sources in seen.items() if source_code not in sources and sources & set(files))
    if len(moved) < OTHER_SOURCE_MIN or len(moved) * 2 < len(codes):
        return []
    count: dict[str, int] = {}
    for c in moved:
        for source in seen[c] & set(files):
            count[source] = count.get(source, 0) + 1
    usual = files[max(count, key=lambda k: count[k])]
    shown = "、".join(moved[:4]) + (f" 等 {len(moved)} 條" if len(moved) > 4 else "")
    return [f"數據源可能選錯了：這個文件裡有 {len(moved)} 條序列（{shown}）以前的數據都記在「{usual}」名下，"
            f"這次要記到「{files.get(source_code, source_code)}」名下。記錯了會憑空多出一套數據，"
            "還可能蓋住原來那個數據源以後的更新。確實是第一次從這個數據源導入這些序列才繼續"]


def make_resolver(session: Session):
    """表頭 → 序列。指向已停用序列的別名不算數（否則整個文件會因為一列而入不了庫）。"""
    active = set(session.scalars(select(Series.code).where(Series.active)))
    table = {a.alias_norm: a.series_code for a in session.scalars(select(SeriesAlias)) if a.series_code in active}
    return lambda label: table.get(normalize_alias(label))


def _duplicates(previews: list[SheetPreview], mapping: dict[str, str | None] | None) -> list[str]:
    seen: dict[str, list[str]] = {}
    for sheet in previews:
        for col in sheet.columns:
            code = mapping.get(col.key, col.series_code) if mapping is not None else col.series_code
            if code:
                seen.setdefault(code, []).append(f"{sheet.name} {col.ref}")
    return [f"{code} 被多處對應：{'；'.join(refs)}（日期重疊時以後面的為準）"
            for code, refs in seen.items() if len(refs) > 1]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _older_report(session: Session, observations: list[Obs], vintage: date | None) -> str | None:
    """這份報告比庫裡已有的舊時，預覽裡說一聲：按期保存的序列，每個點的最新值取報告期最新的那一期，
    所以補導舊報告只進歷史、不改最新值，上傳順序不影響結果。"""
    if vintage is None or not observations:
        return None
    from .models import ObservationVintage
    codes = {o.series_code for o in observations}
    newest: dict[tuple[str, date], date] = {}
    for code, day, issue in session.execute(select(
            ObservationVintage.series_code, ObservationVintage.obs_date, ObservationVintage.vintage).where(
            ObservationVintage.series_code.in_(codes), ObservationVintage.vintage > vintage)):
        newest[code, day] = max(issue, newest.get((code, day), issue))
    hit = [newest[o.series_code, o.obs_date] for o in observations if (o.series_code, o.obs_date) in newest]
    if not hit:
        return None
    return (f"這份報告（報告期 {vintage}）比庫裡已有的舊（庫裡最新到 {max(hit)}）："
            f"{len(hit)} 個數據點已經有更新一期的數，入庫後只記進各期的歷史，最新值不變。上傳順序不影響結果")


CONFLICT_POINTS = 20          # 預覽裡每條序列最多列出這麼多個不一樣的點（最近的）


def manual_conflicts(session: Session, observations: list[Obs]) -> tuple[list[dict], dict[str, list[Observation]]]:
    """文件裡的數和後台手動錄入的不一樣的地方。

    手動錄入的優先級最高：導入之後平台照樣用手填的，文件裡的新數不會被採用，也不會有任何提示。
    手填的可能是有意的更正（文件裡那個數是錯的），也可能是當時臨時填的、現在數據商已經給了正式的數：
    平台分不出來，所以列出來由人決定。回傳（給預覽看的清單, 序列 → 有衝突的手動錄入記錄）。"""
    import math
    wanted: dict[tuple[str, date], float] = {(o.series_code, o.obs_date): o.value for o in observations}
    codes = {code for code, _ in wanted}
    if not codes:
        return [], {}
    manual = set(session.scalars(select(DataSource.code).where(DataSource.kind == "manual")))
    rows: dict[str, list[Observation]] = {}
    for obs in session.scalars(select(Observation).where(Observation.source_code.in_(manual),
                                                         Observation.series_code.in_(codes))):
        new = wanted.get((obs.series_code, obs.obs_date))
        if new is not None and not math.isclose(obs.value, new, rel_tol=1e-9, abs_tol=1e-12):
            rows.setdefault(obs.series_code, []).append(obs)
    names = {code: name for code, name in session.execute(
        select(Series.code, Series.name_zh).where(Series.code.in_(list(rows))))} if rows else {}
    out = []
    for code in sorted(rows):
        rows[code].sort(key=lambda o: o.obs_date)
        out.append({"series_code": code, "name_zh": names.get(code, code), "count": len(rows[code]),
                    "first_date": rows[code][0].obs_date.isoformat(), "last_date": rows[code][-1].obs_date.isoformat(),
                    "points": [{"date": o.obs_date.isoformat(), "manual": o.value,
                                "file": wanted[(o.series_code, o.obs_date)],
                                "entered_at": o.updated_at.isoformat() if o.updated_at else None}
                               for o in rows[code][-CONFLICT_POINTS:][::-1]]})
    return out, rows


def _conflict_warning(conflicts: list[dict]) -> str:
    total = sum(c["count"] for c in conflicts)
    names = "、".join(c["name_zh"] for c in conflicts[:4]) + (" 等" if len(conflicts) > 4 else "")
    return (f"有 {total} 個數據點和後台手動錄入的不一樣（{len(conflicts)} 條序列：{names}）。手動錄入的優先，"
            "不處理的話平台繼續用手填的數、文件裡的不會被採用；可以逐條序列選「改用文件裡的」")


def _replace_manual(session: Session, rows: dict[str, list[Observation]], codes: list[str], actor: str,
                    now, undo: dict) -> int:
    """「改用文件裡的」：把這些序列裡有衝突的手動錄入記錄移除，文件裡的數就成了平台採用的值。
    手填的舊值記進修訂記錄（按時點查詢仍看得到），也記進這一批的撤銷記錄：撤銷這次導入時原樣放回去。"""
    removed = 0
    for code in codes:
        for obs in rows.get(code, []):
            session.add(ObservationRevision(
                series_code=obs.series_code, obs_date=obs.obs_date, source_code=obs.source_code, value=obs.value,
                batch_id=obs.batch_id, source_ref=obs.source_ref, recorded_at=obs.updated_at,
                replaced_at=now, replaced_by=actor))
            undo.setdefault("manual_removed", []).append({
                "series_code": obs.series_code, "obs_date": obs.obs_date.isoformat(), "source_code": obs.source_code,
                "value": obs.value, "source_ref": obs.source_ref, "created_at": obs.created_at.isoformat()})
            for row in session.scalars(select(ObservationVintage).where(      # 按期保存的序列：手填的各期也一起移除
                    ObservationVintage.series_code == obs.series_code, ObservationVintage.obs_date == obs.obs_date,
                    ObservationVintage.source_code == obs.source_code)):
                undo.setdefault("manual_vintage_removed", []).append({
                    "series_code": row.series_code, "obs_date": row.obs_date.isoformat(),
                    "source_code": row.source_code, "vintage": row.vintage.isoformat(), "value": row.value,
                    "source_ref": row.source_ref, "created_at": row.created_at.isoformat(),
                    "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None})
                session.delete(row)
            session.delete(obs)
            removed += 1
    return removed


def _mysteel_units(session: Session, previews: list[SheetPreview], meta: dict[str, dict[str, str]],
                   mapping: dict[str, str | None] | None = None) -> tuple[list[str], list[str]]:
    """鋼聯導出的表如果帶了「單位」「頻率」兩行說明，和平台裡對應序列的設定核對。
    回傳（對不上的：不能直接導入，核對平台 / 沒法核對的：只是說明）。導出時沒勾這兩行就沒有可核對的。
    mapping：入庫時人工指定的對應（列 → 序列），沒指定的列用自動識別的。"""
    from .connectors.mysteel import FREQUENCIES, UNITS
    from .zh import to_simplified
    chosen = {col.label.strip(): (mapping or {}).get(col.key, col.series_code) for p in previews for col in p.columns}
    hit = {label: code for label, code in chosen.items() if code}
    rows = {r.code: r for r in session.scalars(select(Series).where(Series.code.in_(set(hit.values()))))} if hit else {}
    wrong, unknown = [], []
    for name, code in hit.items():
        info, row = meta.get(name, {}), rows.get(code)
        if row is None:
            continue
        unit = to_simplified(info.get("unit", "")).replace(" ", "")
        if unit and unit not in UNITS:
            unknown.append(f"{code}：文件裡寫的單位是「{info['unit']}」，平台不認得這個寫法，沒有核對單位"
                           f"（平台裡這條序列是 {row.unit_code}）")
        elif unit and UNITS[unit] != row.unit_code:
            wrong.append(f"{code}（{row.name_zh}）：文件裡的單位是「{info['unit']}」，"
                         f"平台裡這條序列是 {row.unit_code}，對不上：數值不能直接用，先核對是不是認錯了指標")
        frequency = FREQUENCIES.get(to_simplified(info.get("frequency", "")).strip())
        if frequency and frequency != row.frequency:
            wrong.append(f"{code}（{row.name_zh}）：文件裡是「{info['frequency']}」度數據，"
                         f"平台裡這條序列是 {row.frequency}，對不上：先核對是不是認錯了指標")
    return wrong, unknown


def _hold_items(session: Session, source_code: str, observations: list[Obs], previews: list[SheetPreview],
                stored: Path, mysteel_file: bool,
                mapping: dict[str, str | None] | None = None) -> tuple[list[str], list[str]]:
    """要先核對才能入庫的問題（hold）：疑似數據源選錯、單位（量級）不對、和庫裡已有的數對不上、鋼聯的單位或頻率
    對不上。預覽和入庫用同一套：入庫時人工指定了對應的列，預覽時還沒有數據可查，要在入庫前按實際要寫的數據再查一遍。
    回傳（要先核對的問題, 只是說明的提醒）。"""
    hold = _other_source_hold(session, source_code, observations)
    hold += scale_warnings(session, observations)
    checked = observations
    if source_code == "iea_omr":
        # IEA 月報的季度表（供需平衡、分國需求）不做「舊日子和庫裡差太多」這一項：各期之間歷史大改是真的修訂
        # （沙特需求改過口徑、安哥拉退出 OPEC 後非洲供應的歸類變了），每一期各存各的，補導舊報告不該被攔。
        # 月度表（庫存、各國產量、煉廠加工量、OPEC+ 表）照樣查。
        # 俄羅斯出口表（Table 18）例外：IEA 半年後會把成品油出口整體上修 0.3–0.5（2024-01 那期對 2024-07 那期
        # 差 12–20%），也是真的修訂；它怕的是月份標籤印錯（2025-03 那期整體早了一個月），那個在讀表時直接查
        # （iea_tables.read_russia：最後一行必須是發佈月的前一個月），合計 = 原油 + 成品油也在那裡查
        monthly = set(session.scalars(select(Series.code).where(Series.frequency == "monthly")))
        checked = [o for o in observations if o.series_code in monthly and not o.series_code.startswith("IEA_RU_EXP_")]
    hold += consistency_warnings(session, checked)
    notes: list[str] = []
    if mysteel_file:
        from .connectors import mysteel
        mismatched, notes = _mysteel_units(session, previews, mysteel.metadata(stored), mapping)
        hold += mismatched
    return hold, notes


ALL_SCREENED = "文件裡認出的 {n} 個數據點全部被排除（價格為 0、data_from 之前或 bad_days，見提醒），沒有能入庫的數據"


def nothing_importable(preview: dict) -> str | None:
    """整個文件沒有任何能入庫的數據時，回傳原因（給人看）；有就回傳 None。
    這種文件不能算「導入成功」：格式變了、每天都「成功」卻沒有數據，要很久才會被發現。
    認出了數據點、但全部被篩掉的（例如全是 0）也一樣。"""
    if preview.get("arrivals"):                # Kpler 到港表：沒有列對應，看有沒有讀到數
        return None if preview.get("importable") else "Kpler 到港表裡沒有數據"
    usable = [c for sheet in preview["sheets"] for c in sheet["columns"] if c.get("series_code") and c.get("n_values")]
    if usable and preview.get("importable", 1) == 0:
        return ALL_SCREENED.format(n=sum(c["n_values"] for c in usable))
    if usable:
        return None
    reasons = [f"{sheet['name']}：{sheet['note'] or sheet['layout']}" for sheet in preview["sheets"]]
    return "文件裡沒有能自動入庫的數據" + (f"（{'；'.join(reasons)}）" if reasons else "")


def _require_file_source(session: Session, source_code: str) -> None:
    source = session.get(DataSource, source_code)
    if source is None or source.kind != "excel":
        raise ImportFlowError(f"數據源 {source_code} 不能用於文件導入")


def _preview_arrivals(session: Session, arrival, filename: str, digest: str, stored: Path, source_code: str,
                      actor: str, vintage: date | None) -> dict:
    """Kpler 到港表的預覽：和一般預覽同樣的形狀（頁面、命令行、收件夾共用），只是沒有列對應，概況寫在提醒裡。"""
    from . import arrivals
    if source_code not in (AUTO, arrivals.SOURCE):
        raise ImportFlowError("這是 Kpler 終端下載的表，數據源要選「Kpler（終端下載）」")
    _require_file_source(session, arrivals.SOURCE)
    from . import cargo
    from .connectors.kpler_trades import TradeList
    meta: dict = {arrivals.MARK: arrival.split}
    hold: list[str] = []
    if isinstance(arrival, TradeList):
        # 清單要和庫裡一份按船貨狀態的到港表逐日對得上、或者差得很少才收（下載時間取自那份表），不收的說明差在哪
        found = cargo.match(session, arrival)
        if found is None or not found.accepted:
            raise ImportFlowError(cargo.refusal(session, arrival, found))
        info, warnings = cargo.describe(arrival, found)
        meta[arrivals.EXPECTED] = found.anchor.id     # 入庫時要還是對着這一份表（cargo.store）
    else:
        info, warnings, hold = arrivals.describe(session, arrival)
        warnings += hold
    batch = ImportBatch(source_code=arrivals.SOURCE, filename=filename, sha256=digest, stored_path=str(stored),
                        status="previewed", created_by=actor, vintage=None, mapping=meta)
    batch.stats = {"hold": hold} if hold else None          # 入庫時（commit_batch）據此要求確認
    session.add(batch)
    session.flush()
    earlier = session.scalars(select(ImportBatch.id).where(
        ImportBatch.sha256 == digest, ImportBatch.status == "committed")).all()
    if earlier and isinstance(arrival, TradeList):
        anchors = {t.anchor_id for t in session.scalars(select(KplerTradeList).where(
            KplerTradeList.batch_id.in_(earlier)))}
        warnings.append(f"同一個文件之前已導入過（批次 {', '.join(map(str, earlier))}）。"
                        + ("那一次記在另一份日表名下，這一次記到上面這一份名下"
                           if anchors and meta[arrivals.EXPECTED] not in anchors else
                           "再導入不會算兩遍，也不用重複導"))
    elif earlier:
        warnings.append(f"同一個文件之前已導入過（批次 {', '.join(map(str, earlier))}），"
                        "再導入會多存一份一樣的快照，不用重複導")
    if vintage is not None:
        warnings.append("填了報告發佈日期，但到港表和逐筆清單按下載日 / 快照時間記，報告期不會起作用")
    return {"batch_id": batch.id, "filename": filename, "source_code": arrivals.SOURCE,
            "source_name": getattr(session.get(DataSource, arrivals.SOURCE), "name", arrivals.SOURCE),
            "source_detected": True, "vintage": None, "importable": len(arrival.points),
            "hold": hold,           # 單位沒法確定、千噸版和千桶版對不上：收件夾不自動收，人看過預覽才能確認
            "manual_conflicts": [], "sheets": [], "warnings": warnings, "arrivals": info}


def _commit_arrivals(session: Session, batch: ImportBatch, actor: str) -> dict:
    from . import arrivals
    from .connectors.kpler_arrivals import ArrivalFileError
    try:
        parsed = arrivals.read_stored(batch)
    except ArrivalFileError as exc:
        raise ImportFlowError(str(exc)) from exc
    if parsed is None:
        raise ImportFlowError(f"批次 {batch.id} 的原文件讀不出 Kpler 到港表了，沒有入庫；請重新上傳、預覽")
    from . import cargo
    from .connectors.kpler_trades import TradeList
    mapping = batch.mapping or {}
    if parsed.split != mapping.get(arrivals.MARK):
        raise ImportFlowError(f"批次 {batch.id} 的原文件重讀出來和預覽時不是同一種表，沒有入庫；請重新上傳、預覽")
    if isinstance(parsed, TradeList):
        try:
            batch.stats = cargo.store(session, batch, parsed, mapping.get(arrivals.EXPECTED))
        except ValueError as exc:
            raise ImportFlowError(str(exc)) from exc
        built = cargo.rebuild(session, parsed.zone, [batch.stats["arrivals"]["anchor"]])
    else:
        batch.stats = arrivals.store(session, batch, parsed)
        built = None
        if parsed.unit == "kb" and parsed.split in ("grade", "crude_quality"):
            built = cargo.rebuild(session, parsed.zone)  # 品質分類是從這兩種表裡推的：每一次下載的品質拆分都重算
    note = cargo.status_note(built)
    if note:
        batch.stats = {**batch.stats, "notes": [note]}
    batch.status = "committed"
    session.add(AuditLog(actor=actor, action="import", entity="import_batch", entity_id=str(batch.id),
                         detail={"filename": batch.filename, **batch.stats}))
    return {"batch_id": batch.id, **batch.stats, "unmapped": [], "warnings": [note] if note else []}


def preview_file(session: Session, settings: Settings, content: bytes, filename: str,
                 source_code: str, actor: str = "local", vintage: date | None = None,
                 fallback_source: str | None = None) -> dict:
    """vintage：機構報告的發佈日期。補錄歷史報告（例如 2025 年 3 月那一期 STEO）時填，
    按期保存的序列會記成那一期；不填就是今天。
    fallback_source：數據源寫 auto、文件內容又認不出來時用這個數據源。只給照台賬重做用（當時記在哪個數據源名下，
    重做還記在哪）；平時認不出來就是認不出來，頁面上讓人選，收件夾不收。"""
    if source_code != AUTO:
        _require_file_source(session, source_code)
    if content.lstrip(b"\xef\xbb\xbf").startswith(CONTRACTS_HEADER.encode()):
        raise ImportFlowError("這是路透導出時順便寫的合約對照文件（_contracts.csv），不是行情數據，不用導入；"
                              "用 crudelab verify-rolls 文件名 核對換月規則")
    digest = hashlib.sha256(content).hexdigest()
    safe_name = re.sub(r"[^\w.\-]+", "_", Path(filename).name)[-120:] or "upload"
    stored = settings.raw_dir / digest[:2] / f"{digest[:16]}_{safe_name}"
    stored.parent.mkdir(parents=True, exist_ok=True)
    if not stored.exists() or stored.stat().st_size != len(content) or _sha256(stored) != digest:
        # 先寫到同一個目錄的臨時文件再改名：直接寫的話，同時上傳同一個文件的另一個進程會讀到寫了一半的；
        # 已經有同名文件但大小不對（上次寫到一半斷了）也重寫，不然以後每次上傳這個文件讀到的都是殘缺的；
        # 大小一樣、內容壞了的（磁盤上壞了幾個字節）也重寫：備份發現原始文件損壞時讓人「重新導入原文件」，靠的就是這裡
        fd, tmp = tempfile.mkstemp(dir=stored.parent, prefix=".upload-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            os.replace(tmp, stored)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    from .connectors.kpler_arrivals import ArrivalFileError
    try:
        arrival = _read_snapshot(stored, content, filename)
    except ArrivalFileError as exc:
        raise ImportFlowError(str(exc)) from exc
    if arrival is not None:                    # Kpler 到港表、赴華逐筆清單：不進序列，另存快照（arrivals.py、cargo.py）
        return _preview_arrivals(session, arrival, filename, digest, stored, source_code, actor, vintage)
    try:
        previews, observations = parse_workbook(stored, make_resolver(session), {})   # {}：按自動識別取出數據點
    except ValueError as exc:
        raise ImportFlowError(str(exc)) from exc
    cover_note = None
    if vintage is None and stored.suffix.lower() == ".pdf":          # OPEC 月報：報告期取封面上的發佈日期
        from .connectors.momr import publication_date
        vintage = publication_date(stored)
        if vintage is not None:
            cover_note = f"報告期按月報封面上的發佈日期記為 {vintage}（補錄舊月報也不用另填）"
    if vintage is None and stored.suffix.lower() in (".html", ".htm"):   # IEA 月報頁：報告期取頁面上的 Published
        from .connectors.iea_omr import publication_date as iea_published
        vintage = iea_published(stored)
        if vintage is not None:
            cover_note = f"報告期按頁面上的發佈日期（Published）記為 {vintage}（補錄舊報告也不用另填）"
    detected = detect_source(stored, content, filename, previews)
    if source_code == AUTO and detected is None and fallback_source is not None:
        _require_file_source(session, fallback_source)
        source_code = fallback_source
    elif source_code == AUTO:
        if detected is None:
            raise UnrecognizedFile(
                "認不出這個文件來自哪個數據源，請在「數據源」裡選一個：路透上整理出來的表選「路透（Excel 整理）」，"
                "自己整理的表選「其他 Excel 導入」。鋼聯終端導出的表、Kpler 下載的表、OPEC 月報 PDF 和導入模板、"
                "路透導出腳本寫的 CSV 能自動識別")
        source_code = detected
    else:
        _check_source(source_code, detected)
    if source_code == "kpler_xls" and vintage is None:
        # Kpler 的數常往回修訂：按期保存時記成下載那天（文件名裡有），晚下載的蓋早下載的，上傳順序不影響結果。
        # 名字裡沒有日期的（周度庫存那份）照舊記成今天
        from .connectors.kpler import downloaded_on
        vintage = downloaded_on(filename)
    if source_code == "iea_omr" and vintage is None:
        # 認不出是哪一期就不能導：沒有報告期會被當成今天發佈的，把更新的報告的數蓋掉
        from .connectors.iea_omr import date_from_filename
        vintage = date_from_filename(filename)
        if vintage is None:
            raise ImportFlowError(
                "認不出這份 IEA 月報是哪一期的（頁面上的 Published、PDF 第一頁和文件名裡都沒有日期）。"
                "請在「報告發佈日期」裡填上這一期的發佈日再導入")
        cover_note = f"報告期按文件名裡的日期記為 {vintage}"
    # 報告期都定下來以後再查（填的、封面上的、頁面上的、文件名裡的都算）：放在前面的話，文件名裡帶着未來日期的
    # 預覽時查不到，要到入庫那一步才報錯
    today = clock.fixed_day() or date.today()                # 照台賬重做時是當時那一天（見 clock.py）
    if vintage is not None and vintage > today + timedelta(days=1):              # 差一天以內是時區，和入庫時一樣
        raise ImportFlowError(f"報告期 {vintage} 晚於今天：期號是報告的發佈日期")
    batch = ImportBatch(source_code=source_code, filename=filename, sha256=digest,
                        stored_path=str(stored), status="previewed", created_by=actor, vintage=vintage)
    session.add(batch)
    session.flush()
    earlier = session.scalars(select(ImportBatch.id).where(
        ImportBatch.sha256 == digest, ImportBatch.status == "committed")).all()
    warnings = _duplicates(previews, None)
    # OPEC 月報 PDF 的表裡每期都有年度、季度匯總列，跳過是正常的，不提醒
    pdf = stored.suffix.lower() == ".pdf"
    warnings += [f"{p.name}：{p.note}" for p in previews
                 if p.note and "沒有讀入" in p.note and not (pdf and "季度匯總" in p.note)]
    from .connectors import mysteel
    mysteel_file = detected == mysteel.SOURCE
    observations, screened = screen(session, observations, source_code)
    hold, unchecked = _hold_items(session, source_code, observations, previews, stored, mysteel_file)
    warnings += unchecked
    warnings += screened + hold + quality_warnings(settings, observations)
    conflicts, _ = manual_conflicts(session, observations)
    if conflicts:
        warnings.append(_conflict_warning(conflicts))
    if cover_note:
        warnings.append(cover_note)
    if source_code == "iea_omr" and stored.suffix.lower() == ".pdf" and not any(
            p.name == "IEA Table 1" for p in previews):
        warnings.append("這一期的 Table 1（全球供需平衡表）讀不出來：那一頁在 PDF 裡是圖片，沒有文字。"
                        "這一期不導入全球需求、供應和分地區的供需；其他表照常導入")
    older = _older_report(session, observations, vintage)
    if older:
        warnings.append(older)
    if source_code == "iea_omr":
        from .connectors.iea_omr import capacity_plan, drop_known_capacity
        fresh = drop_known_capacity(session, observations, vintage) if stored.suffix.lower() == ".pdf" else observations
        for key, month, now, value, _issue in capacity_plan(session, fresh, vintage):
            was = "沒有值" if now is None else f"{now:g}"
            warnings.append(f"入庫時會更新參數 {key}：從 {month:%Y-%m} 起由 {was} 改為 {value:g} 千桶/日"
                            "（IEA 的可持續產能）")
    if detected == REUTERS:
        warnings += _stale_export(session, content)
    if earlier:
        warnings.append(f"同一個文件之前已導入過（批次 {', '.join(map(str, earlier))}），重複導入不會產生重複數據")
    if vintage is not None:
        vintaged = {c for c, in session.execute(select(Series.code).where(Series.vintaged))}
        hit = {col.series_code for p in previews for col in p.columns if col.series_code}
        if hit and not hit & vintaged:
            warnings.append(f"填了報告期 {vintage}，但這個文件裡認出的序列都不是按期保存的，報告期不會起作用")
    batch.stats = {"hold": hold} if hold else None          # 入庫時（commit_batch）據此要求確認
    return {"batch_id": batch.id, "filename": filename, "source_code": source_code,
            "source_name": getattr(session.get(DataSource, source_code), "name", source_code),
            "source_detected": detected is not None,
            "vintage": vintage.isoformat() if vintage else None, "importable": len(observations),
            "hold": hold,           # 疑似條件或單位錯了：收件夾自動導入時不收，人看過預覽才能確認
            "manual_conflicts": conflicts,      # 和手動錄入不一樣的點：入庫時用 replace_manual 指定哪些序列改用文件裡的
            "sheets": [p.to_dict() for p in previews], "warnings": warnings}


def commit_batch(session: Session, batch_id: int, mapping: dict[str, str | None] | None = None,
                 learn: bool = True, actor: str = "local", replace_manual: list[str] | None = None,
                 accept_hold: bool = False, shown_hold: list[str] | None = None,
                 explicit: dict[str, str | None] | None = None) -> dict:
    """replace_manual：文件裡的數和後台手動錄入的不一樣時（預覽的 manual_conflicts），這些序列改用文件裡的；
    沒列出的序列照舊用手填的。
    accept_hold：預覽裡有要先核對的問題（hold：疑似數據源、單位或篩選條件錯了）時，要明確確認才入庫。
    頁面上是勾選「我核對過了」，命令行是 --accept-hold；不管從哪裡入庫都要過這一關。
    mapping 指定了對應時，按實際要寫的數據再查一遍 hold：有預覽裡沒列出過的問題就不入庫（ImportHoldError 帶着
    這些問題），看過、確認了再入庫。
    shown_hold：頁面上已經列給人看過的問題（頁面每次都傳）。給了就以它為準：還有沒列出過的問題時，
    即使 accept_hold 也不入庫——那個勾是對着之前列出的問題打的。
    explicit：只在照導入台賬重做時給（ledger.replay）。那時 mapping 是當時每一列最後的對應（不靠現在庫裡的別名
    再認一遍），explicit 是其中當時由人指定的那幾列：只有它們會被記成別名，和當時一樣。
    平時不給，mapping 就是人指定的。"""
    batch = session.get(ImportBatch, batch_id)
    if batch is None:
        raise ImportFlowError(f"找不到導入批次 {batch_id}")
    if batch.status == "committed":
        raise ImportFlowError(f"批次 {batch_id} 已經入庫過")
    if batch.status == "reverted":
        # 撤銷過的批次不能原地再入庫：預覽時查出的問題（hold）入庫時已經清掉，撤銷的記錄也會被新的蓋掉
        raise ImportFlowError(f"批次 {batch_id} 已經撤銷，不能再入庫；要重新導入，請把文件重新上傳、預覽")
    if batch.status != "previewed":
        raise ImportFlowError(f"批次 {batch_id} 的狀態是 {batch.status}，不能入庫")
    from . import arrivals
    held = (batch.stats or {}).get("hold") or []
    if held and not accept_hold:
        raise ImportFlowError("這一批有要先核對的問題，沒有入庫：" + "；".join(held)
                              + "。核對過確實要導入：頁面上勾選「我核對過了」，命令行加 --accept-hold")
    from .ingest import utcnow
    mapping = dict(mapping or {})
    chosen = mapping if explicit is None else dict(explicit)       # 人指定的那幾列
    options = {"mapping": chosen, "learn": learn, "replace_manual": sorted(set(replace_manual or [])),
               "accept_hold": accept_hold}        # 入庫時實際給的選項：記進導入台賬，數據庫恢復後照它重做
    if arrivals.is_arrival_batch(batch):
        moment = ledger.moment(session, utcnow())
        result = _commit_arrivals(session, batch, actor)
        ledger.record_import(session, batch, at=moment, actor=actor, options=options)
        return result
    known = set(session.scalars(select(Series.code).where(Series.active)))
    bad = sorted({c for c in [*mapping.values(), *(replace_manual or [])] if c and c not in known})
    if bad:
        raise ImportFlowError(f"未知的序列代碼：{', '.join(bad)}")

    try:
        previews, observations = parse_workbook(Path(batch.stored_path), make_resolver(session), mapping)
    except (ValueError, OSError) as exc:        # 預覽之後存下的原文件壞了、被刪了
        raise ImportFlowError(f"批次 {batch.id} 存下的原文件重讀不出來，沒有入庫；請重新上傳、預覽（{exc}）") from exc
    parsed = len(observations)
    observations, _ = screen(session, observations, batch.source_code)
    if parsed and not observations:
        raise ImportFlowError(ALL_SCREENED.format(n=parsed))
    if mapping:             # 人工指定了對應：這些列預覽時沒查過。要在寫任何東西（包括記住對應）之前查
        from .connectors import mysteel
        stored = Path(batch.stored_path)
        hold, _ = _hold_items(session, batch.source_code, observations, previews, stored,
                              mysteel.is_export(stored), mapping)
        seen = held if shown_hold is None else shown_hold
        unseen = [h for h in hold if h not in seen]
        if unseen and (shown_hold is not None or not accept_hold):
            raise ImportHoldError("按指定的對應取出的數據有要先核對的問題，沒有入庫：" + "；".join(unseen)
                                  + "。核對過確實要導入：頁面上勾選「我核對過了」再入庫", unseen)
        if hold and not accept_hold:
            raise ImportFlowError("這一批有要先核對的問題，沒有入庫：" + "；".join(hold)
                                  + "。核對過確實要導入：頁面上勾選「我核對過了」，命令行加 --accept-hold")
    if batch.vintage is not None:
        observations = [replace(o, vintage=batch.vintage) for o in observations]
    written = ledger.moment(session, utcnow())     # 入庫的時刻：一定比台賬裡上一條晚（時鐘調回去過也一樣）
    undo: dict = {"written_at": written.isoformat()}       # 撤銷時找「這一批覆蓋掉的舊值」：修訂記錄裡同一時刻被取代的
    conflicts, conflict_rows = manual_conflicts(session, observations)
    replaced = _replace_manual(session, conflict_rows, sorted(set(replace_manual or [])), actor, written, undo)
    kept_manual = sum(c["count"] for c in conflicts) - replaced
    if batch.source_code == "iea_omr" and str(batch.stored_path).lower().endswith(".pdf"):
        from .connectors.iea_omr import drop_known_capacity
        observations = drop_known_capacity(session, observations, batch.vintage)     # 同一期的 HTML 更準：不蓋
    stats = write_observations(session, observations, batch.source_code, batch_id=batch.id, actor=actor,
                               now=written, undo=undo)
    batch.undo = undo
    param_notes: list[str] = []
    if batch.source_code == "iea_omr":           # IEA 的可持續產能變了：給參數加新版本（見 connectors/iea_omr.py）
        from .connectors.iea_omr import apply_capacity
        param_notes = apply_capacity(session, actor)
        from . import iea_revisions
        iea_revisions.refresh(session, actor)             # 各期之間的修訂：每次導入後全部重算，和上傳順序無關

    learned = 0
    if learn:  # 把人工指定的對應記成別名，下次同樣表頭自動識別
        existing = {a.alias_norm: a for a in session.scalars(select(SeriesAlias))}
        for sheet in previews:
            for col in sheet.columns:
                target = chosen.get(col.key)
                norm = normalize_alias(col.label)
                if not target or target == col.series_code or not col.candidates or not norm or len(norm) > 128:
                    continue                                 # 太長的表頭不學（存不下），下次照樣手動指定
                if norm in existing:
                    existing[norm].series_code, existing[norm].origin = target, "learned"
                else:
                    alias = SeriesAlias(alias_norm=norm, alias=col.label[:128], series_code=target, origin="learned")
                    session.add(alias)
                    existing[norm] = alias
                learned += 1

    final = {}
    unmapped = []
    for sheet in previews:
        for col in sheet.columns:
            code = mapping.get(col.key, col.series_code)
            final[col.key] = code
            if not code:
                unmapped.append(f"{sheet.name} {col.ref}：{col.label}")
    batch.status, batch.mapping = "committed", final
    batch.stats = {**stats, "skipped": parsed - len(observations), "learned_aliases": learned,
                   "unmapped_columns": len(unmapped), "manual_replaced": replaced, "manual_kept": kept_manual}
    if replaced:
        session.add(AuditLog(actor=actor, action="replace_manual", entity="import_batch", entity_id=str(batch.id),
                             detail={"series": sorted({m["series_code"] for m in undo["manual_removed"]}),
                                     "points": replaced}))
    session.add(AuditLog(actor=actor, action="import", entity="import_batch", entity_id=str(batch.id),
                         detail={"filename": batch.filename, **batch.stats}))
    days = [o.obs_date for o in observations]
    ledger.record_import(session, batch, at=written, actor=actor, options=options,
                         span=(min(days), max(days)) if days else None)
    warnings = _duplicates(previews, mapping) + param_notes
    if stats.get("older_vintage"):
        warnings.append(f"這份報告（報告期 {batch.vintage}）比庫裡已有的舊：{stats['older_vintage']} 個數據點"
                        "已經有更新一期的數，這一批只記進各期的歷史，最新值不變")
    if kept_manual:
        left = [c for c in conflicts if c["series_code"] not in set(replace_manual or [])]
        warnings.append(f"{kept_manual} 個數據點繼續用手動錄入的數（{'、'.join(c['name_zh'] for c in left[:4])}"
                        f"{' 等' if len(left) > 4 else ''}）：文件裡的數已經入庫，但不被採用")
    return {"batch_id": batch.id, **batch.stats, "unmapped": unmapped, "warnings": warnings}

