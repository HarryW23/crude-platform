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


def export(path, header=HEADER, mark="钢联数据", info=()):
    """照終端導出的樣子寫一份：第 1 行「钢联数据」，第 2 行「指标名称」加指標全名，日期是時間、數值是文字。
    info：導出時勾了選項才有的說明行，例如 [("单位", "美元/桶"), ("频率", "日")]。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "导出数据"
    ws.append([mark])
    ws.append(["指标名称", header])
    for label, value in info:
        ws.append([label, value])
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


FULL = [("单位", "美元/桶"), ("频率", "日"), ("指标ID", "ID00174847"), ("来源", "隆众资讯"), ("更新时间", "2026-12-01")]


def test_description_rows_do_not_get_in_the_way(session, settings, tmp_path):
    """導出時勾了單位、頻率、指標 ID 這些說明行：表頭照樣只認指標全名（否則幾行說明會被拼進表頭，認不出來），
    單位和頻率拿來和平台裡的序列核對。"""
    path = export(tmp_path / "full.xlsx", info=FULL)
    assert mysteel.metadata(path)[HEADER] == {"unit": "美元/桶", "frequency": "日", "id": "ID00174847",
                                              "source": "隆众资讯", "updated": "2026-12-01"}
    assert mysteel.metadata(export(tmp_path / "bare.xlsx")) == {HEADER: {}}          # 沒勾說明行：沒有可核對的
    preview = preview_file(session, settings, path.read_bytes(), "full.xlsx", "mysteel_xls")
    column, = preview["sheets"][0]["columns"]
    assert (column["label"], column["series_code"], column["n_values"]) == (HEADER, "ESPO_FOB", 4)
    assert preview["hold"] == [] and commit_batch(session, preview["batch_id"])["inserted"] == 4


@pytest.mark.parametrize("info, expected", [
    ([("单位", "元/吨")], "文件裡的單位是「元/吨」，平台裡這條序列是 USD/bbl，對不上"),
    ([("单位", "美元/桶"), ("频率", "周")], "文件裡是「周」度數據，平台裡這條序列是 daily，對不上"),
])
def test_unit_or_frequency_that_does_not_match_holds_the_file(session, settings, tmp_path, info, expected):
    """文件裡寫的單位、頻率和平台裡的序列對不上：多半是認錯了指標，不能自動導入。"""
    path = export(tmp_path / "wrong.xlsx", info=info)
    preview = preview_file(session, settings, path.read_bytes(), "wrong.xlsx", "mysteel_xls")
    assert len(preview["hold"]) == 1 and expected in preview["hold"][0]
    assert preview["hold"][0] in preview["warnings"]


def test_unit_the_platform_does_not_know_is_mentioned_but_not_held(session, settings, tmp_path):
    path = export(tmp_path / "odd.xlsx", info=[("单位", "美元/百万英热")])
    preview = preview_file(session, settings, path.read_bytes(), "odd.xlsx", "mysteel_xls")
    assert preview["hold"] == []
    assert any("平台不認得這個寫法，沒有核對單位" in w for w in preview["warnings"])


DES = "ESPO原油：中质：国际市场：远期现货DES价：山东（日）"
PREMIUM = "ESPO原油：中质：国际市场：远期现货DES升贴水价：山东（日）"


def together(path, headers, rows):
    """幾個指標放在同一張表裡導出：日期取並集，某個指標那天沒有數的格子填 0。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "导出数据"
    ws.append(["钢联数据"])
    ws.append(["指标名称", *headers])
    for day, *cells in rows:
        ws.append([datetime.fromisoformat(day), *cells])
    wb.save(path)
    return path.read_bytes()


def test_zeros_padded_into_a_joint_export_are_told_from_real_zeros(session, settings, tmp_path):
    """三個指標一起導出（真實文件的樣子）：到岸價 2022 年才有，之前全是補的 0；升貼水本身也有真的 0。
    價格的 0 一律不導入；升貼水的 0 看同一天到岸價有沒有數：有就是真的，沒有就是補的。"""
    rows = [("2022-03-15", 71.0, 0, 0),            # 到岸價、升貼水都還沒開始：補的 0
            ("2022-03-16", 71.4, 0, -1),           # 升貼水先開始（不是 0，照常導入）
            ("2022-04-12", 73.19, 97.27, -1),
            ("2022-10-03", 0, 0, 0),               # 國慶：三個都沒有數
            ("2024-01-02", 74.1, 77.9, 0),         # 升貼水真的是 0（到岸價有數）
            ("2024-01-05", 73.5, 77.2, -0.5),
            ("2026-12-02", 0, 104.18, 12)]         # 離岸價當天還沒出：補的 0
    content = together(tmp_path / "three.xlsx", [HEADER, DES, PREMIUM], rows)
    preview = preview_file(session, settings, content, "three.xlsx", "mysteel_xls")
    codes = [c["series_code"] for c in preview["sheets"][0]["columns"]]
    assert codes == ["ESPO_FOB", "ESPO_DES_SD", "ESPO_DES_SD_DIFF"] and preview["hold"] == []
    notes = "\n".join(preview["warnings"])
    assert "ESPO_DES_SD_DIFF（ESPO 山東到岸升貼水）有 2 個 0 不導入：同一天 ESPO_DES_SD 沒有數" in notes
    assert "另有 1 個 0 那天 ESPO_DES_SD 有數，是真的 0，照常導入" in notes
    assert "ESPO_DES_SD（ESPO 山東到岸價）有 3 個值正好是 0，不導入" in notes and "分不清" not in notes
    commit_batch(session, preview["batch_id"])
    got = {code: {str(r.obs_date): r.value for r in load_points(session, [code]).itertuples()}
           for code in ("ESPO_FOB", "ESPO_DES_SD", "ESPO_DES_SD_DIFF")}
    assert got["ESPO_DES_SD_DIFF"] == {"2022-03-16": -1, "2022-04-12": -1, "2024-01-02": 0, "2024-01-05": -0.5,
                                       "2026-12-02": 12}
    assert sorted(got["ESPO_DES_SD"]) == ["2022-04-12", "2024-01-02", "2024-01-05", "2026-12-02"]
    assert "2026-12-02" not in got["ESPO_FOB"] and "2022-10-03" not in got["ESPO_FOB"]

    # 之後只導升貼水一條（到岸價在庫裡）：庫裡那天有到岸價，0 也是真的
    alone = together(tmp_path / "two.xlsx", [HEADER, PREMIUM], [("2024-01-02", 74.1, 0), ("2024-01-03", 74.3, 0)])
    preview = preview_file(session, settings, alone, "two.xlsx", "mysteel_xls")
    notes = "\n".join(preview["warnings"])
    assert "有 1 個 0 不導入" in notes and "另有 1 個 0 那天 ESPO_DES_SD 有數" in notes


def test_zeros_that_cannot_be_told_apart_are_pointed_out(session, settings, tmp_path):
    """升貼水這類數、又沒說和誰一起發佈（published_with）：分不清 0 是真是假，照常導入但要說出來。
    只導一個指標時沒有補的 0。"""
    rows = [("2026-11-27", 95.55, 0), ("2026-11-30", 94.52, 1.5), ("2026-12-01", 92.15, 0)]
    content = together(tmp_path / "mixed.xlsx", [HEADER, "烏拉爾升貼水"], rows)
    preview = preview_file(session, settings, content, "mixed.xlsx", "mysteel_xls")
    assert any(w.startswith("URALS_DIFF（烏拉爾升貼水）有 2 個 0，分不清是真的 0") for w in preview["warnings"])
    single = together(tmp_path / "single.xlsx", ["烏拉爾升貼水"], [(d, v) for d, _, v in rows])
    preview = preview_file(session, settings, single, "single.xlsx", "mysteel_xls")
    assert not any("分不清" in w for w in preview["warnings"])


def test_published_with_is_for_series_that_can_really_be_zero(cfg):
    from pydantic import ValidationError

    from crudelab.config import _validate
    from crudelab.schema import SeriesDef
    assert cfg.series["ESPO_DES_SD_DIFF"].published_with == "ESPO_DES_SD"
    base = dict(name_zh="x", commodity="ESPO", location="SHANDONG", unit="USD/bbl")
    with pytest.raises(ValidationError, match="published_with 只用於升貼水"):
        SeriesDef(code="X_PRICE", kind="spot", published_with="ESPO_DES_SD", **base)       # 價格的 0 本來就不導入
    with pytest.raises(ValidationError, match="published_with 只用於升貼水"):
        SeriesDef(code="X_DIFF", kind="diff", published_with="X_DIFF", **base)             # 不能指向自己
    good = cfg.series["ESPO_DES_SD_DIFF"]
    try:
        cfg.series["ESPO_DES_SD_DIFF"] = good.model_copy(update={"published_with": "NOPE"})
        assert any("published_with NOPE 不是序列" in e for e in _validate(cfg))
    finally:
        cfg.series["ESPO_DES_SD_DIFF"] = good
