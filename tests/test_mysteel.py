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


def test_only_terminal_exports_go_under_mysteel(session, settings):
    """鋼聯數據源只收終端原樣導出的表：自己整理的表、路透導出的文件選了鋼聯都拒絕（記錯數據源會憑空多出一套數據）。
    自己整理的表記到「其他 Excel 導入」名下。"""
    lines = ["日期,ESPO FOB", "2026-11-27,95.55", "2026-11-30,94.52", "2026-12-01,92.15"]
    body = "\n".join(lines).encode()
    with pytest.raises(ImportFlowError, match="不是鋼聯數據終端導出的表"):
        preview_file(session, settings, body, "mine.csv", "mysteel_xls")
    preview = preview_file(session, settings, body, "mine.csv", "excel_other")
    assert preview["sheets"][0]["columns"][0]["series_code"] == "ESPO_FOB"


def test_inbox_files_exports_under_mysteel(session, settings, cfg, tmp_path):
    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    path = export(inbox / "原油_ESPO_FOB_2026-12-2_1796209800937.xlsx")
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
NA = "=NA()"


def together(path, headers, rows):
    """幾個指標放在同一張表裡導出：日期取並集，某個指標那天沒有數的格子是公式 =NA()，文件裡存的計算結果是 0
    （終端就是這樣寫的：<f>NA()</f><v>0</v>）。openpyxl 寫不出公式的計算結果，存完之後直接改表的 XML 補上。"""
    import re
    import zipfile
    wb = Workbook()
    ws = wb.active
    ws.title = "导出数据"
    ws.append(["钢联数据"])
    ws.append(["指标名称", *headers])
    for day, *cells in rows:
        ws.append([datetime.fromisoformat(day), *cells])
    wb.save(path)
    with zipfile.ZipFile(path) as z:
        members = {name: z.read(name) for name in z.namelist()}
    sheet = "xl/worksheets/sheet1.xml"
    xml, n = re.subn(r"<f>NA\(\)</f>(<v\s*/>|<v></v>)?", "<f>NA()</f><v>0</v>", members[sheet].decode("utf-8"))
    assert n == sum(cell == NA for row in rows for cell in row)
    members[sheet] = xml.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path.read_bytes()


def test_cells_that_say_na_are_missing_and_plain_zeros_are_values(session, settings, tmp_path):
    """三個指標一起導出（真實文件的樣子）：沒有數的格子是 =NA()，存的計算結果是 0；真的 0 沒有公式。
    只讀計算結果會把空值當成 0。按公式認：=NA() 是空值、不導入；沒有公式的 0 是值，照常導入。"""
    from openpyxl import load_workbook
    rows = [("2022-03-15", 71.0, NA, NA),          # 到岸價、升貼水都還沒開始
            ("2022-03-16", 71.4, NA, -1),          # 升貼水先開始
            ("2022-04-12", 73.19, 97.27, -1),
            ("2023-11-02", 80.2, 85.1, NA),        # 到岸價有數，升貼水那天沒有：空值，不是 0
            ("2024-01-02", 74.1, 77.9, 0),         # 升貼水真的是 0
            ("2024-01-05", 73.5, 77.2, -0.5),
            ("2026-12-02", NA, 104.18, 12)]        # 離岸價當天還沒出
    path = tmp_path / "three.xlsx"
    content = together(path, [HEADER, DES, PREMIUM], rows)
    cached = load_workbook(path, data_only=True).worksheets[0]
    assert cached["C3"].value == 0 and cached["D6"].value == 0         # 只讀結果的話，空值和真的 0 都是 0，分不出來

    preview = preview_file(session, settings, content, "three.xlsx", "mysteel_xls")
    columns = {c["series_code"]: c["n_values"] for c in preview["sheets"][0]["columns"]}
    assert columns == {"ESPO_FOB": 6, "ESPO_DES_SD": 5, "ESPO_DES_SD_DIFF": 5} and preview["hold"] == []
    assert not any("正好是 0" in w for w in preview["warnings"])        # 空值沒有被讀成 0，沒有東西要排除
    commit_batch(session, preview["batch_id"])
    got = {code: {str(r.obs_date): r.value for r in load_points(session, [code]).itertuples()}
           for code in ("ESPO_FOB", "ESPO_DES_SD", "ESPO_DES_SD_DIFF")}
    assert got["ESPO_DES_SD_DIFF"] == {"2022-03-16": -1, "2022-04-12": -1, "2024-01-02": 0, "2024-01-05": -0.5,
                                       "2026-12-02": 12}
    assert sorted(got["ESPO_DES_SD"]) == ["2022-04-12", "2023-11-02", "2024-01-02", "2024-01-05", "2026-12-02"]
    assert "2026-12-02" not in got["ESPO_FOB"]


def test_na_formula_is_recognised_however_it_is_written():
    from crudelab.connectors.excel import NA_FORMULA
    for text in ("NA()", "=NA()", " na( ) ", "=Na()"):
        assert NA_FORMULA.match(text)
    for text in ("NA()+1", "IFERROR(A1,NA())", "SUM(A1:A3)", "0"):
        assert not NA_FORMULA.match(text)


def test_espo_prices_come_straight_from_the_assessments(session, cfg):
    """平台的 ESPO 絕對價和到中國的成本直接用隆眾評估的離岸價、山東到岸價，不再用「基準 + 升貼水 + 手填運費」拼。"""
    day = date(2026, 11, 30)
    write_observations(session, [Obs("ESPO_FOB", day, 94.52), Obs("ESPO_DES_SD", day, 100.05), Obs("USDCNY", day, 6.65),
                                 Obs("DATED_BRENT", day, 94.15), Obs("URALS_DIFF", day, -10.0)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert engine.value_at("OUT_ESPO", day) == 94.52 and engine.value_at("CIF_CN_ESPO", day) == 100.05
    assert engine.value_at("QS_URALS_ESPO", day) == pytest.approx(94.15 - 10.0 - 94.52)
    assert engine.value_at("CN_CRUDE_ESPO_CNY_T", day) == pytest.approx(100.05 * 7.39 * 6.65 * 1.13 + 40)   # 到廠成本
    assert "ESPO_DIFF" not in cfg.series and "ESPO_FREIGHT_CN" not in cfg.parameters


# 2026-12-02 終端導出的山東到岸原油價格表的表頭（簡體原樣）→ 平台的序列
SHANDONG_HEADERS = {
    "ESPO原油：中质：国际市场：FOB价：俄罗斯（日）": "ESPO_FOB",
    "ESPO原油：中质：国际市场：远期现货DES价：山东（日）": "ESPO_DES_SD",
    "ESPO原油：中质：国际市场：远期现货DES升贴水价：山东（日）": "ESPO_DES_SD_DIFF",
    "ESPO原油：中质：国际市场：远期现货DES人民币价：山东（日）": "ESPO_DES_SD_CNY",
    "ESPO原油：中质：国际市场：现货DES人民币价：山东（日）": "ESPO_DES_SD_SPOT_CNY",
    "ESPO原油：中质：国际市场：现货DES价：山东（日）": "ESPO_DES_SD_SPOT",
    "DJENO原油：中质：国际市场：远期现货DES人民币价：山东（日）": "DJENO_DES_SD_CNY",
    "DJENO原油：中质：国际市场：现货DES人民币价：山东（日）": "DJENO_DES_SD_SPOT_CNY",
    "DJENO原油：中质：国际市场：现货DES价：山东（日）": "DJENO_DES_SD_SPOT",
    "DJENO原油：中质：国际市场：远期现货DES价：山东（日）": "DJENO_DES_SD",
    "DJENO原油：中质：国际市场：远期现货DES升贴水价：山东（日）": "DJENO_DES_SD_DIFF",
    "JS原油：中质：国际市场：现货DES人民币价：山东（日）": "JS_DES_SD_SPOT_CNY",
    "JS原油：中质：国际市场：现货DES价：山东（日）": "JS_DES_SD_SPOT",
    "JS原油：中质：国际市场：远期现货DES价：山东（日）": "JS_DES_SD",
    "JS原油：中质：国际市场：远期现货DES人民币价：山东（日）": "JS_DES_SD_CNY",
    "JS原油：中质：国际市场：远期现货DES升贴水价：山东（日）": "JS_DES_SD_DIFF",
    "阿曼原油：中质：国际市场：现货DES人民币价：山东（日）": "OMAN_DES_SD_SPOT_CNY",
    "阿曼原油：中质：国际市场：现货DES价：山东（日）": "OMAN_DES_SD_SPOT",
    "阿曼原油：中质：国际市场：远期现货DES价：山东（日）": "OMAN_DES_SD",
    "阿曼原油：中质：国际市场：远期现货DES人民币价：山东（日）": "OMAN_DES_SD_CNY",
    "阿曼原油：中质：国际市场：远期现货DES升贴水价：山东（日）": "OMAN_DES_SD_DIFF",
    "TUPI原油：中质：国际市场：现货DES人民币价：山东（日）": "TUPI_DES_SD_SPOT_CNY",
    "TUPI原油：中质：国际市场：现货DES价：山东（日）": "TUPI_DES_SD_SPOT",
    "TUPI原油：中质：国际市场：远期现货DES价：山东（日）": "TUPI_DES_SD",
    "TUPI原油：中质：国际市场：远期现货DES人民币价：山东（日）": "TUPI_DES_SD_CNY",
    "TUPI原油：中质：国际市场：远期现货DES升贴水价：山东（日）": "TUPI_DES_SD_DIFF",
    "马瑞原油：重质：国际市场：现货DES价：山东（日）": "MEREY_DES_SD_SPOT",
    "马瑞原油：重质：国际市场：DES人民币价：山东（日）": "MEREY_DES_SD_CNY",
}


def test_every_shandong_crude_header_from_the_terminal_is_recognised(session, cfg):
    from crudelab.imports import make_resolver
    resolve = make_resolver(session)
    assert {header: resolve(header) for header in SHANDONG_HEADERS} == SHANDONG_HEADERS
    for code in SHANDONG_HEADERS.values():                    # 人民幣價是元/噸，其餘美元/桶；升貼水可以是負的
        s = cfg.series[code]
        assert s.unit == ("CNY/t" if code.endswith("_CNY") else "USD/bbl") and s.frequency == "daily"
        assert s.kind == ("diff" if code.endswith("_DIFF") else "spot") and s.calendar == "CN"


def test_joint_export_with_unit_and_frequency_rows(session, settings, cfg, tmp_path):
    """真實導出的樣子：指標名稱下面跟「单位」「频度」兩行（終端裡頻率這一行叫「频度」），再是數據。"""
    headers = ["ESPO原油：中质：国际市场：远期现货DES人民币价：山东（日）",
               "阿曼原油：中质：国际市场：远期现货DES升贴水价：山东（日）",
               "马瑞原油：重质：国际市场：现货DES价：山东（日）"]
    rows = [("单位", "元/吨", "美元/桶", "美元/桶"), ("频度", "日", "日", "日"),
            ("2026-11-30", 5800.1, 9, 101.5), ("2026-12-01", 5790.4, 9, 102.79), ("2026-12-02", 5842.74, 9, NA)]

    def build(path, table):
        wb = Workbook()
        ws = wb.active
        ws.append(["钢联数据"])
        ws.append(["指标名称", *headers])
        for first, *cells in table:
            ws.append([datetime.fromisoformat(first) if first[:2] == "20" else first, *cells])
        wb.save(path)
        return path.read_bytes()

    preview = preview_file(session, settings, build(tmp_path / "ok.xlsx", rows), "ok.xlsx", "mysteel_xls")
    codes = {c["series_code"]: c["n_values"] for c in preview["sheets"][0]["columns"]}
    assert codes == {"ESPO_DES_SD_CNY": 3, "OMAN_DES_SD_DIFF": 3, "MEREY_DES_SD_SPOT": 2} and preview["hold"] == []
    weekly = [rows[0], ("频度", "日", "周", "日"), *rows[2:]]
    preview = preview_file(session, settings, build(tmp_path / "bad.xlsx", weekly), "bad.xlsx", "mysteel_xls")
    assert any("OMAN_DES_SD_DIFF" in w and "「周」度數據" in w for w in preview["hold"])     # 頻率對不上：攔下


def test_shandong_crude_cost_indicators(session, cfg):
    day = date(2026, 12, 1)
    prices = {"ESPO": 5800.0, "OMAN": 5500.0, "TUPI": 5550.0, "DJENO": 5400.0, "JS": 5560.0}
    write_observations(session, [Obs(f"{g}_DES_SD_CNY", day, v) for g, v in prices.items()] +
                       [Obs("ESPO_DES_SD_SPOT_CNY", day, 6830.0), Obs("BRENT_M1", day, 95.0), Obs("USDCNY", day, 6.65),
                        Obs("OMAN_DES_SD_DIFF", day, 9.0)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert engine.value_at("CN_CRUDE_DES_SD_CNY_T", day) == pytest.approx(sum(prices.values()) / 5)
    brent = 95.0 * 6.65 * 7.33 * 1.13 + 40
    assert engine.value_at("CN_CRUDE_DES_SD_VS_BRENT", day) == pytest.approx(sum(prices.values()) / 5 - brent)
    assert engine.value_at("SPR_ESPO_DES_SD_PROMPT", day) == pytest.approx(1030.0)
    assert engine.value_at("SPR_OMAN_DES_SD_BRENT", day) == 9.0


def test_mysteel_marker_takes_priority_over_cargo_columns(session, settings, tmp_path):
    from openpyxl import load_workbook
    path = export(tmp_path / "old.xlsx")
    book = load_workbook(path)
    book.create_sheet("Notes").append(["Trade ID", "Vessel", "Trade Status", "Destination Country", "Volume (bbl)"])
    book.save(path)
    preview = preview_file(session, settings, path.read_bytes(), path.name, "auto")
    assert preview["source_code"] == "mysteel_xls"
    assert preview["sheets"][0]["columns"][0]["series_code"] == "ESPO_FOB"
