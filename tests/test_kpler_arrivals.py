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
from crudelab.models import KplerArrival, KplerArrivalSnapshot, Observation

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
    assert info["arrived_kb"] == 300000.0 and info["transit_kb"] == 25000.0 and info["beyond_kb"] == 1000.0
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


def test_summary_splits_arrived_transit_and_beyond(session, settings):
    commit_batch(session, preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")["batch_id"])
    data = arrivals.summary(session)
    assert data["zone"] == "China" and data["transit_window_days"] == 28
    s = data["splits"][0]
    assert (s["past_days"], s["transit_days"], s["arrived_kb"], s["arrived_kbd"]) == (30, 28, 300000.0, 10000.0)
    assert s["transit_kb"] == 25000.0 and s["beyond_kb"] == 1000.0 and s["compare"] is None and not s["stale"]
    rows = {r["key"]: r for r in s["rows"]}
    assert rows["Medium Sour"]["arrived_share"] == 0.6 and rows["Unknown"]["transit_kb"] == 6500.0
    assert rows["Unknown"]["beyond_kb"] == 700.0 and rows["Medium Sour"]["beyond_kb"] == 300.0    # 第 28 天起算更遠
    phases = {d["date"]: d["phase"] for d in s["daily"]}
    assert phases["2026-12-13"] == "arrived" and phases["2026-12-14"] == "transit"       # 下載日當天算在途
    assert phases["2027-01-10"] == "transit" and phases["2027-01-11"] == "beyond"
    assert len(s["daily"]) == 87 and sum(d["kb"] for d in s["daily"]) == 326000.0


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
    # 比的是這次的在途窗口 12-14 至 01-10：上次看 12-17 那天 20000、01-10 那天 3000；
    # 這次 12-14 當天 2000、12-17 那天 20000、01-10 那天 3000
    compare = quality["compare"]
    assert (compare["as_of"], compare["from"], compare["to"]) == ("2026-12-12", "2026-12-14", "2027-01-10")
    assert compare["before_kb"] == 23000.0 and compare["now_kb"] == 25000.0 and compare["full_window"]
    change = {r["key"]: r["change_kb"] for r in quality["rows"]}
    assert change == {"Medium Sour": 1000.0, "Light Sour": -2500.0, "Unknown": 3500.0}
    # 同一天又下了一次：另存一份，預覽裡說一聲，頁面看最後導入的
    again = preview_file(session, settings, QUALITY, QUALITY_NAME, "auto")
    assert any("已經導入過" in w for w in again["warnings"])
    assert any("同一個文件之前已導入過" in w for w in again["warnings"])
