"""第三輪外部審計（2026-12-17，HEAD 47c169f）復現得出來、修了的問題。每個測試先寫清楚原來哪裡不對。"""
import dataclasses
import io
from datetime import date, timedelta

import pandas as pd
import pytest
from test_iea_revisions import issue, series
from test_kpler_arrivals import STATUS_NAME, table

from crudelab import arrivals, backup, iea_revisions, jobs
from crudelab.connectors import iea_omr
from crudelab.imports import ImportFlowError, preview_file
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.llm import chat, guard
from crudelab.models import Observation


def test_unused_inputs_do_not_empty_a_gated_indicator(session, cfg):
    """gate(x, 開關) 的開關自始至終是 0 時 x 不算（省計算）。原來 x 仍被拿去定「結果落在哪些日子」，剩下的輸入全是
    參數時日期集是空的，整條指標沒有數：配比是 0 的油種成本顯示成「沒有數」而不是 0。"""
    engine = IndicatorEngine(session, cfg)
    code = "RM_CN_FUEL_SD_FEED_ESPO"                      # 預設配比 0
    assert engine.value_at("RM_CN_FUEL_SD_S_ESPO", date(2026, 1, 5)) == 0
    values = engine.compute(code)
    assert len(values) and float(values.iloc[-1]) == 0.0
    assert engine.summary(code)["status"] == "ok"
    # 開關外面再加一個參數：結果是那個參數，不是空的
    base = cfg.indicators[code]
    extra = base.model_copy(update={"code": "T_GATED", "formula": "gate(BRENT_M1, RM_CN_FUEL_SD_S_ESPO) + CN_VAT_RATE"})
    other = dataclasses.replace(cfg, indicators={**cfg.indicators, "T_GATED": extra})
    engine = IndicatorEngine(session, other)
    assert engine.value_at("T_GATED", date(2026, 1, 5)) == engine.value_at("CN_VAT_RATE", date(2026, 1, 5))


def test_revision_is_not_overwritten_by_a_same_month_reissue(session):
    """同一個月有兩個報告期（更正版）時，這個月的修訂原來被「更正版 − 原版」（0）蓋掉。現在同月合成一期。"""
    issue(session, date(2026, 5, 13), [104.4, 101.3, 104.4, 105.7], supply=[103.6, 97.0])
    issue(session, date(2026, 6, 17), [104.4, 98.7, 102.5, 106.6], supply=[103.7, 96.5])
    issue(session, date(2026, 6, 18), [104.4, 98.7, 102.5, 106.6])           # 更正版：需求沒變，沒給供應
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-06": round((0 - 2.6 - 1.9 + 0.9) / 4, 4)}
    assert series(session, "IEA_REV_SUPPLY_CY") == {"2026-06": round((0.1 - 0.5) / 2, 4)}      # 更正版沒給的沿用原版
    assert series(session, "IEA_REV_BALANCE_CY") == {"2026-06": round(((0.1 - 0) + (-0.5 + 2.6)) / 2, 4)}


def test_iea_row_numbers_skip_a_spaced_footnote_mark():
    """行名和註腳編號之間有空格（「Iran 4 2.30 …」）時，原來把 4 當成第一個數，後面的全部錯一格。"""
    assert iea_omr._numbers("4 2.30 2.31 0.01") == [2.3, 2.31, 0.01]
    assert iea_omr._numbers("5 26.91 28.06 - 6.02 34.08") == [26.91, 28.06, -6.02, 34.08]
    assert iea_omr._numbers("27.1 28.06 0 .4") == [27.1, 28.06, 0.4]           # 小數點前面被拆開
    assert iea_omr._numbers("2.30 2.31") == [2.3, 2.31]                        # 沒有註腳的不動


def test_arrival_table_with_an_excel_error_is_rejected(session, settings):
    """到港表裡有 #NAME?、#N/A 這樣的格子，原來當成那天沒有到港量悄悄入庫。"""
    from openpyxl import load_workbook
    daily = {i: [9000, 0] for i in range(-30, 0)} | {3: [0, 5000]}
    book = load_workbook(io.BytesIO(table(["Delivered", "In Transit"], daily)))
    book.active.cell(row=12, column=2, value="#N/A")
    out = io.BytesIO()
    book.save(out)
    with pytest.raises(ImportFlowError, match="Excel 的錯誤值"):
        preview_file(session, settings, out.getvalue(), STATUS_NAME, "auto")


def test_trade_list_with_an_excel_error_is_rejected(session, settings):
    """逐筆清單裡有一格是 Excel 的錯誤值：整份拒收（原來針對舊模板，2026-12-24 改成 Kpler 真實導出的格式）。"""
    from test_kpler_trades import HEADER, export, fleet, row_of
    row = row_of(fleet()[0])
    row[HEADER.index("Grade")] = "#NAME?"
    with pytest.raises(ImportFlowError, match="第 2 行：有一格是 Excel 的錯誤值"):
        preview_file(session, settings, export([], rows=[row]), "export.xlsx", "auto")


def test_inbox_file_that_cannot_be_moved_fails_the_job(session, settings, cfg, monkeypatch):
    """收件夾的文件入庫了、卻沒能移到 done/：原來任務報「正常，導入 0 個」，文件留在原地每輪再導一遍。"""
    inbox = settings.data_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    target = inbox / "sample.csv"            # 路透導出腳本那種寫法：按內容認得出數據源，收件夾才收
    target.write_text("日期,BRENT_M1\n2026-09-01,70\n2026-09-02,71\n", encoding="utf-8")
    import os
    old = (pd.Timestamp.now() - pd.Timedelta(minutes=10)).timestamp()
    os.utime(target, (old, old))

    def refuse(src, dst):
        raise PermissionError("in use")
    monkeypatch.setattr(jobs.shutil, "move", refuse)
    result = jobs.run_now(cfg, settings, "IMPORT_INBOX")
    assert result["status"] == "failed" and "沒能從收件夾移到 done/" in result["message"], result
    assert "導入 1 個文件" in result["message"]
    assert session.query(Observation).count() > 0


def test_number_guard_survives_a_huge_number():
    """回答裡有 2e306 這樣的數：原來取整時乘到無窮大，問答接口報 500。"""
    assert guard.unknown_numbers("test 2e306", "test 2e306") == []
    assert guard.unknown_numbers("漲了 15%", "0.145") == []                     # 四捨五入照舊


def test_chat_history_drops_a_trailing_unanswered_question(session, cfg):
    """等回答時刷新了頁面，歷史末尾留着一條沒回答的問題：後面再接新問題就是連着兩條使用者的話。"""
    seen = {}

    class Fake:
        name, model, supports_tools = "fake", "m", False

        def complete(self, system, user, *, json=False, max_tokens=4000):
            seen["user"] = user
            return '{"answer": "好"}'
    chat.answer(Fake(), session, cfg, "新問題", history=[
        {"role": "user", "content": "第一問"}, {"role": "assistant", "content": "第一答"},
        {"role": "user", "content": "沒等到回答的那一問"}], protocol="json")
    assert "第一答" in seen["user"] and "沒等到回答的那一問" not in seen["user"]


def test_stock_comparison_goes_by_date_not_by_row(session):
    """庫存的「4 周前」原來是往回數 4 行：中間缺過一周，拿到的就是 5 周前的數。現在按日期找，正好那一周沒有就留空。"""
    last = date(2026, 12, 7)
    weeks = [last - timedelta(weeks=k) for k in range(0, 8) if k != 2]         # 缺兩周前那一周
    write_observations(session, [Obs("KPLER_ONSHORE_CHINA", d, 1000.0 + i) for i, d in enumerate(reversed(weeks))],
                       "kpler_xls")
    session.commit()
    china = arrivals._stocks(session)["china_onshore"]
    by_date = {d: 1000.0 + i for i, d in enumerate(reversed(weeks))}
    assert china["kb_4w"] == by_date[last - timedelta(weeks=4)]
    assert china["kb_13w"] is None


def test_capacity_parameters_only_follow_iea_reports(session):
    """可持續產能參數只跟 IEA 月報的數：演示數據、手動錄入的同名序列不算。"""
    write_observations(session, [Obs("IEA_CAPACITY_SAUDI", date(2026, 5, 1), 1.0, vintage=date(2026, 6, 1))], "demo")
    session.commit()
    assert iea_omr._capacity_points(session) == {}


def test_broken_backup_files_do_not_break_the_list(settings, cfg):
    """備份目錄裡混進清單不是字典的包、文件名裡日期不對的包：原來列表接口報 500。"""
    import json
    import tarfile
    folder = backup.directory(settings, cfg)
    folder.mkdir(parents=True, exist_ok=True)
    bad = folder / "crudelab-20261201-010101-manual.tar.gz"
    with tarfile.open(bad, "w:gz") as tar:
        data = json.dumps([1, 2]).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    (folder / "crudelab-20269999-010101-manual.tar.gz").write_bytes(b"x")
    rows = {r["name"]: r for r in backup.list_backups(settings, cfg)}
    assert all(r["error"] for r in rows.values()) and len(rows) == 2
