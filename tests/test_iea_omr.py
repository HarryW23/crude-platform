"""IEA 月報官網頁（存成 HTML）：讀 OPEC+ 表，按報告期入庫；可持續產能變了就給參數加新版本。
數字是 2026-11-13 那期的真實值；網頁是照真實頁面的結構拼的（表格前的標題、上標的註腳、表頭裡的 <br>）。"""
from datetime import date

import pytest
from sqlalchemy import select

from crudelab.connectors import iea_omr
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.models import ParameterVersion

ROWS = [("Algeria", "0.98", "0.98", "-0.03", "1.01", "1.01", "0.03"),
        ("Congo", "0.29", "0.26", "-0.02", "0.28", "0.29", "0.03"),
        ("Equatorial Guinea", "0.03", "0.03", "-0.04", "0.07", "0.04", "0.01"),
        ("Gabon", "0.19", "0.22", "0.04", "0.18", "0.23", "0.01"),
        ("Iraq", "4.06", "4.6", "0.17", "4.43", "4.87", ""),
        ("Kuwait", "1.58", "2.03", "-0.65", "2.68", "2.88", ""),
        ("Nigeria", "1.48", "1.44", "-0.06", "1.5", "1.52", "0.08"),
        ("Saudi Arabia", "8.93", "9.99", "-0.48", "10.48", "12.11", ""),
        ("Total OPEC-8", "17.54", "19.55", "-1.07", "20.62", "22.94", "0.16"),
        ("Iran<sup>4</sup>", "1.94", "1.86", "", "", "3.8", ""),
        ("Libya<sup>4</sup>", "1.26", "1.28", "", "", "1.34", "0.06"),
        ("Venezuela<sup>4</sup>", "1.16", "1.14", "", "", "1.12", "0"),
        ("Total OPEC", "21.89", "23.83", "", "", "29.21", "0.22"),
        ("Azerbaijan", "0.44", "0.43", "-0.12", "0.55", "0.44", "0.01"),
        ("Kazakhstan", "1.88", "1.76", "0.13", "1.63", "1.94", "0.18"),
        ("Mexico<sup>5</sup>", "1.38", "1.37", "", "", "1.41", "0.04"),
        ("Oman", "0.89", "0.88", "0.04", "0.84", "0.9", ""),
        ("Russia", "8.52", "8.73", "-1.22", "9.95", "9.3", ""),
        ("Others <sup>6</sup>", "0.7", "0.72", "-0.15", "0.87", "0.86", ""),
        ("Total Non-OPEC", "13.81", "13.89", "-1.32", "13.84", "14.85", "0.23"),
        ("OPEC+ 18 in Nov 2022 deal<sup>5</sup>", "29.97", "32.07", "-2.39", "34.45", "36.38", "0.35"),
        ("Total OPEC+", "35.71", "37.72", "", "", "44.05", "0.45")]


def page(rows=ROWS, published="13 November 2026", caption="OPEC+ crude oil production", months=("Sep", "Oct")):
    first, last = months
    cells = [f"{first} 2026<br>Supply", f"{last} 2026<br>Supply", f"{last} 2026<br>vs Target",
             f"{last} 2026<br>Implied Target<sup>1</sup>", "Sustainable Capacity<sup>2</sup>",
             f"Eff Spare Cap vs {last}<sup>3</sup>"]
    head = "<tr><th></th>" + "".join(f"<th><strong>{c}</strong></th>" for c in cells) + "</tr>"
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return ("<html><head><title>Oil Market Report - November 2026</title>"
            "<script>var x='<table>';</script></head><body>"
            f"<h1>Oil Market Report - November 2026</h1><div>Published</div><div>{published}</div>"
            f"<h2>Highlights</h2><p>World oil demand is forecast to fall by 2.7 mb/d in 2026.</p>"
            f"<p><strong>{caption}</strong></p><p><em>million barrels per day</em></p>"
            f"<table><thead>{head}</thead><tbody>{body}</tbody></table>"
            "<table class='m-datatable-table'><tr><td>Oil Market Report - October 2026</td></tr></table>"
            "</body></html>")


def test_reads_the_opec_plus_table_in_kbd_with_footnotes_dropped(tmp_path):
    path = tmp_path / "omr.html"
    path.write_text(page(), encoding="utf-8")
    assert iea_omr.is_omr_page(path) and iea_omr.publication_date(path).isoformat() == "2026-11-13"
    (name, grid), = iea_omr.read_html(path).items()
    assert name == "IEA OPEC+ 表" and grid[0] == [None, "2026-09", "2026-10"]
    rows = {r[0]: r[1:] for r in grid[1:]}
    assert rows["iea:supply:Saudi Arabia"] == [8930.0, 9990.0] and rows["iea:supply:Iran"] == [1940.0, 1860.0]
    assert rows["iea:supply:Total OPEC-8"] == [17540.0, 19550.0]                 # 「-8」不是註腳
    assert rows["iea:target:Saudi Arabia"] == [None, 10480.0] and "iea:target:Iran" not in rows
    assert rows["iea:capacity:Saudi Arabia"] == [None, 12110.0]                   # 產能記在最新的產量月
    assert rows["iea:capacity:OPEC+ in Nov 2022 deal"] == [None, 36380.0]
    assert not any("vs Target" in k or "Spare" in k for k in rows)                 # 算出來的列不存
    assert len(grid) - 1 == 22 + 16 + 22


@pytest.mark.parametrize("change, message", [
    (lambda rows: [r if r[0] != "Saudi Arabia" else ("Saudi Arabia", "8.93", "8.99", *r[3:]) for r in rows],
     "「Total OPEC-8」對不上"),                                                    # 頁面沒存全 / 改了數
    (lambda rows: [r for r in rows if r[0] != "Total OPEC-8"], "Total OPEC-8"),
])
def test_refuses_a_table_whose_totals_do_not_add_up(tmp_path, change, message):
    path = tmp_path / "omr.html"
    path.write_text(page(change(ROWS)), encoding="utf-8")
    with pytest.raises(iea_omr.IeaOmrError, match=message):
        iea_omr.read_html(path)


def test_a_page_without_the_table_says_how_to_save_it(tmp_path):
    path = tmp_path / "omr.html"
    path.write_text(page(caption="Something else"), encoding="utf-8")
    assert not iea_omr.is_omr_page(path)
    with pytest.raises(iea_omr.IeaOmrError, match="網頁，僅 HTML"):
        iea_omr.read_html(path)


def test_import_detects_the_page_and_updates_capacity_parameters_that_changed(session, settings, tmp_path):
    """上傳就認得出是 IEA 月報頁，報告期取頁面上的 Published。可持續產能和參數不一樣的才加新版本
    （生效日 = 最新的產量月），預覽先說會改什麼；一樣的不動；同一頁再導一次不會再加。"""
    changed = [r if r[0] != "Saudi Arabia" else (*r[:5], "12.3", "") for r in ROWS]
    changed = [r if r[0] != "Total OPEC-8" else (*r[:5], "23.13", "0.16") for r in changed]
    body = page(changed).encode()
    with pytest.raises(ImportFlowError, match="IEA 月報（官網公開頁）"):
        preview_file(session, settings, body, "omr.html", "reuters_xls")         # 選錯數據源
    preview = preview_file(session, settings, body, "Oil Market Report.html", "auto")
    assert preview["source_code"] == "iea_omr" and preview["vintage"] == "2026-11-13"
    assert preview["importable"] == 82
    notes = [w for w in preview["warnings"] if "入庫時會更新參數" in w]
    assert notes == ["入庫時會更新參數 OPEC_CAPACITY_SAUDI：從 2026-10 起由 12110 改為 12300 千桶/日"
                     "（IEA 的可持續產能）"]

    result = commit_batch(session, preview["batch_id"])
    assert result["inserted"] == 82
    assert any("OPEC_CAPACITY_SAUDI：從 2026-10 起由 12110 改為 12300" in w for w in result["warnings"])
    versions = session.scalars(select(ParameterVersion).where(ParameterVersion.key == "OPEC_CAPACITY_SAUDI")
                               .order_by(ParameterVersion.valid_from)).all()
    assert [(str(v.valid_from), v.value) for v in versions] == [("1900-01-01", 12110.0), ("2026-10-01", 12300.0)]
    assert "IEA 月報 2026-11-13" in versions[-1].note
    assert session.scalars(select(ParameterVersion).where(ParameterVersion.key == "OPEC_CAPACITY_IRAQ")).all()[-1] \
        .valid_from.isoformat() == "1900-01-01"                                  # 伊拉克沒變：不動

    again = preview_file(session, settings, body, "Oil Market Report (1).html", "auto")
    assert not [w for w in again["warnings"] if "入庫時會更新參數" in w]
    commit_batch(session, again["batch_id"])
    saudi = select(ParameterVersion).where(ParameterVersion.key == "OPEC_CAPACITY_SAUDI")
    assert len(session.scalars(saudi).all()) == 2


def edition(published, months, saudi_supply=9.99, saudi_capacity=12.11):
    """另一期報告頁：沙特最新一個月的產量、可持續產能換成別的數，各個合計跟著改（表要過得了自己的核對）。"""
    d_supply, d_capacity = saudi_supply - 9.99, saudi_capacity - 12.11
    totals = ("Saudi Arabia", "Total OPEC-8", "Total OPEC", "OPEC+ 18 in Nov 2022 deal<sup>5</sup>", "Total OPEC+")

    def shift(text, delta):
        return f"{float(text) + delta:.2f}" if text else text
    rows = [r if r[0] not in totals else
            (r[0], r[1], shift(r[2], d_supply), shift(r[3], d_supply), r[4], shift(r[5], d_capacity), r[6])
            for r in ROWS]
    return page(rows, published=published, months=months).encode()


def test_reports_can_be_uploaded_in_any_order(session, settings):
    """同類報告不用按發佈先後上傳：每個點的最新值取報告期最新的那一期，補導舊報告只進各期的歷史，並且說一聲；
    產能參數每次都把各月從早到晚對一遍，後補的舊報告不會把之後月份已經設好的值帶歪。"""
    from crudelab.ingest import load_points, to_series
    from crudelab.models import ObservationVintage
    from crudelab.parameters import effective_versions
    # 9 月那期：8 月產能 12,000。10 月那期：9 月產量 8,300、產能 12,300。11 月那期：9 月產量改成 8,930，10 月產能 12,110
    sep = edition("11 September 2026", ("Jul", "Aug"), saudi_capacity=12.0)
    octo = edition("14 October 2026", ("Aug", "Sep"), saudi_supply=8.3, saudi_capacity=12.3)
    nov = edition("13 November 2026", ("Sep", "Oct"))

    def capacity_by_month():
        versions = effective_versions(session, "OPEC_CAPACITY_SAUDI")
        return {m: [v.value for v in versions if str(v.valid_from) <= f"2026-{m}-01"][-1]
                for m in ("07", "08", "09", "10", "11")}

    first = preview_file(session, settings, nov, "nov.html", "auto")                  # 先傳最新的一期
    assert not [w for w in first["warnings"] if "比庫裡已有的舊" in w or "更新參數" in w]
    commit_batch(session, first["batch_id"])

    old = preview_file(session, settings, sep, "sep.html", "auto")                    # 再補最舊的一期
    assert old["vintage"] == "2026-09-11"
    assert [w for w in old["warnings"] if "更新參數" in w] == [
        "入庫時會更新參數 OPEC_CAPACITY_SAUDI：從 2026-08 起由 12110 改為 12000 千桶/日（IEA 的可持續產能）",
        "入庫時會更新參數 OPEC_CAPACITY_SAUDI：從 2026-10 起由 12000 改為 12110 千桶/日（IEA 的可持續產能）"]
    commit_batch(session, old["batch_id"])
    assert capacity_by_month() == {"07": 12110, "08": 12000, "09": 12000, "10": 12110, "11": 12110}

    middle = preview_file(session, settings, octo, "oct.html", "auto")                # 最後補中間的一期
    assert any("報告期 2026-10-14）比庫裡已有的舊（庫裡最新到 2026-11-13）" in w for w in middle["warnings"])
    result = commit_batch(session, middle["batch_id"])
    assert any("只記進各期的歷史，最新值不變" in w for w in result["warnings"])
    assert capacity_by_month() == {"07": 12110, "08": 12000, "09": 12300, "10": 12110, "11": 12110}

    saudi = to_series(load_points(session, ["IEA_CRUDE_PROD_SAUDI"]), "IEA_CRUDE_PROD_SAUDI")
    assert saudi["2026-09-01"] == 8930 and saudi["2026-10-01"] == 9990       # 9 月取 11 月那期的，不是後傳的 10 月那期
    history = session.execute(select(ObservationVintage.vintage, ObservationVintage.value).where(
        ObservationVintage.series_code == "IEA_CRUDE_PROD_SAUDI", ObservationVintage.obs_date == date(2026, 9, 1))
        .order_by(ObservationVintage.vintage)).all()
    assert [(str(v), x) for v, x in history] == [("2026-10-14", 8300.0), ("2026-11-13", 8930.0)]   # 兩期都留著
    notes = [v.note for v in effective_versions(session, "OPEC_CAPACITY_SAUDI")]
    assert notes[1:] == ["IEA 月報 2026-09-11（官網公開頁 OPEC+ 表的 Sustainable Capacity）",
                         "IEA 月報 2026-10-14（官網公開頁 OPEC+ 表的 Sustainable Capacity）",
                         "IEA 月報 2026-11-13（官網公開頁 OPEC+ 表的 Sustainable Capacity）"]     # 記的是出自哪一期


def test_a_report_whose_date_cannot_be_read_is_not_imported_as_todays(session, settings):
    """認不出是哪一期就不導：沒有報告期會當成今天發佈的，把更新的報告的數蓋掉。
    頁面上沒有 Published 時看文件名（IEA 自己起的文件名帶日期），都沒有就請人填報告發佈日期。"""
    from datetime import date
    body = page(published="").encode()
    with pytest.raises(ImportFlowError, match="認不出這份 IEA 月報是哪一期的"):
        preview_file(session, settings, body, "Oil Market Report.html", "auto")
    named = preview_file(session, settings, body, "13NOV2026_OilMarketReport.html", "auto")
    assert named["vintage"] == "2026-11-13"
    assert "報告期按文件名裡的日期記為 2026-11-13" in named["warnings"]
    given = preview_file(session, settings, body, "Oil Market Report (2).html", "auto", vintage=date(2026, 11, 13))
    assert given["vintage"] == "2026-11-13"
    names = {"12AUG2026_OilMarketReport.pdf": date(2026, 8, 12), "11SEPT2025_OilMarketReport.pdf": date(2025, 9, 11),
             "10JULY2026_OilMarketReport.pdf": date(2026, 7, 10), "17JUN2026__OilMarketReport.pdf": date(2026, 6, 17),
             "13NOV20_OilMarketReport.pdf": None,                                    # 年份被截斷：不猜
             "Oil_Market_Report_-_October_2026_-_IEA.html": None,                    # 只有月份沒有日子：不猜
             "31FEB2026_OilMarketReport.pdf": None}
    assert {n: iea_omr.date_from_filename(n) for n in names} == names


# ------------------------------ 完整月報 PDF（發佈三個月後公開） ------------------------------
# 2026-08-12 那期抽出來的文字，數字是真實的（Table 1 只留核對要用的行）。抽字的毛病照原樣留著：
# 行名後面貼著註腳編號（Total Demand1、Iran4）、負號和小數被拆開（「- 0.01」「1. 95」）、表頭的月份被拆開（Ju l 2026）。

HEAD = ["Oil Market Report Tables", "PAGE | 66  12 AUGUST 2026", "IEA. All rights reserved."]
PERIODS = "2023 2024 1Q25 2Q25 3Q25 4Q25 2025 1Q26 2Q26 3Q26 4Q26 2026 1Q27 2Q27 3Q27 4Q27 2027"
TABLE1 = [
    "Table 1: World Oil Supply and Demand", "WORLD OIL SUPPLY AND DEMAND", "(million barrels per day)", PERIODS,
    "OECD DEMAND",
    "Total OECD         45.8 46.2 45.6 46.0 46.8 46.4 46.2 46.0 44.7 46.1 46.4 45.8 46.0 45.5 46.6 46.3 46.1",
    "NON-OECD DEMAND",
    "China 16.7 16.7 16.8 16.5 17.2 17.4 17.0 17.1 15.0 16.3 17.6 16.5 17.3 16.6 17.0 17.3 17.0",
    "Total Non-OECD         57.2 57.8 57.9 58.2 59.0 59.5 58.7 58.4 54.6 57.0 60.0 57.5 59.6 58.8 59.7 60.4 59.6",
    "Total Demand1 103.0 104.0 103.5 104.2 105.9 105.8 104.8 104.4 99.3 103.1 106.4 103.3 105.6 104.3 106.2 106.7"
    " 105.7",
    "OECD SUPPLY",
    "Total OECD2         31.2 32.1 32.3 32.6 33.6 33.9 33.1 33.4 33.6 33.7 33.9 33.7 33.9 34.0 34.1 34.3 34.1",
    "NON-OECD SUPPLY",
    "Total Non-OECD2 36.9 36.7 37.0 37.4 38.0 38.1 37.7 36.9 36.3 37.2 38.2 37.2 38.9 38.9 39.0 39.2 39.0",
    "Total Non-OPEC 73.6 74.5 74.6 75.8 77.9 77.9 76.6 75.8 75.9 77.2 78.1 76.8 78.5 79.1 79.6 79.6 79.2",
    "OPEC", "Crude 24.2 24.0 24.3 24.8 25.4 25.4 25.0 23.5 17.5",
    "Total OPEC4 28.8 28.6 28.9 29.5 30.3 30.2 29.7 27.8 20.6",
    "Total Supply 102.3 103.1 103.5 105.4 108.2 108.1 106.3 103.6 96.5",
    "Memo items:", "1   Measured as deliveries from refineries and primary stocks."]
TABLE1A = ["Table 1a: World Oil Supply and Demand: Changes from Last Month's Table 1",
           "WORLD OIL SUPPLY AND DEMAND: CHANGES FROM LAST MONTH'S TABLE 1", "(million barrels per day)", PERIODS,
           "Total Demand 0.2 0.3 0.4 0.3 0.3 0.3 0.3 0.2 0.2 -0.8 -0.3 -0.2 0.4 0.0 0.3 0.2 0.2",
           "Total Supply 0.1 0.0 0.0 0.0 0.0 0.0 0.0 0.0 0.3"]
OPEC_PLUS = [
    "fell 70 kb/d to 1.4 mb/d. Net crude exports were 110 kb/d lower m -o-m at 890 kb/d.",
    "Jun 2026 Jul 2026 m-o-m Ju l 2026 Jul 2026 Sustainable Eff Spare Cap",
    "Supply Supply change vs T arget Implied Target1 Capacity2 vs Jul3",
    "Algeria 0.98 0.97 - 0.01 -0.03 1.00 1.0 0.0", "Congo 0.27 0.29 0.02 0.02 0.28 0.3 0.0",
    "Equatorial Guinea 0.04 0.04 0.00 -0.04 0.07 0.1 0.0", "Gabon 0.24 0.20 -0.03 0.03 0.18 0.2 0.0",
    "Iraq 2.41 2.88 0.47 -1.50 4.38 4.9 n/a", "Kuwait 1.46 1.75 0.29 -0.90 2.64 2.9 n/a",
    "Nigeria 1.51 1.44 -0.07 -0.06 1.50 1.4 0.0", "Saudi Arabia 7.34 8.24 0.90 -2.11 10.35 12.1 n/a",
    "Total OPEC-8 14.24 15.81 1.57 -4.58 20.39 22.83 0.1", "Iran4 2.30 2.63 0.33 3.8", "Libya4 1.34 1.35 0.01 1.3 0.0",
    "Venezuela4 1.08 1.12 0.04 1.0 0.0", "Total OPEC 18.96 20.91 1. 95 28.91 0.1",
    "Azerbaijan 0.44 0.44 0.00 -0.11 0.55 0.4 0.0", "Kazakhstan 1.88 1.55 -0.33 -0.05 1.61 1.8 0.2",
    "Mexico5 1.38 1.37 -0.01 1.5 0.1", "Oman 0.85 0.83 - 0.02 0.00 0.83 0.8 n/a",
    "Russia 8.86 8.76 -0.10 -1.06 9.82 9.4",
    "Others6 0.63 0.66 0.04 -0.20 0.87 0.9 n/a", "Total Non-OPEC 14.04 13.62 - 0.42 -1.43 13.68 14.8 0.4",
    "OPEC+ 17 in Nov 2022 deal5 26.91 28.06 1.15 -6.02 34.08 36.1 0.3", "Total OPEC+ 33.00 34.53 1. 52 43.7 0.5",
    "1  Includes extra voluntary curbs and compensation cutback volumes. 4  Iran, Libya, Venezuela exempt from cuts.",
    "OPEC+ Crude Oil Production (excluding condensates)", "(million barrels per day)"]


def omr_pdf(table1=TABLE1, opec_plus=OPEC_PLUS, extra=()):
    from test_momr import pdf
    cover = ["Oil Market Report", "12 August 2026", "World oil demand is forecast to decline by 1.6 mb/d in 2026."]
    return pdf([cover, [*HEAD, *opec_plus], [*HEAD, *table1], [*HEAD, *TABLE1A], *[[*HEAD, *page] for page in extra]])


def test_pdf_reads_table_1_and_the_opec_plus_table(tmp_path):
    path = tmp_path / "12AUG2026_OilMarketReport.pdf"
    path.write_bytes(omr_pdf())
    assert iea_omr.is_omr_pdf(path)
    sheets = iea_omr.read_pdf(path)
    header, demand, supply = sheets["IEA Table 1"]
    assert header[1:4] == ["2023", "2024", "1Q25"] and len(demand) == len(supply) == 18
    assert demand[0] == "iea:table1:Total Demand" and demand[9] == 99.3 and demand[-2] == 106.7     # 2Q26、4Q27
    assert supply[1:10] == [102.3, 103.1, 103.5, 105.4, 108.2, 108.1, 106.3, 103.6, 96.5]
    assert supply[10:] == [None] * 8                              # IEA 不預測 OPEC 原油：以後的季度沒有全球供應
    rows = {r[0]: r[1:] for r in sheets["IEA OPEC+ 表"][1:]}
    assert sheets["IEA OPEC+ 表"][0] == [None, "2026-06", "2026-07"]
    assert rows["iea:supply:Saudi Arabia"] == [7340.0, 8240.0] and rows["iea:target:Saudi Arabia"] == [None, 10350.0]
    assert rows["iea:supply:Iran"] == [2300.0, 2630.0] and "iea:target:Iran" not in rows
    assert rows["iea:supply:Total OPEC"] == [18960.0, 20910.0]                     # 「1. 95」接回去才對得上
    assert rows["iea:supply:OPEC+ in Nov 2022 deal"] == [26910.0, 28060.0]          # 行名裡的「17」去掉
    # 可持續產能：PDF 上只有一位小數，也讀（阿聯酋退出前的產能只有舊 PDF 裡有）。只讀有目標的國家，合計和伊朗等不讀
    assert rows["iea:capacity:Saudi Arabia"] == [None, 12100.0] and rows["iea:capacity:Iraq"] == [None, 4900.0]
    assert not [k for k in rows if k.startswith("iea:capacity:") and ("Total" in k or "Iran" in k or "deal" in k)]
    detail = {r[0]: r[1:] for r in sheets["IEA Table 1 分項"][1:]}       # 其餘各行在另一張工作表裡，兩張都要在
    assert detail["IEA_DEM_OECD"][sheets["IEA Table 1 分項"][0].index("2Q26") - 1] == 44.7
    assert detail["IEA_SUP_OPEC_CRUDE"][-1] is None and "IEA_DEM_CHINA" not in detail   # 中國需求取 Table 2 的


def test_pdf_world_supply_forecast_comes_from_table_1b(tmp_path):
    """Table 1 的全球供應只到已經過去的季度；Table 1b（2026-05 那期起）有以後各季度的，補進同一條序列。"""
    table1b = ["Table 1b: World Oil Production",
               "1Q25 2Q25 3Q25 4Q25 2025 1Q26 2Q26 3Q26 4Q26 2026 1Q27 2Q27 3Q27 4Q27 2027", "NON-OECD SUPPLY",
               "Total Non-OPEC+ 57.6 58.7 60.7 60.9 59.5 59.3 59.2 60.8 61.4 60.2 61.9 62.6 63.2 63.1 62.7",
               "OPEC+ CRUDE", "Saudi Arabia 9.0 9.3 9.6 9.8 9.4 9.3 6.7 7.9 9.9 8.5 10.4 10.4 10.4 10.4 10.4",
               "Total OPEC+ 45.8 46.7 47.5 47.2 46.8 44.3 37.3 40.5 45.2 41.8 47.4 47.7 47.7 47.7 47.6",
               "Total Supply 103.5 105.4 108.2 108.1 106.3 103.6 96.5 101.3 106.6 102.0 109.2 110.3 110.8 110.8 110.3"]
    path = tmp_path / "omr.pdf"
    path.write_bytes(omr_pdf(extra=[table1b]))
    sheets = iea_omr.read_pdf(path)
    header, _, supply = sheets["IEA Table 1"]
    assert supply[header.index("2Q26")] == 96.5 and supply[header.index("3Q26")] == 101.3      # 3Q26 起來自 Table 1b
    assert supply[header.index("4Q27")] == 110.8 and supply[header.index("2027")] is None      # 年度列不補
    saudi = next(r for r in sheets["IEA Table 1b"][1:] if r[0] == "IEA_FC_CRUDE_SAUDI")
    assert saudi[sheets["IEA Table 1b"][0].index("2Q26")] == 6.7


def test_pdf_header_and_numbers_split_by_text_extraction_are_rejoined(tmp_path):
    """2026-05-13 那期抽出來的樣子：表頭的季度被拆開（1Q 24）、數字的小數被拆開（25. 1）；OPEC+ 表裡還有阿聯酋
    和 Total OPEC-9（阿聯酋 2026-05 退出之前）。"""
    split = {"2023 2024 1Q25": "2023 2024 1Q 25", "Total OECD         45.8 46.2": "Total OECD 45.8 46. 2"}
    table1 = TABLE1
    for old, new in split.items():
        table1 = [x.replace(old, new) for x in table1]
    eight = "Total OPEC-8 14.24 15.81 1.57 -4.58 20.39 22.83 0.1"
    opec_plus = [x.replace(eight, "UAE 2.11 2.45 0.34 -0.94 3.39 4.3 n/a") for x in OPEC_PLUS]
    i = next(k for k, x in enumerate(opec_plus) if x.startswith("UAE"))
    opec_plus.insert(i + 1, "Total OPEC-9 16.35 18.26 1.91 -5.52 23.78 27.1 0.0")
    fix = {"Total OPEC 18.96 20.91 1. 95 28.91 0.1": "Total OPEC 21.07 23.36 2. 29 33.2 0.0",
           "Total OPEC+ 33.00 34.53 1. 52 43.7 0.5": "Total OPEC+ 35.11 36.98 1.87 48.0 0.2"}
    opec_plus = [fix.get(x, x) for x in opec_plus]
    path = tmp_path / "omr.pdf"
    path.write_bytes(omr_pdf(table1, opec_plus))
    sheets = iea_omr.read_pdf(path)
    assert sheets["IEA Table 1"][0][3] == "1Q25" and sheets["IEA Table 1"][1][2] == 104.0
    rows = {r[0]: r[1:] for r in sheets["IEA OPEC+ 表"][1:]}
    assert rows["iea:supply:UAE"] == [2110.0, 2450.0] and rows["iea:target:UAE"] == [None, 3390.0]
    assert rows["iea:supply:Total OPEC-9"] == [16350.0, 18260.0] and "iea:supply:Total OPEC-8" not in rows


def test_pdf_opec_plus_table_without_the_month_on_month_column(tmp_path):
    """2026-01 以前的報告沒有環比那一列：產量、產量、比目標、目標、產能、閒置產能。數字是 2025-12-11 那期的。"""
    old = ["Oct 2025 Nov 2025 Nov 2025 Nov 2025 Sustainable Eff Spare Cap",
           "Supply Supply vs Target Implied Target1 Capacity2 vs Nov3",
           "Algeria 0.96 0.96 -0.01 0.97 1.0 0.0", "Congo 0.27 0.27 -0.01 0.28 0.3 0.0",
           "Equatorial Guinea 0.04 0.04 -0.03 0.07 0.1 0.0", "Gabon 0.24 0.24 0.07 0.18 0.2 0.0",
           "Iraq 4.63 4.50 0.37 4.13 4.9 0.4", "Kuwait 2.60 2.56 -0.01 2.57 2.9 0.3",
           "Nigeria 1.40 1.30 -0.20 1.50 1.4 0.1",
           "Saudi Arabia 9.86 9.93 -0.14 10.06 12.1 2.2", "UAE 3.58 3.59 0.20 3.39 4.3 0.7",
           "Total OPEC-9 23.57 23.39 0.25 23.14 27.1 3.7", "Iran4 3.50 3.50 3.8", "Libya4 1.16 1.24 1.3 0.0",
           "Venezuela4 1.01 0.86 1.0 0.1", "Total OPEC 29.24 28.99 33.2 3.9", "Azerbaijan 0.46 0.46 -0.09 0.55 0.5 0.0",
           "Kazakhstan 1.69 1.81 0.33 1.48 1.8 0.0", "Mexico5 1.42 1.42 1.5 0.1", "Oman 0.78 0.79 -0.02 0.81 0.8 0.0",
           "Russia 9.24 9.03 -0.50 9.53 9.4", "Others6 0.78 0.76 -0.11 0.87 0.9 0.1",
           "Total Non-OPEC 14.36 14.26 -0.39 13.24 14.8 0.2",
           "OPEC+ 18 in Nov 2022 deal5 36.52 36.23 -0.14 36.38 40.4 3.9",
           "Total OPEC+ 43.61 43.25 48.0 4.1", "1  Includes extra voluntary curbs.",
           "OPEC+ Crude Oil Production (excluding condensates)", "(million barrels per day)"]
    path = tmp_path / "omr.pdf"
    path.write_bytes(omr_pdf(opec_plus=old))
    grid = iea_omr.read_pdf(path)["IEA OPEC+ 表"]
    rows = {r[0]: r[1:] for r in grid[1:]}
    assert grid[0] == [None, "2025-10", "2025-11"]
    assert rows["iea:supply:Saudi Arabia"] == [9860.0, 9930.0] and rows["iea:target:Saudi Arabia"] == [None, 10060.0]
    assert rows["iea:target:Russia"] == [None, 9530.0]                    # 沒有閒置產能那一格的行
    assert rows["iea:supply:Libya"] == [1160.0, 1240.0] and "iea:target:Libya" not in rows       # 1.3 是產能，不是目標
    assert "iea:target:Total OPEC" not in rows and rows["iea:target:Total OPEC-9"] == [None, 23140.0]


@pytest.mark.parametrize("change, message", [
    (lambda t, o: ([x.replace("Total Demand1 103.0", "Total Demand1 113.0") for x in t], o), "2023 的 Total Demand"),
    (lambda t, o: ([x for x in t if not x.startswith("Total Supply")], o), "沒找到 Total Supply"),
    (lambda t, o: (t, [x.replace("Saudi Arabia 7.34 8.24 0.90", "Saudi Arabia 7.34 8.94 0.90") for x in o]),
     "環比對不上"),
    (lambda t, o: (t, [x.replace("Iraq 2.41 2.88 0.47 -1.50 4.38", "Iraq 2.41 2.88 0.47 -1.50 4.83") for x in o]),
     "vs Target"),
])
def test_pdf_tables_are_checked_against_their_own_totals(tmp_path, change, message):
    path = tmp_path / "omr.pdf"
    path.write_bytes(omr_pdf(*change(TABLE1, OPEC_PLUS)))
    with pytest.raises(iea_omr.IeaOmrError, match=message):
        iea_omr.read_pdf(path)


def test_pdf_import_fills_the_quarterly_iea_series_by_report_date(session, settings):
    """上傳完整月報 PDF：認出是 IEA 的（不當成 OPEC 月報），報告期取第一頁的日期；IEA 的全球需求、供應按季度入庫，
    年度列不讀；PDF 不改產能參數。OPEC 月報的 PDF 照舊當 OPEC 月報。"""
    from test_momr import REPORT

    from crudelab.ingest import load_points, to_series
    preview = preview_file(session, settings, omr_pdf(), "12AUG2026_OilMarketReport.pdf", "auto")
    assert preview["source_code"] == "iea_omr" and preview["vintage"] == "2026-08-12"
    assert not [w for w in preview["warnings"] if "更新參數" in w]
    commit_batch(session, preview["batch_id"])
    demand = to_series(load_points(session, ["IEA_WORLD_DEMAND"]), "IEA_WORLD_DEMAND")
    supply = to_series(load_points(session, ["IEA_WORLD_SUPPLY"]), "IEA_WORLD_SUPPLY")
    assert len(demand) == 12 and demand["2026-04-01"] == 99.3 and demand["2027-10-01"] == 106.7
    assert [str(d.date()) for d in supply.index][-1] == "2026-04-01" and supply["2026-04-01"] == 96.5
    assert preview_file(session, settings, REPORT, "momr.pdf", "auto")["source_code"] == "opec_momr"


def test_pdf_capacity_never_overrides_the_page_of_the_same_edition(session, settings):
    """同一期報告兩種文件都傳時，產能以報告頁 HTML 的兩位小數為準，先傳哪個都一樣；
    PDF 的整百數和參數差不到半個刻度（12.11 印成 12.1）不算變化，不改參數。"""
    from crudelab.ingest import load_points, to_series
    from crudelab.parameters import effective_versions

    def saudi():
        return to_series(load_points(session, ["IEA_CAPACITY_SAUDI"]), "IEA_CAPACITY_SAUDI")["2026-07-01"]
    html = page(published="12 August 2026", months=("Jun", "Jul")).encode()          # 沙特產能 12.11
    first = preview_file(session, settings, omr_pdf(), "12AUG2026_OilMarketReport.pdf", "auto")     # PDF 上是 12.1
    assert not [w for w in first["warnings"] if "更新參數" in w]
    commit_batch(session, first["batch_id"])
    assert saudi() == 12100.0
    second = preview_file(session, settings, html, "aug.html", "auto")
    commit_batch(session, second["batch_id"])
    assert saudi() == 12110.0                                                        # HTML 更正同一期的數
    again = preview_file(session, settings, omr_pdf(), "12AUG2026_OilMarketReport (1).pdf", "auto")
    commit_batch(session, again["batch_id"])
    assert saudi() == 12110.0                                                        # 再傳 PDF 不會蓋回去
    assert [v.value for v in effective_versions(session, "OPEC_CAPACITY_SAUDI")] == [12110.0]


# ------------------------------ OPEC+ 表 2022、2023 年的版式（數字取自真實報告） ------------------------------

def _old_opec_plus(header, rows):
    return ["\n".join(["OPEC+ Crude Oil Production1", "(million barrels per day)", *header, *rows])]


def test_pdf_opec_plus_table_2022_layout_with_a_compliance_column():
    """2022 年：產量、產量、執行率（%）、目標、產能、閒置、年均、同比。沒有「比目標」；有執行率的行才有目標。
    安哥拉還是成員（OPEC-10），協議那一行寫作「OPEC+-19 in cut deal」。"""
    rows = ["Algeria 0.96 0.97 92% 0.96 0.99 0.02 0.91 0.01", "Angola 1.11 1.15 278% 1.39 1.17 0.02 1.12 -0.15",
            "Congo 0.26 0.28 155% 0.30 0.29 0.01 0.27 -0.03", "Equatorial Guinea 0.07 0.10 245% 0.12 0.12 0.02 0.10 -0.01",  # noqa: E501
            "Gabon 0.19 0.21 -135% 0.17 0.21 -0.01 0.18 -0.02", "Iraq 4.25 4.28 90% 4.24 4.82 0.54 4.03 -0.02",
            "Kuwait 2.53 2.55 103% 2.56 2.78 0.23 2.42 0.00", "Nigeria 1.29 1.21 380% 1.67 1.53 0.32 1.31 -0.18",
            "Saudi Arabia 9.89 10.01 101% 10.02 12.22 2.21 9.12 -0.09", "UAE 2.86 2.88 102% 2.89 4.03 1.15 2.72 -0.14",
            "Total OPEC-10 23.41 23.64 128% 24.30 28.15 4.52 22.19 -0.62", "Iran3 2.47 2.50 3.80 1.30 2.42 0.42",
            "Libya3 1.14 1.05 1.23 0.18 1.15 0.79", "Venezuela3 0.78 0.80 0.81 0.01 0.61 0.08",
            "Total OPEC 27.80 27.99 34.00 6.01 26.36 0.68", "Azerbaijan 0.59 0.60 189% 0.65 0.60 0.00 0.59 -0.01",
            "Kazakhstan 1.66 1.67 23% 1.56 1.69 0.02 1.52 0.02", "Mexico4 1.67 1.64 1.75 1.69 0.05 1.67 0.01",
            "Oman 0.78 0.80 111% 0.80 0.87 0.08 0.75 -0.01", "Russia 9.96 9.95 107% 10.02 10.23 0.28 9.61 0.19",
            "Others5 0.89 0.89 218% 1.01 0.93 0.04 0.89 -0.05", "Total Non-OPEC 15.55 15.55 110% 15.79 16.01 0.46 15.04 0.15",  # noqa: E501
            "OPEC+-19 in cut deal4 37.29 37.55 121% 38.34 42.47 4.93 35.56 -0.48",
            "Total OPEC+ 43.35 43.54 50.01 6.47 41.40 0.83"]
    header = ["Nov 2021 Dec 2021 December Dec 2021 Sustainable Spare Cap 2021 Avg Chg vs",
              "Supply Supply Compliance Target Capacity2 vs Dec Production 2020 Output"]
    grid = iea_omr._opec_plus_pdf(_old_opec_plus(header, rows))
    got = {r[0]: r[1:] for r in grid[1:]}
    assert grid[0] == [None, "2021-11", "2021-12"]
    assert got["iea:supply:Angola"] == [1110.0, 1150.0] and got["iea:target:Angola"] == [None, 1390.0]
    assert got["iea:target:Saudi Arabia"] == [None, 10020.0] and got["iea:capacity:Saudi Arabia"] == [None, 12220.0]
    assert got["iea:supply:Total OPEC-10"] == [23410.0, 23640.0] and got["iea:target:Total OPEC-10"] == [None, 24300.0]
    assert got["iea:supply:OPEC+ in Nov 2022 deal"] == [37290.0, 37550.0]       # 協議那一行：國家數各期不同，同一條序列
    assert "iea:target:Iran" not in got and "iea:target:Mexico" not in got       # 沒有執行率的行：沒有目標
    assert "iea:capacity:Total OPEC-10" not in got                               # 合計的產能不讀


def test_pdf_opec_plus_table_2023_layout_where_mexico_has_a_target_but_no_gap():
    """2023 年：產量、產量、比目標、目標、產能、閒置。墨西哥有名義目標但不考核，「比目標」那一格是空的，後面的數
    往前挪了一格：這一行只讀產量，別的行照常。這樣的行多了（列真的變了）才整個拒收。"""
    rows = ["Algeria 1.02 1.01 0.00 1.01 1.0 0.0", "Angola 1.09 1.09 -0.37 1.46 1.2 0.1", "Congo 0.26 0.25 -0.06 0.31 0.3 0.0",  # noqa: E501
            "Equatorial Guinea 0.06 0.06 -0.06 0.12 0.1 0.0", "Gabon 0.19 0.18 0.00 0.18 0.2 0.0",
            "Iraq 4.46 4.45 0.02 4.43 4.7 0.3", "Kuwait 2.68 2.66 -0.02 2.68 2.8 0.1", "Nigeria 1.15 1.23 -0.51 1.74 1.4 0.1",  # noqa: E501
            "Saudi Arabia 10.48 10.48 0.00 10.48 12.2 1.7", "UAE 3.29 3.23 0.21 3.02 4.1 0.9",
            "Total OPEC-10 24.68 24.64 -0.78 25.42 28.0 3.3", "Iran4 2.72 2.72 3.8", "Libya4 1.15 1.17 1.2 0.0",
            "Venezuela4 0.68 0.66 0.8 0.1", "Total OPEC 29.23 29.19 33.7 3.5", "Azerbaijan 0.55 0.55 -0.14 0.68 0.6 0.0",  # noqa: E501
            "Kazakhstan 1.68 1.68 0.06 1.63 1.7 0.0", "Mexico5 1.61 1.65 1.75 1.7 0.0", "Oman 0.84 0.84 0.00 0.84 0.9 0.0",  # noqa: E501
            "Russia 9.80 9.77 -0.71 10.48 10.2", "Others6 0.84 0.85 -0.20 1.06 0.9 0.1",
            "Total Non-OPEC 15.31 15.34 -0.99 16.44 15.9 0.2", "OPEC+ 19 in cut deal4 38.38 38.33 -1.77 40.10 42.2 3.5",
            "Total OPEC+ 44.54 44.53 49.6 3.6"]
    header = ["Nov 2022 Dec 2022 Dec Prod vs Dec 2022 Sustainable Eff Spare Cap", "Supply Supply Target Target Capacity2 vs Dec3"]  # noqa: E501
    got = {r[0]: r[1:] for r in iea_omr._opec_plus_pdf(_old_opec_plus(header, rows))[1:]}
    assert got["iea:supply:Mexico"] == [1610.0, 1650.0] and "iea:target:Mexico" not in got
    assert got["iea:target:Russia"] == [None, 10480.0] and got["iea:capacity:UAE"] == [None, 4100.0]
    broken = [r.replace(" 0.00 1.01 ", " 0.30 1.01 ").replace(" 0.02 4.43 ", " 0.42 4.43 ").replace(" -0.02 2.68 ", " 0.5 2.68 ")  # noqa: E501
              for r in rows]
    with pytest.raises(iea_omr.IeaOmrError, match="「Algeria」的產量 − 目標和表裡的「vs Target」對不上"):
        iea_omr._opec_plus_pdf(_old_opec_plus(header, broken))                    # 各列都在的行對不上：照舊拒收


def test_older_reports_are_only_held_for_monthly_tables(session, settings):
    """補導舊月報：季度表（供需平衡、分國需求）不被「舊日子和庫裡差太多」攔住，各期之間歷史大改是真的修訂，每一期各存各的。
    月度表照樣查，差一個刻度以內的不算。俄羅斯出口表例外：IEA 之後會整體上修，它的月份標籤在讀表時另查。"""
    from crudelab.imports import _hold_items
    from crudelab.ingest import Obs, write_observations
    quarters = [date(y, m, 1) for y in (2020, 2021, 2022) for m in (1, 4, 7, 10)]
    months = [date(2024, m, 1) for m in range(1, 13)]
    newest = date(2025, 1, 15)
    write_observations(session, [Obs("IEA_DEM_SAUDI", d, 3.6, vintage=newest) for d in quarters] +
                       [Obs("IEA_PROD_US", d, 20.4, vintage=newest) for d in months] +
                       [Obs("IEA_RU_EXP_PRODUCTS", d, 2.8, vintage=newest) for d in months], "iea_omr")
    session.commit()
    path = settings.data_dir / "x.pdf"

    def held(code, value, source="iea_omr", days=months):
        return _hold_items(session, source, [Obs(code, d, value, vintage=date(2024, 1, 18)) for d in days], [], path,
                           False)[0]
    assert held("IEA_DEM_SAUDI", 3.0, days=quarters) == []                       # 季度表：差 17% 也不攔
    assert any("普遍相差" in w for w in held("IEA_DEM_SAUDI", 3.0, "manual", quarters))     # 別的來源照攔
    assert held("IEA_PROD_US", 20.3) == []                                       # 月度表：只差一個刻度，不攔
    assert any("IEA_PROD_US" in w and "普遍相差" in w for w in held("IEA_PROD_US", 17.0))    # 差很多：攔
    assert held("IEA_RU_EXP_PRODUCTS", 2.3) == []                                # 俄羅斯出口：之後整體上修過，不攔


def test_capacity_parameter_does_not_flip_with_one_decimal_rounding_and_ignores_upload_order(session, cfg):
    """PDF 上的產能只印一位小數：真值在 4.85 上下時各期在 4.8、4.9 之間跳（2024-04 那期伊拉克 4.8，前後 4.9）。
    和前一個月的取值差不到一個刻度（100）就沿用，參數不跟著來回改；差到一個刻度、或者來了兩位小數的數才改。
    參數只由產能序列決定，和先導哪一期、庫裡已經有哪些版本無關。"""
    from crudelab.ingest import Obs, write_observations
    from crudelab.parameters import effective_versions
    points = {date(2024, 3, 1): 4800.0, date(2024, 4, 1): 4900.0, date(2024, 5, 1): 4900.0,      # 一位小數
              date(2025, 6, 1): 4700.0,                                                           # 差到一個刻度以上
              date(2026, 8, 1): 4870.0}                                                           # 報告頁的兩位小數

    def sync(months):
        write_observations(session, [Obs("IEA_CAPACITY_IRAQ", m, points[m], vintage=m.replace(day=15))
                                     for m in months], "iea_omr")
        return iea_omr.apply_capacity(session, "t")

    def steps():
        out, last = [], None
        for v in effective_versions(session, "OPEC_CAPACITY_IRAQ"):
            if v.value != last:
                out.append((str(v.valid_from)[:7], v.value))
                last = v.value
        return out

    assert sync([date(2024, 4, 1)]) == []                                    # 4900 對 4870：四捨五入，不改
    assert steps() == [("1900-01", 4870.0)]
    assert sync([date(2024, 3, 1)]) == []                                    # 後補更早的 4800：差 70，也不改
    notes = sync([date(2026, 8, 1), date(2025, 6, 1), date(2024, 5, 1)])
    assert len(notes) == 2 and "從 2025-06 起由 4870 改為 4700" in notes[0]
    assert "從 2026-08 起由 4700 改為 4870" in notes[1]
    assert steps() == [("1900-01", 4870.0), ("2025-06", 4700.0), ("2026-08", 4870.0)]


def test_pdf_table_1_total_supply_row_with_a_stray_word():
    """2024-03 那期 Total Supply 那一行抽出來是「Total Supply Crude 94.1 …」（旁邊小標題的字被併進來）：照樣認。"""
    lines = [line.replace("Total Supply ", "Total Supply Crude ", 1) if line.startswith("Total Supply") else line
             for line in TABLE1]
    assert any(line.startswith("Total Supply Crude") for line in lines)
    grid = iea_omr._table1(["\n".join([*HEAD, *lines])])
    assert iea_omr._table1(["\n".join([*HEAD, *TABLE1])]) == grid


def test_a_row_name_whose_first_letter_was_split_onto_its_own_line_is_rejoined():
    """2023-11 那期阿塞拜疆那一行抽出來是「A」和「zerbaijan 0.49 0.49 …」兩行，行名成了認不出的 zerbaijan。"""
    text = ("Total OPEC 28.21 28.21 33.8 4.9\nA\nzerbaijan 0.49 0.49 -0.19 0.68 0.5 0.0\n"
            "Kazakhstan 1.62 1.63 0.08 1.55 1.7 0.0")
    assert "\nAzerbaijan 0.49 0.49 -0.19 0.68 0.5 0.0\nKazakhstan" in iea_omr._rejoin(text)
    untouched = "mb/d\nA\n2020 2021\nB\nRussia 9.5\nTotal\nsupply rose"          # 不是「單個大寫字母 + 小寫開頭」的不動
    assert iea_omr._rejoin(untouched) == untouched


def test_pdf_whose_table_1_page_is_a_picture_still_imports_the_other_tables(session, settings):
    """2022-08 那期的更正版：Table 1 那一頁是貼上去的圖片，抽不出文字。別的表照常導入，預覽裡說明這一期沒有
    全球需求、供應；一張表都讀不出來的 PDF 照舊拒收。"""
    picture = ["Tables", "Table 1: World Oil Supply And Demand"]
    preview = preview_file(session, settings, omr_pdf(table1=picture), "12AUG2026_OilMarketReport_Corrigendum.pdf",
                           "auto")
    assert preview["source_code"] == "iea_omr" and preview["vintage"] == "2026-08-12"
    assert any("Table 1（全球供需平衡表）讀不出來" in w for w in preview["warnings"])
    sheets = {s["name"] for s in preview["sheets"]}
    assert "IEA OPEC+ 表" in sheets and "IEA Table 1" not in sheets
    with pytest.raises(ImportFlowError, match="沒有找到 Table 1"):
        preview_file(session, settings, omr_pdf(table1=picture, opec_plus=["no table here"]), "x.pdf", "iea_omr")


def test_pdf_page_that_only_mentions_opec_plus_production_is_passed_over():
    """2022-02 那期：正文有一頁提到 OPEC+ crude oil production，旁邊還有一張帶 Sustainable 的閒置產能小表，
    不是要找的那張表。原來在這一頁就報「找不到表頭」、整份拒收；現在往後翻，真正的表在後面。"""
    decoy = "\n".join(["OPEC+ crude oil production from all 23-members of OPEC+ rose 90 kb/d in January",
                       "Sustainable Short-Order 90-Day", "(mb/d) Capacity Spare Spare", "Saudi 12.2 1.2 2.1"])
    real = "\n".join([*HEAD, *OPEC_PLUS])
    assert iea_omr._opec_plus_pdf([decoy, real]) == iea_omr._opec_plus_pdf([real])
    assert iea_omr._opec_plus_pdf([decoy]) is None
