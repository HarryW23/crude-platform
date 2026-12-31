"""在裝了 LSEG Workspace（路透 / Eikon）的電腦上運行：檢測能不能取數，並把行情導出成 crudelab 能直接導入的 CSV。

只需要這一個文件和同目錄的 lseg_rics.txt（find 還要 lseg_candidates.txt），不需要裝 crudelab。前提：
  1. 這台電腦上的 Workspace（或 Eikon）已經打開並登錄
  2. 裝了 Python 3.9+，並安裝 LSEG 的 Python 庫（三選一，有哪個用哪個）：
         pip install lseg-data            （新版，推薦）
         pip install refinitiv-data       （舊名）
         pip install eikon                （最舊的 Eikon Data API）
  3. 一個 App Key：在 Workspace 裡搜索「APPKEY」打開 App Key Generator，建一個（類型選 EDP API 或 Eikon Data API）

用法：
    python lseg_export.py probe                 檢測：Workspace 有沒有在運行、裝了哪個庫、能不能取到 LCOc1 最近幾天
    python lseg_export.py export                導出 lseg_rics.txt 裡的全部序列（預設最近 1100 天），寫成 CSV
    python lseg_export.py export --days 10      只導最近 10 天（每天更新用）
    python lseg_export.py find                  給還不知道 RIC 的序列找 RIC：按 lseg_candidates.txt 搜索並試取，
                                                結果寫進 lseg_find_日期.txt，發給負責平台的人寫進配置
    python lseg_export.py search "搜索詞"       只列出搜索到的 RIC 和標題（不取數），寫進 lseg_search_日期.txt；
                                                find 找不到時用它看路透上這一類到底有哪些
    python lseg_export.py watch-news --test     發一條測試消息到釘釘群，確認這台機器能發
    python lseg_export.py watch-news            看路透新聞（預設 IEA 月報，主題代碼 IEA/M）有沒有新的快訊和正文，
                                                有就發到釘釘群
    python lseg_export.py install-watch         讓 Windows 在 IEA 月報發佈日自動跑 watch-news（任務計劃程序）；
                                                uninstall-watch 刪掉

App Key 的給法（不要寫進任何文件）：運行時會提示輸入（不顯示）；要定時運行時，設環境變量 LSEG_APP_KEY。
腳本不會打印、不會保存 App Key；錯誤訊息裡如果出現了它，會被換成 ***。
watch-news 發釘釘用的機器人地址和加簽密鑰同樣放在環境變量裡：NOTIFY_DINGTALK_WEBHOOK、
NOTIFY_DINGTALK_SECRET（沒開加簽就不用）。
Windows 上設用戶環境變量：開始菜單搜「編輯帳戶的環境變量」→ 新建。不要用 setx 命令（會留在命令歷史裡）。

導出的 CSV：第一列是日期，之後每列一條序列，表頭就是 crudelab 的序列代碼，所以導入時會自動識別。
把文件放進 crudelab 的 data/inbox/（十分鐘內自動導入），或在後台「數據導入」頁上傳，數據源選「路透（Excel 整理）」。

請求量很小（每條序列一次請求，之間停 0.3 秒），不會對公司的帳號造成壓力。
"""
from __future__ import annotations

import argparse
import base64
import csv
import getpass
import hashlib
import hmac
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREFERRED_FIELDS = ("SETTLE", "TRDPRC_1", "CLOSE", "MID_PRICE", "BID")   # 期貨優先用結算價
PAUSE_SECONDS = 0.3
PROBE_RIC = "LCOc1"
DEFAULT_PORTS = (9060, 9000)                  # Workspace 的數據通道（9000 是沿用 Eikon 的老端口）
PORT_FILES = ("Refinitiv/Data API Proxy", "LSEG/Data API Proxy", "Thomson Reuters/Eikon API Proxy")
RESTART_HINT = ("Workspace 的數據通道沒有開。把 Workspace 從右下角托盤完全退出（不是只關窗口），"
                "等進程都結束後重新打開並登錄，等首頁加載完再試。\n"
                "  檢查方法（PowerShell）：netstat -ano | findstr LISTENING | findstr \":90\"\n"
                "  應該看到 127.0.0.1:9000 或 :9060\n"
                "  重開後還是沒有：這個帳號或這台機器可能沒開 API 權限，請找 IT / LSEG 確認")
FIND_TRIES = 12                               # find：每條序列最多試這麼多個 RIC（--tries 可改）
CHAIN_TAKE = 3                                # find：鏈（0#…）展開後試前幾個成員
CHAIN_SEARCH_MAX = 2                          # find：搜索結果裡的鏈最多展開幾個（候選裡寫的鏈都展開）
CHAIN_TIMEOUT = 20.0                          # 展開一個鏈最多等幾秒：庫在鏈不存在時可能卡住不返回
CHAIN_GIVE_UP = 3                             # 連續這麼多個鏈都展不開（例如帳號沒有推送權限），這次就不再試鏈
RETRY_WAIT = 3.0                              # 臨時錯誤（網絡、超時）等幾秒重試一次；沒權限、RIC 不存在不重試
# 期貨連續合約每天對應哪個合約：路透的歷史數據裡本來就有這兩個字段，導出時順便存下來，
# 平台用它核對換月規則（crudelab verify-rolls），不多發請求
CONTRACT_FIELDS = ("EXPIR_DATE", "CRT_MNTH")
# 路透歷史數據接口的錯誤代碼在括號裡，例如 (TS.Interday.UserNotPermission.92000, …)：要看它才分得清原因
ERROR_CODE = re.compile(r"\b(TS\.\w+\.\w+(?:\.\d+)?)")
ERROR_KINDS = (("NotPermission", "沒權限（帳號沒訂閱這個數據，常見於 Platts / Argus）"),
               ("Permission", "沒權限（帳號沒訂閱這個數據，常見於 Platts / Argus）"),
               ("InvalidRIC", "RIC 不存在"), ("NotFound", "RIC 不存在"), ("UserRequestError", "RIC 或請求無效"))
FIND_DAYS = 120                               # find 試取多長時間：月度數據（例如產量調查）30 天內可能只有一個點

# LSEG 的庫在新版 pandas 下會刷 FutureWarning，跟取到的數據無關，不顯示
warnings.filterwarnings("ignore", category=FutureWarning, module=r"(lseg|refinitiv)(\.|$)")


class Fail(Exception):
    """給人看的錯誤訊息（已脫敏）。"""


# ------------------------------ 讀 RIC 清單 ------------------------------

def strip_comment(line: str) -> str:
    """# 開頭、或空格後的 # 是註釋；RIC 裡的 #（例如鏈 0#LCO:）不算。"""
    return re.split(r"(?:^|\s)#", line, maxsplit=1)[0].strip()


def read_rics(path: Path) -> list[tuple[str, str, str | None]]:
    """每行：序列代碼  RIC  [字段]。# 開頭是註釋。"""
    if not path.exists():
        raise Fail(f"找不到 {path.name}：它應該和這個腳本放在同一個文件夾")
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = strip_comment(line)
        if not line:
            continue
        parts = line.split()
        if len(parts) not in (2, 3):
            raise Fail(f"{path.name} 第 {n} 行格式不對（應為：序列代碼 RIC [字段]）：{line}")
        out.append((parts[0], parts[1], parts[2] if len(parts) == 3 else None))
    return out


# ------------------------------ 連接 ------------------------------

def _redact(text: object, key: str | None) -> str:
    out = str(text)
    return out.replace(key, "***") if key else out


def app_key(interactive: bool = True) -> str:
    key = os.environ.get("LSEG_APP_KEY", "").strip()
    if not key and not interactive:
        raise Fail("沒有設環境變量 LSEG_APP_KEY：定時運行時沒人輸入 App Key（設法見文件開頭的說明）")
    if not key:
        key = getpass.getpass("App Key（輸入不顯示）：").strip()
    if not key:
        raise Fail("沒有 App Key：在 Workspace 裡搜索 APPKEY 生成一個")
    return key


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def recorded_ports() -> list[tuple[Path, int]]:
    """Workspace 啟動數據通道時把端口寫進 .portInUse。文件可能是很久以前留下的，所以只當線索，以實際在聽為準。"""
    base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    out = []
    for folder in PORT_FILES:
        path = base / folder / ".portInUse"
        try:
            out.append((path, int(path.read_text(encoding="utf-8").strip())))
        except (OSError, ValueError):
            continue
    return out


def proxy_port() -> int | None:
    """正在聽的數據通道端口；沒有就是 None。"""
    candidates = [port for _, port in recorded_ports()] + list(DEFAULT_PORTS)
    for port in dict.fromkeys(candidates):
        if port_open(port):
            return port
    return None


def require_proxy() -> int:
    port = proxy_port()
    if port is None:
        raise Fail(RESTART_HINT)
    return port


_default_excepthook = threading.excepthook


def _quiet_library_threads(args) -> None:
    """LSEG 庫的推送線程（Msg-Proc-Thread…）裡的錯誤已經由我們自己處理（例如鏈不存在），不打印 traceback。"""
    name = getattr(args.thread, "name", "") or ""
    if name.startswith(("Msg-Proc-Thread", "crudelab-chain-")):
        return
    _default_excepthook(args)


threading.excepthook = _quiet_library_threads


class Client:
    """把三種庫的取歷史數據接口統一成 history(ric, field, start, end) -> {date: value}。"""

    def __init__(self, key: str):
        self.key, self.kind, self.lib = key, None, None
        for name in ("lseg.data", "refinitiv.data"):
            try:
                module = __import__(name, fromlist=["open_session"])
            except ImportError:
                continue
            try:
                session = module.open_session(app_key=key)
            except Exception as exc:
                raise Fail(f"{name} 打開會話失敗：{_redact(exc, key)}") from None
            # 庫在連不上時不拋錯，只在日誌裡說一句，返回一個沒打開的會話：這裡要自己檢查
            state = getattr(session, "open_state", None)
            state_name = getattr(state, "name", str(state)).split(".")[-1].lower()
            if state is not None and state_name not in ("opened", "open"):
                try:
                    module.close_session()
                except Exception:
                    pass
                raise Fail(f"會話沒有打開（狀態：{getattr(state, 'name', state)}）。" + RESTART_HINT)
            self.kind, self.lib = name, module
            return
        try:
            import eikon
        except ImportError:
            raise Fail("沒有裝 LSEG 的 Python 庫：運行 pip install lseg-data（或 refinitiv-data / eikon）") from None
        try:
            eikon.set_app_key(key)
        except Exception as exc:
            raise Fail(f"eikon 設置 App Key 失敗：{_redact(exc, key)}") from None
        self.kind, self.lib = "eikon", eikon

    def close(self) -> None:
        if self.kind in ("lseg.data", "refinitiv.data"):
            try:
                self.lib.close_session()
            except Exception:
                pass

    def search(self, query: str, top: int) -> list[tuple[str, str]]:
        """用 LSEG 的搜索找 RIC，回傳 [(RIC, 標題)]。舊版 eikon 庫沒有搜索，回傳空。"""
        discovery = getattr(self.lib, "discovery", None)
        if discovery is None or not hasattr(discovery, "search"):
            return []
        try:
            frame = discovery.search(query=query, top=top, select="RIC,DocumentTitle")
        except Exception as exc:
            raise Fail(f"搜索「{query}」失敗：{_redact(exc, self.key)}") from None
        out = []
        if frame is None or not len(frame) or "RIC" not in frame.columns:
            return out
        for _, row in frame.iterrows():
            ric = str(row.get("RIC") or "").strip()
            if ric and ric.lower() != "nan":
                out.append((ric, str(row.get("DocumentTitle") or "").strip()))
        return out

    def headlines(self, query: str, count: int, start: date) -> list[tuple[str, str, str, str]]:
        """按搜索詞或新聞主題代碼（例如 IEA/M）取新聞標題，回傳 [(時間, 來源, 標題, 稿件編號)]，新的在前。"""
        news = getattr(self.lib, "news", None)
        try:
            if news is not None and hasattr(news, "get_headlines"):
                frame = news.get_headlines(query, count=count, start=f"{start:%Y-%m-%d}T00:00:00")
            elif hasattr(self.lib, "get_news_headlines"):                    # 舊版 eikon 庫
                frame = self.lib.get_news_headlines(query, count=count, date_from=f"{start:%Y-%m-%d}T00:00:00")
            else:
                raise Fail("這個版本的庫沒有取新聞的接口")
        except Fail:
            raise
        except Exception as exc:
            raise Fail(f"取新聞「{query}」失敗：{explain_error(_redact(exc, self.key))}") from None
        out = []
        if frame is None or not len(frame):
            return out
        columns = {str(c).lower(): c for c in frame.columns}

        def cell(row, *names: str) -> str:
            for name in names:
                if name.lower() in columns:
                    value = row[columns[name.lower()]]
                    return "" if value is None or str(value) == "nan" else " ".join(str(value).split())
            return ""

        for when, row in frame.iterrows():
            stamp = cell(row, "versionCreated") or str(when)
            out.append((stamp[:19], cell(row, "sourceCode"), cell(row, "headline", "text"), cell(row, "storyId")))
        return out

    def story(self, story_id: str) -> str:
        """一篇稿子的正文（純文字）。"""
        news = getattr(self.lib, "news", None)
        try:
            if news is not None and hasattr(news, "get_story"):
                text = news.get_story(story_id, format=getattr(getattr(news, "Format", None), "TEXT", "text"))
            elif hasattr(self.lib, "get_news_story"):
                text = self.lib.get_news_story(story_id)
            else:
                raise Fail("這個版本的庫沒有取新聞的接口")
        except Fail:
            raise
        except Exception as exc:
            raise Fail(f"取稿件 {story_id} 失敗：{explain_error(_redact(exc, self.key))}") from None
        return str(text or "")

    def chain(self, ric: str) -> list[str]:
        """展開鏈（0#…）成員 RIC。舊版 eikon 庫、展開失敗或超時都回傳空。
        庫是在後台線程裡用推送方式展開的：鏈不存在時錯誤在那個線程裡拋出（會打印一大段 traceback），
        主線程可能一直等。所以放到單獨的線程裡、限時等待，並且不打印庫線程裡的錯誤。"""
        discovery = getattr(self.lib, "discovery", None)
        maker = getattr(discovery, "Chain", None) if discovery is not None else None
        if maker is None:
            return []
        result: dict[str, list] = {}

        def work() -> None:
            try:
                result["members"] = list(maker(ric).constituents or [])
            except Exception:
                result["members"] = []

        worker = threading.Thread(target=work, name=f"crudelab-chain-{ric}", daemon=True)
        worker.start()
        worker.join(CHAIN_TIMEOUT)
        members = result.get("members", [])
        return [str(m) for m in members if m and not str(m).startswith("0#")]

    def frame(self, ric: str, start: date, end: date, interval: str = "daily"):
        """取一個 RIC 的歷史（預設日度），回傳 pandas DataFrame（索引是日期，列是各字段）。"""
        try:
            if self.kind == "eikon":
                return self.lib.get_timeseries(ric, start_date=start.isoformat(), end_date=end.isoformat(),
                                               interval=interval)
            return self.lib.get_history(universe=ric, interval=interval, start=start.isoformat(),
                                        end=end.isoformat())
        except Exception as exc:
            raise Fail(f"{ric}：{_redact(exc, self.key)}") from None


WRONG_INTERVAL = "70406"       # 周度、月度的統計數據按日度取時，路透回這個錯誤代碼


def fetch(client: Client, ric: str, start: date, end: date):
    """取歷史數據；臨時錯誤重試一次。沒權限、RIC 不存在重試也沒用，直接報。
    周度 / 月度的統計數據（例如隆眾的周度開工率）按日度取會報 70406：改按周、按月再取。"""
    try:
        return client.frame(ric, start, end)
    except Fail as exc:
        if WRONG_INTERVAL in str(exc):
            for interval in ("weekly", "monthly"):
                try:
                    return client.frame(ric, start, end, interval)
                except Fail as again:
                    if WRONG_INTERVAL not in str(again):
                        raise
            raise
        reason = explain_error(str(exc).split("：", 1)[-1])
        if reason.startswith(("沒權限", "RIC")) or "沒有數據" in reason:
            raise
    time.sleep(RETRY_WAIT)
    return client.frame(ric, start, end)


def contract_info(frame) -> dict[date, tuple[str, str]]:
    """每天的（到期日, 合約月），兩個字段都沒有時回傳空。"""
    columns = [str(c[-1] if isinstance(c, tuple) else c) for c in frame.columns]
    present = [f for f in CONTRACT_FIELDS if f in columns]
    if not present:
        return {}
    out = {}
    for ts, row in zip(frame.index, frame.itertuples(index=False)):   # 不用 strict=：公用機可能是 Python 3.9
        values = []
        for f in CONTRACT_FIELDS:
            v = row[columns.index(f)] if f in present else None
            text = "" if v is None or str(v) in ("nan", "NaT", "<NA>", "None") else str(v).strip()
            values.append(text[:10] if f == "EXPIR_DATE" else text)
        if any(values):
            out[ts.date() if hasattr(ts, "date") else ts] = (values[0], values[1])
    return out


def columns_of(frame) -> list[str]:
    return [str(c[-1] if isinstance(c, tuple) else c) for c in frame.columns]


def pick_field(frame, wanted: str | None) -> str | None:
    columns = columns_of(frame)
    if wanted:
        # 指定了字段：有這一列還不夠，要有數。整列都是空的當作沒取到（記進問題清單），不寫一列空的出去
        return wanted if wanted in columns and frame.iloc[:, columns.index(wanted)].notna().any() else None
    for name in PREFERRED_FIELDS:
        if name in columns and frame.iloc[:, columns.index(name)].notna().any():
            return name
    return None


def series_of(frame, field: str) -> dict[date, float]:
    columns = [str(c[-1] if isinstance(c, tuple) else c) for c in frame.columns]
    col = frame.iloc[:, columns.index(field)]
    out = {}
    for ts, value in col.items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number == number:                       # 去掉 NaN
            out[ts.date() if hasattr(ts, "date") else ts] = number
    return out


# 按月份拼代碼的合約：RIC 裡寫 {MY} 的地方換成「月份字母 + 年份末位」（2026 年 12 月 = Z6）。
# 用在沒有連續合約代碼（或沒有權限）、但單月合約取得到的品種：每個月只取當月那個合約在當月的數，接成一條歷史。
# 過期的合約路透不刪，代碼後面多一個 ^ 和年代數字（2026 年 11 月的合約過期後是 …X6^2），留多久因品種而異。
MONTH_MARK = "{MY}"
MONTH_LETTERS = "FGHJKMNQUVXZ"
MONTHS_BACK = 18               # 最多往回試多少個月（每個月一次請求）
MISSES_TO_STOP = 2             # 連續幾個月都取不到就不再往回試：更早的多半已經不保留了


def monthly_candidates(template: str, year: int, month: int, today: date) -> list[str]:
    live = template.replace(MONTH_MARK, f"{MONTH_LETTERS[month - 1]}{year % 10}")
    expired = f"{live}^{year // 10 % 10}"
    return [live, expired] if (year, month) >= (today.year, today.month) else [expired, live]


def fetch_monthly(client: Client, template: str, start: date, end: date, wanted: str | None) -> tuple[dict, list[str]]:
    """（每天的值, 用到的合約代碼）。每個月取當月合約在那個月裡的數。"""
    out: dict[date, float] = {}
    used: list[str] = []
    year, month, misses = end.year, end.month, 0
    for _ in range(MONTHS_BACK):
        first = date(year, month, 1)
        last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1))
        if last < start or misses >= MISSES_TO_STOP:
            break
        got: dict[date, float] = {}
        for ric in monthly_candidates(template, year, month, end):
            try:
                frame = fetch(client, ric, max(first, start), min(last, end))
            except Fail:
                frame = None
            finally:
                time.sleep(PAUSE_SECONDS)
            field = pick_field(frame, wanted) if frame is not None and len(frame) else None
            if field is not None:
                got = {d: v for d, v in series_of(frame, field).items() if first <= d <= last}
                if got:
                    used.append(ric)
                    break
        misses = 0 if got else misses + 1
        out.update(got)
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return out, used


# ------------------------------ 兩個命令 ------------------------------

def probe() -> int:
    print(f"Python {sys.version.split()[0]}")
    port = proxy_port()
    print(f"數據通道：{f'端口 {port} 在聽（Workspace）' if port else '沒有在聽'}")
    for path, recorded in recorded_ports():
        if recorded != port:
            print(f"  （{path} 記著端口 {recorded}，但它現在沒在聽：是之前留下的舊記錄）")
    libs = []
    for name in ("lseg.data", "refinitiv.data", "eikon"):
        try:
            module = __import__(name, fromlist=["__version__"])
            libs.append(f"{name} {getattr(module, '__version__', '')}".strip())
        except ImportError:
            pass
    print(f"Python 庫：{'、'.join(libs) or '都沒有裝（pip install lseg-data）'}")
    if not libs:
        return 1
    if port is None:
        raise Fail(RESTART_HINT)
    client = Client(app_key())
    try:
        print(f"會話：已用 {client.kind} 打開")
        end = date.today()
        frame = client.frame(PROBE_RIC, end - timedelta(days=14), end)
        columns = [str(c[-1] if isinstance(c, tuple) else c) for c in frame.columns]
        print(f"{PROBE_RIC} 最近兩周：{len(frame)} 行，字段：{'、'.join(columns)}")
        field = pick_field(frame, None)
        if field:
            last = sorted(series_of(frame, field).items())[-3:]
            print(f"會用字段 {field}，最後幾天：" + "，".join(f"{d} {v}" for d, v in last))
            print("\n✓ 可以取數。下一步：python lseg_export.py export")
        else:
            print("\n取到了數據，但沒有認識的價格字段。請把上面的輸出發給負責平台的人")
    finally:
        client.close()
    return 0


def fields(rics: list[str], out: Path, days: int) -> int:
    """列出一個 RIC 的歷史數據裡有哪些字段、各自最近的值。用來找「同一個代碼下的另一個數」：
    例如官價的頁面上同時有升貼水、基準價、折算價，導出時預設只取其中一個。不寫歷史數據，只寫每個字段最近幾天的值。"""
    require_proxy()
    client = Client(app_key())
    end, start = date.today(), date.today() - timedelta(days=days)
    rows = [["RIC", "字段", "有值的天數", "最後日期", "最後值", "再往前兩個值"]]
    try:
        for ric in rics:
            try:
                frame = fetch(client, ric, start, end)
            except Fail as exc:
                rows.append([ric, "", "0", "", "", str(exc)])
                continue
            finally:
                time.sleep(PAUSE_SECONDS)
            if frame is None or not len(frame):
                rows.append([ric, "", "0", "", "", "這段時間沒有數據"])
                continue
            for name in dict.fromkeys(columns_of(frame)):
                col = frame.iloc[:, columns_of(frame).index(name)].dropna()
                last = col.index[-1] if len(col) else None
                rows.append([ric, name, str(len(col)), str(last)[:10] if last is not None else "",
                             str(col.iloc[-1]) if len(col) else "", " / ".join(str(v) for v in col.iloc[-3:-1])])
            print(f"{ric}: {len(set(columns_of(frame)))} 個字段")
    finally:
        client.close()
    out.write_text("\n".join("\t".join(r) for r in rows) + "\n", encoding="utf-8")
    print(f"已寫出 {out}：把這個文件交給負責平台的人")
    return 0


ENGLISH = " AND Language:LEN"


def english_only(rows: list[tuple[str, str, str, str]]) -> list[tuple[str, str, str, str]]:
    """只留英文標題，同一條只留一次。路透同一篇稿有七八種語言的譯稿，還有撤稿通知；接口翻頁時同一條也會重複給。
    查詢時已經要求只要英文（Language:LEN）；這裡再按字符篩一遍，查詢條件不起作用時也能擋掉大部分。"""
    seen, out = set(), []
    for row in rows:
        title = row[2]
        plain = title.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("–", "-")
        for mark in "—…€£":                # 英文標題裡也常見的符號：不能因為它們就當成不是英文
            plain = plain.replace(mark, " ")
        if not plain.isascii() or (row[0], title) in seen:
            continue
        seen.add((row[0], title))
        out.append(row)
    return out


def main_stories(rows: list[tuple[str, str, str, str]], n: int) -> list[tuple[str, str, str, str]]:
    """每個發佈日挑一篇正文稿：有「UPDATE n-」的取最新一版（rows 是新的在前），沒有就取當天最新的一篇。
    快訊（全大寫的一句話）沒有正文，不取。"""
    by_day: dict[str, tuple[str, str, str, str]] = {}
    for row in rows:
        if not row[3] or not row[2] or row[2].isupper():
            continue
        day, best = row[0][:10], by_day.get(row[0][:10])
        if best is None or (row[2].startswith("UPDATE") and not best[2].startswith("UPDATE")):
            by_day[day] = row
    return [by_day[d] for d in sorted(by_day, reverse=True)][:n]


def news(queries: list[str], out: Path, days: int, count: int, stories: int, all_languages: bool = False) -> int:
    """列出新聞標題，用來看路透對一份報告（例如 IEA 月報，主題代碼 IEA/M）每期發了些什麼、幾點發的。時間是 UTC。
    預設只要英文、去掉重複。--stories N 另外把最近 N 個發佈日的主稿全文也寫出來。
    輸出是授權內容：只交給負責平台的人，不要放進倉庫。"""
    require_proxy()
    client = Client(app_key())
    start = date.today() - timedelta(days=days)
    lines = ["搜索詞\t時間（UTC）\t來源\t標題\t稿件編號"]
    bodies: list[str] = []
    try:
        for query in queries:
            try:
                if all_languages:
                    rows = client.headlines(query, count, start)
                else:
                    try:
                        rows = client.headlines(query + ENGLISH, count, start)
                    except Fail:
                        rows = []
                    if not rows:                     # 語言條件這個接口不認：不帶條件再取，靠下面按字符篩
                        time.sleep(PAUSE_SECONDS)
                        rows = client.headlines(query, count, start)
                    rows = english_only(rows)
            except Fail as exc:
                lines.append(f"{query}\t\t\t{exc}\t")
                print(f"✗ {exc}")
                continue
            finally:
                time.sleep(PAUSE_SECONDS)
            print(f"{query}: {len(rows)} 條標題" + (f"（{rows[-1][0][:10]} … {rows[0][0][:10]}）" if rows else ""))
            lines += [f"{query}\t{when}\t{source}\t{title}\t{story_id}" for when, source, title, story_id in rows]
            for when, _, title, story_id in main_stories(rows, stories):
                try:
                    bodies.append(f"\n===== {when}  {title}\n{client.story(story_id).strip()}")
                except Fail as exc:
                    bodies.append(f"\n===== {when}  {title}\n{exc}")
                finally:
                    time.sleep(PAUSE_SECONDS)
    finally:
        client.close()
    out.write_text("\n".join(lines + bodies) + "\n", encoding="utf-8")
    print(f"已寫出 {out}：把這個文件發給負責平台的人（路透的授權內容，不要放進倉庫）")
    return 0


# ------------------------------ 新聞提醒（發到釘釘群） ------------------------------
#
# 只在月報發佈日查：IEA 官網公佈的發佈日（IEA_RELEASES），北京時間 15:30–23:30。月報在巴黎時間 10:00 發，
# 即北京時間 17:00（冬令時）或 16:00（夏令時），最後一版正文一般晚上七八點前出完。其他時候運行直接退出，不連 Workspace。
# 清單用完了（年底沒來得及登記明年的）就退回「每月 7–21 日的工作日」；用完前 45 天發一次釘釘提醒去官網抄明年的。
# 每次運行：取最近兩天的新聞標題（只要英文、去重），沒發過的快訊（全大寫的一句話）合成一條消息，
# 沒發過的正文稿（標題是正常大小寫，例如 UPDATE 4-…）每篇一條、帶全文。發成功了才記下稿號，發失敗下次重發。
# 第一次運行只記下現有的稿號、不發，免得把以前的都發一遍。記錄只有稿號，不存內容。

WATCH_TOPICS = {"IEA/M": "IEA 月報"}
WATCH_TASK = "crudelab-lseg-news"
WATCH_DIR = Path.home() / ".crudelab"
WATCH_STATE = WATCH_DIR / "lseg_news_seen.json"
WATCH_LOG = WATCH_DIR / "lseg_news_watch.log"
WATCH_KEEP = 2000                             # 記住最近這麼多個稿號
DING_PREFIX = "【crudelab】"                  # 釘釘機器人的安全設置用「自定義關鍵詞」時，關鍵詞設成 crudelab
DING_MAX_BYTES = 15000                        # 釘釘一條文字消息的上限約 2 萬字節，留出餘量
BEIJING = timezone(timedelta(hours=8))
WATCH_HOURS = ((15, 30), (23, 30))            # 北京時間，從…到…
# IEA 月報的發佈日（巴黎時間 10:00）。來源：IEA 官網 Oil Market Report 頁的 Release schedule，2026-12-10 抄的。
# 每年年底去同一個地方抄明年的，加在後面。
IEA_RELEASES = tuple(date.fromisoformat(d) for d in (
    "2026-11-13", "2026-12-11",
    "2027-01-20", "2027-02-12", "2027-03-16", "2027-04-14", "2027-05-13", "2027-06-15",
    "2027-07-16", "2027-08-12", "2027-09-15", "2027-10-13", "2027-11-16", "2027-12-15"))
FALLBACK_DAYS = range(7, 22)                  # 清單用完時：每月 7–21 日的工作日（往年各期都在這個範圍）
REMIND_DAYS = 45                              # 清單最後一期前多少天提醒去抄明年的


def in_watch_window(now: datetime | None = None) -> bool:
    """現在是不是月報發佈日的下午到晚上（按北京時間算，不管這台機器的時區設成什麼）。"""
    local = (now or datetime.now(timezone.utc)).astimezone(BEIJING)  # noqa: UP017
    minutes = local.hour * 60 + local.minute
    (h1, m1), (h2, m2) = WATCH_HOURS
    if not h1 * 60 + m1 <= minutes <= h2 * 60 + m2:
        return False
    today = local.date()
    if today <= IEA_RELEASES[-1]:
        return today in IEA_RELEASES
    return today.day in FALLBACK_DAYS and today.weekday() < 5


def release_reminder(today: date, reminded: str | None) -> str | None:
    """清單快用完時該發的提醒（同一份清單只提醒一次）；不用提醒回 None。"""
    last = IEA_RELEASES[-1]
    if (last - today).days > REMIND_DAYS or reminded == last.isoformat():
        return None
    return (f"腳本裡登記的 IEA 月報發佈日只到 {last}。去 IEA 官網 Oil Market Report 頁的 Release schedule "
            f"抄下一年的日期，交給負責平台的人加進 lseg_export.py。沒登記之前，{last} 以後改按每月 7–21 日的工作日查。")


def ding_url(webhook: str, secret: str, now_ms: int | None = None) -> str:
    """釘釘機器人的「加簽」：地址後面加 timestamp（毫秒）和 sign = base64(HMAC-SHA256(密鑰, "時間戳\\n密鑰"))。"""
    if not secret:
        return webhook
    stamp = str(now_ms if now_ms is not None else int(time.time() * 1000))
    digest = hmac.new(secret.encode(), f"{stamp}\n{secret}".encode(), hashlib.sha256).digest()
    joiner = "&" if "?" in webhook else "?"
    return f"{webhook}{joiner}timestamp={stamp}&sign={urllib.parse.quote_plus(base64.b64encode(digest).decode())}"


def clip_bytes(text: str, limit: int = DING_MAX_BYTES) -> str:
    if len(text.encode("utf-8")) <= limit:
        return text
    tail = "\n……（太長，後面省略；全文在 Workspace 裡看）"
    room = limit - len(tail.encode("utf-8"))
    return text.encode("utf-8")[:room].decode("utf-8", errors="ignore") + tail


def ding_send(title: str, body: str) -> None:
    """發一條文字消息到釘釘群。地址和加簽密鑰從環境變量讀；出錯時錯誤訊息裡不帶地址。"""
    webhook = os.environ.get("NOTIFY_DINGTALK_WEBHOOK", "").strip()
    secret = os.environ.get("NOTIFY_DINGTALK_SECRET", "").strip()
    if not webhook:
        raise Fail("沒有設環境變量 NOTIFY_DINGTALK_WEBHOOK（釘釘機器人的地址，設法見文件開頭的說明）")
    if not webhook.startswith("https://"):
        raise Fail("NOTIFY_DINGTALK_WEBHOOK 要以 https:// 開頭")
    text = clip_bytes(f"{DING_PREFIX}{title}\n{body}")
    data = json.dumps({"msgtype": "text", "text": {"content": text}}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(ding_url(webhook, secret), data=data,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            reply = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raise Fail(f"釘釘回報 {exc.code}") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise Fail(f"發不出去（{type(exc).__name__}）：這台機器連不上釘釘，或者地址不對") from None
    code = reply.get("errcode", 0) if isinstance(reply, dict) else 0
    if code not in (0, None):
        why = str(reply.get("errmsg") or "")[:120]
        hint = {310000: "安全設置沒通過（關鍵詞要設成 crudelab，或加簽密鑰不對）",
                300001: "機器人地址不對", 130101: "發得太快（每分鐘最多 20 條）"}.get(code, "釘釘拒收")
        raise Fail(f"{hint}（錯誤碼 {code}：{_redact(_redact(why, webhook), secret)}）")


def watch_log(line: str) -> None:
    try:
        WATCH_DIR.mkdir(parents=True, exist_ok=True)
        with WATCH_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")
    except OSError:
        pass


def beijing(stamp: str) -> str:
    """接口給的時間是 UTC（2026-11-13 09:00:00）：換成北京時間的 月-日 時:分。"""
    try:
        when = datetime.strptime(stamp[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)  # noqa: UP017  路透那台機器可能是 Python 3.9
    except ValueError:
        return stamp[:16]
    return when.astimezone(BEIJING).strftime("%m-%d %H:%M")


def news_key(row: tuple[str, str, str, str]) -> str:
    """記錄用的鍵：稿號 + 標題的指紋。路透的第一條快訊和當天的正文稿常常是同一個稿號
    （2026-11-13：nS8N4340CK:1 既是「IEA SEES OIL MARKET IN 1.7 MILLION…」又是「World oil market is returning…」），
    只記稿號的話，正文晚一輪到時會被當成發過了。"""
    return f"{row[3]}#{hashlib.sha1(row[2].encode('utf-8')).hexdigest()[:10]}"


def watch_news(queries: list[str], days: int, test: bool = False, any_time: bool = False) -> int:
    if test:
        ding_send("測試通知", "這是路透那台機器上的 lseg_export.py 發出的測試消息。收到說明這台機器可以往群裡發。")
        print("✓ 已發出測試消息，去群裡看看")
        return 0
    try:
        state = json.loads(WATCH_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    first_run = "seen" not in state        # 沒跑完過一次才算第一次；跑過但當時一條新聞都沒有（平常日子都這樣）不算
    seen: list[str] = list(state.get("seen") or [])
    known = set(seen)
    reminder = release_reminder(datetime.now(BEIJING).date(), state.get("reminded"))
    if reminder:
        try:
            ding_send("IEA 月報發佈日要更新了", reminder)
            state["reminded"] = IEA_RELEASES[-1].isoformat()
            WATCH_DIR.mkdir(parents=True, exist_ok=True)
            kept = {} if first_run else {"seen": seen[-WATCH_KEEP:]}       # 第一次還沒跑完：不寫 seen，下次仍算第一次
            WATCH_STATE.write_text(json.dumps({**kept, "reminded": state["reminded"]}), encoding="utf-8")
        except Fail as exc:
            watch_log(f"提醒更新發佈日沒發出去：{exc}")
    if not first_run and not any_time and not in_watch_window():       # 第一次運行（只記錄）不管時段
        print("今天不是 IEA 月報發佈日（或不在北京時間 15:30–23:30），不查。要現在查加 --any-time")
        return 0
    try:
        require_proxy()
        client = Client(app_key(interactive=False))
    except Fail as exc:                    # 定時任務在後台跑、沒有窗口：連不上也要在記錄裡留一行，不然無跡可查
        watch_log(f"失敗：{exc}")
        raise
    start = date.today() - timedelta(days=days)
    sent_total, problems = 0, []
    finished = False                       # 每個題目都走到了（沒有中途拋出別的錯）
    try:
        for query in queries:
            name = WATCH_TOPICS.get(query, query)
            try:
                rows = client.headlines(query + ENGLISH, 100, start)
            except Fail:
                rows = []
            if not rows:
                time.sleep(PAUSE_SECONDS)
                try:
                    rows = client.headlines(query, 100, start)
                except Fail as exc:
                    problems.append(f"{name}：{exc}")
                    continue
            rows = [r for r in english_only(rows) if r[3] and r[2]]
            fresh = [r for r in reversed(rows) if news_key(r) not in known]     # 舊的在前
            fresh = list({news_key(r): r for r in fresh}.values())     # 同一批裡同一條（時間差一秒的重複）只發一次
            if first_run:
                seen += [news_key(r) for r in fresh]
                known.update(news_key(r) for r in fresh)
                print(f"{name}：第一次運行，記下現有的 {len(fresh)} 條，不發")
                continue
            flashes = [r for r in fresh if r[2].isupper()]
            stories = [r for r in fresh if not r[2].isupper()]
            try:
                if flashes:
                    body = "\n".join(f"{beijing(when)}  {title}" for when, _, title, _ in flashes)
                    ding_send(f"{name}：路透快訊 {len(flashes)} 條", body)
                    seen += [news_key(r) for r in flashes]
                    known.update(news_key(r) for r in flashes)
                    sent_total += 1
                for row in stories:
                    when, _, title, story_id = row
                    time.sleep(PAUSE_SECONDS)
                    try:
                        text = client.story(story_id).strip()
                    except Fail as exc:    # 這一篇取不到正文：不記成發過（下次再試），也不擋住後面幾篇
                        problems.append(f"{name}：《{title[:40]}》的正文取不到（{exc}）")
                        continue
                    ding_send(f"{name}：路透正文（{beijing(when)}）", f"{title}\n\n{text}")
                    seen.append(news_key(row))
                    known.add(news_key(row))
                    sent_total += 1
            except Fail as exc:
                problems.append(f"{name}：{exc}")
            print(f"{name}：新快訊 {len(flashes)} 條、新正文 {len(stories)} 篇")
        finished = True
    finally:
        client.close()
        WATCH_DIR.mkdir(parents=True, exist_ok=True)
        # 第一次運行要每個題目都查成功才算數（寫下 seen）。有一個沒查到就寫的話，下次不再算第一次，
        # 會把這幾天沒記下的舊新聞當成新的，一口氣全發到群裡
        kept = {} if first_run and (problems or not finished) else {"seen": seen[-WATCH_KEEP:]}
        WATCH_STATE.write_text(json.dumps({**kept, "reminded": state.get("reminded")}), encoding="utf-8")
    if problems:
        watch_log("失敗：" + "；".join(problems))
        print("✗ " + "\n✗ ".join(problems))
        return 1
    watch_log(f"正常，發了 {sent_total} 條" + ("（第一次運行，只記錄）" if first_run else ""))
    return 0


def install_watch(remove: bool = False) -> int:
    """在 Windows 的任務計劃程序裡建一個任務：周一到周五 15:30 起每 10 分鐘跑一次 watch-news，跑到 23:30
    （登錄著才跑：要用 Workspace 的數據通道）。是不是發佈日由腳本自己判斷。15:30 是這台機器的本地時間。"""
    script = Path(__file__).resolve()
    if os.name != "nt":
        print("這不是 Windows。Mac / Linux 用 crontab -e 加一行（本機時區是北京時間時）：\n"
              f"*/10 15-23 * * 1-5 cd {script.parent} && {sys.executable} {script.name} watch-news")
        return 0
    if remove:
        result = subprocess.run(["schtasks", "/Delete", "/TN", WATCH_TASK, "/F"], capture_output=True, text=True)
        print(result.stdout.strip() or result.stderr.strip())
        return result.returncode
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")                  # 不彈黑窗口
    runner = quiet if quiet.exists() else exe
    action = f'"{runner}" "{script}" watch-news'
    result = subprocess.run(["schtasks", "/Create", "/TN", WATCH_TASK, "/SC", "WEEKLY", "/D", "MON,TUE,WED,THU,FRI",
                             "/ST", "15:30", "/RI", "10", "/DU", "08:00", "/TR", action, "/F"],
                            capture_output=True, text=True)
    print(result.stdout.strip() or result.stderr.strip())
    if result.returncode == 0:
        print(f"已建好任務「{WATCH_TASK}」：周一到周五 15:30–23:30 每 10 分鐘跑一次，"
              f"不是 IEA 月報發佈日腳本自己跳過。運行記錄在 {WATCH_LOG}")
    return result.returncode


def export(days: int, out: Path, rics_path: Path) -> int:
    rics = read_rics(rics_path)
    require_proxy()
    client = Client(app_key())
    end, start = date.today(), date.today() - timedelta(days=days)
    table: dict[str, dict[date, float]] = {}
    contracts: list[list[str]] = []
    problems = []
    try:
        for i, (code, ric, wanted) in enumerate(rics, 1):
            if MONTH_MARK in ric:                    # 按月份拼代碼的合約：逐月取
                values, used = fetch_monthly(client, ric, start, end, wanted)
                if not values:
                    problems.append(f"{ric}（{code}）：按月份拼出來的合約一個都沒取到")
                    continue
                table[code] = values
                print(f"[{i}/{len(rics)}] {code:<18} {ric:<10} {len(used)} 個合約 {len(values)} 天"
                      f"（{used[-1]} … {used[0]}）")
                continue
            try:
                frame = fetch(client, ric, start, end)
            except Fail as exc:
                problems.append(str(exc))
                continue
            finally:
                time.sleep(PAUSE_SECONDS)
            field = pick_field(frame, wanted) if frame is not None and len(frame) else None
            if field is None:
                problems.append(f"{ric}（{code}）：沒有取到數據" + (f"或沒有字段 {wanted}" if wanted else ""))
                continue
            table[code] = series_of(frame, field)
            contracts += [[d.isoformat(), code, ric, expiry, month]
                          for d, (expiry, month) in sorted(contract_info(frame).items())]
            print(f"[{i}/{len(rics)}] {code:<18} {ric:<10} {field:<9} {len(table[code])} 天")
    finally:
        client.close()
    if not table:
        print("一條都沒取到：\n  " + "\n  ".join(problems))
        return 1
    dates = sorted({d for values in table.values() for d in values})
    codes = list(table)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["日期", *codes])
        for d in dates:
            writer.writerow([d.isoformat(), *[table[c].get(d, "") for c in codes]])
    print(f"\n已寫出 {out}：{len(codes)} 條序列，{len(dates)} 個日期")
    if contracts:
        side = out.with_name(out.stem + "_contracts.csv")
        with side.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["日期", "序列代碼", "RIC", "到期日", "合約月"])
            writer.writerows(contracts)
        print(f"另外寫出 {side}：期貨連續合約每天對應的合約（{len(contracts)} 行），用來核對換月規則。\n"
              f"  這個文件不要放進 inbox、不用導入：交給負責平台的人，用 crudelab verify-rolls 核對")
    if problems:
        print(f"有 {len(problems)} 條沒取到（RIC 不對、沒有權限，或那段時間沒有數據）：\n  " + "\n  ".join(problems))
    print("把這個文件放進 crudelab 的 data/inbox/，或在後台「數據導入」頁上傳（數據源選「路透（Excel 整理）」）")
    return 0


def explain_error(text: str) -> str:
    """把庫的錯誤訊息歸類成人話，附上原始錯誤代碼。"""
    code = ERROR_CODE.search(text)
    if code:
        kind = next((zh for key, zh in ERROR_KINDS if key.lower() in code.group(1).lower()), "取數失敗")
        return f"{kind} [{code.group(1)}]"
    low = text.lower()
    if "no data to return" in low or "empty" in low:
        return "這段時間沒有數據"
    return " ".join(text.split())[:160]


def read_candidates(path: Path, only: set[str] | None) -> list[tuple[str, str, list[str]]]:
    """每行：序列代碼 | 搜索詞（幾個用 ; 分開，可以不寫）| 候選 RIC（空格分隔，可以不寫；RIC@字段 指定字段）。
    # 開頭是註釋。"""
    if not path.exists():
        raise Fail(f"找不到 {path.name}：它應該和這個腳本放在同一個文件夾")
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = strip_comment(line)
        if not line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not parts[0] or not (parts[1] or parts[2]):
            raise Fail(f"{path.name} 第 {n} 行格式不對（應為：序列代碼 | 搜索詞 | 候選 RIC）：{line}")
        if only is None or parts[0] in only:
            out.append((parts[0], parts[1], parts[2].split()))
    return out


SEARCH_TOP = 100


def search(queries: list[str], out: Path, top: int = SEARCH_TOP) -> int:
    """只列出搜索結果（RIC 和標題），不取數。找不到 RIC 時用來看路透上這一類到底有哪些，
    例如「ICE Europe Crude Oil Brent Futures Commitments of Traders」能列出 ICE 持倉報告的所有分類。"""
    require_proxy()
    client = Client(app_key())
    rows: list[list[str]] = []
    try:
        for q in queries:
            hits = client.search(q, top)
            print(f"\n「{q}」：{len(hits)} 個結果")
            for ric, title in hits:
                print(f"  {ric:<20} {title}")
                rows.append([q, ric, title])
            time.sleep(PAUSE_SECONDS)
    finally:
        client.close()
    with out.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(["搜索詞", "RIC", "標題"])
        writer.writerows(rows)
    print(f"\n結果已寫進 {out.name}（只有 RIC 和標題）：把這個文件發給負責平台的人")
    return 0 if rows else 1


def find(cands_path: Path, out: Path, only: set[str] | None, tries_per_series: int = FIND_TRIES) -> int:
    """給還不知道 RIC 的序列找 RIC：先試候選，再試搜索到的前幾個，每個取最近一個月看有沒有數、量級對不對。
    結果只含 RIC、標題、最後一天的值，不含歷史數據。"""
    items = read_candidates(cands_path, only)
    if not items:
        raise Fail("沒有要找的序列（--only 的代碼不在清單裡？）")
    require_proxy()
    client = Client(app_key())
    end = date.today()
    rows: list[list[str]] = []
    found = 0
    chain_fails, chains_off = 0, False
    try:
        for i, (code, query, guesses) in enumerate(items, 1):
            print(f"\n[{i}/{len(items)}] {code}  搜索：{query or '（不搜索）'}")
            tries: dict[str, str] = {ric: "候選" for ric in guesses}
            for q in [q.strip() for q in query.split(";") if q.strip()]:     # 可以寫幾個搜索詞，用 ; 分開
                try:
                    for ric, title in client.search(q, tries_per_series):
                        tries.setdefault(ric, title or "搜索結果")
                except Fail as exc:
                    print(f"  {exc}")
                finally:
                    time.sleep(PAUSE_SECONDS)
            listed = bool(tries)                                             # 有沒有任何候選或搜索結果（含鏈）
            searched_chains = 0
            for ric in [r for r in tries if r.startswith("0#")]:            # 鏈要展開成合約才取得到數
                title = tries.pop(ric)
                if ric not in guesses:
                    searched_chains += 1
                    if searched_chains > CHAIN_SEARCH_MAX:
                        continue
                if chains_off:
                    rows.append([code, ric, "none", "", "", "", "0", title, "沒試：這台機器上鏈都展不開"])
                    continue
                members = client.chain(ric)[:CHAIN_TAKE]
                chain_fails = 0 if members else chain_fails + 1
                if chain_fails >= CHAIN_GIVE_UP:
                    chains_off = True
                    print(f"  （連續 {CHAIN_GIVE_UP} 個鏈都展不開，可能是帳號沒有推送數據的權限；"
                          f"這次不再試鏈，省得每個等 {CHAIN_TIMEOUT:.0f} 秒）")
                if not members:
                    rows.append([code, ric, "none", "", "", "", "0", title, "鏈展開不了（不存在、沒權限或超時）"])
                    print(f"  ✗ {ric:<18} 鏈展開不了  {title}")
                for member in members:
                    tries.setdefault(member, f"鏈 {ric} 的成員")
            ok = 0
            for token, title in list(tries.items())[:tries_per_series]:
                ric, _, wanted = token.partition("@")             # 候選可以寫 RIC@字段（國債要取收益率不取價格）
                error = ""
                try:
                    frame = fetch(client, ric, end - timedelta(days=FIND_DAYS), end)
                    field = pick_field(frame, wanted or None) if frame is not None and len(frame) else None
                    if frame is not None and len(frame) and wanted and field is None:
                        error = f"沒有字段 {wanted}（有：{'、'.join(columns_of(frame))[:120]}）"
                    values = sorted(series_of(frame, field).items()) if field else []
                    if not values and not error:
                        error = "這段時間沒有數據"
                except Fail as exc:
                    field, values, error = None, [], explain_error(str(exc).split("：", 1)[-1])
                finally:
                    time.sleep(PAUSE_SECONDS)
                if values:
                    ok += 1
                    last_day, last_value = values[-1]
                    rows.append([code, ric, "ok", field or "", last_day.isoformat(), f"{last_value:g}",
                                 str(len(values)), title, ""])
                    print(f"  ✓ {ric:<18} {field:<9} {last_day} {last_value:<12g} {len(values):>2} 天  {title}")
                else:
                    rows.append([code, ric, "none", "", "", "", "0", title, error])
                    print(f"  ✗ {ric:<18} {error}  {title}")
            if not listed:
                rows.append([code, "", "none", "", "", "", "0", "", "沒有候選，搜索也沒結果"])
                print("  沒有候選，搜索也沒結果")
            found += ok > 0
    finally:
        client.close()
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(["序列代碼", "RIC", "結果", "字段", "最後日期", "最後值", f"近 {FIND_DAYS} 天點數",
                         "標題", "錯誤"])
        writer.writerows(rows)
    print(f"\n{len(items)} 條序列裡，{found} 條找到了至少一個有數據的 RIC。")
    print(f"結果已寫進 {out}（只有 RIC、標題和最後一天的值）：把這個文件發給負責平台的人，由他確認後寫進配置")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="從 LSEG Workspace 導出行情給 crudelab")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("probe", help="檢測能不能取數")
    p = sub.add_parser("export", help="導出 lseg_rics.txt 裡的序列")
    p.add_argument("--days", type=int, default=1100, help="往回取多少天（預設 1100，約三年）")
    p.add_argument("--out", default=f"reuters_{date.today():%Y%m%d}.csv", help="輸出文件名")
    p.add_argument("--rics", default=str(HERE / "lseg_rics.txt"), help="RIC 清單文件")
    f = sub.add_parser("find", help="給還不知道 RIC 的序列找 RIC（按 lseg_candidates.txt）")
    f.add_argument("--only", help="只找這些序列，逗號分隔，例如 OMAN_M1,MURBAN_M1")
    f.add_argument("--out", default=f"lseg_find_{date.today():%Y%m%d}.txt", help="結果文件名")
    f.add_argument("--candidates", default=str(HERE / "lseg_candidates.txt"), help="候選清單文件")
    f.add_argument("--tries", type=int, default=FIND_TRIES, help=f"每條序列最多試幾個 RIC（預設 {FIND_TRIES}）")
    s = sub.add_parser("search", help="只列出搜索結果（RIC 和標題），不取數")
    s.add_argument("query", nargs="+", help="搜索詞，可以給幾個（有空格的用引號括起來）")
    s.add_argument("--top", type=int, default=SEARCH_TOP, help=f"每個搜索詞最多列多少個（預設 {SEARCH_TOP}）")
    s.add_argument("--out", default=f"lseg_search_{date.today():%Y%m%d}.txt", help="結果文件名")
    fl = sub.add_parser("fields", help="列出一個 RIC 有哪些字段和各自最近的值（不取歷史）")
    fl.add_argument("ric", nargs="+", help="RIC，可以給幾個")
    fl.add_argument("--days", type=int, default=45, help="看最近多少天（預設 45）")
    fl.add_argument("--out", default=f"lseg_fields_{date.today():%Y%m%d}.txt", help="結果文件名")
    nw = sub.add_parser("news", help="列出新聞標題（搜索詞或主題代碼，例如 IEA/M），看一份報告每期發了些什麼")
    nw.add_argument("query", nargs="+", help="搜索詞或主題代碼，可以給幾個（有空格的用引號括起來）")
    nw.add_argument("--days", type=int, default=100, help="看最近多少天（預設 100）")
    nw.add_argument("--count", type=int, default=100, help="每個搜索詞最多多少條標題（預設 100）")
    nw.add_argument("--stories", type=int, default=0, help="另外取最近幾個發佈日的主稿全文（預設 0：只要標題）")
    nw.add_argument("--all-languages", action="store_true", help="各種語言的譯稿和重複的都列出來（預設只要英文、去重）")
    nw.add_argument("--out", default=f"lseg_news_{date.today():%Y%m%d}.txt", help="結果文件名")
    wn = sub.add_parser("watch-news", help="看路透新聞有沒有新的快訊和正文，有就發到釘釘群（定時運行用）")
    wn.add_argument("query", nargs="*", default=["IEA/M"], help="主題代碼或搜索詞（預設 IEA/M：IEA 月報）")
    wn.add_argument("--days", type=int, default=2, help="看最近多少天（預設 2）")
    wn.add_argument("--test", action="store_true", help="只發一條測試消息，確認這台機器能往群裡發")
    wn.add_argument("--any-time", action="store_true", help="不管今天是不是月報發佈日，現在就查")
    sub.add_parser("install-watch", help="Windows：建一個每 10 分鐘跑一次 watch-news 的定時任務")
    sub.add_parser("uninstall-watch", help="Windows：刪掉 install-watch 建的定時任務")
    args = parser.parse_args(argv)
    try:
        if args.command == "watch-news":
            return watch_news(args.query, max(1, args.days), args.test, args.any_time)
        if args.command in ("install-watch", "uninstall-watch"):
            return install_watch(remove=args.command == "uninstall-watch")
        if args.command == "news":
            return news(args.query, Path(args.out), max(1, args.days), max(1, args.count), max(0, args.stories),
                        args.all_languages)
        if args.command == "fields":
            return fields(args.ric, Path(args.out), max(1, args.days))
        if args.command == "probe":
            return probe()
        if args.command == "search":
            return search(args.query, Path(args.out), max(1, args.top))
        if args.command == "find":
            only = {c.strip() for c in args.only.split(",") if c.strip()} if args.only else None
            return find(Path(args.candidates), Path(args.out), only, max(1, args.tries))
        return export(args.days, Path(args.out), Path(args.rics))
    except Fail as exc:
        print(f"✗ {exc}")
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
