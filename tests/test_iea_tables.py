"""IEA 月報完整 PDF 後面的統計表：通用讀法（connectors/iea_tables.py）。
頁面文字照真實月報（2026-08-12 那期）抽出來的樣子寫，數字是真實的，只留用得到的行。"""
from pathlib import Path

import pytest

from crudelab.connectors import iea_tables as T

ROOT = Path(__file__).resolve().parents[1]


def test_period_headers_survive_text_extraction():
    assert T.periods("2023 2024 1Q 25 2Q25 3Q25 4Q25 2025") == [
        ("Y", "2023"), ("Y", "2024"), ("Q", "1Q25"), ("Q", "2Q25"), ("Q", "3Q25"), ("Q", "4Q25"), ("Y", "2025")]
    assert T.periods("$/bbl 2023 2024 3Q25 Fe b 26 Mar 26 Apr 26")[-3:] == [
        ("M", "2026-02"), ("M", "2026-03"), ("M", "2026-04")]
    stocks = T.periods("Feb2026 Mar2026 Apr2026 May2026 Jun2026³ Jun2023 Jun2024 Jun2025 3Q2025 4Q2025 1Q2026 2Q2026")
    assert [k for k, _ in stocks] == list("MMMMMMMMXXXX")
    assert stocks[4] == ("M", "2026-06") and stocks[5] == ("M", "2023-06")
    assert T.periods("2024 2025 May-26 Jun-26 2Q26 Jul-26")[2:5] == [("M", "2026-05"), ("M", "2026-06"), ("Q", "2Q26")]
    assert T.periods("Total Demand 103.5 104.2 105.9") is None and T.periods("2024 2025 2026 2027") is None


def test_numbers_split_by_text_extraction_are_rejoined():
    assert T.numbers("25. 1 0 .4 - 0.01 n/a 1,037.7") == [25.1, 0.4, -0.01, None, 1037.7]
    assert T.numbers("70.3% 12") == [70.3, 12.0] and T.numbers("see note 3") is None


STOCKS = """Table 4: OECD Industry Stocks and Quarterly Stock Changes
Feb2026 Mar2026 Apr2026 May2026 Jun2026³ Jun2023 Jun2024 Jun2025 3Q2025 4Q2025 1Q2026 2Q2026
OECD INDUSTRY-CONTROLLED STOCKS1
OECD Americas
Crude 598.8 612.1 608.4 592.7 570.6 606.4 603.1 566.3 0.01 0.01 0.48 -0.46
Total5 1537.6 1541.9 1508.8 1496.3 1480.2 1514.7 1547.8 1503.9 0.62 -0.13 -0.08 -0.68
OECD Europe
Crude 332.0 329.9 337.9 334.0 333.2 347.0 341.5 333.0 0.13 -0.16 0.00 0.04
Total5 950.1 939.3 933.8 936.2 922.9 920.9 949.6 919.5 0.33 -0.27 0.16 -0.18
OECD Asia Oceania
Crude 125.8 119.7 96.4 109.9 118.4 134.1 115.1 138.4 -0.24 0.22 -0.19 -0.01
Total5 347.4 327.6 315.0 346.0 350.2 358.8 345.3 365.3 -0.08 0.09 -0.43 0.25
Total OECD
Crude 1056.7 1061.6 1042.7 1036.6 1022.2 1087.5 1059.7 1037.7 -0.09 0.07 0.29 -0.43
Total5 2835.0 2808.8 2757.6 2778.4 2753.3 2794.5 2842.7 2788.7 0.87 -0.31 -0.34 -0.61
OECD GOVERNMENT-CONTROLLED STOCKS6
OECD Americas
Crude 415.4 414.8 394.5 355.4 322.9 347.2 373.1 403.0 0.04 0.07 0.02 -1.01
Products 1.0 1.0 1.0 1.0 1.0 2.0 1.0 1.0 0.00 0.00 0.00 0.00
Total OECD
Crude 933.6 932.7 861.7 790.2 754.2 887.8 910.3 925.4 0.01 0.09 -0.02 -1.96
Total5 1246.7 1240.2 1171.0 1098.8 1063.9 1205.8 1225.8 1240.6 -0.03 0.12 -0.09 -1.94
1    Stocks are primary national territory stocks on land."""
RUNS = """Global oil supply rose by 2.4 mb/d to 101.5 mb/d in July.
Jan-21 Jan-22 Jan-23 Jan-24 Jan-25 Jan-26
Russia Crude Throughput
Global Refinery Crude Throughput1
(million barrels per day)
2024 2025 May-26 Jun-26 2Q26 Jul-26 Aug-26 Sep-26 3Q26 Oct-26 Nov-26 2026 2027
Americas 19.1 19.4 19.7 20.2 19.7 20.3 20.5 19.6 20.1 18.8 19.5 19.7 19.8
Total OECD 36.1 36.4 36.1 36.8 36.0 37.5 37.8 36.4 37.2 35.1 36.4 36.4 36.8
China 14.6 14.8 12.7 12.5 12.9 13.2 13.6 14.0 13.6 14.3 14.5 14.0 14.8
Total Non-OECD 47.1 47.7 41.9 42.4 42.2 43.4 43.7 45.0 44.0 46.0 47.1 45.2 48.4
Total 83.2 84.1 78.0 79.2 78.2 80.9 81.4 81.4 81.3 81.1 83.5 81.6 85.1
Y-O-Y change 0.7 0.9 -4.1 -6.1 -5.1 -4.7 -4.3 -3.2 -4.1 -1.5 -0.8 -2.5 3.5"""
DEMAND = """Table 2: Summary of Global Oil Demand
2024 1Q25 2Q25 3Q25 4Q25 2025 1Q26 2Q26
Demand (mb/d)
Europe 13.57 13.01 13.78 13.81 13.48 13.52 13.01 13.09
of which:
United States1 20.46 20.31 20.51 20.97 20.65 20.61 20.71 20.67
Europe 52 7.59 7.32 7.69 7.60 7.49 7.52 7.25 7.27
China 16.74 16.79 16.54 17.18 17.45 16.99 17.10 15.01
Annual Change (% per annum)
China 1.6 1.3 0.3 2.0 3.0 1.7 2.0 -7.8"""
RUSSIA = """Table 18: Russian Oil Exports and Revenues
EU
2025 0.3 0.0 0.8 2.4 1.8 0.0 0.3 0.4 0.2 1.0 0.1 7.4 4.8 2.6 158.3
Mar 2026 0.1 0.0 0.5 2.4 1.7 0.0 0.3 0.5 0.2 1.2 0.3 7.1 4.6 2.5 19.0
Apr 2026 0.1 0.0 0.5 2.0 2.5 0.0 0.4 0.5 0.2 0.8 0.3 7.3 5.0 2.2 21.4"""


def table(key):
    return next(t for t in T.TABLES if t.key == key)


def test_stocks_table_tells_industry_from_government_by_order_and_checks_totals():
    """商業庫存和政府庫存的小標題、行名都一樣：第二次出現的是政府庫存。只要月度列（庫存變化那四列不要）。"""
    found = T.read_table(table("Table 4"), ["cover", STOCKS])
    assert found["IEA_STK_OECD_TOTAL"]["2026-06"] == 2753.3 and found["IEA_STK_OECD_TOTAL"]["2023-06"] == 2794.5
    assert found["IEA_STK_AMERICAS_CRUDE"]["2026-06"] == 570.6 and found["IEA_GSTK_AMERICAS_CRUDE"]["2026-06"] == 322.9
    assert found["IEA_GSTK_OECD_TOTAL"]["2026-02"] == 1246.7 and found["IEA_GSTK_AMERICAS_PRODUCTS"]["2025-06"] == 1.0
    assert len(found["IEA_STK_OECD_CRUDE"]) == 8 and "3Q2025" not in found["IEA_STK_OECD_CRUDE"]
    with pytest.raises(T.TableError, match="IEA_STK_OECD_TOTAL 是 2853.3"):
        T.read_table(table("Table 4"), [STOCKS.replace("2757.6 2778.4 2753.3", "2757.6 2778.4 2853.3")])


def test_runs_table_on_a_prose_page_starts_after_its_caption():
    """正文頁上，表的前面有圖的座標軸（Jan-21 Jan-22 …），樣子也像表頭：要從表的標題往後找。"""
    found = T.read_table(table("煉廠加工量"), [RUNS])
    assert found["IEA_RUNS_WORLD"] == {"2026-05": 78.0, "2026-06": 79.2, "2026-07": 80.9, "2026-08": 81.4,
                                       "2026-09": 81.4, "2026-10": 81.1, "2026-11": 83.5}
    assert found["IEA_RUNS_CHINA"]["2026-11"] == 14.5 and "IEA_RUNS_OECD_EUROPE" not in found


def test_demand_table_keeps_the_level_block_only_and_handles_europe_5():
    found = T.read_table(table("Table 2"), [DEMAND])
    assert found["IEA_DEM_CHINA"]["2Q26"] == 15.01            # 不是後面「年變化」那一塊的 −7.8
    assert found["IEA_DEM_EUROPE5"]["1Q25"] == 7.32            # 「Europe 52」：5 是行名，2 是註腳
    assert found["IEA_DEM_US"] == {"1Q25": 20.31, "2Q25": 20.51, "3Q25": 20.97, "4Q25": 20.65, "1Q26": 20.71,
                                   "2Q26": 20.67}             # 年度列不要


def test_russian_exports_table_is_one_month_per_row():
    found = T.read_russia([RUSSIA])
    assert found["IEA_RU_EXP_TOTAL"] == {"2026-03": 7.1, "2026-04": 7.3} and found["IEA_RU_EXP_INDIA"]["2026-04"] == 2.5
    assert "IEA_RU_EXP_REVENUE" not in found                   # 收入不存（沒有這個單位）
    with pytest.raises(T.TableError, match="合計 9.3"):
        T.read_russia([RUSSIA.replace("0.3 7.3 5.0 2.2", "0.3 9.3 5.0 2.2")])


def test_a_report_without_a_table_just_skips_it():
    assert T.read_table(table("Table 4"), ["nothing here"]) is None and T.read_russia(["nothing"]) is None
    sheets = T.read_all([STOCKS, RUNS, DEMAND, RUSSIA])
    assert set(sheets) == {"IEA Table 4", "IEA 煉廠加工量", "IEA Table 2", "IEA Table 18"}
    assert sheets["IEA Table 2"][0] == [None, "1Q25", "2Q25", "3Q25", "4Q25", "1Q26", "2Q26"]


def test_series_file_is_generated_from_the_table_specs(cfg):
    """iea_tables.yaml 由 SERIES 生成；每張表登記的序列都在配置裡，頻率對得上，都按報告期保存。"""
    assert (ROOT / "config/master/series/iea_tables.yaml").read_text(encoding="utf-8") == T.series_yaml()
    for spec in T.TABLES:
        for code in spec.rows.values():
            series = cfg.series[code]
            assert series.vintaged and series.frequency == ("quarterly" if spec.freq == "Q" else "monthly"), code
    assert all(cfg.series[code].frequency == "monthly" for code in T.RUSSIA_COLUMNS if code in T.SERIES)
