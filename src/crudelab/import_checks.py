"""導入前對數據的檢查（imports.preview_file / commit_batch 用）。

  screen               明顯不能用的點直接去掉：絕對價格正好是 0、data_from 之前、bad_days 裡的；
                       數據商寫錯單位的時段按配置換算（rescale）
  scale_warnings       單位核對：和平台實際採用的值差 20 倍以上
  consistency_warnings 歷史一致性：重新導入同一段歷史時，舊的日子普遍差 10% 以上（篩選條件和上次不一樣）
  quality_warnings     重複報價（repeats.py）、單日錯價（spikes.py）
後兩類以外都只提醒、不擋導入；單位和一致性兩種在收件夾自動導入時不收（見 jobs._import_folder）。
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .ingest import Obs
from .models import Series
from .schema import PRICE_KINDS
from .settings import Settings

LEVEL_KINDS = ("futures", "swap", "spot", "freight", "fx", "stock", "flow", "position")   # 數值本身是量級的類型
SCALE_FACTOR = 20             # 新數據的中位數和庫裡已有數據差這麼多倍以上，多半是單位錯了


def _align_current_period(rows: dict, observations: list[Obs]) -> tuple[list[Obs], list[str]]:
    """「當月」這類 RIC（lseg.period = current）每天給一個數：歸到所屬期間的第一天，一個期間留一個數
    （取這個期間裡最後一天的；期間中途改過的，說明裡寫出來）。其他序列原樣返回。"""
    from dataclasses import replace

    def start(day: date, frequency: str) -> date:
        month = day.month if frequency == "monthly" else 3 * ((day.month - 1) // 3) + 1
        return date(day.year, month, 1)

    current = {code for code, row in rows.items()
               if row.within_period and (row.external_ids or {}).get("lseg_period") == "current"}
    if not current:
        return observations, []
    out: list[Obs] = []
    latest: dict[tuple[str, date], list[Obs]] = {}
    for o in observations:
        if o.series_code not in current:
            out.append(o)
            continue
        key = (o.series_code, start(o.obs_date, rows[o.series_code].frequency))
        latest.setdefault(key, []).append(o)
    notes: list[str] = []
    changed: dict[str, list[str]] = {}
    for (code, period), points in sorted(latest.items()):
        points.sort(key=lambda o: o.obs_date)
        out.append(replace(points[-1], obs_date=period))
        if len({p.value for p in points}) > 1:
            changed.setdefault(code, []).append(f"{period:%Y-%m}")
    periods: dict[str, int] = {}
    for c, _ in latest:
        periods[c] = periods.get(c, 0) + 1
    for code, n in sorted(periods.items()):
        note = f"{code}：每天的「當期」數歸到所屬期間的第一天，共 {n} 期"
        if changed.get(code):
            note += f"；{'、'.join(changed[code][:4])} 期間中途數字變過，取的是期間裡最後一天的"
        notes.append(note)
    return out, notes


def _align_period_start(rows: dict, observations: list[Obs]) -> tuple[list[Obs], list[str]]:
    """月度、季度序列的日期歸到期間第一天（平台的約定：月度數據記在當月 1 日）。
    鋼聯數據終端、統計局這類把月度數據記在月末的，原樣存會和別的月度數據錯開一個月，同比、季節性也會算錯。
    同一個期間裡有幾個日期的（少見），留最後一個。已經在第一天的原樣返回。
    官價（kind = osp）不動：它的日期寫在月中多半是公佈日，而公佈日所在的月份不是它適用的月份
    （11 月初公佈的是 12 月裝船的官價），自動歸位會歸錯，入庫時照舊拒絕。"""
    from dataclasses import replace
    moved: dict[str, date] = {}
    out: dict[tuple[str, date, date | None], Obs] = {}
    plain: list[Obs] = []
    varied: dict[str, set[date]] = {}                    # 同一個期間裡出現過不同的值：這條多半其實是日度數據
    for o in sorted(observations, key=lambda o: o.obs_date):
        row = rows.get(o.series_code)
        if row is None or row.frequency not in ("monthly", "quarterly") or row.kind == "osp":
            plain.append(o)
            continue
        month = o.obs_date.month if row.frequency == "monthly" else 3 * ((o.obs_date.month - 1) // 3) + 1
        start = date(o.obs_date.year, month, 1)
        if start != o.obs_date:
            moved.setdefault(o.series_code, o.obs_date)
        key = (o.series_code, start, o.vintage)
        if key in out and out[key].value != o.value:
            varied.setdefault(o.series_code, set()).add(start)
        out[key] = replace(o, obs_date=start)
    if not moved:
        return observations, []
    code, day = sorted(moved.items())[0]
    notes = [f"{len(moved)} 條月度 / 季度序列在文件裡的日期不是期間第一天（例如 {code} 記在 {day}）："
             "已歸到所屬月份（季度）的第一天，和平台裡其他月度數據對齊"]
    for code, periods in sorted(varied.items()):
        unit = "月" if rows[code].frequency == "monthly" else "季"
        notes.append(f"{code}（{rows[code].name_zh}）在平台裡是{unit}度序列，但文件裡有 {len(periods)} 個期間"
                     f"每個都有幾個不同的值（例如 {min(periods):%Y-%m}）：只留了每個期間最後一天的。"
                     "這條很可能其實是日度數據，先核對它到底是什麼，再決定平台裡該怎麼設")
    return plain + list(out.values()), notes


REUTERS_SOURCES = ("reuters_xls", "reuters_api")     # 「當期」RIC 每天一個數的歸位只對路透的數據做


def screen(session: Session, observations: list[Obs], source_code: str | None = None) -> tuple[list[Obs], list[str]]:
    """去掉文件裡明顯不能用的數據點，回傳（留下的，說明）。預覽和入庫用同一個規則，預覽裡會寫明去掉了什麼：
    - 序列的 data_from 之前的（合約改過規格，見 SeriesDef.data_from）
    - 序列的 bad_days 裡的：核對過是錯的日子
    - 絕對價格正好是 0 的：路透在沒有報價的日子會填 0（例如阿曼期貨 2022 年 6 月連續十幾天是 0）。
      升貼水、官價、比率是 0 是正常的，不去掉；WTI 2020-04-20 的負價也不受影響
    月度、季度序列的日期不在期間第一天的（鋼聯把月度數據記在月末）：歸到期間第一天
    路透「當期」RIC（lseg.period = current）每天一個數的：歸到所屬期間第一天。只對路透來源做：別的來源的官價
    日期寫在月中多半是公佈日，公佈日所在的月份不是它適用的月份，不能自動歸位（入庫時照舊拒絕）
    錯價（bad_days）和 0 價按文件裡原來的日期先去掉，再歸位：否則月內最後一天是 0 時，歸位會先丟掉前面的正常價
    序列配了 rescale 的（數據商在一段時間裡寫錯了單位，例如把百分數寫成小數）：那段時間裡符合條件的值換算後留下"""
    from dataclasses import replace

    from .schema import RescaleRule
    codes = {o.series_code for o in observations}
    rows = {r.code: r for r in session.scalars(select(Series).where(Series.code.in_(codes)))} if codes else {}
    early: dict[str, int] = {}
    zero: dict[str, list[date]] = {}
    bad: dict[str, list[date]] = {}
    scaled: dict[tuple[str, int], list[date]] = {}
    rules = {code: [RescaleRule(**r) for r in row.rescale] for code, row in rows.items() if row.rescale}
    kept = []
    usable = []
    for o in observations:
        row = rows.get(o.series_code)
        if row is not None and row.bad_days and o.obs_date.isoformat() in row.bad_days:
            bad.setdefault(o.series_code, []).append(o.obs_date)
        elif row is not None and row.kind in PRICE_KINDS and o.value == 0:
            zero.setdefault(o.series_code, []).append(o.obs_date)
        else:
            usable.append(o)
    observations = usable
    aligned: list[str] = []
    if source_code is None or source_code in REUTERS_SOURCES:
        observations, aligned = _align_current_period(rows, observations)
    observations, started = _align_period_start(rows, observations)
    aligned += started
    for o in observations:
        row = rows.get(o.series_code)
        if row is not None and row.data_from is not None and o.obs_date < row.data_from:
            early[o.series_code] = early.get(o.series_code, 0) + 1
        elif row is not None and row.bad_days and o.obs_date.isoformat() in row.bad_days:
            bad.setdefault(o.series_code, []).append(o.obs_date)     # bad_days 記的是歸位後的日期（期間第一天）
        else:
            for i, rule in enumerate(rules.get(o.series_code, [])):
                if rule.applies(o.obs_date, o.value):
                    o = replace(o, value=o.value * rule.factor)
                    scaled.setdefault((o.series_code, i), []).append(o.obs_date)
                    break
            kept.append(o)
    notes = aligned + [f"{code}：{rows[code].data_from} 之前的 {n} 個數據點不導入"
                       "（這條序列只用這天之後的數據，見配置裡的 data_from）" for code, n in sorted(early.items())]
    notes += [f"{code}：{'、'.join(str(d) for d in sorted(days))} 核對過是錯價，不導入（見配置裡的 bad_days）"
              for code, days in sorted(bad.items())]
    for (code, i), days in sorted(scaled.items()):
        rule = rules[code][i]
        notes.append(f"{code}（{rows[code].name_zh}）：{min(days)} 至 {max(days)} 的 {len(days)} 個值"
                     f"乘以 {rule.factor:g} 後導入（{rule.why}；見配置裡的 rescale）")
    for code, days in sorted(zero.items()):
        shown = "、".join(str(d) for d in sorted(days)[:5]) + (f" 等 {len(days)} 天" if len(days) > 5 else "")
        notes.append(f"{code}（{rows[code].name_zh}）有 {len(days)} 個值正好是 0，不導入：{shown}。"
                     "價格不會是 0，這是數據商沒有報價的日子；那幾天當作沒有數據")
    notes += _negative_prices(rows, kept)
    return kept, notes


NEGATIVE_RUN = 5              # 價格序列裡負值達到這麼多個才提醒：單獨一兩天可能是真的（WTI 2020-04-20 是 −37.63）


def _negative_prices(rows: dict, observations: list[Obs]) -> list[str]:
    """絕對價格（期貨、掉期、現貨、運費、匯率）成片是負數：照樣導入，但要提醒。
    常見原因是數據商給的是複權過的連續合約（為了把換月的跳空抹平，把歷史價整體平移，越早偏得越多，
    例如路透的 ILUcv1：低硫燃料油 2020 年上市時約 2,400 元/噸，複權後是負幾百）。這種序列的歷史水平不能用。"""
    negative: dict[str, list[date]] = {}
    for o in observations:
        row = rows.get(o.series_code)
        if row is not None and row.kind in PRICE_KINDS and o.value < 0:
            negative.setdefault(o.series_code, []).append(o.obs_date)
    return [f"{code}（{rows[code].name_zh}）有 {len(days)} 個值是負數（{min(days)} 至 {max(days)}）。"
            "價格一般不會是負的："
            "多半是數據商給的複權連續合約（歷史價被整體平移過，水平不能用），先核對這條到底是什麼"
            for code, days in sorted(negative.items()) if len(days) >= NEGATIVE_RUN]




CONSISTENCY_LIMIT = 0.10      # 和庫裡同一批日子的數普遍相差超過 10%：多半是篩選條件不一樣，不是修訂
RECENT_PERIODS = 6            # 最近幾期本來就會修訂（Kpler 流量、EIA、月報），不算進一致性核對


def consistency_warnings(session: Session, observations: list[Obs]) -> list[str]:
    """重新導入同一段歷史時，舊的日子應該和庫裡一樣（修訂只動最近幾期）。普遍差了 10% 以上，
    多半是下載時篩選條件不一樣：商品選了全部油品而不是原油、區域不對、單位是千噸不是千桶、浮倉天數門檻改了……
    這種錯單位核對（差 20 倍才提醒）攔不住。比的是平台實際採用的值，最近 RECENT_PERIODS 期不比。"""
    from collections import defaultdict
    from statistics import median

    from .ingest import load_points
    new: dict[str, dict] = defaultdict(dict)
    for o in observations:
        new[o.series_code][o.obs_date] = o.value
    rows = {r.code: r for r in session.scalars(select(Series).where(Series.code.in_(list(new))))} if new else {}
    out = []
    for code, points in sorted(new.items()):
        row = rows.get(code)
        if row is None or row.kind not in LEVEL_KINDS:
            continue
        effective = load_points(session, [code])
        old = dict(zip(effective["obs_date"], effective["value"], strict=True))
        common = sorted(d for d in points if d in old and old[d] != 0)[:-RECENT_PERIODS]
        if len(common) < 6:
            continue
        # 只印一兩位小數的小數字（IEA 的表：0.5、0.6 百萬桶/日）差一個刻度就是 20%，那是四捨五入，不是篩選條件不同：
        # 差距不超過這批數的最小刻度的，當成沒有差
        step = 10.0 ** -max(_decimals(v) for d in common for v in (points[d], old[d]))
        gap = median(0.0 if abs(points[d] - old[d]) <= step * 1.0001 else abs(points[d] / old[d] - 1) for d in common)
        if gap > CONSISTENCY_LIMIT:
            out.append(f"{code}（{row.name_zh}）：和庫裡已有的 {len(common)} 個相同日子比，數字普遍相差 {gap:.0%}"
                       f"（{common[0]} 到 {common[-1]}；最近 {RECENT_PERIODS} 期本來會修訂，沒算）。"
                       "舊的日子不該變這麼多，多半是下載時的篩選條件和上次不一樣（商品、區域、單位、拆分方式）。"
                       "確認之前不要導入")
    return out


def _decimals(value: float) -> int:
    """這個數寫出來有幾位小數（最多算 6 位）。"""
    text = f"{value:.6f}".rstrip("0")
    return len(text) - text.index(".") - 1


def _amount(x: float) -> str:
    return f"{x:,.0f}" if x >= 100 else f"{x:.4g}"


def scale_warnings(session: Session, observations: list[Obs]) -> list[str]:
    """單位核對：新數據和庫裡這條序列已有的數據（其他來源的也算）差了幾十倍以上時提醒。
    典型是單位錯了：Kpler 插件給的是桶而不是千桶、噸而不是千噸，差 1000 倍；美分和美元差 100 倍。
    比的是平台實際採用的值（同一天有幾個來源時取優先級最高的，和查價一致）：低優先級的演示數據等不能當比較基準。
    比的是同一批日子：兩邊都有的日期上逐日相比取中位數；沒有重疊（例如只導新的一段）時，
    比兩邊各自最近 60 個點。不能拿一大段歷史去比最近的水平：運費這種一年裡能漲十幾倍的，會誤報。
    升貼水、官價、比率會在 0 附近正負來回，不查。"""
    from collections import defaultdict
    from statistics import median

    from .ingest import load_points
    new: dict[str, dict] = defaultdict(dict)
    for o in observations:
        new[o.series_code][o.obs_date] = abs(o.value)
    rows = {r.code: r for r in session.scalars(select(Series).where(Series.code.in_(list(new))))} if new else {}
    out = []
    for code, points in sorted(new.items()):
        row = rows.get(code)
        if row is None or row.kind not in LEVEL_KINDS or len(points) < 3:
            continue
        effective = load_points(session, [code])               # 每天一個值：優先級最高的來源
        old = {d: abs(v) for d, v in zip(effective["obs_date"], effective["value"], strict=True)}
        common = [d for d in points if d in old and old[d] > 0 and points[d] > 0]
        if len(common) >= 3:
            ratio = median(points[d] / old[d] for d in common)
            a, b = median(points[d] for d in common), median(old[d] for d in common)
        else:
            recent = [old[d] for d in sorted(old)[-60:]]
            if len(recent) < 3:
                continue
            a, b = median(points[d] for d in sorted(points)[-60:]), median(recent)
            if a <= 0 or b <= 0:
                continue
            ratio = a / b
        if ratio >= SCALE_FACTOR or ratio <= 1 / SCALE_FACTOR:
            times = f"{ratio:,.0f} 倍" if ratio >= 1 else f"1/{1 / ratio:,.0f}"
            out.append(f"{code}（{row.name_zh}）這批數據的中位數是 {_amount(a)}，庫裡已有的是 {_amount(b)}，"
                       f"差了約 {times}：單位多半不對（這條序列的單位是 {row.unit_code}）。確認之前不要導入")
    return out


def quality_warnings(settings: Settings, observations: list[Obs]) -> list[str]:
    """文件裡的數據質量提醒（不擋導入）：
    - 很長一段相同的值：數據商在沿用舊值（repeats.py，規則見 config/freshness.yaml 的 repeats）
    - 單日錯價：跳上去又回來、同一天其他序列沒一起跳（spikes.py）"""
    if not observations:
        return []
    from . import repeats, spikes
    from .config import load_config
    cfg = load_config(settings.config_dir)
    latest: dict[str, dict[date, float]] = {}
    for o in observations:                      # 同一天出現幾次（兩列對到同一條序列）：和入庫一樣以後面的為準，
        latest.setdefault(o.series_code, {})[o.obs_date] = o.value      # 不然重複的那幾行會被當成「連續不動」
    by_series: dict[str, list[tuple[date, float]]] = {code: list(points.items()) for code, points in latest.items()}
    daily = {c: p for c, p in by_series.items() if c in cfg.series and cfg.series[c].frequency == "daily"}
    kinds = {c: cfg.series[c].kind for c in daily}
    names = {c: cfg.series[c].name_zh for c in daily}
    commodity = {c: cfg.series[c].commodity for c in daily}
    return repeats.import_warnings(cfg, by_series) + spikes.import_warnings(
        kinds, names, daily, commodity, cfg.freshness.spikes.confirmed)
