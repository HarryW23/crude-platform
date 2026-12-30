"""Kpler 逐筆清單：照真實導出的樣子讀；和哪一份到港表是同一次下載靠逐日核對；由它算出其餘的到港快照（桶和噸）；
「逐筆船貨」頁；撤銷。

表頭的名字和怪處（Cargo (tons) 出現兩次、一筆交易兩行、同船順帶的燃料油、編號是數字）照 2026-12-24 真實導出的文件；
船、量、密度都是編的。到港表（按船貨狀態、按油種、按品質）由同一批編出來的貨加總而成，所以和清單一格不差，
和真實下載的一樣。
"""
import io
import os
import time
from collections import defaultdict
from datetime import date, datetime, timedelta

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select
from test_kpler_arrivals import table

from crudelab import arrivals, cargo
from crudelab.connectors import kpler_trades
from crudelab.connectors.kpler_arrivals import ArrivalFileError
from crudelab.connectors.kpler_trades import BBL_PER_M3
from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.models import ImportBatch, KplerArrival, KplerArrivalSnapshot, KplerCargo, KplerTradeList, Observation

AS_OF = date(2026, 12, 14)
WINDOW = (-40, 60)            # 到港表排到的日子：下載日前 40 天到後 60 天（2026-11-04 至 2027-02-12）
ADJ = cargo.ADJUSTMENT
HEADER = ["Vessel", "Date (origin)", "Date (destination)", "Country (origin)", "Country (destination)", "Trade status",
          "Cargo (tons)", "Volume (bbl)", "Family", "Group", "Product", "Grade", "Grade API", "Grade Sulfur",
          "Zone Origin", "Installation origin", "Zone Destination", "Installation Destination", "Start (destination)",
          "Eta (destination)", "Volume (origin m3)", "Volume (destination m3)", "Id (Trade)", "Id (Shipment)",
          "IMO (vessel)", "Cargo Sources", "Buyer (destination)", "Seller (origin)", "Forecasted confidence",
          "Cargo (tons)"]
# (油種, 品質分類, 密度 噸/立方米, 來源國, 卸貨碼頭, 目的港)。油種空的那一種在到港表裡叫 Crude
KINDS = [("ESPO", "Light Sweet", 0.85, "Russian Federation", "Rizhao", "Rizhao Area"),
         ("Arab Lt.", "Light Sour", 0.86, "Saudi Arabia", "Qingdao Huangdao", "Qingdao"),
         ("Basrah Med.", "Medium Sour", 0.88, "Iraq", "", "Ningbo"),
         ("Merey", "Heavy Sour", 0.96, "", "Dongjiakou Oil Terminal", "Dongjiakou"),
         ("", "Unknown", 0.826, "Malaysia", "", "China")]


def status_on(offset: int) -> str:
    return "Delivered" if offset < 0 else "In Transit" if offset <= 20 else "Scheduled"


def fleet(as_of: date = AS_OF, first: date | None = None, last: date | None = None) -> list[dict]:
    """編出來的貨：每天五筆（五種油各一筆，約一千萬桶），狀態按離下載日幾天定。
    從到港表第一天所在的季度初排到下載日後 48 天（AS_OF 是 2026-10-01 至 2027-01-31）。
    貨號只和到港日、第幾筆有關：換一個下載日再編，同一筆貨還是同一個號。"""
    start = as_of + timedelta(days=WINDOW[0])
    first = first or date(start.year, (start.month - 1) // 3 * 3 + 1, 1)
    last = last or as_of + timedelta(days=48)
    out = []
    day = first
    while day <= last:
        for n, (grade, _, density, origin, terminal, port) in enumerate(KINDS):
            m3 = 300000 + 5000 * n + 1000 * (day.toordinal() % 7)
            out.append({"day": day, "status": status_on((day - as_of).days), "m3": m3, "tonnes": int(m3 * density),
                        "grade": grade, "origin": origin, "terminal": terminal, "port": port,
                        "trade": 800000000 + day.toordinal() * 10 + n, "shipment": 20000000 + day.toordinal() * 10 + n,
                        "vessel": f"TANKER {day.toordinal() % 97} {n}"})
        day += timedelta(days=1)
    return out


def row_of(c: dict) -> list:
    stamp = f"{c['day']} 08:30"
    return [c["vessel"], "2026-09-01 00:00", stamp, c["origin"] or None, c.get("country", "China"), c["status"],
            c["tonnes"], int(c["m3"] * BBL_PER_M3), "Dirty", c.get("group", "Crude/Co"),
            c.get("product", "Crude"), c["grade"] or None, 30.5, 1.2, "Loading Zone", None, c["port"],
            c["terminal"] or None, stamp if c["status"] == "Delivered" else None,
            None if c["status"] == "Delivered" else stamp, c["m3"], c.get("trade_m3", c["m3"]), c["trade"],
            c["shipment"], 9400000 + c["trade"] % 1000, "Market,Port", "Buyer A,Buyer B", None, None, c["tonnes"]]


def export(cargoes: list[dict], header: list[str] | None = None, rows: list[list] | None = None) -> bytes:
    """照 Kpler 導出的樣子：工作表叫 export，第一行表頭，一行一筆貨。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "export"
    ws.append(header or HEADER)
    for line in rows if rows is not None else [row_of(c) for c in cargoes]:
        ws.append(line)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def quarter(cargoes: list[dict], year: int, q: int) -> list[dict]:
    return [c for c in cargoes if c["day"].year == year and (c["day"].month - 1) // 3 + 1 == q]


def flows(cargoes: list[dict], key, header: list[str], as_of: date = AS_OF, adjustment: dict[int, float] | None = None,
          days: tuple[int, int] = WINDOW, unit: str = "kb") -> bytes:
    """由同一批貨加總成的到港表（千桶，或千噸）。key：一筆貨歸哪一列。"""
    daily: dict[int, list[float]] = defaultdict(lambda: [0.0] * len(header))
    for c in cargoes:
        offset = (c["day"] - as_of).days
        if days[0] <= offset <= days[1]:
            daily[offset][header.index(key(c))] += c["m3"] * BBL_PER_M3 / 1000 if unit == "kb" else c["tonnes"] / 1000
    for offset, kb in (adjustment or {}).items():
        daily[offset][header.index(ADJ)] += kb
    return table(header, dict(daily), days=days, as_of=as_of)


STATUS_HEADER = ["Delivered", "In Transit", "Scheduled", ADJ, "Loading"]


def name_of(split: str, as_of: date = AS_OF, clock: str = "02h13") -> str:
    return f"China daily imports Crude_Co, by {split} - {as_of} {clock}.xlsx"


def status_table(cargoes: list[dict], as_of: date = AS_OF, **more) -> bytes:
    return flows(cargoes, lambda c: c["status"], STATUS_HEADER, as_of, **more)


def grade_of(c: dict) -> str:
    return c["grade"] or c.get("product", "Crude")


def class_of(c: dict) -> str:
    return next(kind for grade, kind, *_ in KINDS if grade == c["grade"])


def load(session, settings, content: bytes, name: str = "export.xlsx", accept_hold: bool = False) -> dict:
    preview = preview_file(session, settings, content, name, "auto")
    assert preview["source_code"] == "kpler_xls"
    return commit_batch(session, preview["batch_id"], accept_hold=accept_hold)


def download(session, settings, as_of: date = AS_OF, quarters=((2026, 4), (2027, 1)), teach: bool = True,
             adjustment: dict[int, float] | None = None, last: date | None = None) -> tuple[list[dict], dict]:
    """一次完整的下載：按船貨狀態的日表，（teach 時）按油種、按品質的兩張表，和幾個季度的清單。
    回傳 (那一批貨, 最後一份清單的入庫結果)。"""
    cargoes = fleet(as_of, last=last)
    load(session, settings, status_table(cargoes, as_of, adjustment=adjustment), name_of("trade status", as_of))
    if teach:
        grades = sorted({grade_of(c) for c in cargoes})
        kinds = sorted({class_of(c) for c in cargoes})
        load(session, settings, flows(cargoes, grade_of, grades, as_of), name_of("grade", as_of))
        load(session, settings, flows(cargoes, class_of, kinds, as_of), name_of("crude quality", as_of))
    result = {}
    for year, q in quarters:
        result = load(session, settings, export(quarter(cargoes, year, q)), f"export-{year}Q{q}.xlsx")
    return cargoes, result


def derived(session, split: str, unit: str = "kb") -> KplerArrivalSnapshot | None:
    return session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.split == split,
        KplerArrivalSnapshot.unit == unit)).one_or_none()


def cells(session, snapshot: KplerArrivalSnapshot) -> dict[tuple[date, str], float]:
    return {(d, k): v for d, k, v in session.execute(select(
        KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(KplerArrival.snapshot_id == snapshot.id))}


def expected(cargoes: list[dict], key, unit: str, first: date, last: date) -> dict[tuple[date, str], float]:
    out: dict[tuple[date, str], float] = defaultdict(float)
    for c in cargoes:
        if first <= c["day"] <= last:
            out[(c["day"], key(c))] += c["m3"] * BBL_PER_M3 / 1000 if unit == "kb" else c["tonnes"] / 1000
    return out


# ------------------------------ 讀文件 ------------------------------

def test_reads_the_export_as_kpler_writes_it(tmp_path):
    cargoes = quarter(fleet(), 2026, 4)[:10]
    second = dict(cargoes[0], grade="Castilla", shipment=cargoes[0]["shipment"] + 5, m3=120000, tonnes=110000,
                  trade_m3=cargoes[0]["m3"] + 120000)                # 一筆交易裝兩種油：兩行，Id (Trade) 相同
    fuel = dict(cargoes[1], group="Fuel Oils", shipment=1, trade=2)  # 同船順帶的燃料油：不算
    condensate = dict(cargoes[2], grade="", product="Condensate", shipment=3, trade=4)
    path = tmp_path / "export.xlsx"
    path.write_bytes(export([*cargoes, second, fuel, condensate]))
    found = kpler_trades.read(path)
    assert found is not None and (found.zone, found.dropped, len(found.rows)) == ("China", 1, 12)
    assert (found.first_day, found.last_day) == (date(2026, 10, 1), date(2026, 10, 2))
    assert found.months() == (date(2026, 10, 1), date(2026, 10, 31))              # 自稱管整個月
    first = found.rows[0]
    assert first["trade_id"] == str(cargoes[0]["trade"]) and first["imo"].isdigit() and first["source_row"] == 2
    assert first["destination_at"] == datetime(2026, 10, 1, 8, 30) and first["destination_date"] == date(2026, 10, 1)
    assert (first["m3"], first["tonnes"], first["api"], first["sources"]) == (cargoes[0]["m3"], cargoes[0]["tonnes"],
                                                                             30.5, "Market,Port")
    assert first["start"] == datetime(2026, 10, 1, 8, 30) and first["eta"] is None
    assert first["buyer"] == "Buyer A,Buyer B"
    assert found.rows[2]["terminal"] == "" and found.rows[3]["origin"] == ""       # 沒填的是空字串
    assert [kpler_trades.label(r) for r in found.rows[-2:]] == ["Castilla", "Condensate"]
    assert kpler_trades.label(found.rows[4]) == "Crude"                           # 油種、沒有的按 Product
    assert found.rows[-2]["trade_id"] == first["trade_id"] and found.rows[-2]["shipment_id"] != first["shipment_id"]


def test_numbers_resaved_by_excel_as_floats_are_the_same_ids(tmp_path):
    cargoes = quarter(fleet(), 2026, 4)[:2]
    rows = [row_of(c) for c in cargoes]
    for row in rows:
        for name in ("Id (Trade)", "Id (Shipment)", "IMO (vessel)"):
            row[HEADER.index(name)] = float(row[HEADER.index(name)])
        row[HEADER.index("Date (destination)")] = datetime(2026, 10, 1, 8, 30)      # 日期被 Excel 轉成了日期格
    path = tmp_path / "export.xlsx"
    path.write_bytes(export([], rows=rows))
    found = kpler_trades.read(path)
    assert found is not None and found.rows[0]["trade_id"] == str(cargoes[0]["trade"])
    assert found.rows[0]["destination_date"] == date(2026, 10, 1)


@pytest.mark.parametrize("column,value,reason", [
    ("Trade status", "Arrived", "船貨狀態"), ("Volume (origin m3)", 0, "立方米"),
    ("Volume (origin m3)", "many", "不是數字"),
    ("Cargo (tons)", -5, "不一樣"), ("Date (destination)", None, "Date"), ("Date (destination)", "soon", "日期"),
    ("Id (Shipment)", None, "重複"), ("Country (destination)", "India", "目的國"), ("Grade", "#N/A", "錯誤值"),
    ("Vessel", "V" * 200, "128")])
def test_one_bad_row_rejects_the_whole_list(tmp_path, column, value, reason):
    rows = [row_of(c) for c in quarter(fleet(), 2026, 4)[:3]]
    rows[1][HEADER.index(column)] = value
    path = tmp_path / "export.xlsx"
    path.write_bytes(export([], rows=rows))
    with pytest.raises(ArrivalFileError, match=reason):
        kpler_trades.read(path)


def test_same_cargo_twice_missing_columns_and_other_files(tmp_path):
    rows = [row_of(c) for c in quarter(fleet(), 2026, 4)[:2]]
    path = tmp_path / "export.xlsx"
    path.write_bytes(export([], rows=[rows[0], rows[0]]))
    with pytest.raises(ArrivalFileError, match="第 3 行.*重複"):
        kpler_trades.read(path)
    cut = [h for h in HEADER if h != "Trade status"]
    kept = [v for h, v in zip(HEADER, rows[0], strict=True) if h != "Trade status"]
    path.write_bytes(export([], header=cut, rows=[kept]))
    with pytest.raises(ArrivalFileError, match="少了這幾列：Trade status"):
        kpler_trades.read(path)
    path.write_bytes(export([], rows=[[*row_of(dict(c, group="Fuel Oils"))] for c in quarter(fleet(), 2026, 4)[:2]]))
    with pytest.raises(ArrivalFileError, match="沒有原油"):
        kpler_trades.read(path)
    path.write_bytes(status_table(fleet()))                           # 到港表不是逐筆清單
    assert kpler_trades.read(path) is None
    (tmp_path / "notes.csv").write_text("Id (Trade),Id (Shipment),Volume (origin m3)\n1,2,3\n")
    assert kpler_trades.read(tmp_path / "notes.csv") is None


# ------------------------------ 和哪一份到港表是同一次下載 ------------------------------

def test_list_takes_its_download_time_from_the_table_it_matches(session, settings):
    earlier = AS_OF - timedelta(days=3)
    load(session, settings, status_table(fleet(earlier), earlier), name_of("trade status", earlier, "09h00"))
    cargoes = fleet()
    table_batch = load(session, settings, status_table(cargoes), name_of("trade status"))["batch_id"]
    newer = AS_OF + timedelta(days=2)                                 # 更新的一份表，但不是這份清單那次下載的
    load(session, settings, status_table(fleet(newer), newer), name_of("trade status", newer, "10h00"))
    preview = preview_file(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx", "auto")
    assert preview["hold"] == [] and preview["importable"] == 460 and preview["sheets"] == []
    info = preview["arrivals"]
    assert (info["split"], info["zone"], info["downloaded"]) == ("kpler_trades", "China", "2026-12-14 02:13")
    assert (info["first_date"], info["last_date"]) == ("2026-11-04", "2026-12-31")     # 清單管的月份和表都排到的日子
    assert any(f"批次 {table_batch}" in w and "58 天，每一天、每種狀態都一致" in w for w in preview["warnings"])
    result = commit_batch(session, preview["batch_id"])
    assert result["inserted"] == 460 and result["arrivals"]["as_of"] == "2026-12-14"
    entry = session.scalars(select(KplerTradeList)).one()
    assert (entry.as_of, entry.downloaded, entry.first_date, entry.last_date, entry.cargoes, entry.dropped) == (
        AS_OF, "2026-12-14 02:13", date(2026, 11, 4), date(2026, 12, 31), 460, 0)
    assert session.scalar(select(func.count()).select_from(KplerCargo)) == 460
    assert session.scalar(select(func.count()).select_from(Observation)) == 0          # 不進序列


def test_list_with_no_table_covering_its_days_is_refused(session, settings):
    cargoes = fleet()
    with pytest.raises(ImportFlowError, match="先導入那張表"):
        preview_file(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx", "auto")
    session.rollback()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    session.commit()
    with pytest.raises(ImportFlowError, match="2026-07-01 至 2026-09-30.*先導入那張表"):       # 表排不到 7–9 月
        preview_file(session, settings, export(quarter(fleet(first=date(2026, 7, 1)), 2026, 3)), "export.xlsx", "auto")
    session.rollback()
    later = fleet(first=date(2027, 4, 1), last=date(2027, 4, 30))      # 下下個季度的清單：表只排到 2 月 12 日
    with pytest.raises(ImportFlowError, match="只排到 2027-02-12.*這次用不上，不用導"):
        preview_file(session, settings, export(later), "export.xlsx", "auto")
    session.rollback()
    with pytest.raises(ImportFlowError, match="數據源要選"):
        preview_file(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx", "reuters_xls")


def test_list_that_does_not_match_is_refused_with_the_reason(session, settings, cfg):
    """對不上的清單一律不收（沒有「勾選確認也能收」的路），拒收的說明裡寫差在哪、多半是什麼原因。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    session.commit()
    whole = quarter(cargoes, 2026, 4)

    def refused(rows: list[dict]) -> str:
        with pytest.raises(ImportFlowError) as caught:
            preview_file(session, settings, export(rows), "export.xlsx", "auto")
        session.rollback()
        return str(caught.value)

    # 清單每次只載入 40 行：沒滾到底就導出的話，只有最後那些天的貨。它管的月份（12 月）裡前面九天對不上
    short = refused([c for c in whole if c["day"] >= date(2026, 12, 10)])
    assert "2026-12-01 至 2026-12-31 的 31 天裡有 9 天不一樣" in short and "沒滾到最底下" in short
    assert "2026-12-14 02:13 下載的按船貨狀態到港表" in short
    # 一筆貨挪了一天、另一天少了兩筆：只差三天，但合計差了 0.5% 以上，不照收（只挪一筆的照收，見下面 near 那幾條）
    moved = dict(whole[-1], day=whole[-1]["day"] - timedelta(days=1))
    few = refused([c for c in [*whole[:-1], moved] if not (c["day"] == date(2026, 12, 5) and c["trade"] % 10 < 2)])
    assert "58 天裡有 3 天不一樣" in few and "只差這麼幾天，但這段日子的合計差了" in few
    assert "超過能照收的 0.5%，沒有照收" in few and "重新下載一份" in few
    other = refused(quarter(fleet(AS_OF - timedelta(days=6)), 2026, 4))  # 六天前那次下載的清單，那次的表沒導入
    assert "不是同一次下載的" in other and "先導入同一次下載的那張" in other
    assert session.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.source_code == "kpler_xls",
                                                                              ImportBatch.status == "previewed")) == 0
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "export.xlsx").write_bytes(export([c for c in whole if c["day"] >= date(2026, 12, 10)]))
    os.utime(inbox / "export.xlsx", (time.time() - 120,) * 2)
    from crudelab import jobs
    from crudelab.models import JobRun
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "failed"
    assert "沒滾到最底下" in session.get(JobRun, result["id"]).detail["files"][0]["error"]
    assert session.scalar(select(func.count()).select_from(KplerTradeList)) == 0


def test_when_nothing_matches_the_closest_table_is_named(session, settings):
    """幾份表都對不上時，說明裡拿來比的是差得最少的那一份，不是最新的那一份。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    newer = AS_OF + timedelta(days=4)
    load(session, settings, status_table(fleet(newer), newer), name_of("trade status", newer, "10h00"))
    session.commit()
    whole = quarter(cargoes, 2026, 4)
    late = {date(2026, 12, 20), date(2026, 12, 24), date(2026, 12, 28)}        # 三筆貨各挪了一天：六天不一樣，不照收
    shifted = [dict(c, day=c["day"] - timedelta(days=1)) if c["day"] in late and c["trade"] % 10 == 0 else c
               for c in whole]
    with pytest.raises(ImportFlowError, match="最接近的是 2026-12-14 02:13 下載的.*有 6 天不一樣"):
        preview_file(session, settings, export(shifted), "export.xlsx", "auto")


# ------------------------------ 由清單算出到港快照 ------------------------------

def test_derived_snapshots_equal_what_kpler_would_have_given(session, settings):
    cargoes, result = download(session, settings, adjustment={-20: 1850.0})
    first, last = AS_OF + timedelta(days=WINDOW[0]), AS_OF + timedelta(days=WINDOW[1])
    assert "已經由逐筆清單算出來（2026-12-14 02:13 下載，2026-11-04 至 2027-02-12" in result["warnings"][0]
    assert "調整量 185 萬桶" in result["warnings"][0]
    anchor = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.split == "trade_status", KplerArrivalSnapshot.derived_from.is_(None))).one()
    found = session.scalars(select(KplerArrivalSnapshot).where(KplerArrivalSnapshot.derived_from.is_not(None))).all()
    assert sorted((s.split, s.unit) for s in found) == sorted(
        [(split, unit) for unit in ("kb", "kt") for split in cargo.DERIVED_SPLITS] + [("trade_status", "kt")])
    for snapshot in found:                # 下載日、下載時間、日期範圍跟着那份表；記在最後一份清單的批次上
        assert (snapshot.derived_from, snapshot.as_of, snapshot.downloaded, snapshot.first_date, snapshot.last_date,
                snapshot.batch_id, snapshot.zone) == (anchor.id, AS_OF, "2026-12-14 02:13", first, last,
                                                     result["batch_id"], "China")
    keys = {"grade": grade_of, "crude_quality": class_of, "origin_country": lambda c: c["origin"] or "Unknown",
            "destination_installation": lambda c: c["terminal"] or "Unknown", "trade_status": lambda c: c["status"]}
    adjusted = AS_OF - timedelta(days=20)
    for snapshot in found:
        want = expected(cargoes, keys[snapshot.split], snapshot.unit, first, last)
        got = cells(session, snapshot)
        extra = got.pop((adjusted, ADJ))                  # 表裡的調整量照抄（千桶），千噸按公開的桶噸比折
        assert extra == (1850.0 if snapshot.unit == "kb" else pytest.approx(1850.0 / 7.18))
        assert got.keys() == want.keys()
        assert all(got[key] == pytest.approx(want[key], abs=1e-6) for key in want)
    data = arrivals.summary(session, "China", "kt")       # 頁面：千噸的五種拆分都有，山東供需用千噸
    assert data["unit"] == "kt" and data["overview"]["has_status"]
    assert [s["split"] for s in data["splits"]] == list(cargo.DERIVED_SPLITS)
    assert not any(s["stale"] for s in data["splits"]) and data["shandong"]["supply"]["unit"] == "kt"
    week = data["shandong"]["supply"]["windows"][0]
    span = [c for c in cargoes if AS_OF - timedelta(days=14) <= c["day"] <= AS_OF - timedelta(days=8)]
    assert week["sd"] == pytest.approx(sum(c["tonnes"] for c in span if c["terminal"] in (
        "Rizhao", "Qingdao Huangdao", "Dongjiakou Oil Terminal")) / 1000)
    assert week["total"] == pytest.approx(sum(c["tonnes"] for c in span) / 1000)


def test_chart_bars_say_how_much_has_not_arrived_by_status(session, settings):
    """圖上能一類一類去掉還沒到的貨（2026-12-30 他要的）：最新那份表的每根柱另帶已裝船在途、正在裝、排期未裝各多少，
    按列分，和清單裡的行對得上。由清單算出來的拆分、同一次下載的 Kpler 自己的拆分表都有；沒有清單就分不出，不帶。"""
    cargoes = fleet()
    for c in cargoes:                                   # 編的貨裡沒有正在裝的：下載日後第 3 天的算正在裝
        if (c["day"] - AS_OF).days == 3:
            c["status"] = "Loading"
    load(session, settings, status_table(cargoes), name_of("trade status"))
    grades = sorted({grade_of(c) for c in cargoes})
    load(session, settings, flows(cargoes, grade_of, grades), name_of("grade"))       # Kpler 自己的按油種表
    bare = arrivals.summary(session, "China")
    assert [(s["split"], s["by_status"]) for s in bare["splits"]] == [("grade", False)]       # 還沒有清單：分不出
    assert not any("scheduled_kb" in bar for s in bare["splits"] for bar in s["weekly"] + s["monthly"])
    for year, q in ((2026, 4), (2027, 1)):
        load(session, settings, export(quarter(cargoes, year, q)), f"export-{year}Q{q}.xlsx")
    keys = {"grade": grade_of, "crude_quality": lambda c: cargo.UNCLASSED,
            "origin_country": lambda c: c["origin"] or "Unknown",
            "destination_installation": lambda c: c["terminal"] or "Unknown"}
    names = {"transit": "In Transit", "loading": "Loading", "scheduled": "Scheduled"}
    for unit in ("kb", "kt"):
        data = arrivals.summary(session, "China", unit)
        assert sorted(s["split"] for s in data["splits"]) == sorted(cargo.DERIVED_SPLITS)
        assert all(s["by_status"] for s in data["splits"])
        grade = next(s for s in data["splits"] if s["split"] == "grade")
        assert grade["derived"] is (unit == "kt")                    # 千桶的是 Kpler 自己的表，千噸的是清單算的
        for s in data["splits"]:
            for bar in s["weekly"] + s["monthly"]:
                first, last = date.fromisoformat(bar["from"]), date.fromisoformat(bar["to"])
                for name, status in names.items():
                    want = expected([c for c in cargoes if c["status"] == status], keys[s["split"]], unit, first, last)
                    by_key: dict[str, float] = defaultdict(float)
                    for (_, key), value in want.items():
                        by_key[key] += value
                    assert bar[f"{name}_kb"] == pytest.approx(dict(by_key), abs=1e-6), (s["split"], bar["from"], name)
                coming = {key: sum(bar[f"{name}_kb"].get(key, 0) for name in names) for key in bar["kb"]}
                if bar["ahead"]:                        # 整段還沒到的柱：三類加起來就是整根
                    assert coming == pytest.approx(bar["kb"], abs=1e-6)
                assert all(coming[key] <= bar["kb"][key] + 1e-6 for key in bar["kb"])
        week = next(s for s in data["splits"] if s["split"] == "origin_country")["weekly"]
        assert any(bar["loading_kb"] for bar in week) and any(bar["scheduled_kb"] for bar in week)


def test_kplers_own_quality_table_is_not_split_by_status_until_classes_are_known(session, settings):
    """Kpler 自己的按品質表（同一次下載）：油種的品質分類還沒學到時，清單裡還沒到的貨全記在「未歸類」，表裡沒有這一列，
    減不到任何一項上。這時圖上不能出「去掉還沒到的貨」的開關（第九輪審計）；學到了才出。別的拆分不受影響。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    kinds = sorted({class_of(c) for c in cargoes})
    # 只導了按品質的，沒導按油種的
    load(session, settings, flows(cargoes, class_of, kinds), name_of("crude quality"))
    for year, q in ((2026, 4), (2027, 1)):
        load(session, settings, export(quarter(cargoes, year, q)), f"export-{year}Q{q}.xlsx")
    splits = {s["split"]: s for s in arrivals.summary(session, "China")["splits"]}
    assert splits["crude_quality"]["derived"] is False and splits["crude_quality"]["by_status"] is False
    assert not any("scheduled_kb" in bar for bar in splits["crude_quality"]["weekly"])
    assert splits["origin_country"]["by_status"] and splits["grade"]["by_status"]
    grades = sorted({grade_of(c) for c in cargoes})
    load(session, settings, flows(cargoes, grade_of, grades), name_of("grade"))            # 補上按油種的：分類學到了
    splits = {s["split"]: s for s in arrivals.summary(session, "China")["splits"]}
    assert splits["crude_quality"]["by_status"] is True
    bar = next(b for b in splits["crude_quality"]["weekly"] if b["scheduled_kb"])
    assert set(bar["scheduled_kb"]) <= set(bar["kb"])


def test_grades_without_a_class_are_listed_apart_until_the_two_tables_teach_them(session, settings):
    cargoes, result = download(session, settings, teach=False)
    assert "5 個油種平台還推不出屬於哪一類，單獨列在「未歸類」（佔 100.0%" in result["warnings"][0]
    snapshot = derived(session, "crude_quality")
    assert snapshot is not None and {key for _, key in cells(session, snapshot)} == {"未歸類"}
    by_grade = cells(session, derived(session, "grade"))            # 總量不變，只是沒分類
    assert sum(cells(session, snapshot).values()) == pytest.approx(sum(by_grade.values()))
    first_id = snapshot.id
    grades = sorted({grade_of(c) for c in cargoes})
    assert load(session, settings, flows(cargoes, grade_of, grades), name_of("grade"))["warnings"][0]
    assert {key for _, key in cells(session, derived(session, "crude_quality"))} == {"未歸類"}   # 只有按油種的表推不出
    taught = load(session, settings, flows(cargoes, class_of, sorted({class_of(c) for c in cargoes})),
                  name_of("crude quality"))
    assert "未歸類" not in taught["warnings"][0] and "已經由逐筆清單算出來" in taught["warnings"][0]
    snapshot = derived(session, "crude_quality")
    assert snapshot.id == first_id and snapshot.batch_id != taught["batch_id"]      # 原地更新，還是記在清單的批次上
    assert cargo.classes(session, "China") == {grade or "Crude": kind for grade, kind, *_ in KINDS}
    want = expected(cargoes, class_of, "kb", snapshot.first_date, snapshot.last_date)
    assert cells(session, snapshot) == pytest.approx(want, abs=1e-6)
    revert_batch(session, taught["batch_id"], "test")                      # 那張表撤銷了：又推不出來，歸回「未歸類」
    assert {key for _, key in cells(session, derived(session, "crude_quality"))} == {"未歸類"}


def test_classes_learned_later_also_reach_earlier_downloads(session, settings):
    earlier = AS_OF - timedelta(days=4)
    download(session, settings, earlier, teach=False)
    cargoes, _ = download(session, settings, teach=True)                   # 這一次連同那兩張表一起導了
    both = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.split == "crude_quality",
        KplerArrivalSnapshot.unit == "kb")).all()
    assert sorted(s.as_of for s in both) == [earlier, AS_OF]
    assert all("未歸類" not in {key for _, key in cells(session, s)} for s in both)


def test_pair_of_tables_that_do_not_add_up_teaches_nothing():
    day, tomorrow = date(2026, 12, 1), date(2026, 12, 2)
    grades = {"Sokol": {day: 700.0}, "Urals": {day: 300.0, tomorrow: 400.0}}
    # 按品質的表是幾分鐘前下的，那時 Sokol 還是 500：當天兩張表的合計對不上，這一天不用，只剩第二天
    kinds = {"Light Sweet": {day: 500.0}, "Medium Sour": {day: 300.0, tomorrow: 400.0}}
    assert cargo._assign(grades, kinds) == {"Urals": "Medium Sour"}
    # 合計一樣、裡面挪過（一筆貨換了油種）：推完有一個分類減不到 0，整對不用
    grades = {"A": {day: 600.0, tomorrow: 100.0}, "B": {day: 400.0}}
    kinds = {"Sweet": {day: 500.0, tomorrow: 100.0}, "Sour": {day: 500.0}}
    assert cargo._assign(grades, kinds) == {}


def test_ambiguous_grades_get_no_class():
    day = date(2026, 12, 1)
    grades = {"A": {day: 100.0}, "B": {day: 100.0}, "C": {day: 50.0, day + timedelta(days=1): 70.0}}
    kinds = {"Sweet": {day: 150.0, day + timedelta(days=1): 70.0}, "Sour": {day: 100.0}}
    # C 第二天只有 Sweet 裝得下；減掉它以後 Sweet 第一天剩 100，A、B 兩邊都裝得下，分不出來：不猜
    assert cargo._assign(grades, kinds) == {"C": "Sweet"}


def test_partial_download_says_what_is_missing_and_writes_nothing(session, settings):
    _, result = download(session, settings, quarters=((2026, 4),))
    assert result["warnings"] == [
        "赴華到港的各種拆分還沒有更新到 2026-12-14 02:13 這次下載：2027-01-01 至 2027-02-12 還沒有逐筆清單"
        "（把那個季度的柱子也導出來）"]
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None))) == 0
    assert [s["split"] for s in arrivals.summary(session, "China")["splits"]] == ["crude_quality", "grade"]   # 文件原表


def test_older_days_may_be_left_out_but_the_last_thirty_must_be_there(session, settings):
    """上個季度沒導出：下載日前 30 天都在本季度裡的話照樣算，範圍從本季度第一天起。"""
    as_of = date(2026, 2, 5)                              # 表從 12 月 27 日排起；前 30 天是 1 月 6 日起，都在一季度
    cargoes = fleet(as_of, last=date(2026, 4, 30))
    load(session, settings, status_table(cargoes, as_of), name_of("trade status", as_of))
    result = load(session, settings, export(quarter(cargoes, 2026, 1)), "export.xlsx")
    assert result["warnings"] == [
        "赴華到港的各種拆分還沒有更新到 2026-02-05 02:13 這次下載：2025-12-27 至 2025-12-31、2026-04-01 至 2026-04-06 "
        "還沒有逐筆清單（把那個季度的柱子也導出來）"]
    assert derived(session, "grade") is None              # 4 月的還沒導：表的後一段算不出來
    result = load(session, settings, export(quarter(cargoes, 2026, 2)), "export-2.xlsx")
    snapshot = derived(session, "grade")
    assert snapshot is not None and (snapshot.first_date, snapshot.last_date) == (date(2026, 1, 1), date(2026, 4, 6))
    assert "更早的 2025-12-27 至 2025-12-31 這次沒有導出清單，沒有算進去" in result["warnings"][0]
    want = expected(cargoes, grade_of, "kb", date(2026, 1, 1), date(2026, 4, 6))
    assert cells(session, snapshot) == pytest.approx(want, abs=1e-6)
    overview = arrivals.summary(session, "China")         # 總覽照舊用那份按船貨狀態的表（從 12 月 27 日起）
    assert overview["overview"]["first_date"] == "2025-12-27" and overview["splits"][0]["first_date"] == "2026-01-01"
    assert overview["splits"][0]["past_days"] == 30


def test_only_lists_of_the_same_download_are_used(session, settings):
    """上一次下載導過四季度的清單，這一次沒導：那幾天不借上一次的（Kpler 事後會補油種、補碼頭，量不變看不出來）。
    剛過季的頭 30 天裡上個季度還在「下載日前 30 天」之內，所以要連上個季度一起導出，否則算不出來。"""
    first_day = date(2026, 1, 5)
    download(session, settings, first_day, ((2025, 4), (2026, 1)), teach=False)
    later = date(2026, 1, 9)
    cargoes = fleet(later)
    load(session, settings, status_table(cargoes, later), name_of("trade status", later))
    result = load(session, settings, export(quarter(cargoes, 2026, 1)), "export.xlsx")
    assert result["warnings"] == [
        "赴華到港的各種拆分還沒有更新到 2026-01-09 02:13 這次下載：2025-11-30 至 2025-12-31 還沒有逐筆清單"
        "（把那個季度的柱子也導出來）"]
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.as_of == later)) == 0
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.as_of == first_day)) == 9   # 上次的還在
    result = load(session, settings, export(quarter(cargoes, 2025, 4)), "export-2.xlsx")
    assert "已經由逐筆清單算出來（2026-01-09 02:13 下載，2025-11-30 至 2026-03-10" in result["warnings"][0]
    assert "更早的" not in result["warnings"][0]


def test_recomputing_leaves_unchanged_snapshots_alone(session, settings):
    """重算時內容沒變的快照不動（連編號都不變）：頁面正讀着的那一份不會被換掉，也不會因為重寫而排到別的表前面。"""
    cargoes, _ = download(session, settings)
    before = {(s.split, s.unit): (s.id, s.batch_id) for s in session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None)))}
    load(session, settings, flows(cargoes, lambda c: c["origin"] or "Unknown",
                                  sorted({c["origin"] or "Unknown" for c in cargoes})), name_of("origin country"))
    load(session, settings, flows(cargoes, grade_of, sorted({grade_of(c) for c in cargoes})), name_of("grade"))
    again = load(session, settings, export(quarter(cargoes, 2027, 1)), "export-again.xlsx")     # 同一份清單又導了一次
    after = {(s.split, s.unit): (s.id, s.batch_id) for s in session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None)))}
    assert {key: value[0] for key, value in after.items()} == {key: value[0] for key, value in before.items()}
    assert {batch for _, batch in after.values()} == {again["batch_id"]}            # 記到最後導入的那份清單上
    snapshot = derived(session, "grade")
    assert cells(session, snapshot) == pytest.approx(
        expected(cargoes, grade_of, "kb", snapshot.first_date, snapshot.last_date), abs=1e-6)      # 沒有算兩遍


def test_kplers_own_table_of_the_same_download_is_shown_before_the_computed_one(session, settings):
    cargoes, _ = download(session, settings)
    data = arrivals.summary(session, "China")
    file_grade = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.split == "grade", KplerArrivalSnapshot.derived_from.is_(None))).one()
    shown = {s["split"]: s for s in data["splits"]}
    assert shown["grade"]["batch_id"] == file_grade.batch_id and shown["grade"]["derived"] is False
    assert shown["origin_country"]["derived"] is True and not shown["origin_country"]["stale"]
    preview = preview_file(session, settings, flows(cargoes, grade_of, sorted({grade_of(c) for c in cargoes})),
                           name_of("grade", clock="02h20"), "auto")
    assert sum("這一天已經導入過" in w for w in preview["warnings"]) == 1          # 說的是那份文件原表，不是算出來的
    assert f"批次 {file_grade.batch_id}）" in next(w for w in preview["warnings"] if "這一天已經導入過" in w)


def test_tables_downloaded_again_later_the_same_day_make_the_computed_ones_stale(session, settings):
    """早上導了表和清單；下午又下了一次按船貨狀態的表、沒導清單：總覽用下午的，算出來的幾種還是早上的，要標出來。"""
    download(session, settings)
    afternoon = fleet()
    afternoon[-1] = dict(afternoon[-1], m3=afternoon[-1]["m3"] + 1000)
    load(session, settings, status_table(afternoon), name_of("trade status", clock="15h40"))
    data = arrivals.summary(session, "China")
    assert data["overview"]["downloaded"] == "2026-12-14 15:40"
    computed = next(s for s in data["splits"] if s["split"] == "origin_country")
    assert computed["downloaded"] == "2026-12-14 02:13" and computed["stale"]
    assert computed["weeks_firm_share"] == [None] * 4
    assert next(s for s in data["splits"] if s["split"] == "grade")["stale"] is False       # 文件原表按下載日認


# ------------------------------ 撤銷、清除 ------------------------------

def test_revert_removes_the_list_and_what_was_computed_from_it(session, settings):
    _, result = download(session, settings)
    batches = session.scalars(select(ImportBatch.id).order_by(ImportBatch.id)).all()
    table_batch, q4, q1 = batches[0], batches[-2], batches[-1]
    with pytest.raises(ImportFlowError, match=f"批次 {q4}、{q1}.*先撤銷那些清單"):
        revert_batch(session, table_batch, "test")         # 清單的下載時間取自這份表：不能先撤銷它
    plan = revert_batch(session, q1, "test", dry_run=True)
    assert (plan["arrival_snapshots"], plan["arrival_cells"]) == (9, 155)
    assert derived(session, "grade") is not None
    revert_batch(session, q1, "test")
    assert session.get(ImportBatch, q1).status == "reverted"
    assert session.scalar(select(func.count()).select_from(KplerCargo).where(KplerCargo.batch_id == q1)) == 0
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None))) == 0              # 一季度沒有清單了：算不出來，全部拿掉
    again = load(session, settings, export(quarter(fleet(), 2027, 1)), "export.xlsx")
    assert derived(session, "grade").batch_id == again["batch_id"]
    revert_batch(session, q4, "test")
    assert derived(session, "grade") is None
    for batch_id in session.scalars(select(KplerTradeList.batch_id)).all():
        revert_batch(session, batch_id, "test")
    assert revert_batch(session, table_batch, "test")["arrival_snapshots"] == 1        # 清單都撤了，表可以撤


def test_purge_removes_lists_and_snapshots(session, settings):
    download(session, settings)
    assert arrivals.count(session) == 3 + 9 + 2
    assert arrivals.purge(session) == 14
    assert session.scalar(select(func.count()).select_from(KplerCargo)) == 0
    assert session.scalar(select(func.count()).select_from(KplerTradeList)) == 0
    assert arrivals.summary(session)["cargo"] is None


def test_commit_refuses_when_the_tables_changed_since_the_preview(session, settings):
    cargoes = fleet()
    first = load(session, settings, status_table(cargoes), name_of("trade status"))["batch_id"]
    preview = preview_file(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx", "auto")
    load(session, settings, status_table(cargoes), name_of("trade status", clock="03h00"))     # 預覽之後又導了一份
    with pytest.raises(ImportFlowError, match="重新上傳、預覽"):
        commit_batch(session, preview["batch_id"])
    assert first and session.scalar(select(func.count()).select_from(KplerTradeList)) == 0


# ------------------------------ 逐筆船貨頁 ------------------------------

def test_cargo_page_shows_the_latest_download_and_what_changed(session, settings, admin, client):
    earlier = AS_OF - timedelta(days=4)
    download(session, settings, earlier)
    cargoes = fleet()
    gone = next(c for c in cargoes if c["day"] == AS_OF + timedelta(days=5) and c["grade"] == "ESPO")
    late = next(c for c in cargoes if c["day"] == AS_OF + timedelta(days=6) and c["grade"] == "Merey")
    fresh = dict(gone, trade=1, shipment=2, vessel="NEW SHIP")
    changed = [dict(c, terminal="Dalian", port="Dalian") if c is late else c for c in cargoes if c is not gone]
    changed.append(fresh)
    load(session, settings, status_table(changed), name_of("trade status"))
    for year, q in ((2026, 4), (2027, 1)):
        load(session, settings, export(quarter(changed, year, q)), "export.xlsx")
    session.commit()
    data = client.get("/api/arrivals").json()["cargo"]
    assert (data["as_of"], data["downloaded"]) == ("2026-12-14", "2026-12-14 02:13")
    assert data["previous"] == "2026-12-10 02:13"
    assert (data["from"], data["to"]) == ("2026-11-14", "2027-02-12")           # 下載日前 30 天起
    rows = {r["id"]: r for r in data["rows"]}
    assert len(rows) == 5 * 79                             # 11-14 至 01-31，每天五筆
    moved = rows[f"{late['trade']}-{late['shipment']}"]
    assert moved["before"] == {"port": "Dongjiakou", "terminal": "Dongjiakou Oil Terminal"}
    assert moved["province"] == "遼寧"
    assert rows["1-2"]["new"] and rows["1-2"]["vessel"] == "NEW SHIP"
    assert [r["id"] for r in data["missing"]] == [f"{gone['trade']}-{gone['shipment']}"]
    arrived = next(r for r in data["rows"] if r["day"] == "2026-12-12" and r["grade"] == "ESPO")
    assert arrived["before"] == {"status": "In Transit"} and arrived["status"] == "Delivered"       # 四天前還在途
    sample = next(r for r in data["rows"] if r["grade"] == "Basrah Med.")
    assert (sample["quality"], sample["terminal"], sample["province"], sample["origin"]) == (
        "Medium Sour", "", "浙江", "Iraq")                  # 碼頭沒定、港口定了：按港口歸省
    unknown = next(r for r in data["rows"] if r["grade"] == "Crude")
    assert (unknown["quality"], unknown["province"], unknown["port"]) == ("Unknown", "未分省", "China")
    assert sample["barrels"] == pytest.approx(next(c for c in cargoes if c["grade"] == "Basrah Med."
                                                   and c["day"].isoformat() == sample["day"])["m3"] * BBL_PER_M3)
    assert moved["batch"] and moved["row"] >= 2 and data["gaps"] == []
    listed = admin.get("/api/imports").json()
    assert listed[0]["filename"] == "export.xlsx"
    assert listed[0]["label"] == "逐筆清單 · China · 2027-01-01 至 2027-01-31 · 155 筆 · 2026-12-14 02:13 下載"
    assert listed[-1]["label"] is None


def test_cargo_page_gets_chinese_names_for_origin_port_and_terminal(session, settings, client):
    """「逐筆船貨」頁的來源國、目的港、碼頭顯示中文：服務器另給一份原名 → 中文名的對照（names），
    行裡的值還是 Kpler 的原名（篩選、和上次比都按原名）。只給這一次用得到的名字；對照表裡沒有的不給，頁面照原樣顯示。"""
    download(session, settings)
    session.commit()
    data = client.get("/api/arrivals").json()["cargo"]
    assert data["names"]["origin"] == {"Russian Federation": "俄羅斯", "Saudi Arabia": "沙特", "Iraq": "伊拉克",
                                       "Malaysia": "馬來西亞"}
    assert data["names"]["port"] == {"Rizhao Area": "日照地區", "Qingdao": "青島", "Ningbo": "寧波",
                                     "Dongjiakou": "董家口", "China": "港口未定"}
    assert data["names"]["terminal"] == {"Rizhao": "日照", "Qingdao Huangdao": "青島黃島",
                                         "Dongjiakou Oil Terminal": "董家口油碼頭"}
    assert {r["origin"] for r in data["rows"]} == {"Russian Federation", "Saudi Arabia", "Iraq", "", "Malaysia"}
    # 歸了省的港口都要有中文名：以後往歸省表裡加港口，忘了加名字的話這裡會提醒
    assert set(arrivals.PORT_PROVINCES) <= set(arrivals.PORT_NAMES)


def test_densities_come_from_the_rows(session, settings):
    download(session, settings)
    found = {d["grade"]: d for d in cargo.densities(session)}
    assert set(found) == {"ESPO", "Arab Lt.", "Basrah Med.", "Merey", "Crude"}
    for grade, _, density, *_ in KINDS:
        entry = found[grade or "Crude"]
        assert entry["consistent"] and entry["kg_per_m3"] == pytest.approx(1000 * density, abs=1e-9)
        assert entry["bbl_per_t"] == pytest.approx(BBL_PER_M3 / density) and entry["cargoes"] == 123


def test_density_right_on_a_round_number_is_found(session, settings):
    """密度正好是個整數（840.85、700.2）時，原來用 0.01、0.1 這樣的浮點數去整除，常常多進一格：
    兩筆一致的貨被說成「不一致」，或者給出範圍外的 700.3 還說「一致」（第八輪審計）。"""
    download(session, settings)
    batch = session.scalar(select(KplerTradeList.batch_id))
    base = session.scalars(select(KplerCargo).where(KplerCargo.batch_id == batch)).first()
    copy = {c.name: getattr(base, c.name) for c in KplerCargo.__table__.columns if c.name != "id"}
    for n, (grade, m3, tonnes) in enumerate([("Round A", 500000, 420425), ("Round A", 415000, 348952),
                                             ("Round B", 10000, 7002)]):
        session.add(KplerCargo(**copy | {"grade": grade, "m3": m3, "tonnes": tonnes, "trade_id": f"T{n}",
                                         "shipment_id": f"S{n}", "source_row": 90000 + n}))
    session.flush()
    found = {d["grade"]: d for d in cargo.densities(session)}
    assert (found["Round A"]["kg_per_m3"], found["Round A"]["consistent"]) == (840.85, True)
    assert (found["Round B"]["kg_per_m3"], found["Round B"]["consistent"]) == (700.2, True)      # 不是範圍外的 700.3


def test_kpler_factors_are_shown_on_the_admin_site_only(session, settings, admin, client, cfg):
    download(session, settings)
    session.commit()
    data = admin.get("/api/arrivals/kpler-factors").json()
    assert data["bbl_per_m3"] == BBL_PER_M3
    found = {g["grade"]: g for g in data["grades"]}
    assert found["Merey"]["kg_per_m3"] == pytest.approx(960.0) and found["Merey"]["quality"] == "Heavy Sour"
    assert found["Merey"]["bbl_per_t"] == pytest.approx(BBL_PER_M3 / 0.96) and found["Crude"]["quality"] == "Unknown"
    assert client.get("/api/arrivals/kpler-factors").status_code == 404        # 前台沒有這個接口
    # 參數表裡給人看的那個常數和程序裡折桶用的是同一個數（互為倒數，各取 7 位）
    shown = cfg.parameters["M3_PER_BBL"]
    assert shown.verified and shown.value == round(1 / BBL_PER_M3, 7) == 0.1589873


def test_inbox_takes_table_and_lists_in_name_order(session, settings, cfg):
    """一次下載的文件一起放進收件夾：按文件名的先後，到港表（China…）排在清單（export…）前面，各自入庫。"""
    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    cargoes = fleet()
    # 到港表的名字改成排在 export 後面的（別的卸貨國、被人改過名）：清單照樣留到最後
    files = {"zz " + name_of("trade status"): status_table(cargoes), "export.xlsx": export(quarter(cargoes, 2026, 4)),
             "Export (1).xlsx": export(quarter(cargoes, 2027, 1))}
    for name, content in files.items():
        (inbox / name).write_bytes(content)
        os.utime(inbox / name, (time.time() - 120,) * 2)
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "ok" and "已經由逐筆清單算出來" in result["message"]
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(KplerTradeList)) == 2
    assert derived(session, "grade", "kt") is not None


def test_shandong_only_compares_seven_days(session):
    for day, value in [(1, 15), (3, 20), (10, 30)]:
        session.add(Observation(series_code="CN_SD_TEAPOT_RUNS", obs_date=date(2025, 1, day),
                                value=value, source_code="manual"))
    session.add(Observation(series_code="CN_PORT_CRUDE_SD", obs_date=date(2025, 1, 9),
                            value=99, source_code="manual"))
    metrics = arrivals.shandong(session)["metrics"]
    assert metrics["CN_SD_TEAPOT_RUNS"] == {"date": "2025-01-10", "value": 30, "prior": 20}
    assert metrics["CN_PORT_CRUDE_SD"]["prior"] is None


# ------------------------------ 2026-12-24 實現後的獨立審查（42 條，逐條複驗過）跟進 ------------------------------

def test_backfilling_an_earlier_download_does_not_displace_the_newer_one(session, settings):
    """已經過完的季度，幾次下載的表在那幾天一模一樣，同一份清單和幾份表都對得上。補導更早那次下載的文件時，
    它的清單要記到它自己那份表名下：原來一律記到最新的表名下，會頂掉新那次下載自己的清單（油種還是舊的），
    而更早那一次永遠湊不齊。"""
    first_day, later = date(2026, 1, 5), date(2026, 1, 9)
    download(session, settings, later, ((2025, 4), (2026, 1)), teach=False)        # 新的一次先導全了
    cargoes = fleet(first_day)
    unknown = next(c for c in cargoes if c["day"] == date(2025, 12, 20) and c["grade"] == "ESPO")
    older = [dict(c, grade="") if c is unknown else c for c in cargoes]            # 那時 Kpler 還沒認出這筆是什麼油
    load(session, settings, status_table(older, first_day), name_of("trade status", first_day))
    preview = preview_file(session, settings, export(quarter(older, 2025, 4)), "export.xlsx", "auto")
    assert any("另外 1 份日表也逐日對得上" in w for w in preview["warnings"])
    assert preview["arrivals"]["downloaded"] == "2026-01-05 02:13"                 # 記在它自己那一次名下
    commit_batch(session, preview["batch_id"])
    load(session, settings, export(quarter(older, 2026, 1)), "export-2.xlsx")
    by_day = {s.as_of: s for s in session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.split == "grade",
        KplerArrivalSnapshot.unit == "kb"))}
    assert set(by_day) == {first_day, later}                                       # 兩次下載都算出來了
    day = date(2025, 12, 20)
    newer, earlier = cells(session, by_day[later]), cells(session, by_day[first_day])
    assert newer[(day, "ESPO")] == pytest.approx(unknown["m3"] * BBL_PER_M3 / 1000)     # 新那一次沒被舊清單頂掉
    assert (day, "ESPO") not in earlier and earlier[(day, "Crude")] > newer[(day, "Crude")]


def test_same_table_imported_twice_counts_as_one_download(session, settings):
    """同一張按船貨狀態的日表導了兩次（補一個季度的清單時把日表也一起又放了一遍）：清單都記在先導入的那一份名下，
    不會一半記在這份、一半記在那份而兩邊都湊不齊；頁面也不會把算出來的拆分標成「舊」。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    load(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx")
    load(session, settings, status_table(cargoes), name_of("trade status"))        # 同一個文件又導了一次
    result = load(session, settings, export(quarter(cargoes, 2027, 1)), "export-2.xlsx")
    assert "已經由逐筆清單算出來" in result["warnings"][0]
    assert len(set(session.scalars(select(KplerTradeList.anchor_id)))) == 1
    data = arrivals.summary(session, "China")
    assert [s["stale"] for s in data["splits"]] == [False] * 4 and data["splits"][0]["weeks_firm_share"][0] is not None


def test_refusal_names_the_table_that_really_is_closest(session, settings):
    """一份只和清單重疊兩三天的舊表，對不上的天數一定少。按天數比的話它總是「最接近」，原因也就說錯了。"""
    old = date(2026, 11, 3)                                # 這份表只排到 2027-01-02，和一季度的清單只重疊兩天
    load(session, settings, status_table(fleet(old), old), name_of("trade status", old, "09h00"))
    load(session, settings, status_table(fleet()), name_of("trade status"))
    session.commit()
    week_later = quarter(fleet(AS_OF + timedelta(days=7)), 2027, 1)     # 一周後那次下載的清單，那次的表沒導入
    with pytest.raises(ImportFlowError) as caught:
        preview_file(session, settings, export(week_later), "export.xlsx", "auto")
    said = str(caught.value)
    assert "最接近的是 2026-12-14 02:13 下載的" in said and "的 43 天裡有" in said
    assert "不是同一次下載的" in said and "只差這麼幾天" not in said


def test_refusal_says_when_only_the_status_differs(session, settings):
    """合計一樣、只是狀態不同：差的天數多才拒收（不是同一次下載）；只差幾天的照收，見下面 near 那幾條。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    session.commit()
    whole = quarter(cargoes, 2026, 4)
    week = [AS_OF + timedelta(days=i) for i in range(6)]
    arrived = [dict(c, status="Delivered") if c["day"] in week else c for c in whole]      # 六天的船都到了
    with pytest.raises(ImportFlowError) as caught:
        preview_file(session, settings, export(arrived), "export.xlsx", "auto")
    said = str(caught.value)
    assert "有 6 天不一樣：這些天兩邊的合計一樣，只是已到、在途、排期各佔多少不一樣（例如 2026-12-14" in said
    assert "差的天數多：這份清單和庫裡的表不是同一次下載的" in said


def test_refusal_says_when_the_list_is_one_segment_of_the_bar(session, settings):
    """導清單時 Split 還停在 Trade status：點到柱子裡哪一段，清單裡就只有那一種狀態的貨。
    原來本季度那份被說成「沒滾到最底下」或「Kpler 改了一兩筆貨」，都沒指到原因（2026-12-28 真的這樣下過一次）。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    session.commit()
    q4, q1 = quarter(cargoes, 2026, 4), quarter(cargoes, 2027, 1)

    def refused(rows: list[dict]) -> str:
        with pytest.raises(ImportFlowError) as caught:
            preview_file(session, settings, export(rows), "export.xlsx", "auto")
        session.rollback()
        return str(caught.value)

    delivered = refused([c for c in q4 if c["status"] == "Delivered"])         # 本季度：點到了 Delivered 那一段
    assert "清單裡只有 Delivered 一種狀態的貨，那張表同一段日子裡還有 In Transit " in delivered
    assert "多半是導清單時 Split 還停在 Trade status" in delivered and "把 Split 改成 Total" in delivered
    assert "沒滾到最底下" not in delivered and "本身也有" not in delivered
    scheduled = refused([c for c in q1 if c["status"] == "Scheduled"])         # 下一季度：點到了 Scheduled 那一段
    assert "清單裡只有 Scheduled 一種狀態的貨，那張表同一段日子裡還有 In Transit " in scheduled
    # 下那張表和導清單之間又有船到了：這一種狀態本身也差一天，光改 Split 還是對不上，日表也要重下
    later = refused([dict(c, status="Delivered") for c in q4 if c["status"] == "Delivered" or c["day"] == AS_OF])
    assert "Split 還停在 Trade status" in later and "Delivered 本身也有 1 天對不上" in later
    assert "把按船貨狀態的日表重新下載一份" in later


def test_list_exported_after_the_quarter_is_not_called_a_segment(session, settings):
    """季度過完之後才導出的清單也只有 Delivered 一種，但那不是點錯了柱子：清單的量一點不少，
    只是表裡最後那幾天還算在途。不能說成「Split 沒改」。"""
    as_of = date(2026, 9, 28)                              # 這份表下載時，三季度最後三天的貨還在途
    cargoes = fleet(as_of)
    load(session, settings, status_table(cargoes, as_of), name_of("trade status", as_of))
    session.commit()
    after = [dict(c, status="Delivered") for c in quarter(cargoes, 2026, 3)]
    # 這期間 Kpler 還把最後一天的兩筆貨改大了一倍：合計差得多，不照收，但也不是點錯了柱子（清單沒有少掉在途的那些量）
    bigger = [dict(c, m3=c["m3"] * 2, tonnes=c["tonnes"] * 2) if c["day"] == date(2026, 9, 30) and c["trade"] % 10 < 2
              else c for c in after]
    with pytest.raises(ImportFlowError) as caught:
        preview_file(session, settings, export(bigger), "export.xlsx", "auto")
    session.rollback()
    said = str(caught.value)
    assert "有 3 天不一樣" in said and "只差這麼幾天，但這段日子的合計差了" in said and "Split" not in said
    # 量沒變、只是那三天的船都到了：差得少，照收，說的是狀態不一樣
    preview = preview_file(session, settings, export(after), "export.xlsx", "auto")
    told = "".join(preview["warnings"])
    assert "其中 3 天不一樣" in told and "只是已到、在途、排期各佔多少不一樣" in told and "Split" not in told


# ------------------------------ 差得很少的照收 ------------------------------

def test_list_a_cargo_or_two_off_is_taken_and_says_where(session, settings):
    """Kpler 的數幾十分鐘內就在改，導清單又要滾很久：日表和清單很難落在同一刻。對不上的不超過四天、
    整段合計只差 0.5% 以內的照收，預覽和批次統計裡寫明差在哪幾天。原來一格不差才收，他連下三輪都被拒（2026-12-28）。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    q4, q1 = quarter(cargoes, 2026, 4), quarter(cargoes, 2027, 1)
    moved = dict(q4[-1], day=q4[-1]["day"] - timedelta(days=1))               # 一筆貨的到港日挪了一天
    preview = preview_file(session, settings, export([*q4[:-1], moved]), "export.xlsx", "auto")
    told = "".join(preview["warnings"])
    assert "共 58 天，其中 2 天不一樣：2026-12-30（清單 " in told and "這段日子的合計差 +0.0 萬桶（0.00%）" in told
    assert "差得少，照收" in told and "其餘拆分和千噸看清單" in told
    result = commit_batch(session, preview["batch_id"])
    assert [day for day, _, _ in result["arrivals"]["off"]] == ["2026-12-30", "2026-12-31"]
    done = load(session, settings, export(q1), "export-q1.xlsx")                # 另一份逐日一致：統計裡沒有差的日子
    assert done["arrivals"]["off"] == [] and "已經由逐筆清單算出來" in done["notes"][0]
    # 差的那兩天：按船貨狀態的千桶是那張表的，其餘拆分是清單的，兩邊差的正好是挪走的那一筆
    table = cells(session, session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.split == "trade_status", KplerArrivalSnapshot.derived_from.is_(None))).one())
    grades = cells(session, derived(session, "grade"))
    kb = moved["m3"] * BBL_PER_M3 / 1000
    for day, sign in ((date(2026, 12, 30), 1), (date(2026, 12, 31), -1)):
        ours = sum(v for (d, _), v in grades.items() if d == day)
        theirs = sum(v for (d, _), v in table.items() if d == day)
        assert ours - theirs == pytest.approx(sign * kb)
    other = date(2026, 12, 20)
    assert sum(v for (d, _), v in grades.items() if d == other) == pytest.approx(
        sum(v for (d, _), v in table.items() if d == other))


def test_status_changes_on_a_few_days_are_taken(session, settings):
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    whole = quarter(cargoes, 2026, 4)
    arrived = [dict(c, status="Delivered") if c["day"] == AS_OF else c for c in whole]     # 下載日那天的船到了
    preview = preview_file(session, settings, export(arrived), "export.xlsx", "auto")
    told = "".join(preview["warnings"])
    assert "其中 1 天不一樣：2026-12-14（" in told
    assert "這幾天兩邊的合計一樣，只是已到、在途、排期各佔多少不一樣" in told
    assert commit_batch(session, preview["batch_id"])["arrivals"]["off"][0][0] == "2026-12-14"


def test_list_short_on_its_earliest_day_is_not_taken(session, settings):
    """沒滾到底的清單少的是最早那些貨。只少最後一頁裡的幾筆時量差得很少，光看合計攔不住：
    清單最早那一天比表少、少掉的量又沒有出現在別的日子，就不照收。Kpler 把那天的一筆貨挪到後面去不算。"""
    cargoes = fleet()
    load(session, settings, status_table(cargoes), name_of("trade status"))
    session.commit()
    q1 = quarter(cargoes, 2027, 1)
    first = date(2027, 1, 1)

    def told(rows: list[dict]) -> str:
        said = "".join(preview_file(session, settings, export(rows), "export.xlsx", "auto")["warnings"])
        session.rollback()
        return said

    def halved(day: date) -> list[dict]:
        """那一天的一筆貨只剩一半的量（整段只少 0.3%，在能照收的 0.5% 以內）。"""
        return [dict(c, m3=c["m3"] // 2, tonnes=c["tonnes"] // 2) if c["day"] == day and c["trade"] % 10 == 0 else c
                for c in q1]

    with pytest.raises(ImportFlowError, match="這些天清單都比表少：多半是 Trades 沒滾到最底下"):
        preview_file(session, settings, export(halved(first)), "export.xlsx", "auto")
    session.rollback()
    # 同樣少這麼多，但不在最早那一天：是 Kpler 改了數，照收
    assert "其中 1 天不一樣" in told(halved(date(2027, 1, 10)))
    # 最早那天的一筆挪到了後面：那天也比表少，但量出現在另一天，照收
    later = [dict(c, day=date(2027, 1, 5)) if c["day"] == first and c["trade"] % 10 == 0 else c for c in q1]
    assert "其中 2 天不一樣" in told(later)


def test_a_wrong_table_of_the_same_minute_does_not_shut_out_the_right_one(session, settings):
    """下載時間只到分鐘。同一分鐘裡下過兩張不同的日表（先下錯了、馬上改回來重下）：對不上的那一張不能把
    逐日一致的那一張擠掉。放寬核對時把「這一份已經見過」記早了，後一張被當成同一份表導了兩次、直接跳過（第八輪審計）。"""
    cargoes = fleet()
    load(session, settings, status_table([c for c in cargoes if c["day"].day % 3]), name_of("trade status"))
    load(session, settings, status_table(cargoes), name_of("trade status"))
    right = session.scalars(select(KplerArrivalSnapshot.id).order_by(KplerArrivalSnapshot.id.desc())).first()
    preview = preview_file(session, settings, export(quarter(cargoes, 2026, 4)), "export.xlsx", "auto")
    assert preview["arrivals"]["anchor"] == right and "每一天、每種狀態都一致" in "".join(preview["warnings"])


def test_last_ship_of_the_quarter_slipping_into_the_next_is_not_called_a_segment(session, settings):
    """季末那一兩天下載：整季的貨幾乎都到了，表裡只剩一筆在途。導清單之前它的到港日挪到了下一季，
    這一季的清單裡就只有已到港的——看起來和「點到了柱子裡 Delivered 那一段」一樣，但少的只是這一筆（不到 0.5%）。
    原來一律當成 Split 沒改，拒收（第八輪審計）；現在少掉的量在能照收的差距以內就不這麼說，照收。"""
    as_of = date(2026, 9, 30)
    cargoes = fleet(as_of)
    last = [c for c in cargoes if c["day"] == as_of]
    small = dict(last[0], m3=last[0]["m3"] // 2, tonnes=last[0]["tonnes"] // 2)           # 季末那天只剩這一筆在途
    load(session, settings, status_table([c for c in cargoes if c["day"] != as_of] + [small], as_of),
         name_of("trade status", as_of))
    listed = [c for c in quarter(cargoes, 2026, 3) if c["day"] != as_of]                   # 它挪去了下一季
    told = "".join(preview_file(session, settings, export(listed), "export.xlsx", "auto")["warnings"])
    assert "其中 1 天不一樣：2026-09-30（清單 0.0，" in told and "差得少，照收" in told and "Split" not in told


def test_refusal_when_the_table_has_nothing_on_those_days(session, settings):
    """表裡那段日子一點量都沒有：原來寫成「合計差了 … 萬桶（0.00%），超過能照收的 0.5%」，自相矛盾。"""
    cargoes = fleet(last=date(2026, 12, 31))
    load(session, settings, status_table(cargoes), name_of("trade status"))
    session.commit()
    one = [c for c in fleet() if c["day"] == date(2027, 1, 5)][:1]
    with pytest.raises(ImportFlowError) as caught:
        preview_file(session, settings, export(one), "export.xlsx", "auto")
    said = str(caught.value)
    assert "但那張表這段日子一點量都沒有，清單卻有" in said and "0.00%" not in said


def test_missing_stretches_are_looked_up_one_by_one_in_the_other_table(session, settings):
    """同一天兩張日表、各自只有本季度的清單，前後兩頭都缺：原來把兩段缺口合成一個大範圍去查，中間那一段兩張表
    都有清單，於是說「清單記在同一天另一份日表名下，再導一次」——可另一張也沒有缺的這兩段（第八輪審計）。"""
    as_of, end = date(2026, 11, 8), date(2027, 1, 7)       # 表從 9-29 排到 1-07：本季度前後各露出一小段
    cargoes = fleet(as_of, last=end)
    load(session, settings, status_table(cargoes, as_of), name_of("trade status", as_of))
    load(session, settings, status_table(cargoes, as_of), name_of("trade status", as_of, "03h20"))
    q4 = export(quarter(cargoes, 2026, 4))
    load(session, settings, q4, "export.xlsx")                              # 記到新的那一張名下
    done = load(session, settings, q4, "export-again.xlsx")                 # 再導一次：記到還沒有清單的那一張名下
    assert "還沒有逐筆清單" in done["notes"][0] and "另一份日表" not in done["notes"][0]


def test_nothing_to_write_for_a_split_does_not_crash(session, settings):
    """算出來一格都沒有（那段日子清單裡沒有貨）：空的列表交給 insert 會變成插一行全空的，撞上非空約束（第八輪審計）。"""
    cargoes, _ = download(session, settings)
    anchor = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.split == "trade_status", KplerArrivalSnapshot.derived_from.is_(None))).one()
    owner = session.scalar(select(KplerTradeList.batch_id).order_by(KplerTradeList.batch_id.desc()))
    existing = derived(session, "grade")
    cargo._write(session, anchor, existing, "grade", "kb", anchor.first_date, owner, {})
    session.flush()
    assert cells(session, existing) == {}


def test_near_list_goes_to_the_closest_table(session, settings):
    """幾張表都只是差得少時，記在差的天數最少的那一張名下。"""
    cargoes = fleet()
    q4 = quarter(cargoes, 2026, 4)
    x, y = (next(c for c in q4 if c["day"] == day and c["trade"] % 10 == 0)
            for day in (date(2026, 12, 20), date(2026, 12, 24)))

    def shift(rows: list[dict], *which: dict) -> list[dict]:
        ids = {c["trade"] for c in which}
        return [dict(c, day=c["day"] - timedelta(days=1)) if c["trade"] in ids else c for c in rows]

    load(session, settings, status_table(cargoes), name_of("trade status"))                          # 02:13
    load(session, settings, status_table(shift(cargoes, x)), name_of("trade status", clock="03h20"))  # 後來 x 挪了一天
    done = load(session, settings, export(shift(q4, x, y)), "export.xlsx")      # 清單導出時 y 也挪了
    assert done["arrivals"]["downloaded"] == "2026-12-14 03:20" and len(done["arrivals"]["off"]) == 2


def test_lists_between_two_tables_of_the_same_day_end_up_together(session, settings):
    """同一天下了兩張日表、清單夾在中間導出：一次下載的兩份清單各自離不同的表更近，拆開之後哪一張都湊不齊。
    結果裡會說清單記在同一天另一張表名下、再導一次；再導時它跟到已經有清單、這幾天還沒清單管的那一張去。"""
    cargoes = fleet()
    q4, q1 = quarter(cargoes, 2026, 4), quarter(cargoes, 2027, 1)

    def pick(rows: list[dict], *days: date) -> list[dict]:
        return [next(c for c in rows if c["day"] == day and c["trade"] % 10 == 0) for day in days]

    def shift(rows: list[dict], which: list[dict]) -> list[dict]:
        ids = {c["trade"] for c in which}
        return [dict(c, day=c["day"] - timedelta(days=1)) if c["trade"] in ids else c for c in rows]

    x = pick(q4, date(2026, 12, 20))                       # 第一張表之後挪的
    y = pick(q4, date(2026, 12, 24))                       # 第二張表之後、導清單之前挪的
    z = pick(q1, date(2027, 1, 10), date(2027, 1, 14), date(2027, 1, 18))     # 導清單之後、第二張表之前挪的
    w = pick(q1, date(2027, 1, 22))                        # 導清單之前挪的（兩張表都沒有）
    load(session, settings, status_table(cargoes), name_of("trade status"))                                # 02:13
    load(session, settings, status_table(shift(cargoes, x + z)), name_of("trade status", clock="03h20"))
    first = load(session, settings, export(shift(q4, x + y)), "export-q4.xlsx")
    assert first["arrivals"]["downloaded"] == "2026-12-14 03:20"                # 本季度那份離第二張近（差兩天對四天）
    second = load(session, settings, export(shift(q1, w)), "export-q1.xlsx")
    assert second["arrivals"]["downloaded"] == "2026-12-14 02:13"               # 下一季度那份只有第一張差得少
    assert "的清單記在同一天另一份日表（2026-12-14 03:20 下載）名下" in second["notes"][0]
    again = load(session, settings, export(shift(q4, x + y)), "export-q4-again.xlsx")
    assert again["arrivals"]["downloaded"] == "2026-12-14 02:13" and "已經由逐筆清單算出來" in again["notes"][0]


def test_after_downloading_the_table_again_the_lists_follow_it(session, settings):
    """照拒收提示重新下載了一份日表之後：先前收下的清單還記在頭一份表名下，結果裡要說清楚「把那幾份再導一次」，
    而不是說那個季度沒有清單；再導同一個文件時也不能說「不用重複導」。"""
    cargoes = fleet()
    q4 = export(quarter(cargoes, 2026, 4))                # 同一個文件，後面原樣再導一次
    load(session, settings, status_table(cargoes), name_of("trade status"))
    load(session, settings, q4, "export.xlsx")
    changed = [dict(c, m3=c["m3"] + 1000) if c is cargoes[-1] else c for c in cargoes]     # Kpler 改了 1 月的一筆貨
    load(session, settings, status_table(changed), name_of("trade status", clock="02h40"))
    result = load(session, settings, export(quarter(changed, 2027, 1)), "export-2.xlsx")
    assert ("2026-11-04 至 2026-12-31 的清單記在同一天另一份日表（2026-12-14 02:13 下載）名下" in result["warnings"][0]
            and "把那幾份清單再導一次" in result["warnings"][0])
    preview = preview_file(session, settings, q4, "export.xlsx", "auto")
    assert preview["arrivals"]["downloaded"] == "2026-12-14 02:40"             # 頭一份表那幾天已經有清單，記到新的這份
    assert any("那一次記在另一份日表名下，這一次記到上面這一份名下" in w for w in preview["warnings"])
    assert not any("不用重複導" in w for w in preview["warnings"])
    done = commit_batch(session, preview["batch_id"])
    assert "已經由逐筆清單算出來（2026-12-14 02:40 下載" in done["warnings"][0]


def test_newer_file_tables_are_not_called_stale(session, settings):
    """照老辦法導五張表的人：按船貨狀態的表是 12-10 的、別的表是 12-14 的，新的那幾張不能被標成「比其他的舊」。"""
    earlier = AS_OF - timedelta(days=4)
    cargoes = fleet()
    load(session, settings, status_table(fleet(earlier), earlier), name_of("trade status", earlier))
    load(session, settings, flows(cargoes, grade_of, sorted({grade_of(c) for c in cargoes})), name_of("grade"))
    data = arrivals.summary(session, "China")
    assert data["overview"]["stale"] is True and [s["stale"] for s in data["splits"]] == [False]


def test_tonnes_view_follows_the_newest_download(session, settings):
    """萬噸那一面：Kpler 自己的千噸版狀態表也導了的話，同一次算出來的拆分不能被標成舊的；
    最新那次下載只導了日表、清單沒導時，噸還停在上一次，要標出來。"""
    cargoes, _ = download(session, settings)
    own = flows(cargoes, lambda c: c["status"], STATUS_HEADER, unit="kt")
    load(session, settings, own, name_of("trade status", clock="02h20"), accept_hold=True)
    data = arrivals.summary(session, "China", "kt")
    assert data["overview"]["downloaded"] == "2026-12-14 02:20" and not data["overview"]["stale"]
    assert [s["stale"] for s in data["splits"]] == [False] * 4 and data["splits"][0]["weeks_firm_share"][0] is not None
    newer = AS_OF + timedelta(days=4)
    load(session, settings, status_table(fleet(newer), newer), name_of("trade status", newer))
    revert_batch(session, session.scalar(select(func.max(ImportBatch.id)).where(
        ImportBatch.filename == name_of("trade status", clock="02h20"))), "test")
    assert arrivals.summary(session, "China", "kt")["overview"]["stale"] is True


def test_kplers_kt_table_is_checked_against_kplers_own_barrels(session, settings):
    """千噸版的到港表要和同一天的千桶版逐格對：先找 Kpler 自己的千桶版；算出來的品質那一種不拿來對
    （它有「未歸類」那一列，和 Kpler 的品質表不是逐列對應的，對不上會被說成「篩選條件不一樣」）。"""
    cargoes, _ = download(session, settings, teach=False)
    kinds = sorted({class_of(c) for c in cargoes})
    quality_kt = flows(cargoes, class_of, kinds, unit="kt")
    preview = preview_file(session, settings, quality_kt, name_of("crude quality", clock="02h30"), "auto")
    assert len(preview["hold"]) == 1 and "還沒有導入同一天、同一種拆分的千桶版" in preview["hold"][0]
    origins = sorted({c["origin"] or "Unknown" for c in cargoes})
    origin_kt = flows(cargoes, lambda c: c["origin"] or "Unknown", origins, unit="kt")
    preview = preview_file(session, settings, origin_kt, name_of("origin country", clock="02h30"), "auto")
    assert preview["hold"] == [] and any("逐格核對過" in w for w in preview["warnings"])     # 來源國的可以和算出來的對


def test_one_import_cannot_store_two_file_tables(session, settings):
    from sqlalchemy.exc import IntegrityError

    from crudelab.connectors import kpler_arrivals
    preview = preview_file(session, settings, status_table(fleet()), name_of("trade status"), "auto")
    commit_batch(session, preview["batch_id"])
    batch = session.get(ImportBatch, preview["batch_id"])
    parsed = kpler_arrivals.read(__import__("pathlib").Path(batch.stored_path), batch.filename)
    with pytest.raises(IntegrityError):                    # 同一批被入庫兩次（兩個請求同時到）：數據庫擋下第二次
        arrivals.store(session, batch, parsed)
    session.rollback()


def test_formulas_and_absurd_dates_are_refused_cleanly(tmp_path):
    rows = [row_of(c) for c in quarter(fleet(), 2026, 4)[:3]]
    rows[1][HEADER.index("Grade")] = '=TRIM("ESPO")'       # 被別的程序改寫過的文件：公式沒有存算好的值
    path = tmp_path / "export.xlsx"
    path.write_bytes(export([], rows=rows))
    with pytest.raises(ArrivalFileError, match="第 3 行：有一格是公式"):
        kpler_trades.read(path)
    rows[1][HEADER.index("Grade")] = "ESPO"
    rows[2][HEADER.index("Date (destination)")] = "9999-12-31 08:30"
    path.write_bytes(export([], rows=rows))
    with pytest.raises(ArrivalFileError, match="第 4 行：日期認不出來"):
        kpler_trades.read(path)


def test_array_formulas_are_refused_like_plain_ones(tmp_path):
    """陣列公式（UNIQUE、FILTER、{=…}）讀出來是 openpyxl 自己的物件，不是「=」開頭的字串：原來查公式時漏了它，
    物件的名字「<openpyxl.worksheet.formula.ArrayFormula object at 0x…>」被當成油種、船號寫進庫（第八輪審計）。"""
    from openpyxl import load_workbook
    from openpyxl.worksheet.formula import ArrayFormula
    book = load_workbook(io.BytesIO(export(quarter(fleet(), 2026, 4)[:5])))
    sheet = book.worksheets[0]
    cell = sheet.cell(row=2, column=[c.value for c in sheet[1]].index("Grade") + 1)
    cell.value = ArrayFormula(cell.coordinate, "=UNIQUE(A1:A3)")
    path = tmp_path / "export.xlsx"
    book.save(path)
    with pytest.raises(ArrivalFileError, match="第 2 行：有一格是公式，不是數據"):
        kpler_trades.read(path)


def test_inbox_retries_a_list_that_was_tried_before_its_table(session, settings, cfg):
    """清單的文件名被改過、排在到港表前面：頭一次被拒收，等這一輪別的文件入庫之後再試一次，照樣收。"""
    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    cargoes = fleet()
    files = {"A list Q4.xlsx": export(quarter(cargoes, 2026, 4)), "B list Q1.xlsx": export(quarter(cargoes, 2027, 1)),
             name_of("trade status"): status_table(cargoes)}
    for name, content in files.items():
        (inbox / name).write_bytes(content)
        os.utime(inbox / name, (time.time() - 120,) * 2)
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "ok" and "導入 3 個文件" in result["message"]
    assert sorted(p.name.split("_", 1)[1] for p in (inbox / "done").iterdir()) == sorted(files)
    assert list((inbox / "failed").iterdir()) == []
    session.expire_all()
    assert derived(session, "grade") is not None


def test_inbox_retries_the_list_even_when_its_table_could_not_be_moved_away(session, settings, cfg, monkeypatch):
    """到港表入了庫、只是沒能移到 done/（文件被佔用）：它也算這一輪有文件入庫，等它的清單照樣要再試一次。
    原來只看「沒有出錯的」，而移不走的那一項帶着錯誤說明，清單就不試了、直接進 failed/（第八輪審計）。"""
    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)
    cargoes = fleet()
    table = name_of("trade status")
    for name, content in {"A list Q4.xlsx": export(quarter(cargoes, 2026, 4)), table: status_table(cargoes)}.items():
        (inbox / name).write_bytes(content)
        os.utime(inbox / name, (time.time() - 120,) * 2)
    move = jobs.shutil.move

    def stubborn(src, dst):
        if src.endswith(table):
            raise PermissionError("in use")
        return move(src, dst)
    monkeypatch.setattr(jobs.shutil, "move", stubborn)
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert "導入 2 個文件" in result["message"] and "沒能從收件夾移到 done/" in result["message"]
    assert [p.name.split("_", 1)[1] for p in (inbox / "done").iterdir()] == ["A list Q4.xlsx"]
    assert list((inbox / "failed").iterdir()) == []
    assert session.scalar(select(func.count()).select_from(KplerTradeList)) == 1


def test_revert_plan_says_whether_the_computed_tables_stay(session, settings):
    cargoes, _ = download(session, settings)
    again = load(session, settings, export(quarter(cargoes, 2027, 1)), "export-again.xlsx")
    plan_ = revert_batch(session, again["batch_id"], "test", dry_run=True)        # 另一份清單還管着同樣的日子
    assert (plan_["arrival_snapshots"], plan_["recomputed"], plan_["arrival_cells"]) == (0, 9, 155)
    revert_batch(session, again["batch_id"], "test")
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from.is_not(None))) == 9
    last = session.scalar(select(func.max(KplerTradeList.batch_id)))
    plan_ = revert_batch(session, last, "test", dry_run=True)                      # 這一份撤了就算不出來了
    assert (plan_["arrival_snapshots"], plan_["recomputed"]) == (9, 0)


def test_factor_table_counts_each_cargo_once(session, settings):
    earlier = AS_OF - timedelta(days=4)
    download(session, settings, earlier)
    download(session, settings)
    found = {d["grade"]: d for d in cargo.densities(session)}
    assert found["ESPO"]["cargoes"] == 123                 # 兩次下載是同一批貨（庫裡是 119 + 123 行），只算一遍


def test_tables_downloaded_hours_apart_are_not_paired_for_classes(session, settings):
    cargoes = fleet()
    load(session, settings, flows(cargoes, grade_of, sorted({grade_of(c) for c in cargoes})), name_of("grade"))
    kinds = sorted({class_of(c) for c in cargoes})
    late = load(session, settings, flows(cargoes, class_of, kinds), name_of("crude quality", clock="09h30"))
    assert cargo.classes(session, "China") == {}           # 差了七個多小時：中間 Kpler 可能給貨換過油種，不拿來推
    revert_batch(session, late["batch_id"], "test")
    load(session, settings, flows(cargoes, class_of, kinds), name_of("crude quality", clock="02h40"))
    assert len(cargo.classes(session, "China")) == 5
