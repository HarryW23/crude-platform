"""指標引擎：按配置裡的公式計算指標，並能把任何一個結果逐層拆回原始數據點和參數版本。

計算規則：
  1. 取公式引用的每個名字的值：序列 → 數據點；參數 → 按生效日期的階梯函數；指標 → 遞歸計算
  2. 把所有輸入對齊到同一個日期索引（各「隨時間變化」的輸入的日期並集）
       序列缺值時最多沿用 max(指標的 ffill_limit, 序列的 valid_days) 天
       月度、季度序列例外：一個值只用於它自己那個期間，不沿用到下一期（最新一期缺數時另給暫估，見 estimate_info）
       標了 valid_within: year 的指標（按年換的基準費率）同理：沿用不跨過 1 月 1 日
       參數按生效日期取值，不限天數
  3. 逐日代入公式；任何一個輸入在當天沒有值，當天就沒有結果（不估算、不插值）
只引用參數的指標是「純參數指標」，它本身也是階梯函數，被引用時和參數一樣處理。

情境試算：建引擎時傳入 Scenario，可以臨時替換參數值、平移序列，不寫庫。這也是之後推演層的基礎。

一個引擎實例對應一次請求、一個 as_of 時點、一個情境，內部會緩存。
"""
from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import contracts
from . import formula as fx
from .config import Config
from .ingest import data_fingerprint, load_points, load_points_cached, to_series
from .models import ImportBatch, Parameter, ParameterVersion
from .schema import EPOCH

MIN_OBS_FOR_PERCENTILE = 20


PERIODIC = ("monthly", "quarterly")     # 一個值只屬於它自己那個期間的頻率


def _empty() -> pd.Series:
    """沒有結果時的回傳值。索引固定是日期型，調用方可以放心和日期比較。"""
    return pd.Series(dtype=float, index=pd.DatetimeIndex([]))


@dataclass(frozen=True)
class RangedShift:
    """在 [date_from, date_to] 之間給 target（序列或指標）加上 delta。date_to 為空 = 一直持續。"""
    target: str
    date_from: date
    date_to: date | None
    delta: float


@dataclass(frozen=True)
class Scenario:
    """假設情境，疊加在數據之上，不寫庫。

    parameters  參數 key → 替換後的值（全時段）
    shifts      序列或指標代碼 → 在其值上加的數（全時段）
    ranged      分時段的加減，見 RangedShift。保存的情境（scenarios.py）用的就是這個
    """
    parameters: dict[str, float] = field(default_factory=dict)
    shifts: dict[str, float] = field(default_factory=dict)
    ranged: tuple[RangedShift, ...] = ()

    def validate(self, cfg: Config) -> None:
        unknown = [k for k in self.parameters if k not in cfg.parameters]
        unknown += [k for k in (*self.shifts, *(r.target for r in self.ranged))
                    if k not in cfg.series and k not in cfg.indicators]
        if unknown:
            raise KeyError(f"情境裡有不存在的名字：{', '.join(unknown)}")


@dataclass
class _Shared:
    """跨請求共用的計算結果（見 IndicatorEngine._attach_shared）。"""
    cfg: Config                                   # 用 is 比對：配置重新載入後是新的對象
    key: tuple                                    # 數據指紋 + 參數版本
    computed: dict[str, pd.Series] = field(default_factory=dict)
    step: set[str] = field(default_factory=set)
    ends: dict[str, pd.DatetimeIndex] = field(default_factory=dict)
    raw: dict[str, pd.Series] = field(default_factory=dict)
    have: set[str] | None = None
    summaries: dict[tuple[str, date], dict] = field(default_factory=dict)


_shared: _Shared | None = None
_shared_lock = threading.Lock()


class IndicatorEngine:
    def __init__(self, session: Session, cfg: Config, as_of: datetime | None = None,
                 scenario: Scenario | None = None, vintage: date | None = None, shared: bool = True):
        self.session, self.cfg, self.as_of = session, cfg, as_of
        # 按期保存的序列取 vintage 那天（含）之前發佈的最新一期；給了 as_of 而沒給 vintage 時取 as_of 那天
        self.vintage = vintage if vintage is not None else (as_of.date() if as_of is not None else None)
        self.scenario = scenario or Scenario()
        self.scenario.validate(cfg)
        self._points: pd.DataFrame | None = None
        self._have: set[str] | None = None                    # 有數據的序列（missing_series 用）
        self._computed: dict[str, pd.Series] = {}
        self._step: set[str] = set(cfg.parameters)         # 階梯函數型的名字：參數 + 純參數指標
        # 階梯函數型的指標從哪些日子起「沒有結果」（見 _stepped）：結果裡不留空值，所以另記
        self._ends: dict[str, pd.DatetimeIndex] = {}
        self._deps: dict[str, tuple[list[str], list[str]]] = {}
        self._skip: dict[str, set[str]] = {}                  # 見 _unpicked()
        self._walked: dict[str, tuple[set[str], set[str]]] = {}
        self._verified = {p.key: p.verified for p in session.scalars(select(Parameter))}
        self._versions = self._load_versions()
        self._pin: pd.Timestamp | None = None               # 見 pinned()
        self._raw_cache: dict[str, pd.Series] = {}           # 序列代碼 → 原始值（和固定合約視圖共用）
        self._views: dict[pd.Timestamp, IndicatorEngine] = {}
        self._summaries: dict[tuple[str, date], dict] | None = None
        self._shared: _Shared | None = None
        self._estimating = False                              # 見 estimating()
        self._filled: dict[str, dict[pd.Timestamp, dict]] = {}   # 暫估視圖裡每條序列補了哪些期間、怎麼補的
        self._fills: dict[str, pd.Series] = {}                   # 暫估視圖裡補好的序列
        self._estimator: IndicatorEngine | None = None
        # shared=False：用的是一份臨時改過的配置（問答的 calc 加了一條臨時公式），不碰請求之間共用的那份結果
        if shared and as_of is None and vintage is None and not (self.scenario.parameters or self.scenario.shifts
                                                                  or self.scenario.ranged):
            self._attach_shared()

    def _attach_shared(self) -> None:
        """看的是「現在的數據、沒有情境」時，計算結果在請求之間共用：每個頁面請求都要算上百個指標，
        數據和參數沒變時直接用上一次的結果。任何數據寫入或修訂、參數改版、配置重新載入都會換一份新的。
        歷史時點（as_of）、按期（vintage）、情境推演的引擎每次的輸入都不同，不共用。

        共用的字典在多個請求之間同時讀寫：每個值都是算完整之後一次放進去的，讀到的要麼沒有、要麼是完整的。"""
        global _shared
        params = tuple((k, tuple(f.index), tuple(f["value"])) for k, f in sorted(self._versions.items()))
        key = (data_fingerprint(self.session, sorted(self.cfg.series)), params, tuple(sorted(self._verified.items())))
        with _shared_lock:
            if _shared is None or _shared.cfg is not self.cfg or _shared.key != key:
                _shared = _Shared(self.cfg, key, step=set(self.cfg.parameters))
            shared = _shared
        self._computed, self._step, self._raw_cache = shared.computed, shared.step, shared.raw
        self._ends = shared.ends
        self._summaries = shared.summaries
        self._shared = shared

    # ------------------------------ 輸入 ------------------------------
    def _load_versions(self) -> dict[str, pd.DataFrame]:
        stmt = select(ParameterVersion).order_by(ParameterVersion.id)
        if self.as_of is not None:
            stmt = stmt.where(ParameterVersion.created_at <= self.as_of)
        effective: dict[str, dict[date, ParameterVersion]] = {}
        for v in self.session.scalars(stmt):
            effective.setdefault(v.key, {})[v.valid_from] = v       # 同一生效日期，id 大的覆蓋
        return {key: pd.DataFrame(
            [{"valid_from": pd.Timestamp(d), "value": v.value, "note": v.note} for d, v in sorted(rows.items())]
        ).set_index("valid_from") for key, rows in effective.items()}

    def parameter_values(self, key: str) -> pd.Series:
        if key in self.scenario.parameters:
            return pd.Series([float(self.scenario.parameters[key])], index=pd.DatetimeIndex([pd.Timestamp(EPOCH)]))
        frame = self._versions.get(key)
        return frame["value"].astype(float) if frame is not None else _empty()

    def _shifted(self, name: str, values: pd.Series, like: pd.DatetimeIndex | None = None) -> pd.Series:
        """套用情境裡針對 name 的加減。like：判斷「是不是一期一個數」時看的日期（不給就看 values 自己的）。"""
        out = values + self.scenario.shifts.get(name, 0.0)
        # 按期間攤算只用於真的一期一個數的（日期都在月初）。引用了月度官價的日度指標（例如到岸成本）
        # 頻率算月度，但每天都有值：照日度處理，區間內加足、區間外不動
        dates = values.index if like is None else like
        periodic = (self.cfg.has(name) and self.cfg.frequency_of(name) in PERIODIC
                    and bool(len(dates)) and bool((dates.day == 1).all()))
        for r in self.scenario.ranged:
            if r.target != name or not len(out):
                continue
            if periodic:
                out = out + r.delta * _overlap_share(out.index, self.cfg.frequency_of(name), r.date_from, r.date_to)
                continue
            mask = out.index >= pd.Timestamp(r.date_from)
            if r.date_to is not None:
                mask &= out.index <= pd.Timestamp(r.date_to)
            out = out + np.where(mask, r.delta, 0.0)
        return out

    def series_values(self, code: str) -> pd.Series:
        """一條原始序列的值（已套用情境）。固定合約視圖（pinned）下，曲線序列換成錨定日那組合約的價格。
        暫估視圖（estimating）下，月度、季度序列缺的期間按規則補上。"""
        if self._pin is not None:
            return self._shifted(code, contracts.pinned_series(self.cfg, code, self._pin, self._raw))
        if self._estimating and self.cfg.series[code].frequency in PERIODIC:
            return self._shifted(code, self._fill(code))
        return self._shifted(code, self._raw(code))

    # ------------------------------ 暫估 ------------------------------
    def estimating(self) -> IndicatorEngine:
        """暫估視圖：月度、季度序列缺數的期間補上之後再算。只用來顯示「如果把缺的用舊數頂上，結果是多少」，
        不進信號、回測和歷史曲線。補法（見 _fill）：登記了替代序列（releases.yaml 的 fallback）的用替代序列那一期的數；
        否則沿用上一期（最多 releases.max_carry 期；月度總量按日均沿用）。最新的數之後只補到今天所在的期間。"""
        if self._estimating:
            return self
        if self._estimator is None:
            view = copy.copy(self)            # 共用已載入的數據和分組緩存
            view._estimating, view._computed, view._step, view._views = True, {}, set(self.cfg.parameters), {}
            view._ends = {}
            view._summaries, view._shared, view._filled, view._fills, view._estimator = None, None, {}, {}, None
            self._estimator = view
        return self._estimator

    def _today(self) -> date:
        return self.as_of.date() if self.as_of else date.today()

    def _fill(self, code: str) -> pd.Series:
        from . import releases
        if code in self._fills:
            return self._fills[code]
        s = self.cfg.series[code]
        values = self._raw(code)
        if values.empty:
            return values
        freq = "Q" if s.frequency == "quarterly" else "M"
        by_period = pd.Series(values.to_numpy(dtype=float), index=values.index.to_period(freq))
        by_period = by_period[~by_period.index.duplicated(keep="last")]
        rule = releases.rule_for(self.cfg, code)
        fallback = pd.Series(dtype=float)
        if rule is not None and rule.fallback:
            raw = self._raw(rule.fallback)
            fallback = pd.Series(raw.to_numpy(dtype=float), index=raw.index.to_period(freq))
            fallback = fallback[~fallback.index.duplicated(keep="last")]    # 同一期存了兩個日子的取後一個，和主序列一樣
        last = pd.Timestamp(self._today()).to_period(freq)     # 只補到今天所在的期間
        total = s.kind == "flow" and "/d" not in s.unit        # 月度總量（萬噸 / 月）：沿用的是日均，不是總量
        filled: dict[pd.Timestamp, dict] = {}
        out = by_period.copy()
        for period in pd.period_range(by_period.index.min(), max(last, by_period.index.max()), freq=freq):
            if period in by_period.index:
                continue
            if period in fallback.index:
                out[period] = fallback[period]
                filled[period.to_timestamp()] = {"how": "fallback", "from": rule.fallback}       # type: ignore[union-attr]
                continue
            for back in range(1, self.cfg.releases.max_carry + 1):
                source = period - back
                if source in by_period.index:
                    scale = period.days_in_month / source.days_in_month if total and freq == "M" else 1.0
                    out[period] = by_period[source] * scale
                    filled[period.to_timestamp()] = {"how": "carry", "from": str(source), "scaled": scale != 1.0}
                    break
        self._filled[code] = filled
        out = out.sort_index()
        self._fills[code] = pd.Series(out.to_numpy(), index=out.index.to_timestamp(), name=code)
        return self._fills[code]

    def estimate_info(self, code: str) -> dict | None:
        """月度、季度指標的「暫估」：正式值缺的期間裡，補上缺項之後算得出來的那些。

        只給「有真數」的期間：至少有一項有那一期的數，或者缺的每一項都有替代序列那一期的數（全靠沿用上一期
        湊出來的不算暫估，那只是把上個月再抄一遍）。回傳
          periods   {期間第一天: {"value": 暫估值, "missing": [缺的序列…], "filled": [怎麼補的…]}}
          pending   正式值最新一期之後的那一期如果已經有一項真數：缺什麼、各自什麼情況、暫估值（補不出來時為 None）
        不是月度、季度指標，或者沒有缺項：回傳 None。"""
        from . import releases
        if code not in self.cfg.indicators or self.cfg.frequency_of(code) not in PERIODIC or self._pin is not None:
            return None
        leaves = self.dependencies(code)[0]
        if not leaves or any(self.cfg.series[c].frequency not in PERIODIC for c in leaves):
            return None                    # 輸入裡有日度、周度序列（例如官價 + 日度價格）：結果是按天的，沒有「缺一期」
        frequency = self.cfg.frequency_of(code)
        freq = "Q" if frequency == "quarterly" else "M"
        official = self.compute(code)
        est_engine = self.estimating()
        estimated = est_engine.compute(code)
        today = self._today()
        cap = pd.Timestamp(_period_start(today, frequency))
        # 每條序列按它自己的頻率看「有沒有那一期」（月度指標裡的季度序列，一個季度的數管三個月）
        own = {c: "Q" if self.cfg.series[c].frequency == "quarterly" else "M" for c in leaves}
        have = {c: set(self._raw(c).index.to_period(own[c])) for c in leaves}

        def describe(ts: pd.Timestamp) -> tuple[list[dict], list[dict]]:
            missing, filled = [], []
            for c in leaves:
                period = ts.to_period(own[c])
                if period in have[c]:
                    continue
                last = max((p for p in have[c] if p < period), default=None)
                st = (releases.status(self.cfg, c, releases.month_start(ts.date()), today)
                      if frequency == "monthly" else None)
                item = {"code": c, "name_zh": self.cfg.series[c].name_zh,
                        "last_period": str(last) if last is not None else None,
                        "release": st.to_dict() if st else None}
                how = est_engine._filled.get(c, {}).get(period.to_timestamp())
                if how:
                    item["filled"] = how
                    filled.append(item)
                missing.append(item)
            return missing, filled

        def real(missing: list[dict], filled: list[dict]) -> bool:
            # 有一項是那一期的真數；或者缺的每一項都有替代序列那一期的真數。只靠沿用上一期湊出來的不算
            return len(missing) < len(leaves) or (len(filled) == len(missing)
                                                  and all(f["filled"]["how"] == "fallback" for f in filled))

        periods: dict[str, dict] = {}
        for ts in estimated.index.difference(official.index):
            if ts > cap:
                continue
            missing, filled = describe(ts)
            if not missing or not real(missing, filled):       # 沒有缺項 / 全是沿用上一期的（沒有一項是真數）
                continue
            periods[ts.date().isoformat()] = {"value": float(estimated[ts]), "missing": missing, "filled": filled,
                                              "how": self._how(filled)}
        pending = None
        done = official[official.index <= cap]
        after = pd.period_range(done.index[-1].to_period(freq) + 1, cap.to_period(freq), freq=freq) if len(done) else []
        for period in reversed(after):         # 正式值之後、已經有真數的最新一期（中間隔著不發佈的月份也不會卡住）
            nxt = period.to_timestamp()
            missing, filled = describe(nxt)
            if not missing or not real(missing, filled):
                continue
            key = nxt.date().isoformat()
            label = releases.label(nxt.date()) if frequency == "monthly" else f"{nxt.year} 年 {nxt.quarter} 季度"
            names = "；".join(f"{m['name_zh']}（{(m['release'] or {}).get('short') or '還沒有'}）" for m in missing)
            states = {(m["release"] or {}).get("state") for m in missing}
            final = states == {releases.SKIPPED}
            pending = {"period": key, "label": label, "missing": missing,
                       "estimate": periods[key]["value"] if key in periods else None,
                       "late": releases.LATE in states,
                       # 缺的都是「這個月本來就不發佈」的：不會有正式值，暫估就是能看到的全部
                       "final": final,
                       "text": f"{label}{'沒有正式值' if final else '還不能完整計算'}，缺：{names}",
                       "how": periods[key]["how"] if key in periods else None}
            break
        if not periods and pending is None:
            return None
        return {"frequency": frequency, "periods": periods, "pending": pending}

    def _how(self, filled: list[dict]) -> str:
        """暫估是怎麼補的，給人看的一句話。"""
        parts = []
        for f in filled:
            how = f["filled"]
            if how["how"] == "fallback":
                parts.append(f"{f['name_zh']}改用「{self.cfg.series[how['from']].name_zh}」")
            else:
                parts.append(f"{f['name_zh']}沿用 {how['from']} 的{'日均量' if how.get('scaled') else '數'}")
        return "；".join(parts)

    def _raw(self, code: str) -> pd.Series:
        """一條序列的原始值。第一次調用時把所有數據點按序列分組一次，之後直接取（不再每次篩整張表）。"""
        if "" not in self._raw_cache:                                   # "" 是「已經分組過」的標記
            groups = self._all_points().groupby("series_code", sort=False)
            grouped = {str(name): to_series(part, str(name)) for name, part in groups}
            grouped[""] = pd.Series(dtype=float)
            self._raw_cache.update(grouped)          # 一次放進去：共用時別的請求不會讀到分了一半的結果
        cached = self._raw_cache.get(code)
        return cached.copy() if cached is not None else pd.Series(dtype=float, index=pd.DatetimeIndex([]), name=code)

    def pinned(self, anchor: pd.Timestamp) -> IndicatorEngine:
        """固定合約視圖：每條曲線的 Mn 都換成 anchor 那天的 Mn 合約在各天的價格（見 contracts.py）。

        共用已載入的數據，不重新查庫。用來算「同一組合約」的變化，換月不會造成跳動。
        """
        if self._pin is not None:
            raise ValueError("固定合約視圖不能再固定一次")
        if anchor not in self._views:
            view = copy.copy(self)            # 共用已載入的數據和分組緩存
            view._pin, view._computed, view._step, view._views = anchor, {}, set(self._step), {}
            view._ends = dict(self._ends)
            view._summaries, view._shared = None, None     # 固定合約的結果不能混進共用的結果
            self._views[anchor] = view
        return self._views[anchor]

    def adjusted_series(self, code: str) -> tuple[pd.Series, int]:
        """換月調整後的價格（比例調整，最新值等於原始值）和沒能調整的換月次數。非曲線序列原樣返回。"""
        return contracts.adjusted_prices(self.cfg, code, self.series_values)

    def view_values(self, code: str) -> pd.Series:
        """計價視角的值。固定合約視圖下，固定用錨定日那天的計價合約。"""
        values, _ = contracts.view_series(self.cfg, self.cfg.views[code], self._raw, anchor=self._pin)
        return self._shifted(code, values)

    def views_used(self, code: str) -> list[str]:
        """名字（指標）直接或間接用到的計價視角。"""
        if code in self.cfg.views:
            return [code]
        if code not in self.cfg.indicators:
            return []
        found: list[str] = []
        for name in fx.names(self.cfg.indicators[code].formula):
            found += self.views_used(name)
        return list(dict.fromkeys(found))

    def _direct_series(self, code: str) -> list[str]:
        """指標直接用到的序列（不含經計價視角間接用到的曲線月份：那些不按曲線換月，而按計價月份切換）。"""
        found: list[str] = []
        for name in fx.names(self.cfg.indicators[code].formula):
            if name in self.cfg.indicators:
                found += self._direct_series(name)
            elif name in self.cfg.series:
                found.append(name)
        return list(dict.fromkeys(found))

    def rolled_curves(self, code: str) -> list[str]:
        """名字（序列或指標）直接依賴的、有換月規則的曲線。"""
        names = self._direct_series(code) if code in self.cfg.indicators else [code]
        found = [m.curve.code for m in (contracts.member(self.cfg, n) for n in names) if m is not None]
        return list(dict.fromkeys(found))

    def values(self, name: str) -> pd.Series:
        """一個序列、計價視角或指標的值。"""
        if name in self.cfg.views:
            return self.view_values(name)
        return self.compute(name) if name in self.cfg.indicators else self.series_values(name)

    def _all_points(self) -> pd.DataFrame:
        if self._points is None:
            codes = sorted(self.cfg.series)
            points = (load_points(self.session, codes, as_of=self.as_of) if self.as_of is not None
                      else load_points_cached(self.session, codes))
            if self.vintage is not None:
                points = self._apply_vintages(points)
            self._points = points
        return self._points

    def _apply_vintages(self, points: pd.DataFrame) -> pd.DataFrame:
        """按期保存的序列換成 self.vintage 那天之前發佈的最新一期。

        只換「那天已經有期記錄」的序列：在它第一期之前的日子，不知道當時發佈的是什麼，沿用主表的數字（近似），
        不憑空編造期號。"""
        from .ingest import vintage_points
        from .models import ObservationVintage
        vintage = self.vintage
        vintaged = [c for c, s in self.cfg.series.items() if s.vintaged]
        if vintage is None or not vintaged:
            return points
        first = dict(self.session.execute(select(ObservationVintage.series_code, func.min(ObservationVintage.vintage))
                                          .where(ObservationVintage.series_code.in_(vintaged))
                                          .group_by(ObservationVintage.series_code)).all())
        covered = [c for c, d in first.items() if d <= vintage]
        if not covered:
            return points
        replaced = vintage_points(self.session, covered, vintage)
        kept = points[~points["series_code"].isin(covered)]
        return pd.concat([kept, replaced], ignore_index=True)

    def vintage_first(self, code: str) -> date | None:
        """序列最早的一期。"""
        from .models import ObservationVintage
        return self.session.scalar(select(func.min(ObservationVintage.vintage))
                                   .where(ObservationVintage.series_code == code))

    def vintage_covered(self, name: str) -> bool | None:
        """name（序列或指標）用到的按期保存序列，在 self.vintage 那天是否都已經有期記錄。不用按期序列時回 None。"""
        from .models import ObservationVintage
        names = self.dependencies(name)[0] if name in self.cfg.indicators else [name]
        vintaged = [n for n in names if n in self.cfg.series and self.cfg.series[n].vintaged]
        if not vintaged:
            return None
        if self.vintage is None:
            return False
        first = dict(self.session.execute(select(ObservationVintage.series_code, func.min(ObservationVintage.vintage))
                                          .where(ObservationVintage.series_code.in_(vintaged))
                                          .group_by(ObservationVintage.series_code)).all())
        return all(c in first and first[c] <= self.vintage for c in vintaged)

    def dependencies(self, code: str) -> tuple[list[str], list[str]]:
        """一個指標最終依賴的全部（原始序列, 參數）。"""
        if code not in self._deps:
            series: list[str] = []
            params: list[str] = []
            for name in fx.names(self.cfg.indicators[code].formula):
                if name in self.cfg.indicators:
                    sub_series, sub_params = self.dependencies(name)
                    series += sub_series
                    params += sub_params
                elif name in self.cfg.series:
                    series.append(name)
                elif name in self.cfg.views:
                    view = self.cfg.views[name]
                    series += [f"{view.curve}_M{n}" for n in contracts.view_months_needed(self.cfg, view)]
                else:
                    params.append(name)
            self._deps[code] = (list(dict.fromkeys(series)), list(dict.fromkeys(params)))
        return self._deps[code]

    def _unpicked(self, code: str) -> set[str]:
        """這個指標（連同它下面各層）裡現在用不到的名字（按參數現在的值）：pick(k, …) 沒被選中的可選項、
        gate(x, 開關) 開關是 0 的 x。它們沒有數不算缺輸入：例如某個油種配比是 0，或者原料成本選了「手填貼水」，
        數據商的評估價有沒有都不影響。"""
        def now(name: str) -> float | None:          # 今天生效的值：以後才生效的版本不算「現在」
            return self.value_at(name, self._today()) if name in self.cfg.parameters else None

        def walk(name: str) -> tuple[set[str], set[str]]:           # (用得到的, 全部的) 序列和參數
            if name not in self.cfg.indicators:
                return {name}, {name}
            if name not in self._walked:
                self._walked[name] = walk_indicator(name)
            return self._walked[name]

        def walk_indicator(name: str) -> tuple[set[str], set[str]]:
            formula = self.cfg.indicators[name].formula
            off = fx.inactive_names(formula, now)
            used: set[str] = set()
            every: set[str] = set()
            for child in fx.names(formula):
                child_used, child_every = walk(child)
                every |= child_every
                if child not in off:
                    used |= child_used
            return used, every

        if code not in self._skip:
            # 只管用到 pick 的指標（煉廠模型的進料配比）。只用 gate 的（已退出協議的成員不再計入的合計）不管：
            # 退出之前的那些月份照樣要它的數，缺了還是缺，要列出來（第一輪審計 H10 定的，有測試；
            # 第十輪審計 M1 提過，沒改）
            if fx.calls_anywhere(self.cfg, code, "pick"):
                used, every = walk(code)
                self._skip[code] = every - used
            else:
                self._skip[code] = set()
        return self._skip[code]

    def missing_series(self, code: str) -> list[str]:
        if self._have is None:                    # 有數據的序列：數據不變就不變，只算一次（原來每個指標都掃全部數據點）
            shared = self._shared
            if shared is not None and shared.have is not None:
                self._have = shared.have
            else:
                self._have = set(self._all_points()["series_code"].unique())
                if shared is not None:
                    shared.have = self._have
        skip = self._unpicked(code)
        return [s for s in self.dependencies(code)[0] if s not in self._have and s not in skip]

    def missing_parameters(self, code: str) -> list[str]:
        skip = self._unpicked(code)
        return [p for p in self.dependencies(code)[1]
                if p not in self._versions and p not in self.scenario.parameters and p not in skip]

    def unverified_parameters(self, code: str) -> list[str]:
        skip = self._unpicked(code)               # 配比是 0 的油種、沒選中的口徑用到的參數：現在不影響結果，不算
        return [p for p in self.dependencies(code)[1] if not self._verified.get(p, False) and p not in skip]

    def _constant(self, name: str) -> float | None:
        """參數從頭到尾只有一個值時回這個值；有過別的值、沒有值、或者不是參數：None。"""
        if name not in self.cfg.parameters:
            return None
        values = self.parameter_values(name)
        if values.empty or not bool((values == values.iloc[0]).all()):
            return None
        return float(values.iloc[0])

    # ------------------------------ 計算 ------------------------------
    def compute(self, code: str) -> pd.Series:
        if code in self._computed:
            return self._computed[code]
        if code not in self.cfg.indicators:
            raise KeyError(f"沒有名為 {code} 的指標")
        ind = self.cfg.indicators[code]
        env: dict[str, pd.Series] = {}
        tolerance: dict[str, int] = {}
        # 一直用不到的輸入不算：gate(x, 開關) 的開關自始至終是 0、pick 的序號從沒變過時沒選中的那幾個。
        # 結果一樣（gate 在開關是 0 的日子本來就不看 x），省掉一長串計算：例如進料配比裡配比是 0 的油種
        unused = (fx.inactive_names(ind.formula, self._constant)
                  if fx.calls(ind.formula, "gate") or fx.calls(ind.formula, "pick") else set())
        for name in fx.names(ind.formula):
            if name in unused:
                env[name], tolerance[name] = _empty(), 0
            elif name in self.cfg.indicators:
                env[name] = self.compute(name)
                tolerance[name] = ind.ffill_limit
            elif name in self.cfg.series:
                env[name] = self.series_values(name)
                tolerance[name] = max(ind.ffill_limit, self.cfg.series[name].resolved_valid_days)
            elif name in self.cfg.views:
                env[name] = self.view_values(name)
                tolerance[name] = ind.ffill_limit
            else:
                env[name] = self.parameter_values(name)

        # 只寫在 gate(x, 開關) 第一個參數裡的名字，沒有數也不算「缺輸入」：gate 的用處就是開關為 0 的日子不看 x
        # （例如已退出協議的成員，配額、產量從來沒填過）。它在那些日子記 0；開關不是 0 的日子照樣沒有結果。
        # 同一個名字在 gate 外面也用到時，空值照常傳下去，那幾天沒有結果，和原來一樣
        # before_start(x, v) 裡的名字同理：x 還沒有數的日子按 v 算，從來沒有數也一樣
        # pick(k, a, b, …) 的可選項同理：沒被選中的那幾個從來沒有數也照算（選中的那個沒有數，那幾天就沒有結果）
        gated = (set(fx.names_inside(ind.formula, "gate")) | set(fx.names_inside(ind.formula, "before_start"))
                 | set(fx.names_inside(ind.formula, "pick", first=1, last=None))
                 # curve_at(n, M1, M2, …) 的各個合約同理：n 沒有落到的遠月從來沒有數也照算
                 | set(fx.names_inside(ind.formula, "curve_at", first=1, last=None)))
        # 用不到的輸入不決定結果落在哪些日子：剩下的全是參數時，結果和參數一樣是階梯函數
        # （不然日期集是空的，整條沒有數）。
        # 上面那幾種函數裡從來沒有數的名字也一樣：before_start(x, 參數) 的 x 還沒有數，結果就是那個參數
        dynamic = [name for name in env if name not in self._step and name not in unused
                   and not (name in gated and env[name].empty)]
        if not dynamic:
            self._step.add(code)
        if any(values.empty for name, values in env.items() if name not in gated):
            result = _empty()
        else:
            index = pd.DatetimeIndex([])
            for name in dynamic or env:
                # 階梯函數「從這天起沒有結果」的日子也是它的一個台階：不算進去的話，上一層在那一天沒有點，
                # 前一段的結果會被沿用過去
                index = index.union(self._stepped(name, env[name]).index if name in self._step else env[name].index)
            anchors = pd.DatetimeIndex([])
            averaged: frozenset[str] = frozenset()
            if fx.calls(ind.formula, "month_avg") and len(index):
                # month_avg 的結果記在每月 1 日：1 日是周末、假日時輸入裡沒有這一天，參數對不上會整月沒有結果
                starts = pd.DatetimeIndex(index.to_period("M").unique().to_timestamp())
                anchors = starts.difference(index)          # 只為了記結果加進來的 1 日：輸入在這一天本來沒有數
                index = index.union(starts)
                averaged = fx.names_only_inside(ind.formula, "month_avg")
            aligned = {}
            for name, values in env.items():
                if name in self._step:
                    aligned[name] = self._stepped(name, values).reindex(index, method="ffill")
                elif name in self.cfg.series and self.cfg.series[name].frequency in PERIODIC:
                    # 月度、季度的數只用於它自己那個期間，不沿用到下一期：幾條序列更新到的月份不一樣時，
                    # 不會拿不同月份的數相加減。最新一期缺數時的「暫估」另算（見 estimating / estimate_info）
                    aligned[name] = _within_period(values, index, self.cfg.series[name].frequency)
                elif (period := self._period_of(name, values)) is not None:
                    # 本身是月度、季度的指標（一期一個數）和月度序列一個規矩：只用於自己那一期
                    aligned[name] = _within_period(values, index, period)
                elif tolerance[name]:
                    aligned[name] = values.reindex(index, method="ffill",
                                                   tolerance=pd.Timedelta(days=tolerance[name]))
                    if self._yearly(name):
                        aligned[name] = _within_year(values, index, aligned[name])
                else:
                    aligned[name] = values.reindex(index)
                if len(anchors) and name in averaged and name not in self._step:
                    # 月均只算這個月自己的數：上個月最後一個值（周度的數管 7 天）不能沿用到加進來的 1 日，
                    # 再被算進這個月的平均
                    aligned[name] = aligned[name].where(~index.isin(anchors))
            raw = fx.evaluate(ind.formula, aligned).replace([np.inf, -np.inf], np.nan)
            result = self._shifted(code, raw.dropna())
            if code in self._step and bool(raw.isna().any()):
                # 階梯函數在某個參數版本起算不出來了（例如 gate(配比 × 價格, 配比)：配比從 0 改成 0.3，價格卻沒有數）。
                # 光把那一天丟掉的話，前一個版本的結果（0）會被一直沿用下去，缺數據看起來像成本是 0
                self._ends[code] = raw.index[raw.isna()]
        self._computed[code] = result.rename(code)
        return self._computed[code]

    def _stepped(self, name: str, values: pd.Series) -> pd.Series:
        """階梯函數取值用的樣子：在「從這天起沒有結果」的日子上補一個空值，往後沿用時就沿用不過去。"""
        ends = self._ends.get(name)
        if ends is None or not len(ends):
            return values
        return pd.concat([values, pd.Series(np.nan, index=ends.difference(values.index))]).sort_index()

    def _period_of(self, name: str, values: pd.Series) -> str | None:
        """一個指標算出來的結果是不是一期一個數，是的話回 monthly / quarterly。看結果本身的日期，不只看頻率：
        引用了月度官價的日度指標頻率也算月度，但每天都有值；月度除以季度的指標頻率算季度，結果卻是每月一個。"""
        if name not in self.cfg.indicators or self.cfg.frequency_of(name) not in PERIODIC or values.empty:
            return None
        if not bool((values.index.day == 1).all()):
            return None
        quarterly = self.cfg.frequency_of(name) == "quarterly" and bool(values.index.month.isin((1, 4, 7, 10)).all())
        return "quarterly" if quarterly else "monthly"

    def value_at(self, name: str, on: date) -> float | None:
        """某個指標或參數在某一天的值。階梯函數取當天生效的值。"""
        values = self.compute(name) if name in self.cfg.indicators else self.parameter_values(name)
        ts = pd.Timestamp(on)
        if name in self._step:
            past = self._stepped(name, values)
            past = past[past.index <= ts]
            return float(past.iloc[-1]) if len(past) and pd.notna(past.iloc[-1]) else None
        return float(values[ts]) if ts in values.index else None

    def value_asof(self, name: str, on: date, tolerance: int) -> tuple[float | None, date | None]:
        """某個指標、計價視角或參數在 on 那天「被上一層公式用到的值」，以及這個值是哪一天的。

        上一層算的時候，下一層當天沒有值就沿用最近 tolerance 天內的（見 compute 的對齊）。所以當天沒有值不等於沒被用到：
        拆解、追溯要顯示的是實際用到的那個數，否則會出現「上一層有結果、下一層卻是空的」。階梯函數取當天生效的值。"""
        if name not in self.cfg.indicators and name not in self.cfg.views:
            value = self.value_at(name, on)
            return value, (on if value is not None else None)
        values = self.compute(name) if name in self.cfg.indicators else self.view_values(name)
        if name in self._step:                    # 只由參數算出來的指標（例如消費稅）：算過才知道它是階梯函數
            value = self.value_at(name, on)
            return value, (on if value is not None else None)
        ts = pd.Timestamp(on)
        if (period := self._period_of(name, values)) is not None:
            # 一期一個數的指標：上一層用的是 on 所在那一期的值（見 compute 裡的 _within_period），不是「最近幾天內的」
            freq = "Q" if period == "quarterly" else "M"
            part = values[values.index.to_period(freq) == ts.to_period(freq)]
        else:
            part = values[(values.index <= ts) & (values.index >= ts - pd.Timedelta(days=tolerance))]
            if self._yearly(name):                # 只在當年有效：上一年的值不沿用到新年（和 compute 的對齊一樣）
                part = part[part.index.year == ts.year]
        if part.empty:
            return None, None
        return float(part.iloc[-1]), part.index[-1].date()

    def _yearly(self, name: str) -> bool:
        return name in self.cfg.indicators and self.cfg.indicators[name].valid_within == "year"

    def summary(self, code: str) -> dict:
        """指標的摘要（最新值、變化、歷史分位）。共用結果時按（指標, 今天）記住：日期變了「最新」也會變。"""
        today_key = (code, self._today())
        if self._summaries is not None and today_key in self._summaries:
            return dict(self._summaries[today_key])
        out = self._summary(code)
        if self._summaries is not None:
            self._summaries[today_key] = out
        return dict(out)

    def _summary(self, code: str) -> dict:
        ind = self.cfg.indicators[code]
        every = self.compute(code)
        # 「最新值」只看已經發生的期間；日期在今天之後的值是預測，不算最新（as_of 視圖以 as_of 那天為今天）
        today = pd.Timestamp(self._today())
        # 只由參數算出來的指標（例如消費稅）也一樣：還沒生效的參數版本不是現值
        values = every[every.index <= today] if not every.empty else every
        missing_series, missing_params = self.missing_series(code), self.missing_parameters(code)
        if code in self._step and len(values) and pd.isna(self._stepped(code, values)[:today].iloc[-1]):
            # 階梯函數現在這一段算不出來（見 compute 裡的 _ends）：更早那一段的結果不是現值
            values = values.iloc[:0]
            status = "missing_parameter" if missing_params else "missing_data" if missing_series else "no_overlap"
        elif len(every):
            status = "ok"
        elif missing_params:
            status = "missing_parameter"
        elif missing_series:
            status = "missing_data"
        else:
            status = "no_overlap"
        out = {"code": code, "name_zh": ind.name_zh, "module": ind.module, "group": ind.group, "unit": ind.unit,
               "formula": ind.formula, "notes": ind.notes, "model": ind.model, "hidden": ind.hidden,
               "frequency": self.cfg.frequency_of(code),
               "status": status, "missing_series": missing_series, "missing_parameters": missing_params,
               "unverified_parameters": self.unverified_parameters(code), "n": int(len(every)),
               # 按日期判斷，不按個數：階梯函數現在這一段算不出來時 values 被清空了，按個數比會把更早那一段的日期
               # （1900-01-01）當成「預測到哪天」
               "forecast_until": every.index[-1].date().isoformat() if len(every) and every.index[-1] > today else None,
               "last_date": None, "last_value": None, "chg_1d": None, "chg_5d": None, "chg_20d": None,
               "roll_adjusted": bool(self.rolled_curves(code)), "chg_unadjusted": [],
               "percentile_1y": None}
        out["pending"] = None
        if out["frequency"] in PERIODIC and code not in self._step and not self._estimating:
            info = self.estimate_info(code)
            out["pending"] = info["pending"] if info else None       # 最新一期還不能完整計算：缺什麼、暫估多少
        if len(values):
            last = float(values.iloc[-1])
            out["last_date"], out["last_value"] = values.index[-1].date().isoformat(), last
            out.update(self._changes(code, values))
            window = values[values.index >= values.index[-1] - pd.Timedelta(days=365)]
            if len(window) >= MIN_OBS_FOR_PERCENTILE:
                out["percentile_1y"] = float((window <= last).mean() * 100)
        return out

    def _changes(self, code: str, values: pd.Series) -> dict:
        """日 / 5 日 / 20 日變化。依賴期貨曲線的指標按「同一組合約」對比，換月不算進變化。

        同一組合約取不到（例如 M12 往回 20 天要 M13）時退回直接相減，並在 chg_unadjusted 裡標出是哪幾個。
        """
        last, end = float(values.iloc[-1]), values.index[-1]
        curves = self.rolled_curves(code)
        out: dict = {"roll_adjusted": bool(curves) or bool(self.views_used(code)), "chg_unadjusted": []}
        pinned = None
        for key, back in (("chg_1d", 1), ("chg_5d", 5), ("chg_20d", 20)):
            if len(values) <= back:
                continue
            start = values.index[-1 - back]
            out[key] = last - float(values.iloc[-1 - back])
            rolled = [c for c in curves
                      if contracts.rolls_between(contracts.roll_of(self.cfg.curves[c]), start.date(), end.date())]
            rolled += [v for v in self.views_used(code)                 # 計價月份切換了（例如跨月）
                       if contracts.view_target(self.cfg.views[v], start.date())
                       != contracts.view_target(self.cfg.views[v], end.date())]
            if not rolled:
                continue
            if pinned is None:
                view = self.pinned(end)
                pinned = view.compute(code) if code in self.cfg.indicators else view.series_values(code)
            if start in pinned.index and end in pinned.index:
                out[key] = float(pinned[end]) - float(pinned[start])
            else:
                out["chg_unadjusted"].append(key)
        return out

    # ------------------------------ 追溯 ------------------------------
    def trace(self, name: str, on: date, _tolerance: int = 0) -> dict:
        """把某一天的值拆成一棵樹：指標 → 子指標 / 參數版本 / 原始數據點（含來源和所在格子）。"""
        if name in self.cfg.parameters:
            return self._trace_parameter(name, on)
        if name in self.cfg.series:
            return self._trace_series(name, on, _tolerance)
        if name in self.cfg.views:
            return self._trace_view(name, on, _tolerance)
        ind = self.cfg.indicators[name]
        # 上一層沿用了這個指標前幾天的值時（當天它自己沒有值），按實際用到的那一天往下拆
        value, used = self.value_asof(name, on, _tolerance)
        day = used or on
        # gate 的開關那天是 0、pick 沒選中的可選項：那天沒用到，不往下拆（否則是一串空節點）
        off = fx.inactive_names(ind.formula, lambda n: self.value_at(n, day) if n in self.cfg.parameters else None)
        node: dict[str, Any] = {"kind": "indicator", "code": name, "name_zh": ind.name_zh, "unit": ind.unit,
                "formula": ind.formula, "value": value,
                "children": [self.trace(child, day, self._trace_tolerance(ind, child))
                             for child in fx.names(ind.formula) if child not in off]}
        notes = []
        if used is not None and used != on:
            notes.append(f"當天無值，沿用 {used.isoformat()} 的值")
        if value is None and _tolerance and self._yearly(name):
            # 幾天內有值、但是上一年的：說清楚為什麼沒有沿用，不然看起來像漏了數
            earlier = self.compute(name)
            earlier = earlier[(earlier.index <= pd.Timestamp(on))
                              & (earlier.index >= pd.Timestamp(on) - pd.Timedelta(days=_tolerance))]
            if len(earlier):
                notes.append(f"只在當年有效，不沿用上一年 {earlier.index[-1].date().isoformat()} 的值")
        delta = self._scenario_delta(name, day)
        if value is not None and delta:
            notes.append(f"含情境調整 {delta:+g}（公式算出來是 {value - delta:g}）")
        if fx.uses_window(ind.formula):
            notes.append("公式含 lag / ma / diff，結果還用到了更早日期的值，下面只列出當天的輸入")
        if notes:
            node["note"] = "；".join(notes)
        return node

    def _scenario_delta(self, name: str, on: date) -> float:
        """情境在 on 那天給 name（序列或指標）加了多少。沒有情境、或情境沒有動它：0。"""
        # 只拿一天去問的話，on 正好是 1 日時，每天都有值的指標（引用了月度官價的到岸成本）會被當成一期一個數、
        # 區間調整按天數攤：追溯顯示的就和實際算的不一樣。所以按它真實的日期判斷
        if not self.scenario.ranged or not any(r.target == name for r in self.scenario.ranged):
            like = None
        elif name in self.cfg.indicators:
            like = pd.DatetimeIndex(self.compute(name).index)
        elif name in self.cfg.series:
            like = pd.DatetimeIndex(self._raw(name).index)
        else:
            like = None
        point = pd.Series([0.0], index=pd.DatetimeIndex([pd.Timestamp(on)]))
        return float(self._shifted(name, point, like if like is not None and len(like) else None).iloc[0])

    def _trace_parameter(self, key: str, on: date) -> dict:
        node = self._trace_parameter_base(key, on)
        if key in self.scenario.parameters:        # 情境把這個參數換掉了：顯示計算實際用的值，上下層才對得上
            original = node["value"]
            node["value"] = float(self.scenario.parameters[key])
            node["note"] = ("情境把這個參數換成了 " + f"{node['value']:g}"
                            + (f"（原來是 {original:g}）" if original is not None else "（原來沒有數值）"))
        return node

    def _trace_parameter_base(self, key: str, on: date) -> dict:
        p = self.cfg.parameters[key]
        node: dict[str, Any] = {"kind": "parameter", "code": key, "name_zh": p.name_zh, "unit": p.unit, "value": None,
                "verified": self._verified.get(key, False)}
        frame = self._versions.get(key)
        past = frame[frame.index <= pd.Timestamp(on)] if frame is not None else None
        if past is None or past.empty:
            node["note"] = "尚未提供數值" if frame is None else "這一天還沒有生效的版本"
            return node
        node.update(value=float(past["value"].iloc[-1]), valid_from=past.index[-1].date().isoformat(),
                    version_note=past["note"].iloc[-1])
        return node

    def _trace_tolerance(self, ind, child: str) -> int:
        if child in self.cfg.series:
            return max(ind.ffill_limit, self.cfg.series[child].resolved_valid_days)
        return ind.ffill_limit

    def _trace_view(self, code: str, on: date, tolerance: int = 0) -> dict:
        view = self.cfg.views[code]
        values, targets = contracts.view_series(self.cfg, view, self._raw)
        asked = on
        _value, used = self.value_asof(code, on, tolerance)
        on = used or on                          # 上一層沿用了前幾天的值：按那一天的計價月份和合約拆
        ts = pd.Timestamp(on)
        target = contracts.view_target(view, on)
        node: dict[str, Any] = {"kind": "view", "code": code, "name_zh": view.name_zh, "unit": self.cfg.unit_of(code),
                "value": float(values[ts]) if ts in values.index else None,
                "contract": contracts.contract_label(target), "curve": view.curve}
        front = contracts.front_ordinal(contracts.roll_of(self.cfg.curves[view.curve]), on)
        n = target - front + 1
        if n >= 1:
            # 計價視角是用曲線的原始價格算的（情境對曲線月份的調整不經過它），下面也顯示原始值
            node["children"] = [self._trace_series(f"{view.curve}_M{n}", on, 0, adjust=False)]
            node["note"] = f"計價月份 {contracts.contract_label(target)}，當天是曲線上的 M{n}"
        else:
            node["note"] = f"計價月份 {contracts.contract_label(target)} 的合約已到期，用它的最後結算價"
        if on != asked:
            node["note"] = f"當天無值，沿用 {on.isoformat()} 的值；" + node["note"]
        return node

    def _trace_series(self, code: str, on: date, tolerance: int, adjust: bool = True) -> dict:
        s = self.cfg.series[code]
        node: dict[str, Any] = {"kind": "series", "code": code, "name_zh": s.name_zh, "unit": s.unit, "value": None}
        points = self._all_points()
        part = points[points["series_code"] == code]
        dates = pd.to_datetime(part["obs_date"])
        ts = pd.Timestamp(on)
        if s.frequency in PERIODIC:               # 月度、季度：取當天所在期間的那個值（和 _within_period 一樣按期間找）
            freq = "Q" if s.frequency == "quarterly" else "M"
            part = part[dates.dt.to_period(freq) == ts.to_period(freq)]
        else:
            part = part[(dates <= ts) & (dates >= ts - pd.Timedelta(days=tolerance))]
        if part.empty:
            node["note"] = "這一天沒有數據"
            return node
        row = part.sort_values("obs_date").iloc[-1]
        batch = self.session.get(ImportBatch, int(row["batch_id"])) if pd.notna(row["batch_id"]) else None
        node.update(value=float(row["value"]), obs_date=row["obs_date"].isoformat(), source_code=row["source_code"],
                    source_ref=row["source_ref"], batch_id=batch.id if batch else None,
                    filename=batch.filename if batch else None)
        if row["obs_date"] != on:
            node["note"] = f"當天無值，沿用 {row['obs_date'].isoformat()} 的值"
        delta = self._scenario_delta(code, row["obs_date"]) if adjust else 0.0
        if delta:                                  # 顯示計算實際用的值（原始值 + 情境調整），上下層才對得上
            node["note"] = "；".join([*([node["note"]] if "note" in node else []),
                                     f"含情境調整 {delta:+g}（原始值 {node['value']:g}）"])
            node["value"] += delta
        return node


def _overlap_share(index: pd.DatetimeIndex, frequency: str, date_from: date, date_to: date | None) -> np.ndarray:
    """月度、季度的一個值代表整個期間（日均量）。區間 [date_from, date_to] 只蓋住期間的一部分時，
    加減量按「重疊天數 ÷ 期間天數」折算：6 月 15 日起 14 天、每天少 30 萬桶 = 6 月的日均少 14/30 × 30 萬桶。
    不折算的話，只看期間第一天落不落在區間裡：月中開始的中斷影響是 0，1 日開始的又被算成整月。"""
    periods = index.to_period("Q" if frequency == "quarterly" else "M")
    starts, ends = periods.start_time.normalize(), periods.end_time.normalize()         # 期間的第一天、最後一天
    lo = np.maximum(starts.to_numpy(), np.datetime64(pd.Timestamp(date_from)))
    hi = ends.to_numpy() if date_to is None else np.minimum(ends.to_numpy(), np.datetime64(pd.Timestamp(date_to)))
    overlap = ((hi - lo) / np.timedelta64(1, "D")).astype(float) + 1
    days = ((ends - starts) / np.timedelta64(1, "D")).to_numpy().astype(float) + 1
    return np.clip(overlap, 0, None) / days


def _period_start(day: date, frequency: str) -> date:
    if frequency == "quarterly":
        return date(day.year, (day.month - 1) // 3 * 3 + 1, 1)
    return date(day.year, day.month, 1)


def _within_year(values: pd.Series, index: pd.DatetimeIndex, carried: pd.Series) -> pd.Series:
    """只在當年有效的指標（每年 1 月 1 日換新的費率）：carried 是已經按天數沿用好的，把跨了年的那些去掉。"""
    if values.empty:
        return carried
    source = pd.Series(values.index, index=values.index).reindex(index, method="ffill")      # 每天沿用的是哪一天的值
    return carried.where(source.dt.year.to_numpy() == index.year)


def _within_period(values: pd.Series, index: pd.DatetimeIndex, frequency: str) -> pd.Series:
    """只在所屬期間有效的序列（例如官價）對齊到日期索引：每天取它所在月 / 季那一期的值，不沿用到下一期。"""
    if values.empty:
        return pd.Series(np.nan, index=index)
    freq = "Q" if frequency == "quarterly" else "M"
    by_period = pd.Series(values.to_numpy(dtype=float), index=values.index.to_period(freq))
    by_period = by_period[~by_period.index.duplicated(keep="last")]
    return pd.Series(by_period.reindex(index.to_period(freq)).to_numpy(), index=index)
