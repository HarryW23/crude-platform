"""Kpler 逐筆清單（connectors/kpler_trades.py）入庫之後的事：它和哪一份到港表是同一次下載、
由它算出到港表的其餘拆分（桶和噸）、「逐筆船貨」頁看哪些行。

口徑（2026-12-24 倉庫主人定的：以後只下逐筆清單加一張按船貨狀態的日表，其餘由平台算；依據見 docs/handoff.md）：
  - 清單文件裡沒有下載時間。平台拿它去對已經導入的「按船貨狀態、千桶」到港表（直接讀文件的那種）：
    清單管的月份（最早一筆所在的月初到最晚一筆所在的月底）和那份表都排到的日子裡，
    每一天、每種狀態的桶數都一樣（差不超過 TOLERANCE），就認定是同一次下載，下載日、下載時間取自那份表。
    對得上的不止一份時怎麼挑見 match（清單裡全是已到港的貨時會這樣）。
  - 差得很少的也收（2026-12-28 倉庫主人定的，見 _near）：對不上的不超過 FEW_DAYS 天，整段合計只差 NEAR_SHARE 以內。
    原來要求一格不差，但 Kpler 的數幾十分鐘內就在改（那天 68 分鐘裡兩張日表之間有 9 天的數變了，合計只差 0.03%），
    而導清單要滾很久，日表和清單很難落在同一刻，他連下三輪都對不上。
    差的那幾天，按船貨狀態的千桶看那份表，其餘拆分和全部千噸看清單，兩邊會差那一兩筆貨；差在哪幾天記在批次的統計裡。
  - 其餘對不上的拒收，並說出差在哪：沒滾到底就導出、導清單時 Split 沒改成 Total、不是同一次下載、
    或者同一次下載的那張表還沒導入。不設「人確認了也能收」的路：收了差得多的清單，算出來的拆分就和那份表不是一回事了。
  - 一次下載通常是兩三份清單（上季度、本季度、下季度），各導各的、各對各的，不用一起傳。
    對一份到港表來說，哪一天用哪份清單：和它對上的清單裡最後導入的。只用同一次下載的清單，不借更早下載的
    （已經過完的日子 Kpler 也會補油種、補碼頭，量不變，逐日對不出來）。
  - 從表的最後一天往回，連續有清單管的那一段就是算得出來的範圍（表上沒有量的日子不用清單也算有）；
    它往回至少要到下載日前 PAST_DAYS 天（表本身更短的話到表的第一天），才寫出算出來的到港快照：
    千桶的品質、油種、來源國、卸貨碼頭四種，和千噸的全部五種（按船貨狀態的千桶就是那份表自己）。
    不夠的話什麼都不寫，在導入結果裡說缺哪一段。更早的日子不在算出來的快照裡，圖上那一段照舊取自當時那次下載。
  - 桶 = 立方米 × BBL_PER_M3，噸 = 清單裡 Kpler 自己折好的 Cargo (tons)，都不經過我們的桶噸比參數。
    到港表裡那一列「Unidentified discharges (adjustment)」清單裡沒有：千桶照那份表抄過來，
    千噸用它對應的公開參數折（arrivals.bbl_per_t_key），是近似值，Kpler 自己的噸數只有千噸版的表裡有。
  - 品質分類清單裡沒有：從庫裡直接讀文件的「按油種」「按品質」兩張到港表（同一個下載日）裡推，見 classes。
    推不出分類的油種單獨歸一列 UNCLASSED（不是 Kpler 的 Unknown），導入結果裡點名；補導那兩張表之後自動歸回去。
  - 推出來的東西（下載時間、品質分類、每個油種的密度）都不另存，用到時從庫裡的行現算：撤銷、清除、
    重導入之後自然一致，也不會有 Kpler 的數據表落進倉庫裡。算出來的到港快照是存下來的，但它完全由庫裡的清單、
    到港表決定：這些一有增減就重算（rebuild），內容沒變的不動。
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from weakref import WeakKeyDictionary

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from .connectors.kpler_trades import BBL_PER_M3, MARK, STATES, TradeList
from .connectors.kpler_trades import label as grade_label
from .models import ImportBatch, KplerArrival, KplerArrivalSnapshot, KplerCargo, KplerTradeList

ADJUSTMENT = "Unidentified discharges (adjustment)"       # 到港表裡 Kpler 自上而下補的量，清單裡沒有對應的船
UNKNOWN = "Unknown"           # 到港表裡來源國、卸貨碼頭沒填的那一列叫這個
UNCLASSED = "未歸類"          # 品質那一種拆分裡，平台還推不出分類的油種歸這一列（Kpler 自己的 Unknown 是另一回事）
TOLERANCE = 0.005             # 千桶。清單加總和到港表的一格差在這以內算一樣（真實文件裡最大差 0.0001）
CANDIDATES = 400              # 往回最多拿多少份到港表來對（只拿排得到清單那些日子的；一周下兩次，一年一百份）
PAST_DAYS = 30                # 算出來的快照往回至少要到下載日前這麼多天（arrivals.PAST_DAYS 就是它）
FEW_DAYS = 4                  # 只有這麼幾天對不上：多半是兩次下載之間 Kpler 改了一兩筆貨，不是下錯了表
DENSITY_SLACK = 1e-6          # 公斤/立方米。推密度時邊界上的浮點誤差按這麼多容（Kpler 的密度最多三位小數）
NEAR_SHARE = 0.005            # 只差那麼幾天、整段合計又只差這麼多以內的清單照收（見 _near）。少載入一頁 40 行約差 4%
PAIR_MINUTES = 60             # 推品質分類的那一對表，下載時間最多差這麼久（隔久了 Kpler 可能給貨換過油種，會推錯）
STATUS_SPLIT = "trade_status"
DERIVED_SPLITS = ("crude_quality", "grade", "origin_country", "destination_installation")
Cells = dict[tuple[date, str], float]          # (到港日, 列名) → 千桶或千噸


def _kb(m3: float) -> float:
    return m3 * BBL_PER_M3 / 1000


def _key(split: str, row: KplerCargo) -> str:
    """這筆貨在某一種拆分的到港表裡歸哪一列（品質另算，見 classes）。"""
    if split == STATUS_SPLIT:
        return row.status
    if split == "grade":
        return grade_label({"grade": row.grade, "product": row.product})
    return (row.origin if split == "origin_country" else row.terminal) or UNKNOWN


def _newest_first(query):
    """按下載的先後排：下載日、下載時間（同一天下了兩次的看時間，不看哪個先導入），都一樣再看哪個後導入。"""
    return query.order_by(KplerArrivalSnapshot.as_of.desc(), KplerArrivalSnapshot.downloaded.desc(),
                          KplerArrivalSnapshot.id.desc())


# ------------------------------ 和哪一份到港表是同一次下載 ------------------------------

def _file_tables(zone: str, split: str):
    """直接讀文件得來的千桶到港快照（不含由清單算出來的），最新的在前。"""
    return _newest_first(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.zone == zone, KplerArrivalSnapshot.split == split, KplerArrivalSnapshot.unit == "kb",
        KplerArrivalSnapshot.derived_from.is_(None)))


def _status_cells(session: Session, snapshot_id: int, first: date, last: date) -> Cells:
    """按船貨狀態的到港表裡 [first, last] 的格子（千桶），不含調整項。"""
    return {(d, k): v for d, k, v in session.execute(select(
        KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(
        KplerArrival.snapshot_id == snapshot_id, KplerArrival.arrival_date >= first,
        KplerArrival.arrival_date <= last, KplerArrival.key != ADJUSTMENT))}


def _sum_status(rows, first: date, last: date) -> Cells:
    """清單的行按（到港日, 狀態）加總成千桶。"""
    out: Cells = defaultdict(float)
    for day, status, m3 in rows:
        if first <= day <= last:
            out[(day, status)] += _kb(m3)
    return out


def _days_off(mine: Cells, table: Cells) -> dict[date, tuple[float, float]]:
    """兩邊對不上的日子 → (清單那天合計, 表那天合計)。只要有一種狀態差得超過 TOLERANCE 就算那一天對不上。"""
    bad = {day for (day, status) in mine.keys() | table.keys()
           if abs(mine.get((day, status), 0.0) - table.get((day, status), 0.0)) > TOLERANCE}
    return {day: (sum(v for (d, _), v in mine.items() if d == day), sum(v for (d, _), v in table.items() if d == day))
            for day in sorted(bad)}


def _segment(mine: Cells, table: Cells) -> tuple[str, dict[str, float], int] | None:
    """清單是不是從柱子裡的一段導出來的：導清單時 Split 還停在 Trade status、沒改成 Total，
    點到哪一段就只有哪一段的貨。
    認法：兩邊都排到的日子裡，清單只有一種狀態的貨，表裡還有別的狀態；這一種狀態本身兩邊幾乎逐日一樣；
    清單比表少的量，大半就是表裡別的狀態那些。最後一條是為了分開另一種情況：季度過完之後才導出的清單也只有
    Delivered 一種，但它的量不少，只是表裡那幾天還算在途——那是兩次下載，不是點錯了柱子。
    回傳 (那一種狀態, 表裡別的狀態 → 千桶, 這一種狀態對不上的天數)；不是這種情況回傳 None。"""
    statuses = {status for (_, status), v in mine.items() if v > TOLERANCE}
    if len(statuses) != 1:
        return None
    only = next(iter(statuses))
    others: dict[str, float] = defaultdict(float)
    for (_, status), v in table.items():
        if status != only and v > TOLERANCE:
            others[status] += v
    missing = sum(others.values())
    off = sum(1 for day in {d for d, s in mine.keys() | table.keys() if s == only}
              if abs(mine.get((day, only), 0.0) - table.get((day, only), 0.0)) > TOLERANCE)
    total = sum(table.values())
    short = total - sum(mine.values())
    if not others or off > FEW_DAYS or short < missing / 2:
        return None
    if missing <= NEAR_SHARE * total:
        # 表裡別的狀態一共才這麼一點（在能照收的差距以內）：分不出是點錯了柱子，還是季末最後一兩筆在途的船
        # 到港日挪到了下一季（那一季清單裡就只剩已到港的）。不當成點錯柱子，交給 _near 按差多少來定
        return None
    return only, dict(others), off


def _cut_short(first_day: date, off: dict[date, tuple[float, float]], net: float) -> bool:
    """像是沒滾到底：清單最早那一天（或者更早）比表少，而且少掉的量大半沒有出現在別的日子。
    清單是從新到舊排的，沒滾到底少的就是最早那些；只少最後一頁裡的幾筆時量差得很少，光看合計攔不住。
    Kpler 把一筆貨的到港日往後挪也會讓最早那天變少，但那筆量會出現在另一天，合計不變，不算。"""
    short = sum(b - a for day, (a, b) in off.items() if day <= first_day and a < b - TOLERANCE)
    return short > TOLERANCE and net < -short / 2


def _near(first_day: date, mine: Cells, table: Cells, off: dict[date, tuple[float, float]],
          segment: bool) -> tuple[bool, float, float]:
    """對不上、但差得很少，可以照收：對不上的不超過 FEW_DAYS 天，整段合計只差 NEAR_SHARE 以內。
    兩種情況不放行，因為分不清是 Kpler 改了數還是導出時出了錯：清單只是柱子裡的一段（segment，見 _segment）；
    像是沒滾到底（_cut_short）。
    回傳 (能不能照收, 清單合計 − 表合計, 表合計)，千桶。first_day 是清單裡最早一筆貨的到港日。"""
    total = sum(table.values())
    net = sum(mine.values()) - total
    few = bool(off) and len(off) <= FEW_DAYS and total > 0 and abs(net) <= NEAR_SHARE * total
    return few and not segment and not _cut_short(first_day, off, net), net, total


@dataclass
class Match:
    anchor: KplerArrivalSnapshot                     # 拿來對的那份按船貨狀態的到港表
    first: date                                      # 兩邊都排到的第一天
    last: date                                       # 兩邊都排到的最後一天
    off: dict[date, tuple[float, float]] = field(default_factory=dict)       # 對不上的日子 → (清單, 表)，千桶
    states: bool = False                             # 對不上的日子裡，每一天的合計都一樣、只是狀態不同
    segment: tuple[str, dict[str, float], int] | None = None        # 清單只是柱子裡的一段（見 _segment）
    near: bool = False                               # 對不上，但差得很少，照收（見 _near）
    net: float = 0.0                                 # 兩邊都排到的日子裡，清單合計 − 表合計，千桶
    total: float = 0.0                               # 兩邊都排到的日子裡，表合計，千桶
    also: int = 0                                    # 另外還有幾份表也逐日對得上（已經過完的日子幾次下載都一樣）

    @property
    def matched(self) -> bool:
        return not self.off

    @property
    def accepted(self) -> bool:
        """這份清單收不收：逐日對得上，或者差得很少。"""
        return self.matched or self.near

    @property
    def days(self) -> int:
        return (self.last - self.first).days + 1


def _covered(session: Session, anchor_id: int, first: date, last: date) -> bool:
    """這份表在 [first, last] 的每一天是不是都已經有清單管着了。"""
    spans = session.execute(select(KplerTradeList.first_date, KplerTradeList.last_date).where(
        KplerTradeList.anchor_id == anchor_id, KplerTradeList.last_date >= first,
        KplerTradeList.first_date <= last)).all()
    day = first
    while day <= last:
        if not any(a <= day <= b for a, b in spans):
            return False
        day += timedelta(days=1)
    return True


def _has_lists(session: Session, anchor_id: int) -> bool:
    return (session.scalar(select(func.count()).select_from(KplerTradeList).where(
        KplerTradeList.anchor_id == anchor_id)) or 0) > 0


def match(session: Session, trades: TradeList) -> Match | None:
    """這份清單記在哪一份到港表名下（下載時間取自那份表）。一份都排不到回傳 None；回傳的那一份 accepted 才收。
    先看逐日對得上的。不止一份時（清單裡全是已經到港的貨，那幾天幾次下載的表都一樣）：取最新的、那幾天還沒有清單管的一份。
    這樣補導更早一次下載的文件時，它的清單會記到它自己那份表名下，不會頂掉更新那次下載自己的清單；
    每一份都有清單管了，才記到最新的一份名下（同一份清單重導）。
    同一份表導入過兩次的（下載時間一樣）算一份，清單都記在先導入的那一份名下。
    沒有逐日對得上的，看差得很少、可以照收的（_near）：取對不上的天數最少的，一樣少取新的。
    只有一處例外：同一天下了兩張表、清單夾在中間導出時，一次下載的幾份清單可能各自離不同的表更近，
    拆開之後哪一張表都湊不齊；所以同一個下載日的幾張裡，已經有清單、這幾天又還沒清單管的那一張優先。
    都不能收時回傳差得最少的那一份（off 裡是對不上的日子），拿去說明為什麼不收：按對不上的日子佔兩邊都排到的
    日子的比例比，比例一樣取排到的日子多的，再一樣取新的。只按天數比的話，一份只和清單重疊兩三天的舊表會被當成「最接近」。"""
    claimed_first, claimed_last = trades.months()
    rows = [(r["destination_date"], r["status"], r["m3"]) for r in trades.rows]
    overlapping = select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.zone == trades.zone, KplerArrivalSnapshot.split == STATUS_SPLIT,
        KplerArrivalSnapshot.unit == "kb", KplerArrivalSnapshot.derived_from.is_(None),
        KplerArrivalSnapshot.first_date <= claimed_last, KplerArrivalSnapshot.last_date >= claimed_first).order_by(
            KplerArrivalSnapshot.as_of.desc(), KplerArrivalSnapshot.downloaded.desc(), KplerArrivalSnapshot.id)
    exact: list[Match] = []
    near: list[Match] = []                             # 新的在前（和 overlapping 的順序一樣）
    closest: Match | None = None
    # 同一份表導了兩次（下載日、下載時間一樣）：只認先導入的那一份。逐日一致的和差得少的各記各的，而且只記真的收進去的：
    # 下載時間只到分鐘，同一分鐘裡下過兩張不同的表時（先下錯了、馬上改回來重下），對不上的那一張不能把對得上的那一張擠掉
    seen: set[tuple[date, str]] = set()
    seen_near: set[tuple[date, str]] = set()
    for snapshot in session.scalars(overlapping.limit(CANDIDATES)):
        first, last = max(claimed_first, snapshot.first_date), min(claimed_last, snapshot.last_date)
        mine, theirs = _sum_status(rows, first, last), _status_cells(session, snapshot.id, first, last)
        found = Match(snapshot, first, last, _days_off(mine, theirs))
        stamp = (snapshot.as_of, snapshot.downloaded)
        if found.matched:
            if stamp not in seen:
                exact.append(found)
            seen.add(stamp)
            continue
        found.states = all(abs(a - b) <= TOLERANCE for a, b in found.off.values())
        found.segment = _segment(mine, theirs)
        found.near, found.net, found.total = _near(trades.first_day, mine, theirs, found.off, found.segment is not None)
        if found.near:
            if stamp not in seen_near:
                near.append(found)
            seen_near.add(stamp)
        if closest is None or (len(found.off) / found.days, -found.days) < (len(closest.off) / closest.days,
                                                                            -closest.days):
            closest = found
    if exact:
        chosen = next((m for m in exact if not _covered(session, m.anchor.id, m.first, m.last)), exact[0])
        chosen.also = len(exact) - 1
        return chosen
    if near:
        best = min(near, key=lambda m: len(m.off))             # min 取第一個最小的：一樣少時就是新的那一份
        return next((m for m in near if m.anchor.as_of == best.anchor.as_of and _has_lists(session, m.anchor.id)
                     and not _covered(session, m.anchor.id, m.first, m.last)), best)
    return closest


def _span(first: date, last: date) -> str:
    return f"{first} 至 {last}"


def refusal(session: Session, trades: TradeList, found: Match | None) -> str:
    """這份清單為什麼不收（found 是 match 的結果：None 或者對不上的那一份）。"""
    head = f"這是 Kpler 的逐筆清單（{trades.zone}，到港日 {_span(trades.first_day, trades.last_day)}），沒有導入："
    if found is None:
        newest = session.scalars(_file_tables(trades.zone, STATUS_SPLIT)).first()
        if newest is not None and trades.months()[0] > newest.last_date:
            return (head + f"最新的按船貨狀態到港表（{newest.downloaded} 下載）只排到 {newest.last_date}，"
                    "這份清單的日子在那之後，這次用不上，不用導")
        return (head + f"庫裡沒有排得到這些日子的「{trades.zone} 按船貨狀態、千桶」到港表。清單文件裡沒有下載時間，"
                "要靠同一次下載的那張表來定：先導入那張表（日期範圍要蓋住清單的日子），再導這份清單")
    table = (f"{found.anchor.downloaded} 下載的按船貨狀態到港表（批次 {found.anchor.batch_id}，"
             f"{_span(found.anchor.first_date, found.anchor.last_date)}）")
    where = f"和它最接近的是 {table}，{_span(found.first, found.last)} 的 {found.days} 天裡有 {len(found.off)} 天不一樣"
    again = ("把按船貨狀態的日表重新下載一份，連同這一次導出的全部清單（已經收了的也要）一起再導一遍："
             "清單是記在它對上的那份表名下的，同一次的幾份要對着同一份表")
    if found.states:
        return (head + where + "：這些天兩邊的合計一樣，只是已到、在途、排期各佔多少不一樣（例如 "
                + "、".join(map(str, list(found.off)[:3])) + "）。"
                + ("只差這麼幾天，多半是下載那張表和導出清單之間有船到了、裝了。" + again
                   if len(found.off) <= FEW_DAYS else
                   "差的天數多：這份清單和庫裡的表不是同一次下載的。先導入同一次下載的那張按船貨狀態的日表，再導清單"))
    mine, theirs = (sum(v[i] for v in found.off.values()) for i in (0, 1))
    examples = "、".join(f"{day}（清單 {a / 10:,.1f}，表 {b / 10:,.1f}）"
                        for day, (a, b) in list(found.off.items())[:3])
    if found.segment is not None:
        only, others, off = found.segment
        rest = "、".join(f"{name} {kb / 10:,.1f} 萬桶" for name, kb in sorted(others.items(), key=lambda kv: -kv[1]))
        cause = (f"清單裡只有 {only} 一種狀態的貨，那張表同一段日子裡還有 {rest}，清單裡一筆都沒有："
                 "多半是導清單時 Split 還停在 Trade status，點到的是柱子裡的一段。"
                 "把 Split 改成 Total，點整根柱子、滾到底重新導出")
        if off:
            cause += f"。{only} 本身也有 {off} 天對不上（下載那張表和導出清單之間有船到了或 Kpler 改了數）：" + again
    elif all(a < b - TOLERANCE for a, b in found.off.values()):
        cause = ("這些天清單都比表少：多半是 Trades 沒滾到最底下就導出了（清單每次只載入 40 行），"
                 "或者點的柱子不是整月 / 整季。滾到底重新導出")
    elif len(found.off) <= FEW_DAYS:
        # 只差幾天、合計又差得少的本來照收（_near）；走到這裡是另外兩種
        if _cut_short(trades.first_day, found.off, found.net):
            why = "但清單最早的那一天比表少，少掉的量又沒有出現在別的日子，分不清是 Kpler 改了數還是沒滾到底"
        elif found.total <= 0:
            why = f"但那張表這段日子一點量都沒有，清單卻有 {abs(found.net) / 10:,.1f} 萬桶"
        else:
            why = (f"但這段日子的合計差了 {abs(found.net) / 10:,.1f} 萬桶（{abs(found.net) / found.total:.2%}），"
                   f"超過能照收的 {NEAR_SHARE:.1%}")
        cause = f"只差這麼幾天，{why}，沒有照收。" + again
    else:
        cause = ("差得多、有多有少：這份清單和庫裡的表不是同一次下載的。"
                 "先導入同一次下載的那張按船貨狀態的日表，再導清單")
    return (head + where + f"，這些天清單合計 {mine / 10:,.1f} 萬桶，表 {theirs / 10:,.1f} 萬桶（例如 {examples}）。"
            + cause)


def _verdict(found: Match) -> str:
    """核對的結果，一句話：逐日一致，或者差在哪幾天、為什麼照收。"""
    if found.matched:
        return "每一天、每種狀態都一致。"
    days = "、".join(f"{day}（清單 {a / 10:,.1f}，表 {b / 10:,.1f} 萬桶）" for day, (a, b) in found.off.items())
    share = abs(found.net) / found.total if found.total else 0.0
    if found.states:
        gap = "這幾天兩邊的合計一樣，只是已到、在途、排期各佔多少不一樣"
    else:
        gap = f"這段日子的合計差 {found.net / 10:+,.1f} 萬桶（{share:.2%}）"
    return (f"其中 {len(found.off)} 天不一樣：{days}。{gap}。差得少，照收"
            "（多半是下載那張表和導出清單之間 Kpler 改了一兩筆貨）：這幾天按船貨狀態的千桶看那張表，"
            "其餘拆分和千噸看清單，兩邊會差這一點。")


def describe(trades: TradeList, found: Match) -> tuple[dict, list[str]]:
    """預覽用：這份清單的概況和提醒。found 是收下它的那份到港表（match 的結果，accepted）。"""
    volume = sum(_kb(r["m3"]) for r in trades.rows)
    info = {"split": trades.split, "zone": trades.zone, "cargoes": len(trades.rows), "dropped": trades.dropped,
            "first_day": trades.first_day.isoformat(), "last_day": trades.last_day.isoformat(),
            "anchor": found.anchor.id, "as_of": found.anchor.as_of.isoformat(), "downloaded": found.anchor.downloaded,
            "first_date": found.first.isoformat(), "last_date": found.last.isoformat()}
    notes = [f"Kpler 逐筆清單：卸貨地 {trades.zone}，{len(trades.rows):,} 筆，"
             f"到港日 {_span(trades.first_day, trades.last_day)}，合計 {volume / 10:,.0f} 萬桶。"
             + (f"另有 {trades.dropped} 行不是原油（同船順帶的別的油品），沒有算。" if trades.dropped else "")
             + "不進序列，在前台「赴華到港」頁看",
             f"和 {found.anchor.downloaded} 下載的按船貨狀態到港表（批次 {found.anchor.batch_id}，"
             f"{_span(found.anchor.first_date, found.anchor.last_date)}）逐日核對過：{_span(found.first, found.last)} "
             f"共 {found.days} 天，" + _verdict(found) + "下載時間按那份表的算"]
    if found.near:
        info["off"] = [[day.isoformat(), round(a, 3), round(b, 3)] for day, (a, b) in found.off.items()]
    if found.also:
        notes.append(f"這份清單和庫裡另外 {found.also} 份日表也逐日對得上（裡面的貨都已經到港，"
                     "那幾天幾次下載的表一樣）。記在上面這一份名下：最新的、這幾天還沒有清單的那一份")
    return info, notes


def store(session: Session, batch: ImportBatch, trades: TradeList, anchor_id: int | None) -> dict:
    """入庫：清單一行（kpler_trade_list）加它的每一筆貨。再對一次到港表：對上的不是預覽時那一份了
    （預覽之後有人導入、撤銷過到港表），拋 ValueError，讓人重新預覽。回傳批次的統計（鍵和一般導入的一樣，頁面共用）。"""
    found = match(session, trades)
    if found is None or not found.accepted or found.anchor.id != anchor_id:
        raise ValueError("預覽之後到港表有變化（導入或撤銷過），這份清單要對的表不一樣了，沒有入庫；請重新上傳、預覽")
    session.add(KplerTradeList(
        batch_id=batch.id, zone=trades.zone, anchor_id=found.anchor.id, as_of=found.anchor.as_of,
        downloaded=found.anchor.downloaded, first_date=found.first, last_date=found.last,
        cargoes=len(trades.rows), dropped=trades.dropped))
    session.execute(insert(KplerCargo), [dict(row, batch_id=batch.id) for row in trades.rows])
    session.flush()
    return {"inserted": len(trades.rows), "updated": 0, "unchanged": 0, "skipped": 0, "learned_aliases": 0,
            "unmapped_columns": 0, "manual_replaced": 0, "manual_kept": 0,
            "arrivals": {"split": trades.split, "zone": trades.zone, "as_of": found.anchor.as_of.isoformat(),
                         "downloaded": found.anchor.downloaded, "anchor": found.anchor.id,
                         "anchor_batch": found.anchor.batch_id, "first_date": found.first.isoformat(),
                         "last_date": found.last.isoformat(), "first_day": trades.first_day.isoformat(),
                         "last_day": trades.last_day.isoformat(), "cargoes": len(trades.rows),
                         # 差得很少照收的：差在哪幾天（[日期, 清單千桶, 表千桶]）。逐日一致的是空的
                         "off": [[day.isoformat(), round(a, 3), round(b, 3)] for day, (a, b) in found.off.items()]}}


def label(stats: dict | None) -> str | None:
    """導入記錄裡給逐筆清單一個看得懂的名字（文件一律叫 export.xlsx，名字裡什麼都看不出來）。不是清單的回傳 None。"""
    info = (stats or {}).get("arrivals") or {}
    if info.get("split") != MARK:
        return None
    return (f"逐筆清單 · {info['zone']} · {info.get('first_day', info['first_date'])} 至 "
            f"{info.get('last_day', info['last_date'])} · {info['cargoes']:,} 筆 · {info['downloaded']} 下載")


def trade_list(session: Session, batch: ImportBatch) -> KplerTradeList | None:
    """這一批存的是逐筆清單的話，它那一行。"""
    return session.scalar(select(KplerTradeList).where(KplerTradeList.batch_id == batch.id))


def anchored(session: Session, snapshot_ids: list[int]) -> list[int]:
    """和這幾份到港表對上的清單是哪些批次（撤銷到港表之前要先撤銷它們）。"""
    if not snapshot_ids:
        return []
    return list(session.scalars(select(KplerTradeList.batch_id).where(
        KplerTradeList.anchor_id.in_(snapshot_ids)).order_by(KplerTradeList.batch_id)))


def revert(session: Session, batch: ImportBatch, dry_run: bool) -> dict:
    """撤銷一份清單：它的行、它那一行刪掉，它對着的那份到港表名下算出來的快照用剩下的清單重算（不夠就拿掉）。
    回傳的鍵和 arrivals.revert 一樣（撤銷頁共用）：arrival_cells 是貨的行數；arrival_snapshots 是會跟着拿掉的
    算出來的快照數（剩下的清單不夠算了），recomputed 是會用剩下的清單重算、留下來的快照數。"""
    entry = trade_list(session, batch)
    rows = session.scalar(select(func.count()).select_from(KplerCargo).where(KplerCargo.batch_id == batch.id)) or 0
    derived, stays = 0, False
    if entry is not None:
        anchor = session.get(KplerArrivalSnapshot, entry.anchor_id)
        derived = session.scalar(select(func.count()).select_from(KplerArrivalSnapshot).where(
            KplerArrivalSnapshot.derived_from == entry.anchor_id)) or 0
        stays = anchor is not None and plan(session, anchor, without=batch.id).first is not None
    if not dry_run and entry is not None:
        zone, anchor_id = entry.zone, entry.anchor_id
        session.execute(delete(KplerCargo).where(KplerCargo.batch_id == batch.id))
        session.delete(entry)
        session.flush()
        rebuild(session, zone, [anchor_id])
    return {"arrival_snapshots": 0 if stays else int(derived), "recomputed": int(derived) if stays else 0,
            "arrival_cells": int(rows)}


def count(session: Session) -> int:
    """逐筆清單一共幾份。"""
    return int(session.scalar(select(func.count()).select_from(KplerTradeList)) or 0)


def purge(session: Session) -> int:
    """刪掉全部逐筆清單和它們的行（crudelab purge-source kpler_xls 用，見 arrivals.purge；
    算出來的到港快照由那邊連同其他快照一起刪）。回傳刪了幾份。"""
    n = count(session)
    session.execute(delete(KplerCargo), execution_options={"synchronize_session": False})
    session.execute(delete(KplerTradeList), execution_options={"synchronize_session": False})
    return n


# ------------------------------ 哪一天用哪份清單 ------------------------------

@dataclass
class Plan:
    """對一份按船貨狀態的到港表來說，每一天用哪份清單，和算得出來的範圍。"""
    anchor: KplerArrivalSnapshot
    use: dict[date, KplerTradeList]                  # 哪一天用哪份清單（沒有清單管的日子不在裡面）
    first: date | None                               # 算得出來的範圍從哪天起（到表的最後一天為止）；None = 算不出來
    missing: list[tuple[date, date]]                 # 表裡有量、但沒有清單管的日子（連續的併成一段）
    owner: int | None                                # 算出來的快照記在哪個批次上：和它對上的清單裡最後導入的


def _runs(days: list[date]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for day in sorted(days):
        if out and day - out[-1][1] == timedelta(days=1):
            out[-1] = (out[-1][0], day)
        else:
            out.append((day, day))
    return out


def plan(session: Session, anchor: KplerArrivalSnapshot, without: int | None = None) -> Plan:
    """without：假設這個批次的清單不在了（撤銷之前先看撤了以後還算不算得出來）。"""
    lists = [entry for entry in session.scalars(select(KplerTradeList).where(
        KplerTradeList.anchor_id == anchor.id).order_by(KplerTradeList.batch_id.desc())) if entry.batch_id != without]
    table = _status_cells(session, anchor.id, anchor.first_date, anchor.last_date)
    busy = {day for (day, _), v in table.items() if v > TOLERANCE}
    days = [anchor.first_date + timedelta(days=i) for i in range((anchor.last_date - anchor.first_date).days + 1)]
    use = {day: entry for day in days
           if (entry := next((e for e in lists if e.first_date <= day <= e.last_date), None)) is not None}
    start: date | None = None
    for day in reversed(days):
        if day not in use and day in busy:
            break
        start = day
    floor = max(anchor.first_date, anchor.as_of - timedelta(days=PAST_DAYS))
    ready = bool(lists) and start is not None and start <= floor
    # 缺口照「沒有清單管的連續日子」報（裡面至少有一天表上有量）：只報有量的日子會被中間沒船的幾天切成很多段
    gaps = [run for run in _runs([day for day in days if day not in use])
            if any(run[0] <= day <= run[1] for day in busy)]
    return Plan(anchor=anchor, use=use, first=start if ready else None, missing=gaps,
                owner=lists[0].batch_id if lists else None)


def _plan_rows(session: Session, chosen: Plan, first: date, last: date) -> list[KplerCargo]:
    """照 chosen 的安排，[first, last] 裡每一天取該用的那份清單的行。"""
    per_batch: dict[int, set[date]] = defaultdict(set)
    for day, entry in chosen.use.items():
        if first <= day <= last:
            per_batch[entry.batch_id].add(day)
    out: list[KplerCargo] = []
    for batch_id, days in sorted(per_batch.items()):
        out += [row for row in session.scalars(select(KplerCargo).where(
            KplerCargo.batch_id == batch_id, KplerCargo.destination_date >= min(days),
            KplerCargo.destination_date <= max(days)).order_by(KplerCargo.source_row))
            if row.destination_date in days]
    return out


def list_owner(session: Session, table: KplerArrivalSnapshot | None) -> KplerArrivalSnapshot | None:
    """table（頁面總覽用的那份船貨狀態表）對應的、名下有逐筆清單的那份千桶表。
    由清單算出來的快照：它核對用的那一份。Kpler 自己的千桶表：它自己；同一份文件導了兩次時（下載日、下載時間都一樣），
    清單記在先導的那一份名下、頁面用的卻是後導的，要找回名下有清單的那一份。"""
    if table is None:
        return None
    if table.derived_from is not None:
        return session.get(KplerArrivalSnapshot, table.derived_from)
    if table.unit != "kb":
        return table
    twins = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.zone == table.zone, KplerArrivalSnapshot.split == STATUS_SPLIT,
        KplerArrivalSnapshot.unit == "kb", KplerArrivalSnapshot.derived_from.is_(None),
        KplerArrivalSnapshot.as_of == table.as_of, KplerArrivalSnapshot.downloaded == table.downloaded)
        .order_by(KplerArrivalSnapshot.id.desc())).all()
    owned = set(session.scalars(select(KplerTradeList.anchor_id).where(
        KplerTradeList.anchor_id.in_([t.id for t in twins])))) if twins else set()
    return next((t for t in twins if t.id in owned), table)


# 還沒到的貨按 Kpler 的狀態分三類，越往後越不可靠：已裝船在途、正在裝、排期未裝。
# 排期未裝的是 Kpler 的預報：九成多是算法推的，多半沒有卸貨港、沒有油種；2026-12-24 那次下載的排期未裝，
# 四天後按量有三成多整筆消失（同一條船換了編號重排的不算）
PENDING = {"In Transit": "transit", "Loading": "loading", "Scheduled": "scheduled"}


def pending(session: Session, anchor: KplerArrivalSnapshot, split: str, unit: str,
            cache: dict | None = None) -> dict[str, Cells] | None:
    """anchor 那次下載裡，還沒到的貨在某一種拆分下各列各天是多少：
    {"transit": {(到港日, 列名): 量}, "loading": {…}, "scheduled": {…}}，
    量是千桶（unit = kb）或千噸（kt）。列名、範圍和由清單算出來的快照一樣（_build）。
    這份表名下的清單不夠算（沒導、缺日子）時回傳 None：分不出來。cache：同一次請求裡幾種拆分共用一次查出來的行。
    只管清單算得出來的那四種拆分（DERIVED_SPLITS）。別的（Kpler 自己的按卸貨港表……）也回傳 None：
    一筆貨在那種表裡歸哪一列，平台沒有核對過，拿碼頭名去頂會減錯對象。"""
    if split not in DERIVED_SPLITS:
        return None
    cache = {} if cache is None else cache
    if anchor.id not in cache:
        chosen = plan(session, anchor)
        cache[anchor.id] = None
        if chosen.first is not None and chosen.owner is not None:
            cache[anchor.id] = [row for row in _plan_rows(session, chosen, chosen.first, anchor.last_date)
                                if row.status in PENDING]
    rows = cache[anchor.id]
    if rows is None:
        return None
    kinds = classes(session, anchor.zone) if split == "crude_quality" else {}
    out: dict[str, Cells] = {name: defaultdict(float) for name in dict.fromkeys(PENDING.values())}
    for row in rows:
        key = kinds.get(_key("grade", row), UNCLASSED) if split == "crude_quality" else _key(split, row)
        out[PENDING[row.status]][(row.destination_date, key)] += _kb(row.m3) if unit == "kb" else row.tonnes / 1000
    return out


# ------------------------------ 品質分類 ------------------------------

_CLASSES: WeakKeyDictionary = WeakKeyDictionary()        # 數據庫連接 → {卸貨地: (庫裡那兩種表有哪些, 對照表)}


def _minutes(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp() / 60


def classes(session: Session, zone: str) -> dict[str, str]:
    """油種 → 品質分類，從直接讀文件的到港表裡推：同一個下載日的「按油種」和「按品質」兩張千桶表
    （同一天有幾份的，取下載時間最近的一對；差超過 PAIR_MINUTES 分鐘的不配）。
    兩張表當天合計一樣的日子裡，一個油種出現的每一天，
    只有一個分類那天的量裝得下它，它就屬於那個分類；定了的從那個分類裡減掉，再看剩下的，直到推不動為止。
    只認推得出唯一答案的，拿不準的不給。兩張表隔了幾分鐘下載、中間 Kpler 改過數的，會推出錯的來：
    所以推完再驗一遍（每個分類減完要剛好是 0，見 _assign），驗不過的那一對整個不用。
    庫裡每一對表都推一遍，同一個油種以最新那一對的為準（Kpler 改過分類的跟着新的走）。
    結果不存庫，只在進程裡記着：那兩種表有增減（導入、撤銷）就重推。"""
    tables = session.execute(select(KplerArrivalSnapshot.id, KplerArrivalSnapshot.batch_id).where(
        KplerArrivalSnapshot.zone == zone, KplerArrivalSnapshot.unit == "kb",
        KplerArrivalSnapshot.derived_from.is_(None),
        KplerArrivalSnapshot.split.in_(("grade", "crude_quality"))).order_by(KplerArrivalSnapshot.id)).all()
    version = tuple((snapshot_id, batch_id) for snapshot_id, batch_id in tables)       # 批次號不會重用
    cache = _CLASSES.setdefault(session.get_bind(), {})
    if zone in cache and cache[zone][0] == version:
        return cache[zone][1]
    grades: dict[date, list[KplerArrivalSnapshot]] = defaultdict(list)
    for snapshot in session.scalars(_file_tables(zone, "grade")):
        grades[snapshot.as_of].append(snapshot)
    out: dict[str, str] = {}
    for quality in session.scalars(_file_tables(zone, "crude_quality")):
        partners = grades.get(quality.as_of)
        if not partners:
            continue
        grade = min(partners, key=lambda s: abs(_minutes(s.downloaded) - _minutes(quality.downloaded)))
        first, last = max(grade.first_date, quality.first_date), min(grade.last_date, quality.last_date)
        if first > last or abs(_minutes(grade.downloaded) - _minutes(quality.downloaded)) > PAIR_MINUTES:
            continue
        found = _assign(_cells(session, grade.id, first, last), _cells(session, quality.id, first, last))
        for name, kind in found.items():
            out.setdefault(name, kind)
    cache[zone] = (version, out)
    return out


def _cells(session: Session, snapshot_id: int, first: date, last: date) -> dict[str, dict[date, float]]:
    out: dict[str, dict[date, float]] = defaultdict(dict)
    for day, key, value in session.execute(select(KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(
            KplerArrival.snapshot_id == snapshot_id, KplerArrival.arrival_date >= first,
            KplerArrival.arrival_date <= last, KplerArrival.key != ADJUSTMENT)):
        out[key][day] = value
    return out


def _assign(grades: dict[str, dict[date, float]], kinds: dict[str, dict[date, float]]) -> dict[str, str]:
    """一對表（油種 → {日: 量}、分類 → {日: 量}）推出來的 油種 → 分類。只用兩邊當天合計一樣的日子。
    推完以後，每個油種都有了分類的日子裡，每個分類減完要剛好是 0；有一處不是，說明這一對表對不起來
    （中間改過數），推出來的不可信，整個不用（回傳空的）。"""
    totals: dict[date, float] = defaultdict(float)
    for table, sign in ((grades, 1.0), (kinds, -1.0)):
        for per_day in table.values():
            for day, value in per_day.items():
                totals[day] += sign * value
    good = {day for day, gap in totals.items() if abs(gap) <= TOLERANCE}
    grades = {name: usable for name, per_day in grades.items()
              if (usable := {day: v for day, v in per_day.items() if day in good})}
    left = {kind: {day: v for day, v in per_day.items() if day in good} for kind, per_day in kinds.items()}
    out: dict[str, str] = {}
    moved = True
    while moved:
        moved = False
        for name, wanted in grades.items():
            if name in out:
                continue
            fits = [kind for kind, room in left.items()
                    if all(room.get(day, 0.0) >= value - TOLERANCE for day, value in wanted.items())]
            if len(fits) == 1:
                out[name] = fits[0]
                chosen = left[fits[0]]
                for day, value in wanted.items():
                    chosen[day] = chosen.get(day, 0.0) - value
                moved = True
    settled = {day for day in good if all(name in out for name, wanted in grades.items() if day in wanted)}
    if any(abs(room.get(day, 0.0)) > TOLERANCE for room in left.values() for day in settled):
        return {}
    return out


# ------------------------------ 由清單算出到港快照 ------------------------------

def _adjustment(session: Session, anchor: KplerArrivalSnapshot, first: date) -> dict[date, float]:
    return {d: v for d, v in session.execute(select(KplerArrival.arrival_date, KplerArrival.kb).where(
        KplerArrival.snapshot_id == anchor.id, KplerArrival.key == ADJUSTMENT, KplerArrival.arrival_date >= first))}


def _write(session: Session, anchor: KplerArrivalSnapshot, existing: KplerArrivalSnapshot | None, split: str,
           unit: str, first: date, owner: int, cells: Cells) -> None:
    """一份算出來的快照：已經有、內容也一樣的不動（頁面正在讀的那一份不會被換掉）；不一樣的原地換格子。"""
    cells = {key: value for key, value in cells.items() if value > 0}
    if existing is not None:
        stored = {(d, k): v for d, k, v in session.execute(select(
            KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(
            KplerArrival.snapshot_id == existing.id))}
        if (stored == cells and existing.first_date == first and existing.last_date == anchor.last_date
                and existing.batch_id == owner):
            return
        session.execute(delete(KplerArrival).where(KplerArrival.snapshot_id == existing.id),
                        execution_options={"synchronize_session": False})
        existing.first_date, existing.last_date, existing.batch_id = first, anchor.last_date, owner
        snapshot = existing
    else:
        snapshot = KplerArrivalSnapshot(
            batch_id=owner, derived_from=anchor.id, zone=anchor.zone, split=split, as_of=anchor.as_of,
            downloaded=anchor.downloaded, first_date=first, last_date=anchor.last_date, unit=unit)
        session.add(snapshot)
    session.flush()
    if cells:               # 一格都沒有（那段日子清單裡沒有貨）：空的列表交給 insert 會變成插一行全空的，撞上非空約束
        session.execute(insert(KplerArrival), [
            {"snapshot_id": snapshot.id, "arrival_date": day, "key": key, "kb": value}
            for (day, key), value in sorted(cells.items())])


def _build(session: Session, anchor: KplerArrivalSnapshot) -> dict:
    """重算一份到港表名下由清單算出來的快照。回傳結果：written 這份表名下現在有哪幾種（"拆分/單位"），
    算不出來時 missing 是缺清單的日子；unclassed 是推不出品質分類的油種 → 它們的千桶數。"""
    from .arrivals import bbl_per_t_key
    from .parameters import effective_versions
    existing = {(s.split, s.unit): s for s in session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.derived_from == anchor.id))}
    chosen = plan(session, anchor)
    result: dict = {"as_of": anchor.as_of.isoformat(), "downloaded": anchor.downloaded, "written": [],
                    "first_date": chosen.first.isoformat() if chosen.first else None,
                    "last_date": anchor.last_date.isoformat(), "unclassed": {}, "adjustment_kb": 0.0,
                    "missing": [[a.isoformat(), b.isoformat()] for a, b in chosen.missing], "elsewhere": []}
    if chosen.missing and chosen.first is None:
        # 缺的那幾天，同一個下載日的另一份日表名下有沒有清單（日表重新下載過一次、清單還記在先前那一份名下）
        # 一段一段地查：幾段缺口合成一個大範圍去查的話，中間那段兩張表都有清單時，會把人指到另一張表去，
        # 而那張表其實也沒有缺的這幾段
        others = session.execute(select(KplerTradeList.downloaded, KplerTradeList.first_date,
                                        KplerTradeList.last_date).where(
            KplerTradeList.zone == anchor.zone, KplerTradeList.as_of == anchor.as_of,
            KplerTradeList.anchor_id != anchor.id)).all()
        result["elsewhere"] = sorted({stamp for stamp, first, last in others
                                      if any(last >= a and first <= b for a, b in chosen.missing)})
    wanted: dict[tuple[str, str], Cells] = {}
    if chosen.first is not None and chosen.owner is not None:
        rows = _plan_rows(session, chosen, chosen.first, anchor.last_date)
        kinds = classes(session, anchor.zone)
        adjustment = _adjustment(session, anchor, chosen.first)
        result["adjustment_kb"] = sum(adjustment.values())
        # 調整量折噸用的桶噸比：下載日那天生效的值
        versions = [v for v in effective_versions(session, bbl_per_t_key(ADJUSTMENT)) if v.valid_from <= anchor.as_of]
        per_tonne = versions[-1].value if versions else None
        unclassed: dict[str, float] = defaultdict(float)
        for unit in ("kb", "kt"):
            for split in (STATUS_SPLIT, *DERIVED_SPLITS):
                if split == STATUS_SPLIT and unit == "kb":
                    continue                                # 按船貨狀態的千桶就是那份表自己
                cells: Cells = defaultdict(float)
                for row in rows:
                    if split == "crude_quality":
                        name = _key("grade", row)
                        key = kinds.get(name, UNCLASSED)
                        if key == UNCLASSED and unit == "kb":
                            unclassed[name] += _kb(row.m3)
                    else:
                        key = _key(split, row)
                    cells[(row.destination_date, key)] += _kb(row.m3) if unit == "kb" else row.tonnes / 1000
                for day, kb in adjustment.items():
                    if unit == "kb":
                        cells[(day, ADJUSTMENT)] += kb
                    elif per_tonne:
                        cells[(day, ADJUSTMENT)] += kb / per_tonne
                wanted[(split, unit)] = cells
        result["unclassed"] = dict(sorted(unclassed.items(), key=lambda item: -item[1]))
        result["total_kb"] = sum(_kb(row.m3) for row in rows)
    for kind, snapshot in existing.items():
        if kind not in wanted:                               # 算不出來了（清單撤銷了）：拿掉
            session.execute(delete(KplerArrival).where(KplerArrival.snapshot_id == snapshot.id),
                            execution_options={"synchronize_session": False})
            session.delete(snapshot)
    session.flush()
    if chosen.first is not None and chosen.owner is not None:
        for (split, unit), cells in wanted.items():
            _write(session, anchor, existing.get((split, unit)), split, unit, chosen.first, chosen.owner, cells)
            result["written"].append(f"{split}/{unit}")
    return result


def rebuild(session: Session, zone: str, anchor_ids: list[int] | None = None) -> dict | None:
    """重算由清單算出來的到港快照。anchor_ids：只算這幾份到港表名下的（導入、撤銷一份清單只影響它對着的那一份）；
    不給就全部重算（品質分類變了：按油種、按品質的表有增減時，每一次下載的品質那一種都可能跟着變）。
    內容沒變的快照不動。回傳其中最新那一份表的結果（_build）；沒有可算的回傳 None。"""
    query = select(KplerArrivalSnapshot).where(KplerArrivalSnapshot.zone == zone,
                                               KplerArrivalSnapshot.derived_from.is_(None))
    listed = select(KplerTradeList.anchor_id).where(KplerTradeList.zone == zone)
    derived = select(KplerArrivalSnapshot.derived_from).where(KplerArrivalSnapshot.derived_from.is_not(None))
    if anchor_ids is not None:
        query = query.where(KplerArrivalSnapshot.id.in_(anchor_ids))
    else:                                                    # 有清單對着的，或者名下還有算出來的快照的
        query = query.where(KplerArrivalSnapshot.id.in_(listed) | KplerArrivalSnapshot.id.in_(derived))
    result = None
    for anchor in reversed(session.scalars(_newest_first(query)).all()):
        result = _build(session, anchor)
    return result


def status_note(result: dict | None) -> str | None:
    """導入結果裡的一句話：算出來的到港快照寫了沒有、缺什麼。"""
    if result is None:
        return None

    def spans(items: list[list[str]]) -> str:
        return "、".join(a if a == b else f"{a} 至 {b}" for a, b in items)
    if not result["written"]:
        if not result["missing"]:
            return None
        text = f"赴華到港的各種拆分還沒有更新到 {result['downloaded']} 這次下載：{spans(result['missing'])} "
        if result["elsewhere"]:
            return (text + f"的清單記在同一天另一份日表（{'、'.join(result['elsewhere'])} 下載）名下。"
                    "清單是跟着它對上的那份表走的：把那幾份清單再導一次（原來的文件就行），它們會記到這份新的表名下")
        return text + "還沒有逐筆清單（把那個季度的柱子也導出來）"
    text = (f"赴華到港的各種拆分已經由逐筆清單算出來（{result['downloaded']} 下載，"
            f"{result['first_date']} 至 {result['last_date']}，千桶和千噸）")
    extra = []
    if result["missing"]:
        extra.append(f"更早的 {spans(result['missing'])} 這次沒有導出清單，沒有算進去")
    if result["unclassed"]:
        share = sum(result["unclassed"].values()) / result["total_kb"] if result.get("total_kb") else 0.0
        extra.append(f"品質那一種裡有 {len(result['unclassed'])} 個油種平台還推不出屬於哪一類，單獨列在「{UNCLASSED}」"
                     f"（佔 {share:.1%}：" + "、".join(list(result["unclassed"])[:8])
                     + "）。把「按油種」和「按品質」兩張日表各下一份導入，平台就能認，以前算的也會跟着歸回去")
    if result["adjustment_kb"]:
        extra.append(f"表裡 Kpler 的調整量 {result['adjustment_kb'] / 10:,.0f} 萬桶沒有對應的船，"
                     "千噸是按公開的桶噸比折的近似值")
    return text + ("。" + "；".join(extra) if extra else "")


# ------------------------------ 給頁面的 ------------------------------

def _record(row: KplerCargo, kinds: dict[str, str]) -> dict:
    name = _key("grade", row)
    return {"id": f"{row.trade_id}-{row.shipment_id}", "vessel": row.vessel, "imo": row.imo, "status": row.status,
            "barrels": row.m3 * BBL_PER_M3, "tonnes": row.tonnes, "grade": name, "quality": kinds.get(name, UNCLASSED),
            "origin": row.origin, "port": row.port, "terminal": row.terminal, "sources": row.sources,
            "day": row.destination_date.isoformat(), "batch": row.batch_id, "row": row.source_row}


def _latest_with_lists(session: Session, zone: str, before: date | None = None) -> KplerArrivalSnapshot | None:
    query = select(KplerArrivalSnapshot).where(KplerArrivalSnapshot.id.in_(
        select(KplerTradeList.anchor_id).where(KplerTradeList.zone == zone)))
    if before is not None:
        query = query.where(KplerArrivalSnapshot.as_of < before)
    return session.scalars(_newest_first(query)).first()


def _known(session: Session, chosen: Plan) -> set[tuple[str, str]]:
    """這次下載的清單裡出現過的貨號（不管歸在哪一天、那一天頁面上看不看得到）。"""
    batches = {entry.batch_id for entry in chosen.use.values()}
    if not batches:
        return set()
    return {(trade, shipment) for trade, shipment in session.execute(select(
        KplerCargo.trade_id, KplerCargo.shipment_id).where(KplerCargo.batch_id.in_(batches)).distinct())}


def summary(session: Session, zone: str = "China") -> dict | None:
    """頁面用：最新一次下載的清單（rows：下載日前 PAST_DAYS 天起，哪一天用哪份清單同 plan），
    和上一個下載日的比每筆變了什麼（before、new），上次有而這次沒有的（missing）。一份清單都沒有回傳 None。
    只比兩次都有清單管的日子；一筆貨只是挪到了看得到的範圍之外（兩邊的清單裡都有它）不算新增、也不算不見了。"""
    anchor = _latest_with_lists(session, zone)
    if anchor is None:
        return None
    chosen = plan(session, anchor)
    start = max(anchor.first_date, anchor.as_of - timedelta(days=PAST_DAYS))
    kinds = classes(session, zone)
    now = {(r.trade_id, r.shipment_id): _record(r, kinds)
           for r in _plan_rows(session, chosen, start, anchor.last_date)}
    earlier = _latest_with_lists(session, zone, before=anchor.as_of)
    previous: dict[tuple[str, str], dict] = {}
    shared: set[str] = set()
    seen_before: set[tuple[str, str]] = set()
    if earlier is not None:
        before = plan(session, earlier)
        days = {day for day in chosen.use if day >= start} & set(before.use)
        shared = {day.isoformat() for day in days}
        if days:
            previous = {(r.trade_id, r.shipment_id): _record(r, kinds)
                        for r in _plan_rows(session, before, min(days), max(days))}
            seen_before = _known(session, before)
    fields = ("status", "day", "port", "terminal", "barrels", "grade", "vessel", "imo", "origin")
    for key, row in now.items():
        old = previous.pop(key, None)
        row["new"] = old is None and row["day"] in shared and key not in seen_before
        row["before"] = {f: old[f] for f in fields if row[f] != old[f]} if old else {}
    still_listed = _known(session, chosen) if previous else set()
    missing = [row for key, row in previous.items() if row["day"] in shared and key not in still_listed]
    return {"zone": zone, "as_of": anchor.as_of.isoformat(), "downloaded": anchor.downloaded,
            "from": start.isoformat(), "to": anchor.last_date.isoformat(), "rows": list(now.values()),
            "gaps": [[a.isoformat(), b.isoformat()] for a, b in chosen.missing if b >= start],
            "previous": earlier.downloaded if earlier is not None and shared else None, "missing": missing}


def densities(session: Session, zone: str | None = None) -> list[dict]:
    """Kpler 給每個油種定的密度，從庫裡逐筆清單的行推出來（不另存，也不進倉庫）。
    一行的噸數是立方米乘密度再去掉小數，所以每一行給出密度的一個範圍；同一個油種所有行的範圍疊起來，
    取落在裡面、小數位最少的那個數（Kpler 的密度表多數是整數公斤/立方米，最多三位小數）。
    疊不出共同範圍的（Kpler 中途改過密度）用總噸數除以總立方米，consistent 為假。只有一兩筆貨的油種範圍還很寬，
    給出的數只是「和這幾筆不矛盾的最整的數」，筆數多了才準。cargoes 是有幾筆不同的貨（同一筆貨在幾次下載的
    清單裡各有一行，只算一筆）。"""
    query = select(KplerCargo.grade, KplerCargo.product,
                   func.count(func.distinct(KplerCargo.trade_id + "-" + KplerCargo.shipment_id)),
                   func.sum(KplerCargo.m3), func.sum(KplerCargo.tonnes), func.max(KplerCargo.tonnes / KplerCargo.m3),
                   func.min((KplerCargo.tonnes + 1) / KplerCargo.m3))
    if zone is not None:
        query = query.where(KplerCargo.batch_id.in_(select(KplerTradeList.batch_id).where(KplerTradeList.zone == zone)))
    found: dict[str, list[float]] = {}
    grouped = session.execute(query.group_by(KplerCargo.grade, KplerCargo.product))
    for grade, product, n, m3, tonnes, low, high in grouped:
        name = grade_label({"grade": grade, "product": product})
        entry = found.setdefault(name, [0.0, 0.0, 0.0, 0.0, float("inf")])
        entry[0] += n
        entry[1] += m3
        entry[2] += tonnes
        entry[3], entry[4] = max(entry[3], low), min(entry[4], high)
    out = []
    for name, (rows, volume, weight, lowest, highest) in sorted(found.items()):
        density: float = 1000 * weight / volume
        consistent = False
        if lowest < highest:
            for digits in range(4):
                # 範圍裡最小的、只有 digits 位小數的數。先乘成整數再取整：用 0.1、0.01 這樣的浮點數去整除，
                # 下界正好是個整數（840.85）時常常多進一格。DENSITY_SLACK 容得下浮點誤差，又遠小於密度表最細的一格
                scale = 10 ** digits
                candidate = math.ceil(1000 * lowest * scale - DENSITY_SLACK) / scale
                if candidate < 1000 * highest - DENSITY_SLACK:
                    density, consistent = candidate, True
                    break
        out.append({"grade": name, "cargoes": int(rows), "kg_per_m3": density, "consistent": consistent,
                    "bbl_per_t": BBL_PER_M3 * 1000 / density})
    return out


__all__ = ["ADJUSTMENT", "STATES", "UNCLASSED", "Match", "Plan", "anchored", "classes", "count", "densities",
           "describe", "label", "match", "plan", "purge", "rebuild", "refusal", "revert", "status_note", "store",
           "summary", "trade_list"]
