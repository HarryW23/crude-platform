"""Kpler 到港表（赴華到港）：原樣導入、另存快照不進序列；下載時選錯的拒收；撤銷整份刪掉；頁面接口的口徑。

數字取自 2026-12-14 那天真實下載的兩份表（按品質、按油種）的頭幾天，量級和真實的一樣。
"""
import io
from datetime import date, timedelta

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select

from crudelab import arrivals
from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, commit_batch, nothing_importable, preview_file
from crudelab.models import ImportBatch, KplerArrival, KplerArrivalSnapshot, Observation

AS_OF = date(2026, 12, 14)
TITLE = "China daily imports (Crude-Co, "            # Kpler 下載的工作表名（截到 31 個字）
QUALITY_NAME = "China daily imports Crude_Co, by crude quality - 2026-12-14 02h13.xlsx"


def table(header: list[str], daily: dict[int, list[float]], days: tuple[int, int] = (-30, 56),
          title: str = TITLE, as_of: date = AS_OF) -> bytes:
    """照 Kpler 下載的樣子：一行一天（下載日前 30 天到後 8 周），沒寫的日子全是 0。daily：{離下載日幾天: 各列的數}。"""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(["date", *header])
    for offset in range(days[0], days[1] + 1):
        ws.append([(as_of + timedelta(days=offset)).isoformat(), *daily.get(offset, [0] * len(header))])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


QUALITIES = ["Medium Sour", "Light Sour", "Unknown"]
# 已到港 30 天每天 1 萬千桶上下；在途頭 4 周有數；4 周以後只剩零星（真實的表也是這樣）
DAILY = {**{d: [6000.0, 3000.0, 1000.0] for d in range(-30, 0)},
         0: [1000.0, 500.0, 500.0], 3: [9000.0, 6000.0, 5000.0], 27: [2000.0, 0, 1000.0],
         28: [0, 0, 700.0], 40: [300.0, 0, 0]}
QUALITY = table(QUALITIES, DAILY)
EARLIER = date(2026, 12, 12)                          # 前一次下載（測試裡的日子都在過去，不依賴今天是幾號）
GRADES = table(["ESPO", "ME"], {**{d: [9000.0, 1000.0] for d in range(-28, 0)}, 2: [700.0, 900.0]},
               days=(-28, 58), as_of=EARLIER)
GRADE_NAME = "China daily imports Crude_Co, by grade - 2026-12-12 09h30.xlsx"


def test_arrival_table_is_stored_as_a_snapshot_not_as_series(session, settings):
    preview = preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")
    assert preview["source_code"] == "kpler_xls" and preview["sheets"] == [] and preview["hold"] == []
    info = preview["arrivals"]
    assert (info["zone"], info["split"], info["as_of"]) == ("China", "crude_quality", "2026-12-14")
    assert info["past_days"] == 30
    assert info["arrived_kb"] == 300000.0 and info["transit_kb"] == 22000.0 and info["beyond_kb"] == 4000.0     # 頭兩周
    assert nothing_importable(preview) is None                       # 收件夾自動導入不會把它當成空文件
    assert any("已到港 30,000 萬桶（日均 10,000 千桶/日）" in w for w in preview["warnings"])
    result = commit_batch(session, preview["batch_id"])
    assert result["inserted"] == 30 * 3 + 3 + 3 + 2 + 1 + 1          # 0 的格子不存
    assert session.scalar(select(func.count()).select_from(Observation)) == 0      # 不進序列
    snapshot = session.scalars(select(KplerArrivalSnapshot)).one()
    assert (snapshot.zone, snapshot.split, snapshot.as_of, snapshot.downloaded) == (
        "China", "crude_quality", AS_OF, "2026-12-14 02:13")
    assert session.scalar(select(func.sum(KplerArrival.kb))) == 326000.0


def test_filename_as_the_upload_form_or_browser_may_rewrite_it(session, settings):
    for name in ("China_daily_imports_Crude_Co__by_crude_quality_-_2026-12-14_02h13.xlsx",
                 "China daily imports Crude_Co, by crude quality - 2026-12-14 02h13 (1).xlsx"):
        assert preview_file(session, settings, QUALITY, name, "kpler_xls")["arrivals"]["split"] == "crude_quality"
    assert preview_file(session, settings, GRADES, GRADE_NAME, "auto")["arrivals"]["split_name"] == "油種"


def _case_id(value) -> str:
    return value if isinstance(value, str) and len(value) < 40 else ""


@pytest.mark.parametrize("content, name, message", ids=_case_id, argvalues=[
    # 選了 Actual：下載日之後沒有數，在途看不到
    (table(QUALITIES, {d: [6000.0, 3000.0, 1000.0] for d in range(-30, 1)}), QUALITY_NAME, "Predictive"),
    # 單位或篩選不對：中國日均只有幾百
    (table(QUALITIES, {**{d: [200.0, 100.0, 0] for d in range(-30, 0)}, 3: [100.0, 0, 0]}), QUALITY_NAME,
     "單位不是 kbd"),
    (QUALITY, "China daily imports Crude_Co - 2026-12-14 02h13.xlsx", "看不出拆分方式"),       # Split 選了 Total
    (QUALITY, "China daily imports Crude_Co, by crude quality.xlsx", "沒有下載時間"),           # 文件名改過
    (QUALITY, "China daily imports Gasoline, by grade - 2026-12-14 02h13.xlsx", "看不出是原油"),
    (table(QUALITIES, DAILY, title="China weekly imports (Crude-Co, "), QUALITY_NAME, "區域是 China"),      # 不是按日
    (table(QUALITIES, DAILY, days=(5, 40)), QUALITY_NAME, "不包含下載日"),
    (table(QUALITIES, {**DAILY, 2: [-5.0, 0, 0]}), QUALITY_NAME, "負數"),
])
def test_wrong_downloads_are_rejected_with_how_to_fix(session, settings, content, name, message):
    with pytest.raises(ImportFlowError, match=message):
        preview_file(session, settings, content, name, "auto")
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) == 0


def test_wrong_source_and_world_tables_keep_their_old_behaviour(session, settings):
    with pytest.raises(ImportFlowError, match="數據源要選「Kpler（終端下載）」"):
        preview_file(session, settings, QUALITY, QUALITY_NAME, "mysteel_xls")
    # 全球的月度表照舊走序列那一套；別的卸貨地的出口表仍然拒收
    exports = table(["Saudi Arabia"], {-3: [5000.0]}, title="China daily exports (Crude-Co, ")
    with pytest.raises(ImportFlowError, match="區域是 China"):
        preview_file(session, settings, exports, "China daily exports Crude_Co, by grade - 2026-12-14 02h13.xlsx",
                     "auto")


def test_revert_removes_the_whole_snapshot(session, settings):
    batch = preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")["batch_id"]
    commit_batch(session, batch)
    plan = revert_batch(session, batch, dry_run=True)
    assert plan["removed"] == 100 and plan["restored"] == 0 and plan["series"] == []
    assert session.scalar(select(func.count()).select_from(KplerArrival)) == 100     # 只是看看，沒有動
    revert_batch(session, batch)
    assert session.scalar(select(func.count()).select_from(KplerArrival)) == 0
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) == 0
    assert arrivals.summary(session)["zones"] == []
    with pytest.raises(ImportFlowError, match="已經撤銷"):
        commit_batch(session, batch)


def test_summary_buckets_what_is_ahead_by_week(session, settings):
    """沒有船貨狀態的表時：已到港是下載日之前 30 天，還沒到的按到港周分（下載日起每 7 天一周，看 4 周），再遠的另列。"""
    commit_batch(session, preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")["batch_id"])
    data = arrivals.summary(session)
    assert data["zone"] == "China" and (data["past_days"], data["weeks"], data["near_days"]) == (30, 4, 14)
    s = data["splits"][0]
    assert (s["past_days"], s["arrived_kb"], s["arrived_kbd"]) == (30, 300000.0, 10000.0)
    assert s["weeks_kb"] == [22000.0, 0.0, 0.0, 3000.0] and s["near_kb"] == 22000.0 and s["beyond_kb"] == 1000.0
    assert s["compare"] is None and not s["stale"] and s["weeks_firm_share"] == [None] * 4
    rows = {r["key"]: r for r in s["rows"]}
    assert rows["Medium Sour"]["arrived_share"] == 0.6 and rows["Unknown"]["weeks_kb"] == [5500.0, 0.0, 0.0, 1000.0]
    assert rows["Unknown"]["beyond_kb"] == 700.0 and rows["Medium Sour"]["beyond_kb"] == 300.0    # 第 28 天起算更遠
    o = data["overview"]                                   # 沒有船貨狀態：只能按下載日分，給不出當月預判
    assert o["split"] == "crude_quality" and not o["has_status"] and o["firm_to"] is None
    assert o["month"]["estimate_kbd"] is None and o["month"]["to_date_kbd"] == 10000.0 and o["last7_kbd"] == 10000.0
    kinds = {d["date"]: {k for k in ("delivered", "loaded", "planned", "forecast") if d[k]} for d in o["daily"]}
    assert kinds["2026-12-13"] == {"delivered"} and kinds["2026-12-14"] == {"forecast"}  # 下載日當天算還沒到
    assert len(o["daily"]) == 87 and sum(d["delivered"] + d["forecast"] for d in o["daily"]) == 326000.0


STATUS_NAME = "China daily imports Crude_Co, by trade status - 2026-12-14 02h13.xlsx"
# 船貨狀態的表：已到的排到下載日當天；之後三周是已裝船在途；再往後主要是排期未裝（真實的表也是這樣）
STATUS = table(["Delivered", "In Transit", "Scheduled", "Loading"],
               {**{d: [10000.0, 0, 0, 0] for d in range(-30, 0)}, 0: [4000.0, 5000.0, 0, 0],
                **{d: [0, 9000.0, 0, 0] for d in range(1, 17)}, 17: [0, 8000.0, 0, 1000.0],
                **{d: [0, 2000.0, 6000.0, 0] for d in range(18, 30)}})


def test_kplers_adjustment_column_counts_as_delivered(session, settings):
    """船貨狀態表裡的「Unidentified discharges (adjustment)」是 Kpler 認不出哪條船卸的、自己補上去的卸貨量：
    算已到，不當成不認得的狀態歸到排期未裝，頁面也不再提示。真不認得的列照舊歸未裝並提示。"""
    daily = {**{d: [10000.0, 0, 0, 0, 0, 0] for d in range(-30, 0)}, -20: [10000.0, 0, 0, 0, 1850.0, 0],
             3: [0, 9000.0, 0, 0, 0, 700.0]}
    header = ["Delivered", "In Transit", "Scheduled", "Loading", "Unidentified discharges (adjustment)", "Diverted"]
    content = table(header, daily)
    _store(session, settings, content, STATUS_NAME)
    o = arrivals.summary(session)["overview"]
    day = {row["date"]: row for row in o["daily"]}
    adjusted = day[(AS_OF - timedelta(days=20)).isoformat()]
    assert (adjusted["delivered"], adjusted["planned"]) == (11850.0, 0.0)          # 調整量和當天已到的加在一起
    assert o["unknown_statuses"] == ["Diverted"]                                   # 真不認得的才提示
    assert day[(AS_OF + timedelta(days=3)).isoformat()]["planned"] == 700.0


def test_month_estimate_counts_delivered_and_loaded_only(session, settings):
    """有船貨狀態的表：當月預判 =（當月已到 + 當月內到的已裝船在途）÷ 當月天數，排期未裝和正在裝的另列。"""
    preview = preview_file(session, settings, STATUS, STATUS_NAME, "auto")
    assert preview["arrivals"]["split"] == "trade_status" and preview["arrivals"]["split_name"] == "船貨狀態"
    commit_batch(session, preview["batch_id"])
    commit_batch(session, preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")["batch_id"])
    data = arrivals.summary(session)
    o, month = data["overview"], data["overview"]["month"]
    assert o["has_status"] and o["split"] == "trade_status" and o["downloads"] == 1 and o["unknown_statuses"] == []
    assert [s["split"] for s in data["splits"]] == ["crude_quality"]            # 船貨狀態的內容都在總覽裡
    # 12 月：1–13 日每天 10000 已到，14 日已到 4000；已裝船 5000 + 16 × 9000 + 8000（31 日）；31 日另有 1000 正在裝
    assert (month["month"], month["days"], month["covered"]) == ("2026-12", 31, True)
    assert month["delivered_kb"] == 134000.0 and month["loaded_kb"] == 157000.0 and month["planned_kb"] == 1000.0
    assert month["estimate_kbd"] == pytest.approx(291000.0 / 31)
    assert (month["elapsed_days"], month["to_date_kbd"]) == (13, 10000.0)
    assert o["earlier_months"] == [] and o["last30_kbd"] == 10000.0             # 表從 11-14 開始，沒有完整的 11 月
    shares = [w["firm_share"] for w in o["weeks"]]
    assert shares[:2] == [1.0, 1.0] and shares[2] == pytest.approx(41000 / 60000) and shares[3] == 0.25
    assert o["firm_to"] == "2026-12-27"                                         # 第三周已裝船的不到八成
    assert data["splits"][0]["weeks_firm_share"] == shares[:4]                  # 同一天下載的品質表：標每周裝船的比例


def test_terminals_are_added_up_by_province_and_unknown_origin_keeps_its_name(session, settings):
    places = ["Rizhao", "Yantai", "Dalian", "Unknown", "Some New Terminal"]
    content = table(places, {**{d: [3000.0, 2000.0, 1000.0, 500.0, 500.0] for d in range(-30, 0)},
                             2: [0, 0, 0, 9000.0, 0]})
    name = "China daily imports Crude_Co, by destination installation - 2026-12-14 02h13.xlsx"
    commit_batch(session, preview_file(session, settings, content, name, "auto")["batch_id"])
    split = arrivals.summary(session)["splits"][0]
    assert split["split_name"] == "卸貨碼頭"
    groups = {g["key"]: g for g in split["groups"]}
    assert list(groups) == ["山東", "遼寧", "碼頭不明", "未分省"]                # 認得出的省按量排，認不出的排最後
    assert groups["山東"]["arrived_kb"] == 150000.0 and groups["山東"]["arrived_share"] == pytest.approx(5 / 7)
    assert groups["碼頭不明"]["weeks_kb"][0] == 9000.0                          # 還沒到的船多半不知道卸哪個碼頭
    assert {r["key"]: r["group"] for r in split["rows"]}["Some New Terminal"] == "未分省"


def test_latest_download_is_shown_and_compared_with_the_previous_one(session, settings, client):
    """每次下載各存一份；頁面看下載日最新的那份，和上一個下載日的那份比同一段到港日。"""
    earlier = table(QUALITIES, {**{d: [6000.0, 3000.0, 1000.0] for d in range(-28, 2)},        # 12-12 下載的那份
                                5: [9000.0, 9000.0, 2000.0], 29: [2000.0, 0, 1000.0], 31: [500.0, 0, 0]},
                    days=(-28, 58), as_of=EARLIER)
    name = "China daily imports Crude_Co, by crude quality - 2026-12-12 09h30.xlsx"
    commit_batch(session, preview_file(session, settings, earlier, name, "auto")["batch_id"])
    commit_batch(session, preview_file(session, settings, GRADES, GRADE_NAME, "auto")["batch_id"])
    commit_batch(session, preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")["batch_id"])
    session.commit()

    data = client.get("/api/arrivals", params={"zone": "China"}).json()
    assert [z["zone"] for z in data["zones"]] == ["China"] and data["zones"][0]["splits"] == ["crude_quality", "grade"]
    quality, grade = data["splits"]
    assert quality["as_of"] == "2026-12-14" and not quality["stale"]
    assert grade["as_of"] == "2026-12-12" and grade["stale"]                  # 油種那份沒跟着一起下：標出來
    # 比的是下載日起頭兩周 12-14 至 12-27：上次看 12-17 那天 20000；這次 12-14 當天 2000、12-17 那天 20000
    compare = quality["compare"]
    assert (compare["as_of"], compare["from"], compare["to"]) == ("2026-12-12", "2026-12-14", "2026-12-27")
    assert compare["before_kb"] == 20000.0 and compare["now_kb"] == 22000.0 and compare["full_window"]
    # 上次下載前 7 天（12-05 至 12-11）當時算已到的數，現在還是那麼多：沒被改
    assert compare["revised"] == {"from": "2026-12-05", "to": "2026-12-11", "before_kb": 70000.0, "now_kb": 70000.0}
    change = {r["key"]: r["change_kb"] for r in quality["rows"]}
    assert change == {"Medium Sour": 1000.0, "Light Sour": -2500.0, "Unknown": 3500.0}
    # 同一天又下了一次：另存一份，預覽裡說一聲，頁面看最後導入的
    again = preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")
    assert any("已經導入過" in w for w in again["warnings"])
    assert any("同一個文件之前已導入過" in w for w in again["warnings"])


# ------------------------------ 2026-12-14 審計跟進 ------------------------------

def _store(session, settings, content: bytes, name: str, accept_hold: bool = False) -> int:
    preview = preview_file(session, settings, content, name, "auto")
    commit_batch(session, preview["batch_id"], accept_hold=accept_hold)
    return preview["batch_id"]


def test_comparison_stops_where_the_shorter_table_ends(session, settings):
    """和上一次下載比，只比兩份表都排到的日子。這次的表排得短時，不能拿這次的十天去減上次的兩周。"""
    earlier, later = date(2026, 12, 10), AS_OF
    flat = {d: [10000.0] for d in range(-30, 60)}
    _store(session, settings, table(["ESPO"], flat, days=(-30, 41), as_of=earlier),
           "China daily imports Crude_Co, by grade - 2026-12-10 09h00.xlsx")          # 排到 2027-01-20
    _store(session, settings, table(["ESPO"], flat, days=(-30, 9), as_of=later),
           "China daily imports Crude_Co, by grade - 2026-12-14 09h00.xlsx")          # 只排到 12-23
    split = arrivals.summary(session, "China")["splits"][0]
    compare = split["compare"]
    assert (compare["from"], compare["to"]) == ("2026-12-14", "2026-12-23")
    assert compare["now_kb"] == compare["before_kb"] == 100000.0         # 同樣的十天，兩次看都一樣：沒有變
    assert compare["full_window"] is False and compare["cut_by"] == "now"
    assert split["rows"][0]["change_kb"] == 0


def test_blank_header_columns_do_not_shift_the_values(session, settings, tmp_path):
    """表頭中間有空白列時，後面各列的數不能往前錯一格；只有空白字符的表頭也當作空白。"""
    from crudelab.connectors.kpler_arrivals import read
    content = table(["ESPO", None, "   ", "Urals"], {d: [4000.0, 7.0, 7.0, 6000.0] for d in range(-30, 20)})
    path = tmp_path / "t.xlsx"
    path.write_bytes(content)
    parsed = read(path, "China daily imports Crude_Co, by grade - 2026-12-14 02h13.xlsx", today=AS_OF)
    assert parsed.keys == ["ESPO", "Urals"]
    by_key = {key: {v for _, k, v in parsed.points if k == key} for key in parsed.keys}
    assert by_key == {"ESPO": {4000.0}, "Urals": {6000.0}}


def test_odd_names_are_refused_or_cut_before_they_reach_the_database(session, settings):
    """很長的表頭截到數據庫能存的長度，截完撞名的拒收（不能到入庫時才報數據庫錯誤）；文件名裡的時間要是個時間。"""
    long_a, long_b = "X" * 130 + "a", "X" * 130 + "b"
    with pytest.raises(ImportFlowError, match="重複的名字"):
        preview_file(session, settings, table([long_a, long_b], {d: [5000.0, 5000.0] for d in range(-30, 20)}),
                     QUALITY_NAME, "auto")
    batch = _store(session, settings, table([long_a, "ESPO"], {d: [5000.0, 5000.0] for d in range(-30, 20)}),
                   QUALITY_NAME)
    assert batch and session.scalar(select(func.max(func.length(KplerArrival.key)))) == 128
    with pytest.raises(ImportFlowError, match="不是一個日子"):
        preview_file(session, settings, QUALITY, QUALITY_NAME.replace("02h13", "27h99"), "auto")


def test_purging_the_kpler_source_removes_arrival_snapshots_too(tmp_path, monkeypatch):
    """crudelab purge-source kpler_xls：到港快照也記在這個數據源名下，要一起刪，頁面上不能還留着。
    查詢時那個卸貨地剛好被清空也不報錯。（命令行用的是環境變量指的那個庫，所以整段都走命令行。）"""
    from crudelab import cli, db
    path = tmp_path / QUALITY_NAME
    path.write_bytes(QUALITY)
    assert cli.main(["init"]) == 0 and cli.main(["import", str(path)]) == 0
    with db.session_scope() as s:
        assert arrivals.summary(s)["splits"]
        with monkeypatch.context() as m:
            m.setattr(arrivals, "zones", lambda _: [{"zone": "China", "splits_by_unit": {"kb": ["grade"]},
                                                    "as_of": "2026-12-14", "units": ["kb"]}])
            assert arrivals.summary(s, "China")["splits"] == []          # 列出來的拆分一份快照都沒有：空的，不報錯
    assert cli.main(["purge-source", "kpler_xls", "--yes"]) == 0
    with db.session_scope() as s:
        assert s.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) == 0
        assert s.scalar(select(func.count()).select_from(KplerArrival)) == 0


def test_date_gap_is_rejected(session, settings):
    """文件中間少一天的整份拒收，提示裡寫明缺哪天（2026-12-16 他定的：不把缺的日子當成零到港）。"""
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(STATUS))
    missing = str(book.active.cell(row=26, column=1).value)[:10]
    book.active.delete_rows(26)
    stream = io.BytesIO()
    book.save(stream)
    with pytest.raises(ImportFlowError, match=f"中間缺 1 天（{missing}）"):
        _store(session, settings, stream.getvalue(), STATUS_NAME)
    assert arrivals.summary(session)["zones"] == []


def test_past_days_count_every_status(session, settings):
    """下載日之前的日子，各種狀態都算進「已到」的日均（2026-12-16 他定的：Codex 改的「只算 Delivered」撤回）。"""
    data = table(["Delivered", "Scheduled"], {**{i: [9000, 1000] for i in range(-30, 0)}, 2: [0, 7000]})
    _store(session, settings, data, STATUS_NAME)
    overview = arrivals.summary(session)["overview"]
    assert overview["month"]["to_date_kbd"] == overview["last7_kbd"] == overview["last30_kbd"] == 10000


def test_shandong_windows_keep_unmapped_separate(session, settings):
    data = table(["Rizhao", "Unknown", "Dalian"], {i: [2000, 5000, 1000] for i in range(-30, 15)})
    _store(session, settings, data, STATUS_NAME.replace("trade status", "destination installation"))
    windows = arrivals.summary(session)["shandong"]["supply"]["windows"]
    assert [w["forecast"] for w in windows] == [False, False, True, True]
    assert all(w["sd"] == 14000 and w["unmapped"] == 35000 and w["total"] == 56000 for w in windows)


@pytest.mark.parametrize("header", [["Vessel", "Status"],
                                    ["Trade ID", "Vessel", "Status", "Destination Country", "Volume (bbl)"]])
def test_daily_flows_has_priority_over_notes(session, settings, header):
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(STATUS))
    book.create_sheet("Notes").append(header)
    stream = io.BytesIO()
    book.save(stream)
    _store(session, settings, stream.getvalue(), STATUS_NAME)
    data = arrivals.summary(session)
    assert data["cargo"] is None
    assert data["overview"]["month"]["estimate_kbd"] == pytest.approx(291000 / 31)


def test_weekly_buckets_for_the_chart(session, settings):
    """圖用的按周分段：從下載日往兩邊每 7 天一段，和表裡的第 1 周、第 2 周同一個分法；只給整 7 天都在表裡的段；
    每段各項分開；還沒到的幾周帶上船貨狀態表算的「已到加已裝船」佔比（同一天下載的才有）。"""
    _store(session, settings, STATUS, STATUS_NAME)
    daily = {**{d: [6000.0, 4000.0] for d in range(-30, 0)}, 0: [700.0, 0], 3: [0, 2100.0], 8: [1400.0, 0]}
    _store(session, settings, table(["ESPO", "Tupi"], daily), STATUS_NAME.replace("trade status", "grade"))
    split = arrivals.summary(session)["splits"][0]
    weekly = split["weekly"]
    assert [w["ahead"] for w in weekly] == [False] * 4 + [True] * 8     # 表從下載日前 30 天排到後 56 天：前面整 4 周
    assert weekly[0]["from"] == (AS_OF - timedelta(days=28)).isoformat()
    assert weekly[3]["to"] == (AS_OF - timedelta(days=1)).isoformat()
    assert weekly[3]["kb"] == {"ESPO": 42000.0, "Tupi": 28000.0}
    assert weekly[4]["from"] == AS_OF.isoformat() and weekly[4]["kb"] == {"ESPO": 700.0, "Tupi": 2100.0}
    assert weekly[5]["kb"] == {"ESPO": 1400.0} and weekly[6]["kb"] == {}
    assert [w["kb"].get("ESPO", 0) + w["kb"].get("Tupi", 0) for w in weekly[4:8]] == split["weeks_kb"]      # 和表對得上
    assert weekly[3]["firm_share"] is None and weekly[4]["firm_share"] == split["weeks_firm_share"][0]


def test_terminals_added_on_2026_12_18():
    """華錦阿美（盤錦）2026-12 起開始卸原油，Kpler 記成 HAPCO Refinery；Xinhaiwan 在連雲港，Wanzijiao 在舟山。"""
    assert arrivals.PROVINCE_OF["HAPCO Refinery"] == "遼寧"
    assert arrivals.PROVINCE_OF["Xinhaiwan Terminal"] == "江蘇"
    assert arrivals.PROVINCE_OF["Wanzijiao"] == "浙江"
    assert "Taidi Oil Terminal" not in arrivals.PROVINCE_OF            # 泰地在 4 個省都有碼頭，查不到是哪個


def test_names_that_only_show_up_in_two_years_of_history():
    """2026-12-23 他補了一份兩年的表：多出幾個三個月的表裡沒有的碼頭和泛稱，查得到的補上，查不到的不猜。"""
    assert arrivals.PROVINCE_OF["Hengli Refinery"] == "遼寧" and arrivals.PROVINCE_OF["Huaying Storage"] == "廣東"
    assert arrivals.PROVINCE_OF["Dongjiakou"] == arrivals.PROVINCE_OF["Wanhua Yantai"] == "山東"
    assert {arrivals.PROVINCE_OF[name] for name in ("Huangze", "Dading Oil Storage Terminal", "Jinrun Terminal",
                                                    "Huatai Eastern Bailianshan Oil Terminal")} == {"浙江"}
    assert arrivals.terminal_name("Dongjiakou") == "董家口" != arrivals.terminal_name("Dongjiakou Oil Terminal")
    for name in ("Yangshan", "Yadong Petrochemical", "Unidentified discharges (adjustment)"):      # 拿不準的不歸省
        assert name not in arrivals.PROVINCE_OF
    # EOPL 是馬來西亞外海的過駁區，不是油種；「某國 Crude」「某地區」這類也是泛稱
    assert "來源未確認" in arrivals.GENERIC_GRADES["EOPL"] and "EOPL Heavy" in arrivals.GENERIC_GRADES
    assert {"Venezuela Crude", "Kuwait Crude", "APAC", "S. Amer"} <= set(arrivals.GENERIC_GRADES)
    assert "Kuwait" not in arrivals.GENERIC_GRADES                          # 科威特出口原油是具體油種
    assert "Unidentified discharges (adjustment)" not in arrivals.GENERIC_GRADES
    assert arrivals.CHART_MONTHS_BACK == 24


def test_origin_countries_show_chinese_names_but_keep_kpler_keys(session, settings):
    """「按來源國」的表和圖顯示中文國名（2026-12-29 他要的）：和碼頭一樣另給一份 labels，鍵還是 Kpler 的英文名。
    Unknown 頁面上另叫「來源不明」，不在 labels 裡；對照表裡沒有的國名不給，照原樣顯示。"""
    daily = {i: [3000, 2500, 2000, 500, 300, 100] for i in range(-30, 15)}
    name = STATUS_NAME.replace("trade status", "origin country")
    columns = ["Russian Federation", "Saudi Arabia", "Unknown", "Republic of the Congo", "Atlantis",
               "Unidentified discharges (adjustment)"]
    _store(session, settings, table(columns, daily), name)
    split = next(s for s in arrivals.summary(session)["splits"] if s["split"] == "origin_country")
    assert [r["key"] for r in split["rows"]] == columns                       # 鍵和順序不變
    assert split["labels"] == {"Russian Federation": "俄羅斯", "Saudi Arabia": "沙特",
                               "Republic of the Congo": "剛果（布）",
                               "Unidentified discharges (adjustment)": "認不出的卸貨（Kpler 的調整項）"}
    assert set(split["weekly"][0]["kb"]) == set(columns)
    assert len(set(arrivals.COUNTRY_NAMES.values())) == len(arrivals.COUNTRY_NAMES) - 1     # 只有新加坡有兩種寫法
    # 別的拆分不受影響
    other = STATUS_NAME.replace("trade status", "grade")
    _store(session, settings, table(["ESPO", "Russian Federation"], {i: [5000, 3000] for i in range(-30, 15)}), other)
    assert "labels" not in next(s for s in arrivals.summary(session)["splits"] if s["split"] == "grade")


def test_terminals_show_chinese_names_but_keep_kpler_keys(session, settings):
    """卸貨碼頭在頁面上顯示中文名：接口另給一份 labels（英文鍵 → 中文名），表、圖、歸省用的鍵還是 Kpler 的英文名。
    沒有中文名的（新碼頭、還沒查到的）不在 labels 裡，頁面照原樣顯示英文。"""
    daily = {i: [2000, 5000, 1000, 300, 200] for i in range(-30, 15)}
    name = STATUS_NAME.replace("trade status", "destination installation")
    _store(session, settings, table(["Rizhao", "Unknown", "Dalian", "Wanzijiao", "Some New Terminal"], daily), name)
    split = next(s for s in arrivals.summary(session)["splits"] if s["split"] == "destination_installation")
    assert [r["key"] for r in split["rows"]] == ["Unknown", "Rizhao", "Dalian", "Wanzijiao", "Some New Terminal"]
    assert split["labels"] == {"Rizhao": "日照", "Unknown": "碼頭不明", "Dalian": "大連", "Wanzijiao": "萬字礁"}
    assert split["group_of"]["Rizhao"] == "山東" and split["group_of"]["Wanzijiao"] == "浙江"       # 歸省不受影響
    assert set(split["weekly"][0]["kb"]) == {"Rizhao", "Unknown", "Dalian", "Wanzijiao", "Some New Terminal"}
    # 對照表本身：每個碼頭只歸一個省；中文名不重複（兩個碼頭顯示成同一個名字就分不清了）
    listed = [name for names in arrivals.PROVINCES.values() for name in names]
    assert len(listed) == len(set(listed)) == len(arrivals.PROVINCE_OF)
    shown = list(arrivals.TERMINAL_NAMES.values())
    assert len(shown) == len(set(shown)) and arrivals.UNKNOWN_PLACE not in shown


def test_generic_grade_names_are_marked_and_their_share_is_given(session, settings):
    """油種表裡 Kpler 的泛稱（ME、Arab 這類，沒對應到具體品種）：接口標出是哪幾行、各自的說明和頁面用的前綴，
    並給出每一列裡泛稱佔多少（還沒到的幾周會高得多）。鍵還是 Kpler 的原名；具體品種（Arab M）不算；
    別的拆分表沒有這幾項。"""
    daily = {**{d: [6000.0, 2000.0, 1000.0, 1000.0] for d in range(-30, 0)},
             **{d: [1000.0, 3000.0, 0, 0] for d in range(0, 7)}}
    name = STATUS_NAME.replace("trade status", "grade")
    _store(session, settings, table(["ESPO", "ME", "Arab", "Arab M"], daily), name)
    _store(session, settings, QUALITY, QUALITY_NAME)
    splits = {s["split"]: s for s in arrivals.summary(session)["splits"]}
    grade = splits["grade"]
    assert grade["generic"] == {"ME": "中東原油（品種未確認）", "Arab": "沙特原油（等級未確認）"}
    assert grade["generic_prefix"] == "unspec-"
    assert {r["key"] for r in grade["rows"]} == {"ESPO", "ME", "Arab", "Arab M"}             # 鍵不加前綴
    assert grade["generic_share"]["arrived"] == pytest.approx(0.3)
    assert grade["generic_share"]["weeks"] == [pytest.approx(0.75), None, None, None]        # 沒有量的周給不出佔比
    assert "generic" not in splits["crude_quality"] and "generic_share" not in splits["crude_quality"]
    # 對照表本身：每個泛稱都有說明，說明裡都寫明沒確認的是什麼
    assert all("未確認" in text for text in arrivals.GENERIC_GRADES.values())


def test_monthly_bars_cover_whole_calendar_months_only(session, settings):
    """按月的圖：每個自然月一段，只給表裡排滿整月的月份（頭尾湊不滿的不畫，不然那根柱矮一截）。
    下載日所在的月分開給已到的和還沒到的（下載日當天算還沒到），整月都沒到的標 ahead。"""
    daily = {d: [6000.0, 3000.0, 1000.0] for d in range(-75, 57)}
    _store(session, settings, table(QUALITIES, daily, days=(-75, 56)), QUALITY_NAME)     # 2026-09-30 至 2027-02-08
    months = arrivals.summary(session)["splits"][0]["monthly"]
    assert [(m["from"], m["to"], m["days"], m["ahead"]) for m in months] == [
        ("2026-10-01", "2026-10-31", 31, False), ("2026-11-01", "2026-11-30", 30, False),
        ("2026-12-01", "2026-12-31", 31, False), ("2027-01-01", "2027-01-31", 31, True)]   # 9 月 1 天、2 月 8 天不畫
    assert months[0]["kb"] == {"Medium Sour": 186000.0, "Light Sour": 93000.0, "Unknown": 31000.0}
    assert months[0]["ahead_kb"] == {} and months[1]["kb"]["Medium Sour"] == 180000.0
    # 12-14 下載：12 月整月 31 天的量裡，14 日起的 18 天還沒到
    assert months[2]["kb"]["Medium Sour"] == 186000.0
    assert months[2]["ahead_kb"] == {"Medium Sour": 108000.0, "Light Sour": 54000.0, "Unknown": 18000.0}
    assert months[3]["ahead_kb"] == {} and all(m["as_of"] is None for m in months)               # 都出自最新這份


def test_monthly_bars_reach_back_through_earlier_downloads(session, settings, monkeypatch):
    """最新的表只排三個月：更早的月份取自當時的下載（最後一份排滿該月的快照，標出是哪天下載的），
    最新的表排得到的月份不用舊的。中間缺一個月就停在那裡，不留空檔；往回的月數有上限。"""
    def stored(as_of: date, days: tuple[int, int], values: list[float]) -> None:
        content = table(QUALITIES, {d: values for d in range(days[0], days[1] + 1)}, days=days, as_of=as_of)
        _store(session, settings, content, QUALITY_NAME.replace("2026-12-14", as_of.isoformat()))

    stored(date(2026, 5, 20), (-80, 41), [9000.0, 500.0, 500.0])            # 03-01 至 06-30：和下一份之間缺 7 月
    stored(date(2026, 10, 20), (-81, 56), [7000.0, 2000.0, 1000.0])         # 07-31 至 12-15：排滿 8 至 11 月
    stored(date(2026, 12, 14), (-75, 56), [6000.0, 3000.0, 1000.0])         # 09-30 至 02-08：排滿 10 月至次年 1 月
    months = arrivals.summary(session)["splits"][0]["monthly"]
    assert [(m["from"][:7], m["as_of"]) for m in months] == [
        ("2026-08", "2026-10-20"), ("2026-09", "2026-10-20"),               # 7 月沒有哪份排滿，往前的 3 至 6 月也不接
        ("2026-10", None), ("2026-11", None), ("2026-12", None), ("2027-01", None)]
    assert months[0]["kb"]["Medium Sour"] == 31 * 7000.0 and not months[0]["ahead"] and months[0]["ahead_kb"] == {}
    assert months[2]["kb"]["Medium Sour"] == 31 * 6000.0                    # 10 月兩份都有：用最新的
    monkeypatch.setattr(arrivals, "CHART_MONTHS_BACK", 2)                   # 下載日所在的月往回最多 2 個月
    assert [m["from"][:7] for m in arrivals.summary(session)["splits"][0]["monthly"]] == [
        "2026-10", "2026-11", "2026-12", "2027-01"]


def test_monthly_bars_keep_the_terminal_names_and_provinces(session, settings):
    """卸貨碼頭那張：只在更早的周、月到過的碼頭也要有省和中文名（圖比表長得多），不然會被堆進「其他」。"""
    name = STATUS_NAME.replace("trade status", "destination installation")
    old = {**{d: [9000.0, 1000.0] for d in range(-130, -100)}, **{d: [10000.0, 0.0] for d in range(-100, 57)}}
    _store(session, settings, table(["Rizhao", "Dalian"], old, days=(-130, 56)), name)    # 大連只在 9 月 5 日之前到過
    split = next(s for s in arrivals.summary(session)["splits"] if s["split"] == "destination_installation")
    assert [r["key"] for r in split["rows"]] == ["Rizhao"]                                # 表裡（近 30 天起）沒有大連
    assert any("Dalian" in week["kb"] for week in split["weekly"])                        # 按周的圖往回排得到
    assert split["monthly"][0]["from"] == "2026-09-01" and split["monthly"][0]["kb"]["Dalian"] == 4000.0
    assert split["group_of"]["Dalian"] == "遼寧"
    assert split["labels"]["Dalian"] == "大連"


def test_generic_names_seen_only_in_earlier_months_are_still_marked(session, settings):
    """只在更早的月份出現過的泛稱（表只看近 30 天，裡面沒有它）圖上照樣要加前綴：接口的 generic 也給它。"""
    daily = {**{d: [9000.0, 1000.0] for d in range(-75, -40)}, **{d: [10000.0, 0.0] for d in range(-40, 57)}}
    name = STATUS_NAME.replace("trade status", "grade")
    _store(session, settings, table(["ESPO", "EOPL"], daily, days=(-75, 56)), name)
    split = next(s for s in arrivals.summary(session)["splits"] if s["split"] == "grade")
    assert [r["key"] for r in split["rows"]] == ["ESPO"] and "EOPL" in split["monthly"][0]["kb"]
    assert split["generic"] == {"EOPL": "馬來西亞外海過駁原油（來源未確認）"}
    assert split["generic_share"]["arrived"] == 0                        # 佔比只算表裡的那段時間


def test_weekly_bars_reach_back_through_earlier_downloads_too(session, settings, monkeypatch):
    """按周的圖和按月的一樣往回接：最新的表排不到的周取自當時的下載（最後一份排滿那 7 天、下載時那 7 天已經過完的），
    標出是哪天下載的；分段還是從最新這份的下載日往兩邊數；中間接不上就停；往回的周數有上限。"""
    def stored(as_of: date, days: tuple[int, int], values: list[float]) -> None:
        content = table(QUALITIES, {d: values for d in range(days[0], days[1] + 1)}, days=days, as_of=as_of)
        _store(session, settings, content, QUALITY_NAME.replace("2026-12-14", as_of.isoformat()))

    def weekly() -> list[dict]:
        return arrivals.summary(session)["splits"][0]["weekly"]

    stored(date(2026, 5, 20), (-80, 41), [9000.0, 500.0, 500.0])            # 03-01 至 06-30：和下一份之間斷了一個月
    stored(date(2026, 10, 20), (-81, 56), [7000.0, 2000.0, 1000.0])         # 07-31 至 12-15
    stored(date(2026, 12, 14), (-30, 56), [6000.0, 3000.0, 1000.0])         # 11-14 至 02-08：往回只有 4 整周
    own = [w for w in weekly() if w["as_of"] is None]
    assert own[0]["from"] == "2026-11-16" and [w["ahead"] for w in own].count(False) == 4 and len(own) == 12
    # 11-09 那一周只有 10-20 那份排得到，可它下載時那一周還沒到（裡面是當時的預排量）：不借，往回就接不上了
    assert [w for w in weekly() if w["as_of"]] == []
    stored(date(2026, 11, 20), (-81, 56), [5000.0, 4000.0, 1000.0])         # 08-31 至 01-15：下載時 11-09 那周已過完
    old = [w for w in weekly() if w["as_of"]]
    assert [w["from"] for w in old if w["as_of"] == "2026-11-20"][::10] == ["2026-08-31", "2026-11-09"]
    # 再往前 11-20 那份排不到，接 10-20 那份（那幾周它下載時也已經過完）；更早的 05-20 那份中間斷了，接不上
    assert [w["from"][5:] for w in old if w["as_of"] == "2026-10-20"] == ["08-03", "08-10", "08-17", "08-24"]
    assert {w["as_of"] for w in old} == {"2026-10-20", "2026-11-20"} and old[0]["kb"]["Medium Sour"] == 49000.0
    # 借來的都是過完的周：沒有「還沒到」的，也沒有一半到一半沒到的
    assert not any(w["ahead"] or w["ahead_kb"] for w in old)
    everything = weekly()
    assert all(w["days"] == 7 for w in everything) and everything == sorted(everything, key=lambda w: w["from"])
    monkeypatch.setattr(arrivals, "CHART_WEEKS_BACK", 6)                    # 上限：下載日往回 6 周
    assert weekly()[0]["from"] == "2026-11-02"


def test_months_still_unfinished_when_downloaded_are_not_borrowed(session, settings):
    """9 月中下過一份表，之後三個月沒下，12 月再下：最新的表排不滿 9 月，9 月中那份排得滿，但它下載時 9 月才過了一半，
    後半個月是當時的預排量。原來照樣借來畫成 9 月的柱（一半斜紋），三個月前的預排量混在歷史裡，
    單項佔比的折線還會從 11 月倒着連回 9 月。現在不借，按月的圖從 10 月開始。"""
    def stored(as_of: date, days: tuple[int, int]) -> None:
        daily = {d: [6000.0, 3000.0, 1000.0] for d in range(days[0], days[1] + 1)}
        content = table(QUALITIES, daily, days=days, as_of=as_of)
        _store(session, settings, content, QUALITY_NAME.replace("2026-12-14", as_of.isoformat()))

    stored(date(2026, 9, 15), (-92, 56))                                    # 06-15 至 11-10
    stored(date(2026, 12, 14), (-75, 56))                                   # 09-30 至 02-08
    months = arrivals.summary(session)["splits"][0]["monthly"]
    assert [m["from"][:7] for m in months] == ["2026-10", "2026-11", "2026-12", "2027-01"]
    assert all(m["as_of"] is None for m in months)
    assert [bool(m["ahead_kb"]) for m in months] == [False, False, True, False]         # 只有下載日所在的月分兩層


def test_excel_error_cells_in_an_arrival_table_are_refused(session, settings, tmp_path):
    """到港表的格子裡是 Excel 的錯誤值（文件被打開改過）：不能當成那天沒有到港。
    新版 Excel 的錯誤值（#SPILL! 這類）也認。"""
    from openpyxl import load_workbook
    for broken in ("#VALUE!", "#SPILL!", "#GETTING_DATA"):
        path = tmp_path / "t.xlsx"
        path.write_bytes(QUALITY)
        wb = load_workbook(path)
        wb.active.cell(row=5, column=2).value = broken
        wb.save(path)
        with pytest.raises(ImportFlowError, match="是 Excel 的錯誤值"):
            preview_file(session, settings, path.read_bytes(), QUALITY_NAME, "auto")


def test_reimporting_the_original_repairs_a_damaged_stored_copy(session, settings):
    """原始文件夾裡的那一份壞了（長度沒變、內容變了）：重新導入完好的原文件要把它換掉。
    備份發現原始文件損壞時讓人「重新導入原文件」，靠的就是這一步；原來只比大小，壞的那份永遠換不掉。"""
    from pathlib import Path
    first = preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")
    stored = Path(session.get(ImportBatch, first["batch_id"]).stored_path)
    damaged = bytearray(QUALITY)
    damaged[len(damaged) // 2] ^= 0xFF                                   # 中間壞一個字節，長度不變
    stored.write_bytes(bytes(damaged))
    assert stored.read_bytes() != QUALITY and len(stored.read_bytes()) == len(QUALITY)
    preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")
    assert stored.read_bytes() == QUALITY



# ------------------------------ 千噸版（2026-12-23） ------------------------------
# Kpler 的桶數和噸數之間是每個油種一個固定密度（噸是它折出來的）。下載時單位另選 kt 得到千噸版：
# 文件名、工作表名和千桶版一樣，文件裡沒有寫單位，平台按量級認；兩種各存各的，頁面上切換着看。

def tonnes(daily: dict[int, list[float]], bbl_per_t: float = 7.2) -> dict[int, list[float]]:
    return {d: [v / bbl_per_t for v in row] for d, row in daily.items()}


QUALITY_KT = table(QUALITIES, tonnes(DAILY))
QUALITY_KT_NAME = "China daily imports Crude_Co, by crude quality - 2026-12-14 02h20.xlsx"


def test_the_kt_version_is_recognised_by_size_and_kept_apart_from_barrels(session, settings, client):
    alone = preview_file(session, settings, QUALITY_KT, QUALITY_KT_NAME, "auto")
    assert alone["arrivals"]["unit"] == "kt"
    assert any("千噸版" in w and "已到港 4,167 萬噸（日均 1,389 千噸/日）" in w for w in alone["warnings"])
    # 沒有同一天的千桶版可以核對：要人確認才入庫（量級像千噸版的，也可能是留着篩選條件的千桶表）
    assert len(alone["hold"]) == 1 and "還沒有導入同一天、同一種拆分的千桶版" in alone["hold"][0]
    with pytest.raises(ImportFlowError, match="要先核對的問題"):
        commit_batch(session, alone["batch_id"])
    _store(session, settings, QUALITY, QUALITY_NAME)
    preview = preview_file(session, settings, QUALITY_KT, QUALITY_KT_NAME, "auto")
    assert preview["arrivals"]["bbl_per_t"] == pytest.approx(7.2)
    assert any("逐格核對過" in w and "折合 7.20 桶/噸" in w for w in preview["warnings"]) and preview["hold"] == []
    assert not any("已經導入過" in w for w in preview["warnings"])                       # 同一天的千桶版不算重複
    commit_batch(session, preview["batch_id"])
    stored = {s.unit: s for s in session.scalars(select(KplerArrivalSnapshot))}
    assert set(stored) == {"kb", "kt"} and stored["kb"].as_of == stored["kt"].as_of == AS_OF
    # 各看各的：不指定就是千桶；千噸的數是千噸版表裡的原數，不是拿桶折的
    barrels, mass = arrivals.summary(session), arrivals.summary(session, unit="kt")
    assert (barrels["unit"], mass["unit"]) == ("kb", "kt")
    assert barrels["zones"][0]["units"] == mass["zones"][0]["units"] == ["kb", "kt"]
    assert barrels["splits"][0]["arrived_kb"] == 300000.0
    assert mass["splits"][0]["arrived_kb"] == pytest.approx(300000.0 / 7.2)
    assert mass["splits"][0]["downloaded"] == "2026-12-14 02:20"
    assert barrels["splits"][0]["downloaded"] == "2026-12-14 02:13"
    assert mass["overview"]["month"]["to_date_kb"] == pytest.approx(barrels["overview"]["month"]["to_date_kb"] / 7.2)
    session.commit()
    assert client.get("/api/arrivals").json()["unit"] == "kb"
    assert client.get("/api/arrivals?unit=kt").json()["unit"] == "kt"
    assert client.get("/api/arrivals?unit=t").status_code == 422
    again = preview_file(session, settings, QUALITY_KT, QUALITY_KT_NAME.replace("02h20", "02h40"), "auto")
    assert any("已經導入過" in w for w in again["warnings"])                             # 同一天同一種單位的才算


def test_asking_for_tonnes_before_any_kt_table_falls_back_to_barrels(session, settings):
    _store(session, settings, QUALITY, QUALITY_NAME)
    data = arrivals.summary(session, unit="kt")
    assert data["unit"] == "kb" and data["zones"][0]["units"] == ["kb"] and data["splits"][0]["arrived_kb"] == 300000.0
    with pytest.raises(ValueError, match="單位"):
        arrivals.summary(session, unit="tonnes")


def test_a_size_between_the_two_units_is_refused(session, settings):
    """日均 2,700：千桶版不會這麼低，千噸版不會這麼高，認不出是哪一種就不收。"""
    odd = table(QUALITIES, {**{d: [1700.0, 700.0, 300.0] for d in range(-30, 0)}, 3: [900.0, 0, 0]})
    with pytest.raises(ImportFlowError, match="千噸版是 400–2,400 千噸/日"):
        preview_file(session, settings, odd, QUALITY_NAME, "auto")


def test_a_kt_table_that_does_not_match_its_barrel_twin_is_flagged(session, settings):
    """千噸版和同一天的千桶版折合出來不像原油（這裡是 5 桶/噸）：多半兩份表的篩選條件不一樣，預覽時說出來。"""
    _store(session, settings, QUALITY, QUALITY_NAME)
    preview = preview_file(session, settings, table(QUALITIES, tonnes(DAILY, 5.0)), QUALITY_KT_NAME, "auto")
    assert len(preview["hold"]) == 1 and preview["hold"][0] in preview["warnings"]
    assert "折合 5.00 桶/噸" in preview["hold"][0] and "不是同樣的篩選條件" in preview["hold"][0]


def test_kt_charts_take_their_history_from_kt_downloads_only(session, settings):
    """千噸的圖往回接更早的表時只接千噸的：不能把千桶的數接進萬噸的圖裡。"""
    older = date(2026, 12, 5)                # 12 月初下載的：10 月、11 月那時已經過完

    def stored(values: list[float], unit_mark: str, as_of: date, days: tuple[int, int]) -> None:
        name = f"China daily imports Crude_Co, by crude quality - {as_of} {unit_mark}.xlsx"
        _store(session, settings, table(QUALITIES, {d: values for d in range(days[0], days[1] + 1)}, days=days,
                                        as_of=as_of), name, accept_hold=True)      # 最新那份沒有同一天的千桶版
    stored([6000.0, 3000.0, 1000.0], "09h00", older, (-95, 30))          # 更早的千桶版：排到 9 月初
    stored([800.0, 400.0, 200.0], "09h10", older, (-95, 30))             # 更早的千噸版
    stored([800.0, 400.0, 200.0], "02h20", AS_OF, (-30, 56))             # 最新的千噸版只排到 11 月中
    months = {m["from"][:7]: m for m in arrivals.summary(session, unit="kt")["splits"][0]["monthly"]}
    assert "2026-10" in months and months["2026-10"]["as_of"] == older.isoformat()      # 10 月取自更早的那份
    assert sum(months["2026-10"]["kb"].values()) == pytest.approx(31 * 1400.0)          # 是千噸的數，不是千桶的
    assert arrivals.summary(session)["unit"] == "kb"
    assert arrivals.summary(session)["splits"][0]["as_of"] == older.isoformat()         # 千桶那邊看它自己最新的一份


def test_shandong_supply_uses_the_kt_terminal_table_when_it_is_as_new(session, settings):
    """山東供需旁邊的加工量、港口庫存都是萬噸：有千噸版的碼頭表就用它（Kpler 自己的噸數）。
    千噸版比千桶版舊時用新的千桶版，並且說明單位；只有千噸版時也照樣用。"""
    places = ["Rizhao", "Unknown", "Dalian"]
    name = "China daily imports Crude_Co, by destination installation - {} {}.xlsx"

    def stored(values: list[float], as_of: date, clock: str) -> None:
        daily = {i: values for i in range(-30, 15)}
        _store(session, settings, table(places, daily, as_of=as_of), name.format(as_of, clock), accept_hold=True)

    stored([300.0, 700.0, 150.0], EARLIER, "09h10")                  # 先只有千噸版（沒有千桶版可核對，確認後入庫）
    supply = arrivals.summary(session)["shandong"]["supply"]
    assert supply["unit"] == "kt" and supply["windows"][0]["sd"] == pytest.approx(2100.0)
    stored([2000.0, 5000.0, 1000.0], EARLIER, "09h00")               # 同一天的千桶版也有了：仍用千噸版
    assert arrivals.summary(session)["shandong"]["supply"]["unit"] == "kt"
    stored([2200.0, 5000.0, 1000.0], AS_OF, "02h13")                 # 後來只下了千桶版：用新的千桶版
    supply = arrivals.summary(session)["shandong"]["supply"]
    assert supply["unit"] == "kb" and supply["downloaded"] == "2026-12-14 02:13"
    assert supply["windows"][0]["sd"] == pytest.approx(15400.0)
    stored([310.0, 700.0, 150.0], AS_OF, "02h20")                    # 補上同一天的千噸版：回到千噸
    supply = arrivals.summary(session)["shandong"]["supply"]
    assert supply["unit"] == "kt" and supply["windows"][0]["sd"] == pytest.approx(2170.0)
    assert [w["forecast"] for w in supply["windows"]] == [False, False, True, True]
    assert arrivals.summary(session, unit="kt")["shandong"]["supply"]["unit"] == "kt"      # 和頁面上選桶還是噸無關


# ------------------------------ 自查（2026-12-23）：千噸版靠量級認帶來的幾個問題 ------------------------------

def test_a_filtered_barrel_table_is_not_taken_for_the_kt_version(session, settings):
    """留着 From 篩選條件的千桶表（只剩一個來源，日均 1,400）量級正好像千噸版。有千噸版之前這種表是直接拒收的；
    現在和同一天的千桶版逐格對：一格一格是 1 桶/噸或者對不上，不能因為合計「像」7 桶/噸就當成千噸版收下。"""
    _store(session, settings, QUALITY, QUALITY_NAME)                                # 全量：每天 1 萬千桶
    filtered = table(QUALITIES, {**{d: [1400.0, 0, 0] for d in range(-30, 0)}, 3: [900.0, 0, 0]})
    preview = preview_file(session, settings, filtered, QUALITY_KT_NAME, "auto")
    assert preview["arrivals"]["bbl_per_t"] == pytest.approx(10000 / 1400)          # 合計看是 7.14，會被放過去
    assert len(preview["hold"]) == 1 and "對不上" in preview["hold"][0] and "只佔 0%" in preview["hold"][0]
    assert "Reset all" in preview["hold"][0]
    with pytest.raises(ImportFlowError, match="要先核對的問題"):
        commit_batch(session, preview["batch_id"])
    assert [s.unit for s in session.scalars(select(KplerArrivalSnapshot))] == ["kb"]


def test_kt_version_reaching_further_back_than_its_twin_is_compared_on_the_days_both_have(session, settings):
    """補長歷史：千噸版往回排了 400 天，同一天的千桶版只有 30 天。只比兩份都有的那 30 天（原來千桶只加 30 天、
    千噸加 400 天，算出 0.54 桶/噸，對的文件也被提醒「不是同樣的篩選條件」）。"""
    _store(session, settings, QUALITY, QUALITY_NAME)
    long_kt = table(QUALITIES, tonnes({**{d: [6000.0, 3000.0, 1000.0] for d in range(-400, 0)}, 3: [900.0, 0, 0]}),
                    days=(-400, 56))
    preview = preview_file(session, settings, long_kt, QUALITY_KT_NAME, "auto")
    assert preview["hold"] == [] and preview["arrivals"]["bbl_per_t"] == pytest.approx(7.2)


def test_a_database_with_only_kt_tables_is_not_shown_as_empty(session, settings, client):
    """只導過千噸版（或者千桶版後來撤銷了）：頁面照樣看得到，單位是噸。原來預設按千桶找，一份都找不到就顯示成沒導入過。"""
    _store(session, settings, table(QUALITIES, tonnes(DAILY)), QUALITY_KT_NAME, accept_hold=True)
    session.commit()
    for query in ("", "?unit=kb", "?unit=kt"):
        data = client.get(f"/api/arrivals{query}").json()
        assert (data["zone"], data["unit"], data["zones"][0]["units"]) == ("China", "kt", ["kt"])
        assert data["splits"][0]["arrived_kb"] == pytest.approx(300000.0 / 7.2)


def test_each_zone_falls_back_to_the_unit_it_has(session, settings):
    """要的單位這個卸貨地沒有時，換的是單位，不是卸貨地（原來 zone=Shandong&unit=kt 會給回 China 的千噸版）。"""
    _store(session, settings, QUALITY, QUALITY_NAME)
    _store(session, settings, table(QUALITIES, tonnes(DAILY)), QUALITY_KT_NAME)
    shandong = table(QUALITIES, {d: [600.0, 300.0, 100.0] for d in range(-30, 15)}, title="Shandong daily imports (")
    _store(session, settings, shandong, QUALITY_NAME.replace("China", "Shandong"))
    data = arrivals.summary(session, "Shandong", unit="kt")
    assert (data["zone"], data["unit"]) == ("Shandong", "kb") and data["splits"][0]["arrived_kb"] == 30000.0
    assert [(z["zone"], z["units"]) for z in data["zones"]] == [("China", ["kb", "kt"]), ("Shandong", ["kb"])]
    assert arrivals.summary(session, "China", unit="kt")["unit"] == "kt"


def test_too_few_past_days_to_tell_the_unit_needs_a_look(session, settings):
    """下載日之前不到 7 天、日均又低：分不清是千桶版偏低、千噸版還是留着篩選條件。照千桶存，但要人看過才入庫。"""
    short = table(QUALITIES, {**{d: [840.0, 400.0, 160.0] for d in range(-5, 0)}, 3: [100.0, 0, 0]}, days=(-5, 56))
    preview = preview_file(session, settings, short, QUALITY_NAME, "auto")
    assert preview["arrivals"]["unit"] == "kb" and len(preview["hold"]) == 1 and "只有 5 天" in preview["hold"][0]
    normal = table(QUALITIES, {**{d: [6000.0, 3000.0, 1000.0] for d in range(-5, 0)}, 3: [100.0, 0, 0]}, days=(-5, 56))
    assert preview_file(session, settings, normal, QUALITY_NAME, "auto")["hold"] == []      # 量級正常的照舊直接收


def test_inbox_takes_a_kt_table_only_when_its_barrel_twin_checks_out(session, settings, cfg):
    """收件夾沒有人看預覽：千桶版、千噸版一起放進去，按文件名的先後千桶版先入庫，千噸版對得上就跟着收；
    單獨一份千噸版（沒有千桶版可核對）不自動收，移到 failed/。"""
    import os
    import time

    from crudelab import jobs
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True)

    def drop(name: str, content: bytes) -> None:
        (inbox / name).write_bytes(content)
        old = time.time() - 120
        os.utime(inbox / name, (old, old))

    drop(QUALITY_KT_NAME, QUALITY_KT)                               # 只有千噸版
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    from crudelab.models import JobRun
    assert result["status"] == "failed"
    assert "沒法核對" in session.get(JobRun, result["id"]).detail["files"][0]["error"]       # 原因記在任務記錄裡
    assert session.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) == 0
    assert [p.name.split("_", 1)[1] for p in (inbox / "failed").iterdir()] == [QUALITY_KT_NAME]
    drop(QUALITY_NAME, QUALITY)                                     # 兩份一起：02h13 的千桶版排在 02h20 的千噸版前面
    drop(QUALITY_KT_NAME, QUALITY_KT)
    assert jobs.run_now(cfg, settings, "IMPORT_INBOX")["status"] == "ok"
    session.expire_all()
    assert sorted(s.unit for s in session.scalars(select(KplerArrivalSnapshot))) == ["kb", "kt"]
