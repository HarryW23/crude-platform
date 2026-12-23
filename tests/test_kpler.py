"""Kpler 終端下載的表：原樣導入；只收要的拆分方式；這一期不讀；沒有序列的國家不列出；帶 Kpler 公式的拒收。"""
import io
from datetime import date, timedelta

import pytest
from openpyxl import Workbook

from crudelab.connectors.kpler import adapt
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.ingest import load_points, to_series
from crudelab.periods import parse_period

TODAY = date.today()
THIS_MONTH = f"{TODAY:%Y-%m}"


@pytest.fixture(autouse=True)
def _same_today(monkeypatch):
    """讀表時的「今天」固定成這個文件載入時的那一天。不固定的話，測試跑的時候正好跨過午夜
    （CI 有一組按洛杉磯時間跑），「這一周 / 這個月還沒結束」的判斷就和上面算的 TODAY 對不上。"""
    from crudelab.connectors import kpler

    class Today(date):
        @classmethod
        def today(cls):
            return TODAY
    monkeypatch.setattr(kpler, "date", Today)


def kpler_file(title: str, header: list, rows: list[list]) -> bytes:
    """照 Kpler 下載的樣子：一張工作表，名字是圖的標題（截到 31 個字），第一列 date。"""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(["date", *header])
    for row in rows:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


EXPORTS = kpler_file("World monthly exports (Crude-Co by origin country)",
                     ["Saudi Arabia", "Russian Federation", "Senegal"],
                     [["2026-07", 4562.0, 5708.0, 1290.0], ["2026-08", 2448.2, 5606.1, 1300.0],
                      ["2026-09", 6700.4, 5529.0, 1350.0],
                      [THIS_MONTH, 5054.6, 5115.1, 1434.7]])
EXPORTS_NAME = "World_monthly_exports_Crude_Co_by_origin_country___2026-11-26_00h28.xlsx"


def values(session, code):
    return {str(d.date()): v for d, v in to_series(load_points(session, [code]), code).items()}


def test_exports_download_imports_as_is_without_the_unfinished_month(session, settings):
    preview = preview_file(session, settings, EXPORTS, EXPORTS_NAME, "kpler_xls")
    sheet = preview["sheets"][0]
    assert {c["series_code"]: c["n_values"] for c in sheet["columns"]} == {"KPLER_EXP_SAUDI": 3, "KPLER_EXP_RUSSIA": 3}
    assert "另有 1 列（國家 / 分類）平台裡沒有對應的序列，跳過" in sheet["note"]     # Senegal 量小沒設序列
    assert any(f"{THIS_MONTH} 是這個月，還沒結束" in w for w in preview["warnings"])
    commit_batch(session, preview["batch_id"])
    assert values(session, "KPLER_EXP_SAUDI") == {"2026-07-01": 4562.0, "2026-08-01": 2448.2, "2026-09-01": 6700.4}
    assert values(session, "CRUDE_PROD_SAUDI") == {}                           # 不會對到 OPEC 月報的沙特產量


def test_weekly_inventories_use_iso_weeks(session, settings):
    week = f"{TODAY.isocalendar()[0]}-W{TODAY.isocalendar()[1]:02d}"
    content = kpler_file("World weekly inventories including commodities-on-water",
                         ["Level (Kb)", "Onshore", "Oil in Transit on Ships", "Floating Storage", "Revisit Rate"],
                         [["2026-W46", 4615842.5, 3375302.7, 1146813.5, 93726.3, 0.67],
                          ["2026-W47", 4605316.5, 3399249.8, 1109027.1, 97039.6, 0.71],
                          [week, 4553562.3, 3393204.3, 1067677.3, 92680.7, 0.22]])
    name = "World_weekly_inventories_including_commodities-on-water_by_onshore_offshore_status.xlsx"
    preview = preview_file(session, settings, content, name, "kpler_xls")
    commit_batch(session, preview["batch_id"])
    assert values(session, "KPLER_FLOATING_WORLD") == {"2026-11-09": 93726.3, "2026-11-16": 97039.6}   # 那一周的周一
    assert parse_period("2026-W48") == date(2026, 11, 23) and parse_period("2026-W54") is None


def test_wrong_split_or_renamed_file_is_rejected(session, settings):
    """進口按來源國拆分：「United States」是從美國運出的量，不是美國的進口，整個文件拒收並說明怎麼下載。"""
    content = kpler_file("World monthly imports (Crude-Co by origin country)", ["United States", "China"],
                         [["2026-09", 4224.8, 10.0]])
    with pytest.raises(ImportFlowError, match="拆分方式不對.*Destination"):
        preview_file(session, settings, content, "World_monthly_imports_Crude_Co_by_origin_country.xlsx", "kpler_xls")
    with pytest.raises(ImportFlowError, match="文件名"):                        # 文件名改過：認不出
        preview_file(session, settings, EXPORTS, "kpler.xlsx", "kpler_xls")
    imports = kpler_file("World monthly imports (Crude-Co by destination country)", ["China", "South Korea"],
                         [["2026-08", 11000.0, 2800.0], ["2026-09", 11200.0, 2900.0]])
    preview = preview_file(session, settings, imports, "World_monthly_imports_Crude_Co_by_destination_country.xlsx",
                           "kpler_xls")
    assert {c["series_code"] for c in preview["sheets"][0]["columns"]} == {"KPLER_IMP_CHINA", "KPLER_IMP_KOREA"}


def test_other_workbooks_are_left_alone(tmp_path):
    grids = {"價格": [["Date", "Saudi Arabia"], ["2026-09", 9950]]}
    assert adapt(tmp_path / "x.xlsx", grids) == {} and grids["價格"][0] == ["Date", "Saudi Arabia"]


def test_files_still_holding_kpler_formulas_are_rejected(session, settings):
    wb = Workbook()
    ws = wb.active
    ws.append(["Date", "BRENT_M1"])
    ws.append([date(2026, 9, 1), 70.0])
    ws["B3"] = '=Kpler.getFlows("Crude","Export")'
    out = io.BytesIO()
    wb.save(out)
    with pytest.raises(ImportFlowError, match=r"Kpler公式.*B3.*貼上「值」"):
        preview_file(session, settings, out.getvalue(), "k.xlsx", "kpler_xls")


def test_wrong_units_are_flagged_against_existing_data(session, settings):
    """單位錯了（給的是桶/日而不是千桶/日）：和庫裡已有的數據差 1000 倍，預覽提醒。"""
    commit_batch(session, preview_file(session, settings, EXPORTS, EXPORTS_NAME, "kpler_xls")["batch_id"])
    wrong = kpler_file("World monthly exports (Crude-Co by origin country)", ["Saudi Arabia"],
                       [["2026-08", 2_448_200.0], ["2026-09", 6_700_400.0], ["2026-07", 4_562_000.0]])
    warnings = preview_file(session, settings, wrong, EXPORTS_NAME, "kpler_xls")["warnings"]
    assert any(w.startswith("KPLER_EXP_SAUDI") and "單位是 kb/d" in w for w in warnings)


def test_long_history_is_not_mistaken_for_a_unit_change(session, settings):
    """運費一年裡漲十幾倍：十年歷史（中位數 55）和最近的水平（1000 上下）差很多，不是單位問題，不提醒。"""
    from datetime import timedelta
    days = [date(2016, 1, 4) + timedelta(days=7 * i) for i in range(560)]
    vals = [55.0] * 530 + [1000.0] * 30
    lines = ["Date,TD3C_WS"] + [f"{d},{v}" for d, v in zip(days[-40:], vals[-40:], strict=True)]
    first = preview_file(session, settings, "\n".join(lines).encode(), "r1.csv", "reuters_xls")
    commit_batch(session, first["batch_id"])
    full = ["Date,TD3C_WS"] + [f"{d},{v}" for d, v in zip(days, vals, strict=True)]
    warnings = preview_file(session, settings, "\n".join(full).encode(), "r2.csv", "reuters_xls")["warnings"]
    assert not [w for w in warnings if "單位" in w]


def test_kpler_download_dropped_into_inbox_is_recorded_as_kpler(session, settings, cfg):
    import os
    import time

    from sqlalchemy import select

    from crudelab import jobs
    from crudelab.models import Observation
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    path = inbox / EXPORTS_NAME
    path.write_bytes(EXPORTS)
    old = time.time() - 120
    os.utime(path, (old, old))
    assert jobs.run_now(cfg, settings, "IMPORT_INBOX")["status"] == "ok"
    sources = set(session.scalars(select(Observation.source_code).where(Observation.series_code == "KPLER_EXP_SAUDI")))
    assert sources == {"kpler_xls"}


def test_downloads_with_the_wrong_filters_are_refused(session, settings):
    """區域不是 World（否則「Saudi Arabia」會被當成 OPEC 月報的沙特產量）、粒度不對、數據源選錯：整個拒收。"""
    china = kpler_file("China monthly imports (Crude-Co by origin country)", ["Saudi Arabia", "Russian Federation"],
                       [["2026-08", 1600.0, 2100.0], ["2026-09", 1650.0, 2200.0]])
    with pytest.raises(ImportFlowError, match="區域是 China：平台只收全球（World）"):
        preview_file(session, settings, china, "China_monthly_imports_Crude_Co_by_origin_country.xlsx", "kpler_xls")
    with pytest.raises(ImportFlowError, match="區域是 China"):            # 數據源選錯了也一樣攔下
        preview_file(session, settings, china, "China_monthly_imports_Crude_Co_by_origin_country.xlsx", "reuters_xls")
    weekly = kpler_file("World weekly exports (Crude-Co by origin country)", ["Saudi Arabia"],
                        [["2026-W40", 6700.0], ["2026-W41", 6800.0]])
    with pytest.raises(ImportFlowError, match="是 weekly：exports 要選 Monthly"):
        preview_file(session, settings, weekly, "World_weekly_exports_Crude_Co_by_origin_country.xlsx", "kpler_xls")
    with pytest.raises(ImportFlowError, match="數據源要選「Kpler（終端下載）」"):
        preview_file(session, settings, EXPORTS, EXPORTS_NAME, "reuters_xls")
    with pytest.raises(ImportFlowError, match="不是 Kpler 終端下載的表"):
        preview_file(session, settings, b"Date,BRENT_M1\n2026-09-01,70\n2026-09-02,71\n", "r.csv", "kpler_xls")


def test_history_that_no_longer_matches_is_held_back(session, settings, cfg):
    """重新下載的十年歷史，舊的日子普遍差了 10% 以上（例如商品選成了全部油品）：預覽提醒，收件夾不自動收。"""
    import os
    import time

    from crudelab import jobs
    months = [f"{y}-{m:02d}" for y in (2024, 2025) for m in range(1, 13)]
    def download(scale):
        return kpler_file("World monthly exports (Crude-Co by origin country)", ["Saudi Arabia"],
                          [[mo, 6500.0 * scale + i] for i, mo in enumerate(months)])
    commit_batch(session, preview_file(session, settings, download(1.0), EXPORTS_NAME, "kpler_xls")["batch_id"])
    assert not preview_file(session, settings, download(1.03), EXPORTS_NAME, "kpler_xls")["hold"]   # 小修訂：不算
    held = preview_file(session, settings, download(1.4), EXPORTS_NAME, "kpler_xls")
    assert held["hold"] and "數字普遍相差 40%" in held["hold"][0] and "篩選條件" in held["hold"][0]
    session.commit()
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    path = inbox / EXPORTS_NAME
    path.write_bytes(download(1.4))
    old = time.time() - 120
    os.utime(path, (old, old))
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "failed" and list((inbox / "failed").iterdir())


def test_china_and_iran_inventories_have_their_own_series(session, settings):
    """中國、伊朗的庫存表（赴華到港頁配套看）：和全球那張同樣的列，進各自的序列，不和全球的混。別的區域照舊拒收。"""
    header = ["Level (Kb)", "Onshore", "Oil in Transit on Ships", "Floating Storage", "Capacity (Kb)", "Revisit Rate"]
    rows = [["2026-W46", 1216014.0, 1137734.0, 66090.0, 12189.0, 1934034.0, 0.51],
            ["2026-W47", 1217991.0, 1142724.0, 62655.0, 12611.0, 1934034.0, 0.59]]
    name = "{} weekly inventories including commodities-on-water by onshore_offshore status.xlsx"
    for zone in ("China", "Iran"):
        content = kpler_file(f"{zone} weekly inventories including commodities-on-water", header, rows)
        commit_batch(session, preview_file(session, settings, content, name.format(zone), "auto")["batch_id"])
    assert values(session, "KPLER_ONSHORE_CHINA") == {"2026-11-09": 1137734.0, "2026-11-16": 1142724.0}
    assert values(session, "KPLER_CAPACITY_IRAN") == {"2026-11-09": 1934034.0, "2026-11-16": 1934034.0}
    assert values(session, "KPLER_ONSHORE_WORLD") == {}
    india = kpler_file("India weekly inventories including commodities-on-water", header, rows)
    with pytest.raises(ImportFlowError, match="區域是 India"):
        preview_file(session, settings, india, name.format("India"), "auto")


def test_iranian_crude_on_water_from_fleet_metrics(session, settings):
    """Fleet metrics 的伊朗水上原油：日期是周日（那一周的最後一天），記在那一周的周一；這一周的不讀；別的篩選拒收。"""
    sunday = TODAY - timedelta(days=TODAY.isoweekday())        # 剛過的周日（今天是周日就是上周日）
    week = timedelta(days=7)
    rows = [[(sunday - week).isoformat(), 42208.4], [sunday.isoformat(), 41513.4], [TODAY.isoformat(), 41306.0]]
    content = kpler_file("Weekly Commodities on water from Iran", ["Total"], rows)
    name = f"Weekly Commodities on water from Iran Crude_Co - {TODAY:%Y-%m-%d} 01h24.xlsx"    # 今天下載的
    preview = preview_file(session, settings, content, name, "auto")
    assert preview["source_code"] == "kpler_xls"
    assert any("是這一周，還沒結束" in w for w in preview["warnings"])
    commit_batch(session, preview["batch_id"])
    monday = sunday - timedelta(days=6)
    assert values(session, "KPLER_COW_IRAN") == {str(monday - week): 42208.4, str(monday): 41513.4}
    for wrong in ("Weekly Commodities on water from Russia Crude_Co - 2026-12-15 01h24.xlsx",
                  "Weekly Commodities on water from Iran Crude_Co, by destination installation - 2026-12-15.xlsx"):
        with pytest.raises(ImportFlowError, match="只收伊朗原油在水上的合計"):
            preview_file(session, settings, content, wrong, "auto")


# ---------- 霍爾木茲海峽過船記錄（Strait of Hormuz 頁的 Download） ----------
SOH_HEADER = ["Vessel Name", "IMO", "Vessel Classification", "Flag Name", "Direction", "Crossing Date", "Crossing Type",
              "Loading State", "Cargo Type", "Quantity", "Quantity Unit", "Last Cargo Zone", "Last Cargo Country",
              "Next Port", "Next Port Country", "Deadweight", "Build Year", "Build Country"]


def crossing(day, direction, state, cargo, quantity, unit, vessel="VLCC", route="Dark/Unknown Route", loaded=None):
    """照真實導出的寫法：日期是 2026/12/5，數量是帶千分位的文字，空載的貨種是空的。"""
    return ["SHIP", "9000000", vessel, "Panama", direction, f"{day.year}/{day.month}/{day.day}", route, state, cargo,
            f"{quantity:,}", unit, "Zone", loaded, None, None, "300,000", "2,010", "China"]


def soh_file(rows: list[list], header: list | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "SoH Crossing"
    ws.append(header or SOH_HEADER)
    for row in rows:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def soh_rows(d0):
    day = lambda n: d0 + timedelta(days=n)                   # noqa: E731
    return [
        crossing(day(0), "Exited MEG", "Laden", "Crude/Co", 2_000_000, "bbl", loaded="Saudi Arabia", route="IMO Route"),
        crossing(day(0), "Exited MEG", "Laden", "Crude/Co", 1_000_000, "bbl", vessel="Suezmax/LR3", loaded="Iran"),
        crossing(day(0), "Exited MEG", "Laden", "Crude/Co, DPP", 500_000, "bbl", vessel="Aframax/LR2", loaded="Oman"),
        crossing(day(0), "Entered MEG", "Laden", "Crude/Co", 700_000, "bbl", loaded="Iraq"),       # 進海灣的不算出口
        crossing(day(0), "Exited MEG", "Laden", "CPP", 300_000, "bbl", vessel="MR"),
        crossing(day(0), "Exited MEG", "Laden", "DPP", 200_000, "bbl", vessel="MR"),
        crossing(day(0), "Exited MEG", "Laden", "lng", 170_000, "cm", vessel="Q-Flex"),
        crossing(day(0), "Entered MEG", "Ballast", None, 0, "bbl", vessel="VLCC"),
        crossing(day(0), "Entered MEG", "Ballast", None, 0, "bbl", vessel="MR"),                   # 小船不算
        crossing(day(0), "Exited MEG", "Ballast", None, 0, "bbl", vessel="VLCC"),                  # 出海灣的空船不算
        crossing(day(0), "Entered MEG", "Laden", "Grains/Oilseeds", 60_000, "tons", vessel="Supramax"),
        # 第 1 天沒有船；第 2 天一條；最後兩天（下載當天和前一天）是初步數
        crossing(day(2), "Exited MEG", "Laden", "Crude/Co", 1_900_000, "bbl", loaded="Iraq"),
        crossing(day(3), "Exited MEG", "Laden", "Crude/Co", 2_100_000, "bbl", loaded="Iraq"),
        crossing(day(4), "Exited MEG", "Laden", "Crude/Co", 2_200_000, "bbl", loaded="Iraq"),
    ]


def test_hormuz_crossings_become_daily_series(session, settings):
    """過船明細按天匯總：出海灣的滿載原油（桶數、船數、按裝貨國）、成品油、LNG 船、進海灣的空載大型油輪、
    全部過船數和走 IMO 航道的；沒有船的日子記 0；最新兩天是初步數，不讀。"""
    d0 = TODAY - timedelta(days=4)
    name = f"{TODAY:%Y-%m-%d}_23_20_soh_crossing.xlsx"
    preview = preview_file(session, settings, soh_file(soh_rows(d0)), name, "auto")
    assert preview["source_code"] == "kpler_xls" and not preview.get("arrivals")
    assert any("是 Kpler 的初步數" in w for w in preview["warnings"])
    commit_batch(session, preview["batch_id"])
    days = [str(d0 + timedelta(days=n)) for n in range(3)]
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT") == dict(zip(days, [3500.0, 0.0, 1900.0]))
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT_N") == dict(zip(days, [3.0, 0.0, 1.0]))
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT_SAUDI") == dict(zip(days, [2000.0, 0.0, 0.0]))
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT_IRAN") == dict(zip(days, [1000.0, 0.0, 0.0]))
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT_IRAQ") == dict(zip(days, [0.0, 0.0, 1900.0]))
    assert values(session, "KPLER_HORMUZ_PRODUCT_OUT") == dict(zip(days, [500.0, 0.0, 0.0]))
    assert values(session, "KPLER_HORMUZ_LNG_OUT_N") == dict(zip(days, [1.0, 0.0, 0.0]))
    assert values(session, "KPLER_HORMUZ_BALLAST_IN_N") == dict(zip(days, [1.0, 0.0, 0.0]))
    assert values(session, "KPLER_HORMUZ_TRANSITS") == dict(zip(days, [11.0, 0.0, 1.0]))
    assert values(session, "KPLER_HORMUZ_IMO_ROUTE_N") == dict(zip(days, [1.0, 0.0, 0.0]))


def test_hormuz_file_without_a_date_in_its_name_uses_today(session, settings):
    """文件名被改過，看不出哪天下載的：按今天算最新兩天。"""
    d0 = TODAY - timedelta(days=4)
    preview = preview_file(session, settings, soh_file(soh_rows(d0)), "hormuz.xlsx", "kpler_xls")
    commit_batch(session, preview["batch_id"])
    assert list(values(session, "KPLER_HORMUZ_CRUDE_OUT")) == [str(d0 + timedelta(days=n)) for n in range(3)]


def test_filtered_or_broken_hormuz_files_are_refused(session, settings):
    """下載時篩過 Commodity（沒有空載船、沒有乾散貨船）的整份拒收：不然別的序列會悄悄變成 0。少列的也拒收。"""
    d0 = TODAY - timedelta(days=10)
    name = f"{TODAY:%Y-%m-%d}_23_20_soh_crossing.xlsx"
    only_crude = [r for r in soh_rows(d0) if r[8] == "Crude/Co"]
    with pytest.raises(ImportFlowError, match="像是篩過 Commodity"):
        preview_file(session, settings, soh_file(only_crude), name, "auto")
    short = [h for h in SOH_HEADER if h != "Loading State"]
    with pytest.raises(ImportFlowError, match="少了這幾列：Loading State"):
        preview_file(session, settings, soh_file([[c for c, h in zip(r, SOH_HEADER) if h != "Loading State"]
                                                  for r in soh_rows(d0)], short), name, "auto")
    fresh = soh_rows(TODAY - timedelta(days=1))[:11]                # 只有最新兩天
    with pytest.raises(ImportFlowError, match="只有最新 2 天"):
        preview_file(session, settings, soh_file(fresh), name, "auto")


def test_hormuz_cells_that_cannot_be_trusted_are_refused(session, settings):
    """過船表裡拿不準的格不能悄悄算成 0：滿載油輪的數量是空的、錯誤格、NaN、負數（那一船的量會少掉，船數卻照算），
    滿載空載認不出（空的、Unknown），成品油的單位不是桶，都整份拒收。空載船數量是空的照常。"""
    d0 = TODAY - timedelta(days=10)
    name = f"{TODAY:%Y-%m-%d}_23_20_soh_crossing.xlsx"

    def with_row(row):
        return soh_file([*soh_rows(d0), row])

    bad = crossing(d0, "Exited MEG", "Laden", "Crude/Co", 2_000_000, "bbl", loaded="Iraq")
    for cell in ("#VALUE!", "#N/A", "nan", "-2,000,000", None):
        row = [*bad]
        row[SOH_HEADER.index("Quantity")] = cell
        with pytest.raises(ImportFlowError, match="數量讀不成數"):
            preview_file(session, settings, with_row(row), name, "auto")
    for state in (None, "Unknown"):
        row = [*bad]
        row[SOH_HEADER.index("Loading State")] = state
        with pytest.raises(ImportFlowError, match="認不出是滿載還是空載"):
            preview_file(session, settings, with_row(row), name, "auto")
    with pytest.raises(ImportFlowError, match="成品油的單位是 tons"):
        tons = crossing(d0, "Exited MEG", "Laden", "CPP", 40_000, "tons")
        preview_file(session, settings, with_row(tons), name, "auto")
    empty = crossing(d0, "Entered MEG", "Ballast", None, 0, "bbl")
    empty[SOH_HEADER.index("Quantity")] = None                         # 空載船的數量是空的：照常
    assert preview_file(session, settings, with_row(empty), name, "auto")["importable"] > 0


def test_download_date_comes_from_the_filename():
    from crudelab.connectors.kpler import downloaded_on
    today = date(2026, 12, 23)
    cases = {"World_monthly_exports_Crude_Co__by_origin_country___2026-12-13_18h12.xlsx": date(2026, 12, 13),
             "China daily imports Crude_Co, by grade - 2026-12-14 02h13.xlsx": date(2026, 12, 14),
             "ab12cd34ef56ab78_2026-12-20_23_20_soh_crossing.xlsx": date(2026, 12, 20),
             "World_weekly_inventories_by_onshore_offshore_status-2.xlsx": None,      # 本來就沒有日期
             "x___2026-13-40_18h12.xlsx": None,                                       # 不成立的日期
             "x___2026-12-24_00h10.xlsx": date(2026, 12, 24),                         # 差一天以內是時區
             "x___2027-01-05_18h12.xlsx": None}                                       # 晚於今天：不信
    assert {name: downloaded_on(name, today) for name in cases} == cases


def test_unfinished_period_is_judged_by_the_download_day_not_the_import_day(session, settings):
    """上個月底下載的月度表，這個月才導入：上個月那一行當時還沒結束（數是殘缺的），
    不能因為現在過了月就當成整月讀進來。"""
    first = TODAY.replace(day=1)
    last_month = first - timedelta(days=1)                              # 上個月最後一天下載的
    before = (last_month.replace(day=1) - timedelta(days=1)).replace(day=1)
    older = (before - timedelta(days=1)).replace(day=1)
    content = kpler_file("World monthly exports (Crude-Co by origin country)", ["Saudi Arabia"],
                         [[f"{older:%Y-%m}", 6000.0], [f"{before:%Y-%m}", 6100.0], [f"{last_month:%Y-%m}", 2500.0]])
    name = f"World_monthly_exports_Crude_Co_by_origin_country___{last_month:%Y-%m-%d}_23h50.xlsx"
    preview = preview_file(session, settings, content, name, "kpler_xls")
    assert any(f"{last_month:%Y-%m} 是這個月，還沒結束" in w for w in preview["warnings"])
    assert preview["vintage"] == last_month.isoformat()                 # 按期保存記成下載那天
    commit_batch(session, preview["batch_id"])
    assert values(session, "KPLER_EXP_SAUDI") == {str(older): 6000.0, str(before): 6100.0}


def test_an_older_download_imported_later_does_not_overwrite_a_newer_one(session, settings):
    """Kpler 的數常往回修訂。先導了新下載的，再補導舊下載的：舊的只進歷史，最新值不變，預覽裡說明。"""
    d0 = TODAY - timedelta(days=12)

    def soh(downloaded, barrels):
        rows = soh_rows(d0)
        rows[0] = crossing(d0, "Exited MEG", "Laden", "Crude/Co", barrels, "bbl", loaded="Saudi Arabia")
        return soh_file(rows), f"{downloaded:%Y-%m-%d}_23_20_soh_crossing.xlsx"

    newer = preview_file(session, settings, *soh(TODAY - timedelta(days=1), 2_600_000), "auto")
    assert newer["vintage"] == str(TODAY - timedelta(days=1))
    commit_batch(session, newer["batch_id"])
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT_SAUDI")[str(d0)] == 2600.0
    older = preview_file(session, settings, *soh(TODAY - timedelta(days=5), 900_000), "auto")      # 當時那天還是暫定數
    assert any("比庫裡已有的舊" in w and "最新值不變" in w for w in older["warnings"])
    commit_batch(session, older["batch_id"])
    assert values(session, "KPLER_HORMUZ_CRUDE_OUT_SAUDI")[str(d0)] == 2600.0

