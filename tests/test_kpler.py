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
    assert {c["series_code"]: c["n_values"] for c in sheet["columns"]} == {
        "KPLER_EXP_SAUDI": 3, "KPLER_EXP_RUSSIA": 3, "KPLER_EXP_WORLD": 3}        # 最後一列是平台加的全球合計
    assert "另有 1 列（國家 / 分類）平台裡沒有對應的序列，跳過" in sheet["note"]     # Senegal 量小沒設序列
    assert any(f"{THIS_MONTH} 是這個月，還沒結束" in w for w in preview["warnings"])
    commit_batch(session, preview["batch_id"])
    assert values(session, "KPLER_EXP_SAUDI") == {"2026-07-01": 4562.0, "2026-08-01": 2448.2, "2026-09-01": 6700.4}
    assert values(session, "CRUDE_PROD_SAUDI") == {}                           # 不會對到 OPEC 月報的沙特產量
    # 全球合計含平台沒單獨設序列的國家（Senegal）
    assert values(session, "KPLER_EXP_WORLD") == {"2026-07-01": 11560.0, "2026-08-01": 9354.3,
                                                   "2026-09-01": pytest.approx(13579.4)}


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
    weekly = kpler_file("World weekly imports (Crude-Co by destination country)", ["China"],
                        [["2026-W40", 6700.0], ["2026-W41", 6800.0]])
    with pytest.raises(ImportFlowError, match="是 weekly：imports 要選 Monthly"):
        preview_file(session, settings, weekly, "World_weekly_imports_Crude_Co_by_destination_country.xlsx",
                     "kpler_xls")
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
    name = "Weekly Commodities on water from Iran Crude_Co - 2026-12-15 01h24.xlsx"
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



def test_weekly_exports_go_to_their_own_series(session, settings):
    """周度的出口表（同一個頁面粒度選 Weekly）：進周度的序列，不碰月度的；日期是那一周的周一；這一周的不讀。"""
    monday = TODAY - timedelta(days=TODAY.weekday())
    rows = [[(monday - timedelta(weeks=k)).isoformat(), 6000.0 + k, 5000.0, 100.0] for k in (3, 2, 1, 0)]
    content = kpler_file("World weekly exports (Crude-Co, by origin country)",
                         ["Saudi Arabia", "Russian Federation", "Senegal"], rows)
    name = "World weekly exports Crude_Co, by origin country - 2026-12-15 18h55.xlsx"
    preview = preview_file(session, settings, content, name, "auto")
    assert {c["series_code"] for c in preview["sheets"][0]["columns"]} == {
        "KPLER_EXPW_SAUDI", "KPLER_EXPW_RUSSIA", "KPLER_EXPW_WORLD"}
    assert any("是這一周，還沒結束" in w for w in preview["warnings"])
    commit_batch(session, preview["batch_id"])
    week = timedelta(weeks=1)
    assert values(session, "KPLER_EXPW_SAUDI") == {
        str(monday - 3 * week): 6003.0, str(monday - 2 * week): 6002.0, str(monday - week): 6001.0}
    assert values(session, "KPLER_EXPW_WORLD")[str(monday - week)] == 11101.0
    assert values(session, "KPLER_EXP_SAUDI") == {}


def test_export_page_keeps_the_unfinished_week_out_of_the_average(session, settings, client):
    """全球出口頁：月度取上一個完整月；近 4 周不含最新那一周（還沒統計全）；最新一周單獨給；按地區小計。"""
    from crudelab import export_flows
    monday = TODAY - timedelta(days=TODAY.weekday())
    # 60 周：沙特每周 6000，最新一周只統計到 4000；科威特一周有一周沒有（噪音大）
    rows = [[(monday - timedelta(weeks=k)).isoformat(), 4000.0 if k == 1 else 6000.0, 2000.0 if k % 2 else 0.0, 500.0]
            for k in range(60, 0, -1)]
    weekly = kpler_file("World weekly exports (Crude-Co, by origin country)",
                        ["Saudi Arabia", "Kuwait", "Senegal"], rows)
    commit_batch(session, preview_file(
        session, settings, weekly, "World weekly exports Crude_Co, by origin country - 2026-12-15 18h55.xlsx",
        "auto")["batch_id"])
    commit_batch(session, preview_file(session, settings, EXPORTS, EXPORTS_NAME, "auto")["batch_id"])
    session.commit()
    data = client.get("/api/export-flows").json()
    assert data["has_monthly"] and data["has_weekly"] and data["average_weeks"] == export_flows.AVERAGE_WEEKS == 4
    middle_east = next(g for g in data["regions"] if g["name"] == "中東")
    saudi, kuwait = (next(r for r in middle_east["rows"] if r["key"] == key) for key in ("SAUDI", "KUWAIT"))
    assert (saudi["month"], saudi["month_date"]) == (6700.4, "2026-09-01")
    assert (saudi["four"], saudi["latest"]) == (6000.0, 4000.0)                # 4000 那一周沒有拉低平均
    assert saudi["latest_date"] == str(monday - timedelta(weeks=1))
    assert saudi["four_to"] == str(monday - timedelta(weeks=2)) and saudi["four_year_ago"] == 6000.0
    assert not saudi["noisy"] and kuwait["noisy"] and kuwait["month"] is None  # 科威特沒有月度：格子是空的
    assert middle_east["total"]["four"] == 7000.0 and middle_east["total"]["month"] == 6700.4
    assert data["world"]["name"] == "全球合計" and data["world"]["four"] == 7500.0       # 含沒單獨設序列的 Senegal
    assert [g["name"] for g in data["regions"]] == ["中東", "俄羅斯"]          # 俄羅斯只有月度那份裡有


def test_download_checklist_goes_by_import_history(session, settings, admin):
    """後台的 Kpler 下載清單：按導入記錄裡的文件名認上次哪天導入的；沒導入過的、過了節奏的標「該下了」。"""
    from datetime import datetime

    from crudelab import kpler_checklist
    from crudelab.models import ImportBatch
    batch = preview_file(session, settings, EXPORTS, "World monthly exports (Crude_Co, by origin country) — x.xlsx",
                         "auto")["batch_id"]
    commit_batch(session, batch)
    session.commit()
    rows = {r["key"]: r for r in admin.get("/api/imports/kpler-checklist").json()}
    assert len(rows) == 12 and not rows["exports_monthly"]["due"] and rows["exports_monthly"]["age_days"] < 1
    assert rows["exports_weekly"]["due"] and rows["exports_weekly"]["last_imported"] is None
    assert rows["arrivals_status"]["rhythm"] == "每周一、周四" and rows["exports_monthly"]["rhythm"] == "每周一"
    at = session.get(ImportBatch, batch).created_at
    later = {r["key"]: r for r in kpler_checklist.checklist(session, now=at + timedelta(days=8))}
    assert later["exports_monthly"]["due"] and isinstance(at, datetime)
