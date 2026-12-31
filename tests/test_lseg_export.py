"""LSEG 導出腳本：用假的 lseg.data 模擬 Workspace，驗證導出的 CSV 能被 crudelab 正確識別入庫，且不洩漏 App Key。"""
import importlib.util
import json
import os
import sys
import types
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from crudelab.data_needs import lseg_rics_text
from crudelab.imports import commit_batch, preview_file

ROOT = Path(__file__).resolve().parents[1]
KEY = "lseg-fake-appkey-5f1c0b"                 # 測試用的假 App Key  # secret-scan: ok


def load_script(listening=(9000,)):
    """載入腳本；listening 是假裝在聽的本機端口（測試機上沒有 Workspace）。"""
    spec = importlib.util.spec_from_file_location("lseg_export", ROOT / "scripts" / "lseg_export.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.port_open = lambda port: port in listening
    return module


@pytest.fixture()
def fake_lseg(monkeypatch):
    calls = []
    lseg = types.ModuleType("lseg")
    data = types.ModuleType("lseg.data")

    def open_session(app_key=None):
        calls.append(("open", app_key))

    def get_history(universe, interval, start, end):
        calls.append(("history", universe))
        if universe == "WEEKLYSTAT" and interval == "daily":          # 周度統計按日度取：路透報 70406
            raise RuntimeError("Error code -1 | (TS.Interday.UserRequestError.70406, invalid request)")
        if universe == "BADc1":
            raise RuntimeError(f"no permission for key {KEY}")
        if universe == "PLATTS00":                  # 路透真實的錯誤格式：原因代碼在括號裡，在很長的訊息後面
            raise RuntimeError("Error code -1 | No data to return, please check errors: "
                               "ERROR: No successful response.\n"
                               "(TS.Interday.UserNotPermission.92000, User has no permission)")
        days = pd.bdate_range(end="2026-11-17", periods=5)
        if universe == "CNY=":
            return pd.DataFrame({"BID": [7.1] * 5, "MID_PRICE": [7.11, 7.12, 7.13, 7.14, 7.15]}, index=days)
        if universe == "NODATA":
            return pd.DataFrame()
        if universe == "FLAKYc1" and calls.count(("history", "FLAKYc1")) == 1:
            raise RuntimeError("ReadTimeout: timed out")              # 臨時錯誤：第二次就好了
        base = 80.0 if universe.startswith("LCO") else 60.0
        frame = pd.DataFrame({"TRDPRC_1": [base + 9] * 5, "SETTLE": [base + i for i in range(5)]}, index=days)
        if universe == "LCOc1":                                         # 期貨連續合約：路透帶到期日和合約月
            frame["EXPIR_DATE"] = ["2026-11-14"] * 2 + ["2026-12-31"] * 3
            frame["CRT_MNTH"] = ["JAN7"] * 2 + ["FEB7"] * 3
        return frame

    def search(query, top, select):
        calls.append(("search", query))
        if query == "broken":
            raise RuntimeError(f"search failed for {KEY}")
        hits = {"Oman crude oil futures": [("OQDc1", "DME Oman Crude Oil Futures"), ("NODATA", "Old Oman contract")]}
        return pd.DataFrame(hits.get(query, []), columns=["RIC", "DocumentTitle"])

    data.open_session, data.get_history, data.close_session = open_session, get_history, lambda: None
    class Chain:
        def __init__(self, name):
            if name != "0#OQ:":
                raise RuntimeError("unknown chain")
            self.constituents = ["0#OQ:sub", "OQc1", "OQc2", "OQc3", "OQc4"]

    data.discovery = types.SimpleNamespace(search=search, Chain=Chain)
    lseg.data = data
    monkeypatch.setitem(sys.modules, "lseg", lseg)
    monkeypatch.setitem(sys.modules, "lseg.data", data)
    monkeypatch.setenv("LSEG_APP_KEY", KEY)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return calls


def test_rics_file_is_generated_from_config(cfg):
    assert (ROOT / "scripts" / "lseg_rics.txt").read_text(encoding="utf-8") == lseg_rics_text(cfg), \
        "scripts/lseg_rics.txt 過期了：運行 crudelab lseg-rics --output scripts/lseg_rics.txt"


def test_export_produces_importable_csv(fake_lseg, tmp_path, capsys, session, settings, cfg):
    script = load_script()
    rics = tmp_path / "rics.txt"
    rics.write_text("# 註釋\nBRENT_M1 LCOc1\nWTI_M1 CLc1\nUSDCNY CNY=\nBRENT_M2 BADc1\n", encoding="utf-8")
    out = tmp_path / "out.csv"
    assert script.main(["export", "--days", "10", "--out", str(out), "--rics", str(rics)]) == 0
    printed = capsys.readouterr().out
    assert KEY not in printed and "***" in printed and "BADc1" in printed       # 錯誤裡的 key 被遮住
    assert ("open", KEY) in fake_lseg
    text = out.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "日期,BRENT_M1,WTI_M1,USDCNY"

    preview = preview_file(session, settings, out.read_bytes(), "reuters.csv", "reuters_xls")
    mapped = {c["label"]: c["series_code"] for c in preview["sheets"][0]["columns"]}
    assert mapped == {"BRENT_M1": "BRENT_M1", "WTI_M1": "WTI_M1", "USDCNY": "USDCNY"}
    result = commit_batch(session, preview["batch_id"])
    assert result["inserted"] == 15
    from crudelab.indicators import IndicatorEngine
    brent = IndicatorEngine(session, cfg).series_values("BRENT_M1")
    assert brent.iloc[-1] == 84.0 and brent.index[-1].date() == date(2026, 11, 17)   # 用的是結算價 SETTLE


def test_bad_rics_file_and_missing_library(tmp_path, monkeypatch):
    script = load_script()
    bad = tmp_path / "rics.txt"
    bad.write_text("ONLY_ONE_COLUMN\n", encoding="utf-8")
    with pytest.raises(script.Fail, match="第 1 行"):
        script.read_rics(bad)
    for name in ("lseg", "lseg.data", "refinitiv", "refinitiv.data", "eikon"):
        monkeypatch.setitem(sys.modules, name, None)                  # 模擬都沒裝
    with pytest.raises(script.Fail, match="pip install lseg-data"):
        script.Client("k")


def test_candidates_cover_exactly_the_series_without_ric():
    """lseg_candidates.txt 要和 lseg_rics.txt 裡「還不知道 RIC」的清單一致：RIC 寫進配置後，候選裡那一行就該刪掉。"""
    import re
    script = load_script()
    codes = [code for code, _, _ in script.read_candidates(ROOT / "scripts" / "lseg_candidates.txt", None)]
    unknown = re.findall(r"^# (\w+)\s+\?", (ROOT / "scripts" / "lseg_rics.txt").read_text(encoding="utf-8"), re.M)
    assert len(codes) == len(set(codes)) and set(codes) == set(unknown)


def test_find_tries_guesses_and_search_hits(fake_lseg, tmp_path, capsys):
    script = load_script()
    cands = tmp_path / "cands.txt"
    cands.write_text("# 註釋\nOMAN_M1 | Oman crude oil futures | DMOc1 OQDc1\n"
                     "FU_M1 | broken; Nothing here | BADc1 PLATTS00\n"
                     "PTA_CN | | ZTAc1\nURALS_DIFF | | 0#OQ: 0#BAD: # 行尾註釋\n", encoding="utf-8")
    out = tmp_path / "find.txt"
    assert script.main(["find", "--candidates", str(cands), "--out", str(out),
                        "--only", "OMAN_M1,FU_M1,URALS_DIFF"]) == 0
    printed = capsys.readouterr().out
    assert KEY not in printed and KEY not in out.read_text(encoding="utf-8")       # 錯誤裡的 key 被遮住
    assert ("search", "Oman crude oil futures") in fake_lseg and ("history", "ZTAc1") not in fake_lseg   # --only
    rows = [line.split("\t") for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows[0][:3] == ["序列代碼", "RIC", "結果"]
    got = {(r[0], r[1]): r for r in rows[1:]}
    # 候選在前、搜索結果在後；同一個 RIC 只試一次，標題用候選標記
    assert [r[1] for r in rows[1:] if r[0] == "OMAN_M1"] == ["DMOc1", "OQDc1", "NODATA"]
    assert got[("OMAN_M1", "OQDc1")][2:6] == ["ok", "SETTLE", "2026-11-17", "64"]
    assert got[("OMAN_M1", "NODATA")][2] == "none"
    assert got[("FU_M1", "BADc1")][2] == "none" and "***" in got[("FU_M1", "BADc1")][8]
    # 錯誤原因從括號裡的代碼判斷，不會被截掉
    assert got[("FU_M1", "PLATTS00")][8] == ("沒權限（帳號沒訂閱這個數據，常見於 Platts / Argus）"
                                             " [TS.Interday.UserNotPermission.92000]")
    assert ("search", "Nothing here") in fake_lseg                          # ; 分開的第二個搜索詞也搜了
    # 鏈展開成合約（跳過子鏈，只取前 3 個），展不開的鏈直接略過
    assert [r[1] for r in rows[1:] if r[0] == "URALS_DIFF"] == ["0#BAD:", "OQc1", "OQc2", "OQc3"]
    assert got[("URALS_DIFF", "0#BAD:")][8].startswith("鏈展開不了")
    assert got[("URALS_DIFF", "OQc1")][7] == "鏈 0#OQ: 的成員"
    assert "3 條序列裡，2 條找到了" in printed and "搜索「broken」失敗" in printed

    with pytest.raises(script.Fail, match="格式不對"):
        cands.write_text("ONLY | \n", encoding="utf-8")
        script.read_candidates(cands, None)
    cands.write_text("OMAN_M1 | x | y\n", encoding="utf-8")
    assert script.main(["find", "--candidates", str(cands), "--only", "NOPE"]) == 1


def test_no_proxy_or_closed_session_gives_restart_steps(fake_lseg, tmp_path, monkeypatch, capsys):
    script = load_script(listening=())
    rics = tmp_path / "rics.txt"
    rics.write_text("BRENT_M1 LCOc1\n", encoding="utf-8")
    assert script.main(["export", "--rics", str(rics), "--out", str(tmp_path / "o.csv")]) == 1
    assert "托盤完全退出" in capsys.readouterr().out and not any(c[0] == "open" for c in fake_lseg)   # 沒開會話就停下

    # 舊的 .portInUse 指向沒在聽的端口：probe 說明那是舊記錄
    appdata = tmp_path / "appdata"
    (appdata / "Refinitiv" / "Data API Proxy").mkdir(parents=True)
    (appdata / "Refinitiv" / "Data API Proxy" / ".portInUse").write_text("9123", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))
    assert script.main(["probe"]) == 1
    printed = capsys.readouterr().out
    assert "數據通道：沒有在聽" in printed and "記著端口 9123" in printed and "舊記錄" in printed

    # 端口在聽，但庫返回一個沒打開的會話（它不拋錯）：不能誤報「已打開」
    script = load_script()
    closed = types.SimpleNamespace(open_state=types.SimpleNamespace(name="Closed"))
    monkeypatch.setattr(sys.modules["lseg.data"], "open_session", lambda app_key=None: closed)
    assert script.main(["probe"]) == 1
    printed = capsys.readouterr().out
    assert "數據通道：端口 9000 在聽" in printed and "會話沒有打開（狀態：Closed）" in printed
    assert "已用" not in printed


def test_explain_error_and_comment_stripping():
    script = load_script()
    explained = script.explain_error("(TS.Interday.UserRequestError.70005, The universe is not found)")
    assert explained.startswith("RIC 或請求無效")
    assert script.explain_error("ERROR: No successful response. No data to return") == "這段時間沒有數據"
    assert script.strip_comment("OMAN 0#OQ: SETTLE   # 說明") == "OMAN 0#OQ: SETTLE"
    assert script.strip_comment("# 整行註釋") == ""


def test_lseg_ref_in_config_feeds_rics_file_and_import_aliases(cfg, session):
    """配置裡的 lseg: {ric, field}（含曲線模板的月序偏移）會進 lseg_rics.txt，也會成為導入時認得的表頭。"""
    from crudelab.imports import make_resolver
    from crudelab.master import sync_to_db
    text = lseg_rics_text(cfg)
    assert "DUBAI_SWAP_M1            DCBc2            SETTLE" in text            # 迪拜掉期 M1 = DCBc2（offset 1）
    assert "DUBAI_SWAP_M12           DCBc13" in text
    assert "ESPO_FOB                 LNZI-CORU-ESPO   TRDPRC_1" in text
    sync_to_db(session, cfg)
    resolve = make_resolver(session)
    assert resolve("LNZI-CORU-ESPO") == "ESPO_FOB" and resolve("DCBc2") == "DUBAI_SWAP_M1"
    from crudelab.schema import CurveDef
    with pytest.raises(ValueError):
        CurveDef(code="X", name_zh="x", commodity="X", location="X", kind="swap", unit="USD/bbl", months=[1],
                 lseg={"ric": "NOPLACEHOLDER"})                              # 曲線的 RIC 模板必須有 {n}


def test_chain_expansion_never_hangs_and_library_thread_errors_stay_quiet(fake_lseg, monkeypatch, capsys):
    """路透庫在鏈不存在時，錯誤在它自己的推送線程裡拋出，主線程可能一直等：要限時，也不能刷一屏 traceback。"""
    import threading
    import time as real_time
    script = load_script()
    client = script.Client(KEY)
    monkeypatch.setattr(script, "CHAIN_TIMEOUT", 0.2)

    class Hanging:
        def __init__(self, name):
            def boom():
                raise RuntimeError("Error code NotFound | The record could not be found")
            t = threading.Thread(target=boom, name="Msg-Proc-ThreadOMMSTREAMING_CHAINS_0.0")
            t.start()
            t.join()
            threading.Event().wait(5)                               # 然後一直不返回（time.sleep 被夾具換掉了）

    monkeypatch.setattr(sys.modules["lseg.data"].discovery, "Chain", Hanging)
    started = real_time.monotonic()
    assert client.chain("0#GX0010551S1630M:") == []
    assert real_time.monotonic() - started < 2
    assert "Traceback" not in capsys.readouterr().err


def test_proxy_rics_are_labelled_in_rics_file_and_series_api(cfg, admin):
    """用替代數據的序列：lseg_rics.txt 行尾寫明（腳本讀的時候當註釋），序列接口帶出說明給後台顯示。"""
    script = load_script()
    text = lseg_rics_text(cfg)
    line = next(x for x in text.splitlines() if x.startswith("OMAN_M1 "))
    assert "# 替代：" in line and script.strip_comment(line).split() == ["OMAN_M1", "OMANCALMc1", "TRDPRC_1"]
    rows = {r["code"]: r for r in admin.get("/api/series").json()}       # 全部序列的字典只在後台（前台只列庫存類）
    assert rows["OMAN_M1"]["ric"] == "OMANCALMc1" and rows["OMAN_M1"]["proxy"].startswith("阿曼掉期評估價")
    assert rows["BRENT_M1"]["ric"] == "LCOc1" and rows["BRENT_M1"]["proxy"] is None
    assert rows["JAPAN_NAPHTHA"]["ric"] == "NAF-1H-TYO" and rows["JAPAN_NAPHTHA"]["proxy"] is None


def test_export_writes_contract_sidecar_and_retries_transient_errors(fake_lseg, tmp_path, capsys):
    script = load_script()
    rics = tmp_path / "rics.txt"
    rics.write_text("BRENT_M1 LCOc1\nWTI_M1 FLAKYc1\nUSDCNY CNY=\n", encoding="utf-8")
    out = tmp_path / "reuters_x.csv"
    assert script.main(["export", "--days", "10", "--out", str(out), "--rics", str(rics)]) == 0
    assert fake_lseg.count(("history", "FLAKYc1")) == 2                  # 超時重試了一次
    assert out.read_text(encoding="utf-8").splitlines()[0] == "日期,BRENT_M1,WTI_M1,USDCNY"
    side = tmp_path / "reuters_x_contracts.csv"
    rows = side.read_text(encoding="utf-8").splitlines()
    assert rows[0] == "日期,序列代碼,RIC,到期日,合約月" and len(rows) == 6          # 只有帶合約字段的序列
    assert rows[1].endswith(",BRENT_M1,LCOc1,2026-11-14,JAN7") and rows[-1].endswith(",2026-12-31,FEB7")
    assert "crudelab verify-rolls" in capsys.readouterr().out

    # 合約對照文件可以直接交給平台核對
    from crudelab import rollcheck
    data = rollcheck.read_contracts(side)
    assert rollcheck.actual_rolls(data["BRENT_M1"]) == [date(2026, 11, 13)]

    # 沒權限不重試
    rics.write_text("FU_M1 PLATTS00\n", encoding="utf-8")
    assert script.main(["export", "--out", str(tmp_path / "o.csv"), "--rics", str(rics)]) == 1
    assert fake_lseg.count(("history", "PLATTS00")) == 1


def test_find_stops_trying_chains_when_none_expand(fake_lseg, tmp_path, capsys, monkeypatch):
    script = load_script()
    monkeypatch.setattr(script, "CHAIN_TIMEOUT", 0.1)
    cands = tmp_path / "c.txt"
    cands.write_text("A | | 0#X1: 0#X2: 0#X3: 0#X4: 0#X5:\n", encoding="utf-8")
    out = tmp_path / "f.txt"
    assert script.main(["find", "--candidates", str(cands), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "這次不再試鏈" in printed
    errors = [line.split("\t")[8] for line in out.read_text(encoding="utf-8").splitlines()[1:]]
    assert errors.count("沒試：這台機器上鏈都展不開") == 2 and len(errors) == 5


def test_find_candidates_can_name_the_field(fake_lseg, tmp_path):
    """國債 RIC 同時有價格和收益率：候選寫 RIC@字段 取指定的那個；沒有那個字段時說清楚有哪些。"""
    script = load_script()
    cands = tmp_path / "c.txt"
    cands.write_text("MACRO_UST10Y | | LCOc1@TRDPRC_1 LCOc1@MID_YLD_1\n", encoding="utf-8")
    out = tmp_path / "f.txt"
    assert script.main(["find", "--candidates", str(cands), "--out", str(out)]) == 0
    rows = [line.split("\t") for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows[0][6] == f"近 {script.FIND_DAYS} 天點數"
    assert rows[1][1:4] == ["LCOc1", "ok", "TRDPRC_1"] and rows[1][5] == "89"      # 不是預設的 SETTLE
    assert rows[2][2] == "none" and rows[2][8].startswith("沒有字段 MID_YLD_1（有：TRDPRC_1、SETTLE")


def test_search_lists_rics_and_titles_without_fetching(fake_lseg, tmp_path, capsys):
    """search 只列出搜索結果，不取數；結果文件只有搜索詞、RIC、標題。"""
    script = load_script()
    out = tmp_path / "search.txt"
    assert script.main(["search", "Oman crude oil futures", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "OQDc1" in printed and "DME Oman Crude Oil Futures" in printed
    assert not [c for c in fake_lseg if c[0] == "history"]                         # 沒有取數
    rows = [line.split("\t") for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows[0] == ["搜索詞", "RIC", "標題"]
    assert rows[1] == ["Oman crude oil futures", "OQDc1", "DME Oman Crude Oil Futures"]
    assert script.main(["search", "nothing", "--out", str(out)]) == 1               # 沒有結果：退出碼 1


def test_weekly_statistics_are_fetched_weekly_after_70406(fake_lseg):
    """周度統計（隆眾開工率）按日度取報 70406：改按周取到就回傳；其他錯誤照常報。"""
    script = load_script()
    client = script.Client("k" * 40)
    frame = script.fetch(client, "WEEKLYSTAT", date(2026, 9, 1), date(2026, 11, 20))
    assert len(frame) == 5 and fake_lseg.count(("history", "WEEKLYSTAT")) == 2


def test_monthly_contracts_are_stitched_month_by_month(monkeypatch):
    """沒有連續合約代碼的品種：RIC 裡的 {MY} 按月份拼成合約代碼，每個月取當月合約在那個月裡的數。
    過期的合約代碼後面多一個 ^ 和年代數字；連續兩個月取不到就不再往回試。"""
    script = load_script()
    asked = []

    def fetch(client, ric, start, end):
        asked.append((ric, start, end))
        if ric not in ("BAWAMZ6", "BAWAMX6^2", "BAWAMV6^2"):            # 更早的路透已經不保留
            raise script.Fail(f"{ric}：RIC 或請求無效")
        days = pd.bdate_range(start, end)
        return pd.DataFrame({"TRDPRC_1": [float(day.month * 100 + day.day) for day in days]}, index=days)

    monkeypatch.setattr(script, "fetch", fetch)
    monkeypatch.setattr(script.time, "sleep", lambda seconds: None)
    values, used = script.fetch_monthly(None, "BAWAM{MY}", date(2026, 1, 1), date(2026, 12, 4), None)
    assert used == ["BAWAMZ6", "BAWAMX6^2", "BAWAMV6^2"]
    assert min(values) == date(2026, 10, 1) and max(values) == date(2026, 12, 4)
    assert values[date(2026, 11, 27)] == 1127.0 and values[date(2026, 12, 4)] == 1204.0
    rics = [ric for ric, _, _ in asked]
    assert rics[:2] == ["BAWAMZ6", "BAWAMX6^2"]                         # 當月的先試沒過期的寫法，過去的先試過期的
    assert "BAWAMU6^2" in rics and "BAWAMQ6^2" in rics and "BAWAMN6^2" not in rics    # 9、8 月都沒有：停
    assert all(start.month == end.month for _, start, end in asked)     # 每次只要那一個月
    assert script.monthly_candidates("X{MY}", 2027, 1, date(2026, 12, 4)) == ["XF7", "XF7^2"]


def test_fields_lists_every_column_of_a_ric(fake_lseg, tmp_path, capsys):
    """同一個代碼下常常不止一個數（官價頁面上有升貼水、基準價、折算價）：列出全部字段和最近的值，不寫歷史。"""
    script = load_script()
    out = tmp_path / "fields.txt"
    assert script.main(["fields", "LCOc1", "NODATA", "BADc1", "--out", str(out)]) == 0
    rows = [line.split("\t") for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows[0][:5] == ["RIC", "字段", "有值的天數", "最後日期", "最後值"]
    brent = {r[1]: r for r in rows if r[0] == "LCOc1"}
    assert set(brent) == {"TRDPRC_1", "SETTLE", "EXPIR_DATE", "CRT_MNTH"}
    assert brent["SETTLE"][2:5] == ["5", "2026-11-17", "84.0"] and brent["SETTLE"][5] == "82.0 / 83.0"
    assert [r for r in rows if r[0] == "NODATA"][0][5] == "這段時間沒有數據"
    assert KEY not in out.read_text(encoding="utf-8") and KEY not in capsys.readouterr().out      # 錯誤裡不帶 key


def test_news_keeps_english_headlines_once_and_picks_the_main_story(fake_lseg, tmp_path, capsys):
    """路透同一篇稿有七八種語言的譯稿、撤稿通知，接口翻頁時還會重複給（2026-12-09 真實導出裡 9 月那批快訊重複了 7 遍）：
    預設只留英文、去重；--stories 每個發佈日只取一篇主稿（有 UPDATE 的取最新一版），快訊沒有正文不取。"""
    data = sys.modules["lseg.data"]
    asked = []

    def get_headlines(query, count, start):
        asked.append(query)
        if query.startswith("NOPE"):
            raise RuntimeError(f"(NEWS.UserNotPermission.70112, no permission) key {KEY}")
        rows = [("2026-11-13 15:33:58", "敬告客戶-以下稿子現予以撤銷-國際能源署：緊急儲備石油釋放", "urn:zh"),
                ("2026-11-13 14:08:46", "Die Entnahmen aus den IEA-Notvorräten werden im Februar anziehen", "urn:de"),
                ("2026-11-13 14:08:11", "Oil releases from IEA emergency stocks to pick up, agency says", "urn:e2"),
                ("2026-11-13 11:31:08", "UPDATE 4-World oil market is returning to surplus, IEA says", "urn:u4"),
                ("2026-11-13 09:00:00", "IEA SEES OIL MARKET IN 1.7 MILLION BPD SUPPLY SURPLUS IN Q4 2026", "urn:al"),
                ("2026-11-13 09:00:00", "World oil market is returning to surplus, IEA says", "urn:e1"),
                ("2026-10-14 08:00:00", "Diesel shortages could persist well into 2027, IEA says", "urn:oc"),
                ("2026-10-14 08:00:00", "Diesel shortages could persist well into 2027, IEA says", "urn:oc")]
        return pd.DataFrame({"headline": [r[1] for r in rows], "storyId": [r[2] for r in rows],
                             "sourceCode": ["NS:RTRS"] * len(rows)},
                            index=pd.Index(pd.to_datetime([r[0] for r in rows]), name="versionCreated"))

    data.news = types.SimpleNamespace(get_headlines=get_headlines, Format=types.SimpleNamespace(TEXT="text"),
                                      get_story=lambda story_id, format: f"body of {story_id}\nline 2")
    script = load_script()
    out = tmp_path / "news.txt"
    assert script.main(["news", "IEA/M", "NOPE", "--stories", "2", "--out", str(out)]) == 0
    assert asked[0] == "IEA/M AND Language:LEN"                         # 先讓路透只給英文的
    text = out.read_text(encoding="utf-8")
    rows = [line.split("\t") for line in text.splitlines() if line.startswith("IEA/M\t")]
    assert [r[4] for r in rows] == ["urn:e2", "urn:u4", "urn:al", "urn:e1", "urn:oc"]     # 譯稿、撤稿、重複的都不要
    assert rows[2][3].startswith("IEA SEES OIL MARKET") and rows[0][2] == "NS:RTRS"
    assert text.count("body of ") == 2 and "body of urn:u4\nline 2" in text and "body of urn:oc" in text
    assert "70112" in [line for line in text.splitlines() if line.startswith("NOPE\t")][0]
    assert KEY not in text and KEY not in capsys.readouterr().out
    assert script.main(["news", "IEA/M", "--all-languages", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8").count("IEA/M\t") == 8 and asked[-1] == "IEA/M"


class _Reply:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_watch_news_pushes_new_flashes_and_stories_to_dingtalk(fake_lseg, tmp_path, monkeypatch, capsys):
    """路透那台機器定時跑 watch-news：第一次只記下現有的稿號；之後沒發過的快訊合成一條，正文每篇一條帶全文；
    發成功才記下，發失敗下次重發。記錄裡只有稿號。加簽和平台算出來的一樣。"""
    from crudelab import notifications
    script = load_script()
    for name in ("WATCH_DIR", "WATCH_STATE", "WATCH_LOG"):
        monkeypatch.setattr(script, name, tmp_path / getattr(script, name).name if name != "WATCH_DIR" else tmp_path)
    secret = "SEC" + "fedcba9876543210" * 4                       # 假密鑰  # secret-scan: ok
    hook = "https://oapi.dingtalk.com/robot/send?access_token=fake"
    assert script.ding_url(hook, secret, 1796900000123) == notifications.dingtalk_signed(hook, secret, 1796900000123)
    assert script.ding_url(hook, "", 1) == hook

    rows = [("2026-11-13 09:00:00", "IEA SEES OIL MARKET IN 1.7 MILLION BPD SURPLUS IN Q4 2026", "urn:f1")]
    stories = {}
    data = sys.modules["lseg.data"]
    asked = []

    def get_headlines(query, count, start):
        asked.append(query)
        return pd.DataFrame({"headline": [r[1] for r in rows], "storyId": [r[2] for r in rows],
                             "sourceCode": ["NS:RTRS"] * len(rows)},
                            index=pd.Index(pd.to_datetime([r[0] for r in rows]), name="versionCreated"))

    data.news = types.SimpleNamespace(get_headlines=get_headlines, Format=types.SimpleNamespace(TEXT="text"),
                                      get_story=lambda story_id, format: stories[story_id])
    sent, refuse = [], []

    def urlopen(request, timeout=None):
        if refuse:
            return _Reply({"errcode": 310000, "errmsg": "keywords not in content"})
        sent.append((request.full_url, json.loads(request.data.decode())["text"]["content"]))
        return _Reply({"errcode": 0})
    monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("NOTIFY_DINGTALK_WEBHOOK", hook)
    monkeypatch.setenv("NOTIFY_DINGTALK_SECRET", secret)

    monkeypatch.setattr(script, "release_reminder", lambda today, reminded: None)   # 提醒另有測試，這裡不按真實日期發
    monkeypatch.setattr(script, "in_watch_window", lambda now=None: False)
    held, rows[:] = list(rows), []
    assert script.main(["watch-news"]) == 0 and sent == []                # 第一次：只記錄（不管時段）
    assert "第一次運行" in capsys.readouterr().out and len(asked) == 2    # 平常日子一條都沒有：英文篩選沒結果再查一次
    assert json.loads((tmp_path / "lseg_news_seen.json").read_text(encoding="utf-8"))["seen"] == []
    assert script.main(["watch-news"]) == 0 and len(asked) == 2           # 記錄是空的也算跑過：不在時段就不再查
    asked.clear()
    (tmp_path / "lseg_news_seen.json").unlink()
    rows[:] = held
    assert script.main(["watch-news"]) == 0 and sent == []
    assert asked == ["IEA/M AND Language:LEN"] and "第一次運行" in capsys.readouterr().out

    rows[:0] = [("2026-12-11 11:31:08", "UPDATE 4-World oil market is returning to surplus, IEA says", "urn:s4"),
                ("2026-12-11 09:00:00", "IEA SAYS 2026 WORLD OIL DEMAND TO DROP BY 2.7 MILLION BPD", "urn:f3"),
                ("2026-12-11 09:00:00", "IEA SEES 2027 SUPPLY 3.8 MILLION BPD ABOVE DEMAND", "urn:f2"),
                ("2026-12-11 09:00:00", "Die IEA sieht einen Überschuss", "urn:de")]
    stories["urn:s4"] = "By Alex Lawler\nLONDON, Dec 11 - World oil demand is forecast to fall by 2.7 million bpd."
    assert script.main(["watch-news"]) == 0 and sent == [] and len(asked) == 1     # 不在時段：不連、不查
    monkeypatch.setattr(script, "in_watch_window", lambda now=None: True)
    assert script.main(["watch-news"]) == 0
    assert [url.split("&timestamp=")[0] for url, _ in sent] == [hook, hook] and "&sign=" in sent[0][0]
    flash, story = sent[0][1], sent[1][1]
    assert flash.splitlines() == ["【crudelab】IEA 月報：路透快訊 2 條",
                                  "12-11 17:00  IEA SEES 2027 SUPPLY 3.8 MILLION BPD ABOVE DEMAND",
                                  "12-11 17:00  IEA SAYS 2026 WORLD OIL DEMAND TO DROP BY 2.7 MILLION BPD"]
    assert story.startswith("【crudelab】IEA 月報：路透正文（12-11 19:31）\nUPDATE 4-World oil")
    assert "fall by 2.7 million bpd" in story and "Überschuss" not in flash + story
    state = (tmp_path / "lseg_news_seen.json").read_text(encoding="utf-8")
    assert "urn:s4" in state and "IEA SEES" not in state                   # 只記稿號

    sent.clear()
    assert script.main(["watch-news"]) == 0 and sent == []                # 發過的不再發

    rows.insert(0, ("2026-12-11 09:00:00", "World oil market is returning to surplus, IEA says", "urn:f2"))
    stories["urn:f2"] = "Body of the first story."                    # 和一條已發的快訊同一個稿號，晚一輪才到
    assert script.main(["watch-news"]) == 0 and len(sent) == 1 and "Body of the first story." in sent[0][1]
    sent.clear()

    rows.insert(0, ("2026-12-11 14:08:11", "Oil releases from IEA emergency stocks to pick up, agency says", "urn:s5"))
    stories["urn:s5"] = "x" * 30000
    refuse.append(True)
    assert script.main(["watch-news"]) == 1                                # 釘釘拒收：記失敗，不記稿號
    log = (tmp_path / "lseg_news_watch.log").read_text(encoding="utf-8")
    assert "安全設置沒通過" in log and secret not in log and "fake" not in log
    refuse.clear()
    assert script.main(["watch-news"]) == 0 and len(sent) == 1            # 下次重發
    assert len(sent[0][1].encode()) <= script.DING_MAX_BYTES and sent[0][1].endswith("全文在 Workspace 裡看）")

    assert script.main(["watch-news", "--test"]) == 0 and "測試通知" in sent[-1][1]
    monkeypatch.delenv("NOTIFY_DINGTALK_WEBHOOK")
    assert script.main(["watch-news", "--test"]) == 1 and "NOTIFY_DINGTALK_WEBHOOK" in capsys.readouterr().out
    monkeypatch.delenv("LSEG_APP_KEY")
    with pytest.raises(script.Fail, match="LSEG_APP_KEY"):
        script.app_key(interactive=False)                                  # 定時運行時不能停下來等輸入


def test_install_watch_builds_a_windows_scheduled_task(monkeypatch, capsys):
    script = load_script()
    calls = []
    monkeypatch.setattr(script, "os", types.SimpleNamespace(name="nt", environ=os.environ))
    done = types.SimpleNamespace(returncode=0, stdout="成功", stderr="")
    monkeypatch.setattr(script.subprocess, "run", lambda args, **kw: calls.append(args) or done)
    assert script.main(["install-watch"]) == 0
    args = calls[0]
    assert args[:5] == ["schtasks", "/Create", "/TN", "crudelab-lseg-news", "/SC"]
    assert args[5:15] == ["WEEKLY", "/D", "MON,TUE,WED,THU,FRI", "/ST", "15:30", "/RI", "10", "/DU", "08:00", "/TR"]
    assert args[15].endswith('lseg_export.py" watch-news') and args[15].startswith('"') and args[16] == "/F"
    assert script.main(["uninstall-watch"]) == 0
    assert calls[1] == ["schtasks", "/Delete", "/TN", "crudelab-lseg-news", "/F"]


def test_watch_runs_on_iea_release_days_and_reminds_before_the_list_runs_out():
    """只在 IEA 官網公佈的發佈日（巴黎時間 10:00 = 北京 16:00 或 17:00）的北京時間 15:30–23:30 查。
    清單用完了退回「每月 7–21 日的工作日」；用完前 45 天提醒一次去官網抄明年的。"""
    from datetime import UTC, datetime
    script = load_script()
    at = lambda *a: datetime(*a, tzinfo=UTC)                                   # noqa: E731
    assert script.in_watch_window(at(2026, 12, 11, 9, 0))                      # 12-11 17:00 北京：發佈日
    assert script.in_watch_window(at(2026, 12, 11, 7, 30)) and not script.in_watch_window(at(2026, 12, 11, 7, 29))
    assert script.in_watch_window(at(2026, 12, 11, 15, 30)) and not script.in_watch_window(at(2026, 12, 11, 15, 31))
    assert not script.in_watch_window(at(2026, 12, 14, 9, 0))                  # 不是發佈日的工作日
    assert script.in_watch_window(at(2027, 1, 20, 9, 0))                       # 1 月那期在 20 號
    assert not script.in_watch_window(at(2027, 1, 13, 9, 0))
    assert script.in_watch_window(at(2028, 1, 14, 9, 0))                       # 清單用完：每月 7–21 日的工作日
    assert not script.in_watch_window(at(2028, 1, 4, 9, 0)) and not script.in_watch_window(at(2028, 1, 15, 9, 0))
    assert all(d.weekday() < 5 for d in script.IEA_RELEASES)                   # 定時任務只在工作日跑

    assert script.release_reminder(date(2027, 10, 30), None) is None
    note = script.release_reminder(date(2027, 11, 1), None)
    assert note and "2027-12-15" in note and "Release schedule" in note
    assert script.release_reminder(date(2027, 11, 1), "2027-12-15") is None    # 同一份清單只提醒一次


def test_watch_news_first_run_that_fails_stays_a_first_run(fake_lseg, tmp_path, monkeypatch):
    """第一次運行時新聞沒查到（接口出錯）：原來照樣寫下空的 seen，下次就不算第一次，把這幾天的舊新聞全當新的發到群裡。
    現在第一次要查成功才算數；一篇正文取不到也不擋住後面幾篇。"""
    script = load_script()
    for name in ("WATCH_DIR", "WATCH_STATE", "WATCH_LOG"):
        monkeypatch.setattr(script, name, tmp_path / getattr(script, name).name if name != "WATCH_DIR" else tmp_path)
    monkeypatch.setattr(script, "release_reminder", lambda today, reminded: None)
    monkeypatch.setattr(script, "in_watch_window", lambda now=None: True)
    monkeypatch.setattr(script, "PAUSE_SECONDS", 0)
    monkeypatch.setenv("NOTIFY_DINGTALK_WEBHOOK", "https://oapi.dingtalk.com/robot/send?access_token=fake")
    data = sys.modules["lseg.data"]
    rows = [("2026-12-11 12:00:00", "Second story, IEA says", "urn:s2"),
            ("2026-12-11 11:00:00", "First story, IEA says", "urn:s1")]
    broken = [True]

    def get_headlines(query, count, start):
        if broken[0]:
            raise RuntimeError("backend down")
        return pd.DataFrame({"headline": [r[1] for r in rows], "storyId": [r[2] for r in rows],
                             "sourceCode": ["NS:RTRS"] * len(rows)},
                            index=pd.Index(pd.to_datetime([r[0] for r in rows]), name="versionCreated"))

    def get_story(story_id, format):
        if story_id == "urn:s1":
            raise RuntimeError("no permission")
        return "Body two."
    data.news = types.SimpleNamespace(get_headlines=get_headlines, Format=types.SimpleNamespace(TEXT="text"),
                                      get_story=get_story)
    sent = []

    def urlopen(request, timeout=None):
        sent.append(json.loads(request.data.decode())["text"]["content"])
        return _Reply({"errcode": 0})
    monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)

    assert script.main(["watch-news"]) == 1 and sent == []
    assert "seen" not in json.loads((tmp_path / "lseg_news_seen.json").read_text(encoding="utf-8"))
    broken[0] = False
    assert script.main(["watch-news"]) == 0 and sent == []               # 這才是第一次：只記錄，不發
    rows.insert(0, ("2026-12-11 13:00:00", "Third story, IEA says", "urn:s3"))
    rows.insert(0, ("2026-12-11 12:30:00", "Another first story, IEA says", "urn:s1"))
    assert script.main(["watch-news"]) == 1                              # s1 的正文取不到：算失敗，但 s3 照發
    assert len(sent) == 1 and "Third story" in sent[0]


def test_watch_news_sends_a_story_repeated_within_one_batch_once(fake_lseg, tmp_path, monkeypatch):
    """路透同一批裡給了兩條同稿號、同標題、時間差一秒的記錄：原來兩條都當新的，同一篇正文發兩次。"""
    script = load_script()
    for name in ("WATCH_DIR", "WATCH_STATE", "WATCH_LOG"):
        monkeypatch.setattr(script, name, tmp_path / getattr(script, name).name if name != "WATCH_DIR" else tmp_path)
    monkeypatch.setattr(script, "release_reminder", lambda today, reminded: None)
    monkeypatch.setattr(script, "in_watch_window", lambda now=None: True)
    monkeypatch.setattr(script, "PAUSE_SECONDS", 0)
    monkeypatch.setenv("NOTIFY_DINGTALK_WEBHOOK", "https://oapi.dingtalk.com/robot/send?access_token=fake")
    (tmp_path / "lseg_news_seen.json").write_text(json.dumps({"seen": []}), encoding="utf-8")      # 不是第一次運行
    rows = [("2026-12-11 12:00:01", "World oil market is returning to surplus, IEA says", "urn:s1"),
            ("2026-12-11 12:00:00", "World oil market is returning to surplus, IEA says", "urn:s1")]
    data = sys.modules["lseg.data"]
    data.news = types.SimpleNamespace(
        get_headlines=lambda query, count, start: pd.DataFrame(
            {"headline": [r[1] for r in rows], "storyId": [r[2] for r in rows], "sourceCode": ["NS:RTRS"] * 2},
            index=pd.Index(pd.to_datetime([r[0] for r in rows]), name="versionCreated")),
        Format=types.SimpleNamespace(TEXT="text"), get_story=lambda story_id, format: "Body.")
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        return _Reply({"errcode": 0})
    monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)
    assert script.main(["watch-news"]) == 0 and len(sent) == 1
