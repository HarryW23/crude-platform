"""鋼聯數據終端導出的 Excel：原樣導入，按表的左上角認出來，記到鋼聯名下。"""
import os
import time
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from crudelab.connectors import mysteel
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, load_points, write_observations

HEADER = "ESPO原油：中质：国际市场：FOB价：俄罗斯（日）"          # 終端導出的表頭是簡體
ROWS = [("2026-11-26", "98.87"), ("2026-11-27", "95.55"), ("2026-11-30", "94.52"), ("2026-12-01", "92.15")]


def export(path, header=HEADER, mark="钢联数据"):
    """照終端導出的樣子寫一份：第 1 行「钢联数据」，第 2 行「指标名称」加指標全名，日期是時間、數值是文字。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "导出数据"
    ws.append([mark])
    ws.append(["指标名称", header])
    for day, value in ROWS:
        ws.append([datetime.fromisoformat(day), value])
    wb.save(path)
    return path


def test_export_is_recognised_by_its_corner_cell(tmp_path):
    assert mysteel.is_export(export(tmp_path / "a.xlsx"))
    assert not mysteel.is_export(export(tmp_path / "b.xlsx", mark="我自己整理的表"))
    text = tmp_path / "c.csv"
    text.write_text("钢联数据\n", encoding="utf-8")
    assert not mysteel.is_export(text)
    broken = tmp_path / "d.xlsx"
    broken.write_bytes(b"not a workbook")
    assert not mysteel.is_export(broken)


def test_import_reads_the_indicator_by_its_full_name(session, settings, cfg, tmp_path):
    content = export(tmp_path / "espo.xlsx").read_bytes()
    with pytest.raises(ImportFlowError, match="數據源要選「鋼聯數據（Excel 導出）」"):
        preview_file(session, settings, content, "espo.xlsx", "reuters_xls")        # 記到別的數據源名下：不收
    preview = preview_file(session, settings, content, "espo.xlsx", "mysteel_xls")
    column, = preview["sheets"][0]["columns"]
    assert (column["series_code"], column["n_values"], column["last_value"]) == ("ESPO_FOB", 4, 92.15)
    commit_batch(session, preview["batch_id"])
    write_observations(session, [Obs("ESPO_FOB", date(2026, 11, 30), 94.52), Obs("ESPO_FOB", date(2026, 12, 2), 91.0),
                                 Obs("DUBAI_SWAP_M1", date(2026, 11, 30), 86.88),
                                 Obs("BRENT_M1", date(2026, 11, 30), 95.66)], "reuters_xls")
    session.commit()
    used = {str(r.obs_date): r.source_code for r in load_points(session, ["ESPO_FOB"]).itertuples()}
    assert used["2026-11-30"] == "mysteel_xls" and used["2026-12-02"] == "reuters_xls"   # 兩邊都有：用鋼聯的
    engine = IndicatorEngine(session, cfg)
    assert engine.value_at("SPR_ESPO_FOB_DUBAI", date(2026, 11, 30)) == pytest.approx(94.52 - 86.88)
    assert engine.value_at("SPR_ESPO_FOB_BRENT", date(2026, 11, 30)) == pytest.approx(94.52 - 95.66)
    assert cfg.series["ESPO_FOB"].lseg.ric == "LNZI-CORU-ESPO"            # 路透上同一條，每天導出時順帶更新


def test_own_spreadsheet_can_still_be_filed_under_mysteel(session, settings):
    """自己整理的表（不是終端原樣導出的）也可以記到鋼聯名下：數據源由上傳的人定。"""
    lines = ["日期,ESPO FOB", "2026-11-27,95.55", "2026-11-30,94.52", "2026-12-01,92.15"]
    preview = preview_file(session, settings, "\n".join(lines).encode(), "mine.csv", "mysteel_xls")
    assert preview["sheets"][0]["columns"][0]["series_code"] == "ESPO_FOB"


def test_inbox_files_exports_under_mysteel(session, settings, cfg, tmp_path):
    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    path = export(inbox / "原油_ESPO_FOB_2026-12-2_1796209800937.xlsx")
    assert jobs.inbox_source(path, "reuters_xls") == "mysteel_xls"
    old = time.time() - 120
    os.utime(path, (old, old))
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "ok" and "新增 4" in result["message"]
    session.expire_all()
    assert set(load_points(session, ["ESPO_FOB"])["source_code"]) == {"mysteel_xls"}
