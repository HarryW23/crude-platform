"""第二份審計報告（2026-12-11）的回歸測試：大模型、報告、運維（#15–#24 及相關的中低優先級）。"""
import io
import logging

from crudelab import credentials
from crudelab.llm.guard import unknown_numbers


def test_guard_checks_split_thousands_leading_dots_and_exponents():
    """#16：千分位寫壞的、省略前導零的小數、科學記號都要核對；四捨五入按人的習慣（14.5 → 15）。"""
    assert unknown_numbers("約81,100999桶", "81100") == ["81", "100999"]
    assert unknown_numbers("比率為.85，另有1.5e6桶", "x") == [".85", "1.5e6"]
    assert unknown_numbers("比率為.85", "0.85") == []
    assert unknown_numbers("佔比15%", '{"share": 0.145}') == []
    assert unknown_numbers("庫存為430,000桶，產量1,234.5千桶", "庫存 430000，產量 1234.5") == []
    assert unknown_numbers("CRK_US_321 和 M1 在2026E", "2026") == []


def test_docx_survives_a_template_without_heading_3_and_keeps_lone_pipe_lines(tmp_path, monkeypatch):
    """#18、#51：自定義範本沒有「標題 3」樣式時照樣導出；單獨一行以「|」開頭的文字不丟；\\uFFFE 不讓 XML 寫壞。"""
    import docx

    from crudelab import report_docx
    real = docx.document.Document.add_heading

    def add_heading(self, text="", level=1):
        if level == 3:
            raise KeyError("no style with name 'Heading 3'")
        return real(self, text, level)
    monkeypatch.setattr(docx.document.Document, "add_heading", add_heading)
    data = report_docx.to_docx("# 周報\n\n#### 小節標題\n\n| 這一行不是表格\n\n正文\ufffe結束", title="周報")
    text = "\n".join(p.text for p in docx.Document(io.BytesIO(data)).paragraphs)
    assert "小節標題" in text and "| 這一行不是表格" in text and "正文結束" in text


def test_access_log_records_keep_their_args_and_structured_errors_are_redacted(monkeypatch):
    """#19：uvicorn 存取日誌的格式器要自己拆 5 個參數，脫敏不能把 args 清掉；dict 形式的錯誤詳情也要遮。"""
    from uvicorn.logging import AccessFormatter
    credentials.install_log_redaction()
    record = logging.getLogRecordFactory()("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                                           ("127.0.0.1:1", "GET", "/api/x?api_key=abcdef1234567890", "1.1", 200), None)
    line = AccessFormatter('%(client_addr)s "%(request_line)s" %(status_code)s').format(record)
    assert "GET" in line and "200" in line
    secret = "sk-" + "a1b2c3d4" * 5                                    # 假密鑰  # secret-scan: ok
    out = credentials.redact_any({"detail": [f"Authorization: Bearer {secret}", 3], "n": 1})
    assert secret not in str(out) and out["n"] == 1 and out["detail"][1] == 3


def test_scheduler_slots_across_dst_and_long_gaps():
    """#21：有夏令時的時區在切換那天不能提前觸發、下一次不能算到過去；「每月 1 日且是工作日」隔三個月也找得到。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from crudelab import scheduler
    from crudelab.schema import JobDef
    la = ZoneInfo("America/Los_Angeles")
    job = JobDef(code="X", name_zh="x", action="backup", at="02:30")
    now = datetime(2026, 3, 8, 9, 50)                   # UTC；洛杉磯 01:50（春季跳時那天，02:00 直接到 03:00）
    due, nxt = scheduler.due_slot(job, now, la), scheduler.next_slot(job, now, la)
    assert due is not None and due <= now and nxt is not None and nxt > now
    now = datetime(2026, 11, 1, 9, 10)                  # UTC；洛杉磯秋季回撥後的第二個 01:10
    job = JobDef(code="X", name_zh="x", action="backup", at="01:30")
    nxt = scheduler.next_slot(job, now, la)
    assert nxt is not None and nxt > now
    first = JobDef(code="X", name_zh="x", action="backup", at="09:00", day_of_month=1, days="weekdays")
    sh = ZoneInfo("Asia/Shanghai")
    assert scheduler.next_slot(first, datetime(2025, 1, 2), sh) == datetime(2025, 4, 1, 1, 0)
    assert scheduler.due_slot(first, datetime(2025, 3, 30), sh) == datetime(2025, 1, 1, 1, 0)



def test_sync_events_does_not_take_a_manual_price_branch_for_the_baseline(session, cfg):
    """#24：沒有「基準」、只有一條手動加價的分支時，同步事件不能把它當成基準改寫機率。"""
    import pytest

    from crudelab import events, projection
    row = projection.create(session, "P")
    for case in projection.cases(session, row.id):
        projection.remove_case(session, case.id)
    projection.add_case(session, cfg, row.id, "風險溢價", None, 0.3, price_adjustment=10.0)
    events.create(session, cfg, title="E", status="ongoing", bias=1, probability=0.3, price_premium=4.0)
    session.commit()
    projection.sync_events(session, cfg, row.id)
    rows = {c.label: (c.probability, c.price_adjustment) for c in projection.cases(session, row.id)}
    assert rows == {"風險溢價": (0.3, 10.0), "地緣：E": (0.3, 4.0), "基準": (pytest.approx(0.4), 0.0)}


def test_two_backups_in_the_same_second_do_not_share_a_temp_file(settings, cfg, session):
    """#22：同一秒的第二次備份拿不到臨時文件名，直接拒絕；第一次的成品不受影響。"""
    from datetime import UTC, datetime

    import pytest

    from crudelab import backup
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    target = backup.directory(settings, cfg)
    target.mkdir(parents=True, exist_ok=True)
    partial = target / f"crudelab-{now:%Y%m%d-%H%M%S}-manual.tar.gz.partial"
    partial.write_bytes(b"other run in progress")
    with pytest.raises(backup.BackupError, match="已經有一份備份在進行"):
        backup._create(settings, cfg, "manual", now)
    assert partial.read_bytes() == b"other run in progress"              # 別人的臨時文件沒被刪
    partial.unlink()
    assert backup._create(settings, cfg, "manual", now)["name"].endswith("-manual.tar.gz")


def test_serve_urls_and_port_check_handle_ipv6():
    """#23：--host ::1 不能報錯，網址要帶方括號。"""
    from crudelab import cli
    assert cli._site_url("::1", 8000) == "http://[::1]:8000" and cli._site_url("127.0.0.1", 8000) == "http://127.0.0.1:8000"
    assert cli._port_in_use("::1", 1) is False


def test_a_view_is_not_scored_on_the_due_day_before_that_days_close_arrives(session, cfg):
    """#35：到期日當天的收盤價還沒導入時先等，不拿前一天的價評分；有了當天（或更晚）的價格才評。"""
    from datetime import date

    import pandas as pd

    from crudelab import journal
    from crudelab.ingest import Obs, write_observations
    made = date(2026, 6, 1)
    days = list(pd.bdate_range(end="2026-06-01", periods=200).date)
    write_observations(session, [Obs("BRENT_M1", d, 80 + (0.3 if i % 2 else -0.3)) for i, d in enumerate(days)],
                       "manual")
    session.commit()
    view = journal.create(session, cfg, horizon="M1", direction=1, today=made)
    session.commit()
    due = view.target_date
    upto = [d for d in pd.bdate_range(made, due).date if made < d < due]
    write_observations(session, [Obs("BRENT_M1", d, 90.0) for d in upto], "manual")
    session.commit()
    assert journal.overview(session, cfg, today=due)["views"][0]["status"] == "waiting"
    write_observations(session, [Obs("BRENT_M1", due, 70.0)], "manual")
    session.commit()
    row = journal.overview(session, cfg, today=due)["views"][0]
    assert row["status"] == "scored" and row["end_price"] == 70.0 and row["hit"] is False
