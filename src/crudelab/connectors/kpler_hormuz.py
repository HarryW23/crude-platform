"""Kpler 的霍爾木茲海峽過船記錄（Strait of Hormuz 頁右上角 Download，2026-12-21 加）。

下載的表一行一次過船：船型、方向（Entered MEG 進海灣 / Exited MEG 出海灣）、日期、走哪條航道、滿載還是空載、
貨種、數量。這裡按天匯總成一張寬表（表頭「kpler:hormuz:…」，對應 config/master/series/kpler.yaml 末尾的序列），
之後和別的 Kpler 表走同一套導入。

口徑（用 2026-01-01 至 12-20 的真實導出核對過：1–2 月出海灣的滿載原油 1,560–1,620 萬桶/日）：
  - 原油：貨種第一項是 Crude/Co、滿載、出海灣，桶數加總；按 Last Cargo Country（裝貨國）另拆六國。
  - 成品油：貨種第一項是 CPP 或 DPP、滿載、出海灣。
  - 空載大型油輪進海灣：VLCC、Suezmax、Aframax，空載、進海灣。這些船幾天後裝完油出來，是出口量的先行數。
  - 全部過船數、走 IMO 航道（正常分道通航）的過船數：兩個方向、所有貨船都算，和 Kpler 頁面上的柱圖同一個數。
  - 同一條船同一天同一方向出現兩行的（全年 4 對，都是空載）照樣各算一次，和 Kpler 頁面的計數一致。
表裡沒有行的日子是真的沒有船過，記 0。
Kpler 頁面上寫明：最新兩天是初步數、再往前七天是暫定數，之後常往上修。最新兩天不讀；暫定的那七天讀，下次導入時更新。
下載時篩過 Commodity 的表會讓別的序列變成 0，認得出來的（沒有空載船、沒有乾散貨）拒收。
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta

SHEET = re.compile(r"^soh crossing", re.I)
PRELIMINARY_DAYS = 2
NEEDED = ("Vessel Classification", "Direction", "Crossing Date", "Crossing Type", "Loading State", "Cargo Type",
          "Quantity", "Quantity Unit", "Last Cargo Country")
OUT, IN = "exited meg", "entered meg"
BIG_TANKERS = ("vlcc", "suezmax/lr3", "aframax/lr2")
COUNTRIES = ("Saudi Arabia", "Iraq", "United Arab Emirates", "Kuwait", "Iran", "Qatar")
COLUMNS = ("crude out", "crude out vessels", "products out", "lng out vessels", "ballast tankers in",
           "transits", "imo route transits", *(f"crude out:{c}" for c in COUNTRIES))
HOW = "Strait of Hormuz 頁：Commodity、Deadweight 都不篩，日期範圍隨意（建議從 1 月 1 日起），點 Download，文件名不要改"


def _number(value) -> float | None:
    """數量。讀不成數的回傳 None：空的、#VALUE! 這類錯誤格、NaN、負數。只有滿載的原油和成品油用得到數量
    （真實導出裡這些行都有數，空載船寫的是 0），由用到的地方決定拒不拒收。"""
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float)):
        try:
            value = float(str(value).replace(",", "").strip())
        except ValueError:
            return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def adapt(title: str, grid: list[list], downloaded: date, error: type[Exception], prefix: str) -> str:
    """把過船明細就地改成按天的寬表，回傳說明。downloaded：哪天下載的（文件名裡有就是那一天，沒有就是今天）。"""
    from .excel import parse_date
    header = [str(h or "").strip() for h in (grid[0] if grid else [])]
    missing = [c for c in NEEDED if c not in header]
    if missing:
        raise error(f"Kpler 的過船記錄「{title}」少了這幾列：{'、'.join(missing)}。要的是：{HOW}。這個文件沒有導入")
    col = {c: header.index(c) for c in NEEDED}
    rows = []
    for raw in grid[1:]:
        cells = {c: raw[i] if i < len(raw) else None for c, i in col.items()}
        text = {c: str(v or "").strip() for c, v in cells.items()}
        day = parse_date(cells["Crossing Date"])
        if day is not None:
            rows.append((day, text["Direction"].lower(), text["Loading State"].lower(),
                         text["Cargo Type"].split(",")[0].strip().lower(), _number(cells["Quantity"]),
                         text["Quantity Unit"].lower(), text["Vessel Classification"].lower(),
                         text["Crossing Type"].lower(), text["Last Cargo Country"]))
    if not rows:
        raise error(f"Kpler 的過船記錄「{title}」裡沒有讀到任何一行。這個文件沒有導入")
    units = {r[5] for r in rows}
    if not any(r[2] == "ballast" for r in rows) or "tons" not in units or "bbl" not in units:
        raise error(f"Kpler 的過船記錄「{title}」不是全部船型（沒有空載船，或沒有油輪、乾散貨船）："
                    f"下載時像是篩過 Commodity。要的是：{HOW}。這個文件沒有導入")
    last = downloaded - timedelta(days=PRELIMINARY_DAYS)
    first = min(r[0] for r in rows)
    newest = max(r[0] for r in rows)
    if last < first:
        raise error(f"Kpler 的過船記錄「{title}」只有最新 {PRELIMINARY_DAYS} 天（初步數，不讀）。"
                    "日期範圍選長一點再下載")
    daily: dict[date, list[float]] = {first + timedelta(days=i): [0.0] * len(COLUMNS)
                                      for i in range((min(last, newest) - first).days + 1)}
    for day, direction, state, cargo, quantity, unit, vessel, route, loaded_in in rows:
        tally = daily.get(day)
        if tally is None:
            continue
        tally[5] += 1
        tally[6] += route == "imo route"
        if state == "ballast":
            tally[4] += direction == IN and vessel in BIG_TANKERS
            continue
        if state != "laden":
            # 真實導出裡只有 Laden、Ballast 兩種。空的或別的寫法既不能當滿載（會多算出口），也不能當空載（會少算）
            raise error(f"Kpler 的過船記錄「{title}」：{day} 有一條船的 Loading State 是「{state or '空的'}」，"
                        "認不出是滿載還是空載。這個文件沒有導入")
        if direction != OUT:
            continue
        if cargo in ("crude/co", "cpp", "dpp"):
            what = "原油" if cargo == "crude/co" else "成品油"
            if unit != "bbl":
                raise error(f"Kpler 的過船記錄「{title}」：{day} 有一船{what}的單位是 {unit}，不是桶。這個文件沒有導入")
            if quantity is None:
                # 空的、錯誤格、NaN、負數不能當成 0：那一船的量會悄悄少掉（船數卻照算），或者把那一天整個弄沒
                raise error(f"Kpler 的過船記錄「{title}」：{day} 有一船{what}的數量讀不成數"
                            "（空的、錯誤格、不是數字的文字或負數）。重新下載一份，文件不要改。這個文件沒有導入")
            if cargo != "crude/co":
                tally[2] += quantity / 1000
                continue
            tally[0] += quantity / 1000
            tally[1] += 1
            if loaded_in in COUNTRIES:
                tally[7 + COUNTRIES.index(loaded_in)] += quantity / 1000
        elif cargo == "lng":
            tally[3] += 1
    grid[:] = [["date", *(f"{prefix}hormuz:{c}" for c in COLUMNS)],
               *([day.isoformat(), *(round(v, 3) for v in tally)] for day, tally in sorted(daily.items()))]
    dropped = sorted({r[0] for r in rows if r[0] > last})
    note = f"{len(rows)} 次過船按天匯總，{first} 至 {max(daily)}"
    if dropped:
        note += f"；{'、'.join(str(d) for d in dropped)} 是 Kpler 的初步數（最新 {PRELIMINARY_DAYS} 天），沒有讀入"
    return note + "；最近一周多是暫定數，下次導入會更新"
