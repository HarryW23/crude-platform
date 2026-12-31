"""配置載入與校驗：把 config/ 下的 YAML 變成一個校驗過的 Config 對象。

config/ 的結構：
    master/units.yaml          原子單位與單位字典
    master/locations.yaml      地區
    master/commodities.yaml    品種
    master/sources.yaml        數據源
    master/series/*.yaml       序列（可按領域拆成多個文件）
    parameters/*.yaml          參數
    indicators/*.yaml          指標
    refineries/*.yaml          煉廠模型（一個文件一個模型）
    balances/*.yaml            供需平衡表（一個文件一張表）
    relations/*.yaml           關係模型（線性擬合）
    signals/*.yaml             方向信號
    geo/playbooks.yaml         地緣事件預案
    geo/analogs.yaml           歷史事件類比（事實和出處；市場反應現算）
    projection.yaml            價格推演設定
    schedule.yaml              定時任務
    notifications.yaml         通知渠道與規則
    freshness.yaml             數據斷更的判斷規則
    menu.yaml                  前台的標題欄和子菜單：每個指標放在哪個子菜單、常顯還是收起
    releases.yaml              月度數據通常什麼時候發佈，最新一個月缺數時怎麼暫估
    backtest.yaml              回測設定
    fair_value.yaml            基本面公允價值模型
    backup.yaml                備份位置與保留策略
    access.yaml                前台防批量取數：每個帳號每分鐘、每天的上限
    llm.yaml                   大模型的調用限制
    jin10.yaml                 金十數據：額度、財經日曆的換算規則、快訊關鍵詞
    calendars.yaml             交易所節假日日曆

校驗一次做完並一次報全：結構（字段名、類型）、引用（單位、地區、品種、公式裡的名字）、
唯一性（代碼、別名）、公式語法、循環引用、量綱。任何一項不過，整份配置都不生效。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import ValidationError

from . import formula as fx
from . import units
from .balance import BalanceSpec, compile_balance
from .calendars import WEEKDAYS, Calendar
from .calendars import build as build_calendar
from .refinery import RefinerySpec, compile_model
from .schema import (
    FREQUENCY_ORDER,
    AccessSettings,
    AnalogDef,
    AtomDef,
    BacktestSettings,
    BackupSettings,
    BalanceDef,
    CalendarDef,
    CalendarsFile,
    CommodityDef,
    CurveDef,
    FairValueModel,
    Frequency,
    FreshnessDef,
    IndicatorDef,
    Jin10Settings,
    LLMSettings,
    LocationDef,
    MenuDef,
    NotificationsDef,
    ParameterDef,
    PlaybookDef,
    PricingView,
    ProjectionSettings,
    RefineryModelDef,
    RelationDef,
    ReleasesDef,
    ScheduleDef,
    SeriesDef,
    SeriesFile,
    SignalDef,
    SourceDef,
    Strict,
    UnitDef,
)
from .units import Dim

_NORM_RE = re.compile(r"[\s\-_/().,#:：（）|｜]+")
T = TypeVar("T", bound=Strict)


class ConfigError(ValueError):
    """配置有錯。訊息會列出全部問題，並指出文件和條目。"""


def normalize_alias(text: str) -> str:
    """別名比對用的歸一化：忽略大小寫、空白和常見標點，繁體轉成簡體。
    國內資訊商導出的表頭是簡體（山东汽油92），配置裡寫的是繁體（山東汽油92）：兩種寫法都能認出來。"""
    from .zh import to_simplified
    return _NORM_RE.sub("", to_simplified(str(text))).lower()


@dataclass
class Config:
    atoms: set[str] = field(default_factory=set)
    units: dict[str, UnitDef] = field(default_factory=dict)
    locations: dict[str, LocationDef] = field(default_factory=dict)
    commodities: dict[str, CommodityDef] = field(default_factory=dict)
    sources: dict[str, SourceDef] = field(default_factory=dict)
    series: dict[str, SeriesDef] = field(default_factory=dict)
    parameters: dict[str, ParameterDef] = field(default_factory=dict)
    indicators: dict[str, IndicatorDef] = field(default_factory=dict)
    refineries: dict[str, RefinerySpec] = field(default_factory=dict)
    balances: dict[str, BalanceSpec] = field(default_factory=dict)
    relations: dict[str, RelationDef] = field(default_factory=dict)
    signals: dict[str, SignalDef] = field(default_factory=dict)
    playbooks: dict[str, PlaybookDef] = field(default_factory=dict)
    analogs: dict[str, AnalogDef] = field(default_factory=dict)         # 歷史事件類比（geo/analogs.yaml）
    projection: ProjectionSettings | None = None
    schedule: ScheduleDef = field(default_factory=ScheduleDef)
    notifications: NotificationsDef = field(default_factory=NotificationsDef)
    freshness: FreshnessDef = field(default_factory=FreshnessDef)
    menu: MenuDef = field(default_factory=MenuDef)       # 前台的標題欄和子菜單（menu.yaml）
    releases: ReleasesDef = field(default_factory=ReleasesDef)
    backtest: BacktestSettings = field(default_factory=BacktestSettings)
    backup: BackupSettings = field(default_factory=BackupSettings)
    access: AccessSettings = field(default_factory=AccessSettings)
    llm: LLMSettings = field(default_factory=LLMSettings)
    jin10: Jin10Settings = field(default_factory=Jin10Settings)
    fair_values: dict[str, FairValueModel] = field(default_factory=dict)
    curves: dict[str, CurveDef] = field(default_factory=dict)          # 期貨曲線：代碼 → 模板
    views: dict[str, PricingView] = field(default_factory=dict)        # 計價視角：代碼 → 定義（見 schema.PricingView）
    calendar_defs: dict[str, CalendarDef] = field(default_factory=dict)
    calendars: dict[str, Calendar] = field(default_factory=dict)       # 交易日曆：代碼 → 推出來的假期（calendars.py）

    def calendar_of(self, code: str) -> Calendar:
        """序列的交易日曆；沒指定的只按周一到周五算。"""
        name = self.series[code].calendar if code in self.series else None
        return self.calendars.get(name, WEEKDAYS) if name else WEEKDAYS

    @property
    def market_series(self) -> list[str]:
        """日度和周度的序列：用來判斷「數據截至哪一天」。"""
        return [s.code for s in self.series.values() if s.frequency in ("daily", "weekly")]

    def has(self, name: str) -> bool:
        """name 是不是一個能取值的序列、計價視角或指標。"""
        return name in self.series or name in self.indicators or name in self.views

    def name_of(self, name: str) -> str:
        if name in self.views:
            return self.views[name].name_zh
        return self.indicators[name].name_zh if name in self.indicators else self.series[name].name_zh

    def frequency_of(self, name: str) -> Frequency:
        """一個序列或指標的頻率。指標取它依賴的序列裡最粗的頻率；只依賴參數的指標算 daily。"""
        if name in self.series:
            return self.series[name].frequency
        if name in self.views:
            return "daily"
        if name not in self.indicators:
            return "daily"
        found = [self.frequency_of(n) for n in fx.names(self.indicators[name].formula)]
        if fx.calls(self.indicators[name].formula, "month_avg"):
            found.append("monthly")                       # month_avg 的結果是月度的，不管輸入是什麼頻率
        if fx.calls(self.indicators[name].formula, "week_avg_fri_thu"):
            found.append("weekly")     # 折成周度的結果一周一個數（「數據太舊」按周度的期限判斷）
        return max(found, key=FREQUENCY_ORDER.index, default="daily")

    def dim(self, unit: str) -> Dim:
        return units.parse_unit(unit, self.atoms)

    def unit_of(self, name: str) -> str:
        """公式裡一個名字的單位。"""
        if name in self.series:
            return self.series[name].unit
        if name in self.parameters:
            return self.parameters[name].unit
        if name in self.views:
            return self.curves[self.views[name].curve].unit
        return self.indicators[name].unit


class _Loader:
    def __init__(self, config_dir: Path):
        self.dir = config_dir
        self.errors: list[str] = []

    def read(self, path: Path) -> Any:
        try:
            with path.open(encoding="utf-8") as fh:
                return yaml.safe_load(fh)
        except FileNotFoundError:
            self.errors.append(f"找不到配置文件：{self.rel(path)}")
        except yaml.YAMLError as exc:
            self.errors.append(f"{self.rel(path)}：YAML 格式錯誤（{exc}）")
        return None

    def rel(self, path: Path) -> str:
        return str(path.relative_to(self.dir)) if path.is_relative_to(self.dir) else str(path)

    def files(self, subdir: str) -> list[Path]:
        found = sorted((self.dir / subdir).glob("*.yaml"))
        if not found:
            self.errors.append(f"{subdir}/ 下沒有任何 .yaml 文件")
        return found

    def build(self, model: type[T], raw: Any, path: Path) -> T | None:
        label = raw.get("code") or raw.get("key") or "?" if isinstance(raw, dict) else "?"
        try:
            return model.model_validate(raw)
        except ValidationError as exc:
            for err in exc.errors():
                where = ".".join(str(x) for x in err["loc"])
                self.errors.append(f"{self.rel(path)} 的 {label}：{where + '：' if where else ''}{err['msg']}")
            return None

    def section(self, model: type[T], name: str) -> T | None:
        """一個可選的單文件配置（例如 backtest.yaml）：文件不存在、或內容有錯（錯誤已記下）時回傳 None。"""
        path = self.dir / name
        return self.build(model, self.read(path) or {}, path) if path.exists() else None

    def optional_items(self, model: type[T], name: str, label: str) -> dict | None:
        """一個可選的列表文件（例如 geo/analogs.yaml），按 code 建索引；文件不存在時回傳 None。"""
        path = self.dir / name
        return self.keyed(self.items(model, path), label) if path.exists() else None

    def items(self, model: type[T], path: Path, raw: Any = None) -> list[T]:
        raw = self.read(path) if raw is None else raw
        if raw is None:
            return []
        if not isinstance(raw, list):
            self.errors.append(f"{self.rel(path)}：內容應該是一個列表")
            return []
        return [obj for obj in (self.build(model, item, path) for item in raw) if obj is not None]

    def keyed(self, objects: list, label: str, key: str = "code") -> dict:
        out: dict = {}
        for obj in objects:
            code = getattr(obj, key)
            if code in out:
                self.errors.append(f"{label} {code} 重複定義")
            out[code] = obj
        return out


def _optional(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.yaml")) if directory.is_dir() else []


def _load_master(ld: _Loader, cfg: Config) -> None:
    """字典：單位、地區、品種、數據源。"""
    master = ld.dir / "master"
    unit_doc = ld.read(master / "units.yaml") or {}
    if not isinstance(unit_doc, dict):      # 寫成了列表或一段文字：報成配置錯誤（熱載入時繼續用舊配置），而不是程序出錯
        ld.errors.append(f"{ld.rel(master / 'units.yaml')}：最外層應該是 atoms: 和 units: 兩段，現在不是")
        unit_doc = {}
    cfg.atoms = {a.code for a in ld.items(AtomDef, master / "units.yaml", unit_doc.get("atoms", []))}
    cfg.units = ld.keyed(ld.items(UnitDef, master / "units.yaml", unit_doc.get("units", [])), "單位")
    cfg.locations = ld.keyed(ld.items(LocationDef, master / "locations.yaml"), "地區")
    cfg.commodities = ld.keyed(ld.items(CommodityDef, master / "commodities.yaml"), "品種")
    cfg.sources = ld.keyed(ld.items(SourceDef, master / "sources.yaml"), "數據源")


def _load_series(ld: _Loader, cfg: Config) -> None:
    """序列、期貨曲線（展開成 Mn）、計價視角。"""
    series: list[SeriesDef] = []
    curves: list[CurveDef] = []
    views: list[PricingView] = []
    for path in ld.files("master/series"):
        doc = ld.build(SeriesFile, ld.read(path) or {}, path)
        if doc:
            series += [s for curve in doc.curves for s in curve.expand()] + doc.series
            curves += doc.curves
            views += doc.views
    cfg.curves = ld.keyed(curves, "期貨曲線")
    cfg.views = ld.keyed(views, "計價視角")
    cfg.series = ld.keyed(series, "序列")


def _load_models(ld: _Loader, cfg: Config) -> None:
    """參數、指標，以及會編譯出參數和指標的煉廠模型、平衡表、信號（信號權重是參數）；關係模型。"""
    params = [p for path in ld.files("parameters") for p in ld.items(ParameterDef, path)]
    indicators = [i for path in ld.files("indicators") for i in ld.items(IndicatorDef, path)]
    specs: list[RefinerySpec] = []
    for model in (ld.build(RefineryModelDef, ld.read(p) or {}, p) for p in _optional(ld.dir / "refineries")):
        if model:
            model_params, model_indicators, spec = compile_model(model)
            params += model_params
            indicators += model_indicators
            specs.append(spec)
    balance_specs: list[BalanceSpec] = []
    for table in (ld.build(BalanceDef, ld.read(p) or {}, p) for p in _optional(ld.dir / "balances")):
        if table:
            table_indicators, table_spec = compile_balance(table)
            indicators += table_indicators
            balance_specs.append(table_spec)
    cfg.balances = ld.keyed(balance_specs, "平衡表")
    cfg.relations = ld.keyed([r for path in _optional(ld.dir / "relations")
                              for r in ld.items(RelationDef, path)], "關係模型")
    cfg.signals = ld.keyed([s for path in _optional(ld.dir / "signals")
                            for s in ld.items(SignalDef, path)], "信號")
    # 每個信號的權重是一個參數 W_{code}：帶生效日期和版本記錄，可以按回測結果採用新版本（backtest.calibrate）；
    # 配置裡的 weight 是它的初始值。回測按每個日期當時生效的權重合成，結果可以重現。
    params += [ParameterDef(key=sig.weight_parameter, name_zh=f"信號權重：{sig.name_zh}", group="信號權重",
                            value=sig.weight, verified=True,
                            description="模組內的相對權重；0 = 不參與合成。初始值來自 config/signals/，"
                                        "可在回測頁按校準結果採用新值")
               for sig in cfg.signals.values()]
    cfg.parameters = ld.keyed(params, "參數", key="key")
    cfg.indicators = ld.keyed(indicators, "指標")
    cfg.refineries = ld.keyed(specs, "煉廠模型")


def _load_sections(ld: _Loader, cfg: Config) -> None:
    """可選的配置文件：沒有這個文件就用預設值（內容有錯時錯誤已記下，最後統一報）。"""
    cfg.analogs = ld.optional_items(AnalogDef, "geo/analogs.yaml", "歷史類比") or cfg.analogs
    cfg.playbooks = ld.optional_items(PlaybookDef, "geo/playbooks.yaml", "事件預案") or cfg.playbooks
    cfg.fair_values = ld.optional_items(FairValueModel, "fair_value.yaml", "公允價值模型") or cfg.fair_values
    cfg.projection = ld.section(ProjectionSettings, "projection.yaml")
    cfg.schedule = ld.section(ScheduleDef, "schedule.yaml") or ScheduleDef()
    cfg.notifications = ld.section(NotificationsDef, "notifications.yaml") or NotificationsDef()
    cfg.backtest = ld.section(BacktestSettings, "backtest.yaml") or BacktestSettings()
    cfg.jin10 = ld.section(Jin10Settings, "jin10.yaml") or Jin10Settings()
    cfg.llm = ld.section(LLMSettings, "llm.yaml") or LLMSettings()
    cfg.backup = ld.section(BackupSettings, "backup.yaml") or BackupSettings()
    cfg.access = ld.section(AccessSettings, "access.yaml") or AccessSettings()
    cfg.freshness = ld.section(FreshnessDef, "freshness.yaml") or FreshnessDef()
    cfg.menu = ld.section(MenuDef, "menu.yaml") or MenuDef()
    cfg.releases = ld.section(ReleasesDef, "releases.yaml") or ReleasesDef()
    ld.keyed(cfg.notifications.channels, "通知渠道")
    channel_codes = {c.code for c in cfg.notifications.channels}
    for job in cfg.schedule.jobs:
        unknown = [c for c in job.notify or [] if c not in channel_codes]
        if unknown:
            ld.errors.append(f"schedule.yaml 的任務 {job.code}：notify 裡有不存在的通知渠道：{'、'.join(unknown)}")
    alert_codes: set[str] = set()
    for alert in cfg.jin10.flash_alerts:
        if alert.code in alert_codes:
            ld.errors.append(f"jin10.yaml 的快訊提醒 {alert.code} 重複了")
        alert_codes.add(alert.code)
        unknown = [c for c in alert.notify or [] if c not in channel_codes]
        if unknown:
            ld.errors.append(f"jin10.yaml 的快訊提醒 {alert.code}：notify 裡有不存在的通知渠道：{'、'.join(unknown)}")
    calendars_doc = ld.section(CalendarsFile, "calendars.yaml")
    if calendars_doc:
        cfg.calendar_defs = ld.keyed(calendars_doc.calendars, "交易日曆")
        cfg.calendars = {code: build_calendar(d) for code, d in cfg.calendar_defs.items()}
    for curve in cfg.curves.values():                 # 換月的工作日：換月規則自己指定的日曆，否則曲線的交易日曆
        if curve.roll is not None:
            code = curve.roll.calendar or curve.calendar
            if code in cfg.calendars:
                curve.roll._calendar = cfg.calendars[code]


def load_config(config_dir: Path) -> Config:
    ld = _Loader(config_dir)
    cfg = Config()
    _load_master(ld, cfg)
    _load_series(ld, cfg)
    _load_models(ld, cfg)
    _load_sections(ld, cfg)

    errors = ld.errors + _validate(cfg)
    if errors:
        raise ConfigError("配置校驗失敗：\n  - " + "\n  - ".join(dict.fromkeys(errors)))
    return cfg


def _validate(cfg: Config) -> list[str]:
    return (_validate_dictionary(cfg) + _validate_references(cfg) + _validate_projection(cfg)
            + _validate_schedule(cfg) + _validate_freshness(cfg) + _validate_menu(cfg) + _validate_releases(cfg)
            + _validate_indicators(cfg))


def _validate_dictionary(cfg: Config) -> list[str]:
    """單位、地區、品種、交易日曆都在字典裡；序列 / 參數 / 指標 / 計價視角不重名；別名不指向兩條序列。"""
    errors: list[str] = []

    def check_unit(unit: str, owner: str) -> None:
        try:
            cfg.dim(unit)
        except units.UnitError as exc:
            errors.append(f"{owner}：{exc}")

    for unit in cfg.units.values():
        check_unit(unit.code, f"單位 {unit.code}")
    for s in cfg.series.values():
        if s.unit not in cfg.units:
            errors.append(f"序列 {s.code}：單位 {s.unit} 不在單位字典裡")
        if s.location not in cfg.locations:
            errors.append(f"序列 {s.code}：地區 {s.location} 不在地區字典裡")
        if s.commodity not in cfg.commodities:
            errors.append(f"序列 {s.code}：品種 {s.commodity} 不在品種字典裡")
    for p in cfg.parameters.values():
        check_unit(p.unit, f"參數 {p.key}")
    for spec in cfg.refineries.values():
        if spec.definition.location not in cfg.locations:
            errors.append(f"煉廠模型 {spec.code}：地區 {spec.definition.location} 不在地區字典裡")
        ref = spec.definition.reference
        if ref is not None and ref not in cfg.indicators:
            errors.append(f"煉廠模型 {spec.code}：reference {ref} 不是指標")
        elif ref is not None and cfg.indicators[ref].unit != spec.definition.unit:
            errors.append(f"煉廠模型 {spec.code}：reference {ref} 的單位是 {cfg.indicators[ref].unit}，"
                          f"和模型的 {spec.definition.unit} 不一樣")

    # 序列、參數、指標共用一個命名空間（都會出現在公式裡）
    spaces = (("序列", set(cfg.series)), ("參數", set(cfg.parameters)), ("指標", set(cfg.indicators)),
              ("計價視角", set(cfg.views)))
    for i, (label_a, a) in enumerate(spaces):
        for label_b, b in spaces[i + 1:]:
            errors += [f"{label_a}與{label_b}重名：{name}" for name in sorted(a & b)]

    owner_of: dict[str, str] = {}
    for s in cfg.series.values():
        # 路透代碼（lseg.ric）也算別名：同步到數據庫時它和別名登記在一起（master.sync_to_db），導入靠它認列。
        # 兩條序列寫了同一個 RIC 時只有先登記的那條生效，另一條的數據會悄悄進錯序列
        for alias in (s.code, s.name_zh, *s.aliases, *([s.lseg.alias] if s.lseg and s.lseg.alias else [])):
            norm = normalize_alias(alias)
            if norm and owner_of.setdefault(norm, s.code) != s.code:
                errors.append(f"別名「{alias}」同時指向 {owner_of[norm]} 和 {s.code}")
    # 在這裡才引入：data_needs 反過來要用這個模塊
    from .data_needs import PROVIDERS
    for s in cfg.series.values():
        if s.provider is not None and s.provider not in PROVIDERS:
            errors.append(f"序列 {s.code}：provider {s.provider} 不認識，可用的：{'、'.join(PROVIDERS)}")

    for s in cfg.series.values():
        if s.calendar is not None and s.calendar not in cfg.calendars:
            errors.append(f"序列 {s.code}：交易日曆 {s.calendar} 不在 calendars.yaml 裡")
    for c in cfg.curves.values():
        if c.calendar is not None and c.calendar not in cfg.calendars:
            errors.append(f"曲線 {c.code}：交易日曆 {c.calendar} 不在 calendars.yaml 裡")
        if c.roll is not None and c.roll.calendar is not None and c.roll.calendar not in cfg.calendars:
            errors.append(f"曲線 {c.code}：換月規則的日曆 {c.roll.calendar} 不在 calendars.yaml 裡")
    return errors


def _validate_references(cfg: Config) -> list[str]:
    """模型之間的引用：計價視角、關係模型、信號、事件預案、公允價值、回測錨定引用的東西都存在。"""
    errors: list[str] = []
    if cfg.projection is not None:
        codes = [m.code for m in cfg.projection.drift_models]
        if len(codes) != len(set(codes)):
            errors.append("projection.yaml：drift_models 的代碼重複")
        clash = set(codes) & set(cfg.fair_values)
        if clash:
            errors.append(f"projection.yaml：統計漂移模型和公允價值模型重名：{'、'.join(sorted(clash))}")
    for v in cfg.views.values():
        curve = cfg.curves.get(v.curve)
        if curve is None:
            errors.append(f"計價視角 {v.code}：曲線 {v.curve} 不存在")
        elif curve.roll is None:
            errors.append(f"計價視角 {v.code}：曲線 {v.curve} 沒有換月規則（roll），不知道每天的 Mn 是哪個月份")

    for r in cfg.relations.values():
        for side in (r.y, r.x):
            if side not in cfg.series and side not in cfg.indicators:
                errors.append(f"關係模型 {r.code}：{side} 既不是序列也不是指標")

    for sig in cfg.signals.values():
        if sig.source == "fair_value":
            if sig.input not in cfg.fair_values:
                errors.append(f"信號 {sig.code}：{sig.input} 不是公允價值模型（fair_value.yaml）")
        elif not cfg.has(sig.input):
            errors.append(f"信號 {sig.code}：{sig.input} 既不是序列也不是指標")
    for pb in cfg.playbooks.values():
        errors += [f"事件預案 {pb.code}：{i.target} 既不是序列也不是指標" for i in pb.impacts if not cfg.has(i.target)]
    for m in cfg.fair_values.values():
        if m.target not in cfg.series:
            errors.append(f"公允價值模型 {m.code}：target {m.target} 不是序列")
        errors += [f"公允價值模型 {m.code}：因子 {f.input} 既不是序列也不是指標"
                   for f in m.factors if not cfg.has(f.input)]
    if cfg.backtest.anchor and cfg.backtest.anchor not in cfg.series:
        errors.append(f"backtest.yaml：anchor {cfg.backtest.anchor} 不是序列")
    return errors


def _validate_releases(cfg: Config) -> list[str]:
    errors: list[str] = []
    seen: dict[str, int] = {}
    for i, rule in enumerate(cfg.releases.rules, 1):
        where = f"releases.yaml 第 {i} 條規則（{rule.publisher}）"
        for code in rule.series:
            s = cfg.series.get(code)
            if s is None:
                errors.append(f"{where}：{code} 不是序列")
            elif s.frequency != "monthly":
                errors.append(f"{where}：{code} 不是月度序列（發佈日曆目前只管月度數據）")
            elif code in seen:
                errors.append(f"{where}：{code} 已經在第 {seen[code]} 條規則裡了")
            else:
                seen[code] = i
        if rule.fallback is not None:
            fb = cfg.series.get(rule.fallback)
            if fb is None:
                errors.append(f"{where}：fallback {rule.fallback} 不是序列")
            else:
                errors += [f"{where}：fallback {rule.fallback} 的單位或頻率和 {code} 不一樣"
                           for code in rule.series if code in cfg.series
                           and (cfg.series[code].unit, cfg.series[code].frequency) != (fb.unit, fb.frequency)]
    return errors


def _validate_freshness(cfg: Config) -> list[str]:
    errors: list[str] = []
    fr = cfg.freshness
    for label, codes in (("required", fr.required), ("ignore", fr.ignore),
                         ("overrides", [o.series for o in fr.overrides]),
                         ("repeats.series", fr.repeats.series), ("repeats.ignore", fr.repeats.ignore),
                         ("repeats.slow", fr.repeats.slow),
                         ("spikes.confirmed", list(fr.spikes.confirmed))):
        errors += [f"freshness.yaml 的 {label}：{code} 不是序列" for code in codes if code not in cfg.series]
    missing = [f for f in ("daily", "weekly", "monthly", "quarterly") if f not in fr.defaults]
    if missing:
        errors.append(f"freshness.yaml 的 defaults 缺少：{'、'.join(missing)}")
    return errors


def board_indicators(cfg: Config, module: str) -> list[str]:
    """一個 module 下放在看板上的指標：看得見的、不是煉廠模型或平衡表自己生成的。"""
    return [code for code, ind in cfg.indicators.items() if ind.module == module and not ind.hidden and not ind.model]


MENU_MORE = "more"          # 放指標的子菜單下面「其餘 N 個」那一項的代號（接口 /menu 自動加的）


def _validate_menu(cfg: Config) -> list[str]:
    """menu.yaml 自己寫錯的地方：頁面、子菜單重名，列了不存在或不屬於這一頁的指標，一個指標放了兩次。
    指標還沒有位置不算錯（頁面把它排在最後的「未歸類」）：位置只管顯示，不該讓整份配置失效；
    倉庫裡的配置有沒有漏放，由測試把關（tests/test_menu.py）。"""
    errors: list[str] = []
    pages = [p.key for p in cfg.menu.pages]
    errors += [f"menu.yaml：頁面 {k} 寫了兩次" for k in sorted({k for k in pages if pages.count(k) > 1})]
    modules = [p.module for p in cfg.menu.pages if p.module]
    errors += [f"menu.yaml：module {m} 被兩個頁面用了" for m in sorted({m for m in modules if modules.count(m) > 1})]
    shown = {code for m in modules for code in board_indicators(cfg, m)}
    for page in cfg.menu.pages:
        where = f"menu.yaml 的 {page.key}（{page.title}）"
        keys = [s.key for s in page.sections]
        errors += [f"{where}：子菜單 {k} 寫了兩次" for k in sorted({k for k in keys if keys.count(k) > 1})]
        # 第三級的代號在一頁裡不能重：網址 #頁面/子菜單/代號 落到頁面裡 data-anchor="代號" 的那一個元素
        kids = [c.key for s in page.sections for c in s.children]
        errors += [f"{where}：第三級的代號 {k} 寫了兩次（一頁裡不能重）"
                   for k in sorted({k for k in kids if kids.count(k) > 1})]
        errors += [f"{where}：第三級的代號 {k} 和這一頁的子菜單同名" for k in sorted(set(kids) & set(keys))]
        errors += [f"{where}：第三級的代號 {k} 是保留的（「其餘 N 個」用它）" for k in sorted(set(kids) & {MENU_MORE})]
        placed = [code for s in page.sections for code in (*s.core, *s.more)]
        for s in page.sections:
            listed = [*s.core, *s.more, *s.also]
            if (s.block or not page.module) and listed:
                errors.append(f"{where} › {s.title}：這個子菜單不放指標（block 或頁面沒有看板），卻列了 {listed[0]} 等")
            errors += [f"{where} › {s.title}：{c} 在這個子菜單裡寫了兩次"
                       for c in sorted({c for c in listed if listed.count(c) > 1})]
            errors += [f"{where} › {s.title}：also 裡的 {c} 不是看板上的指標（不存在、隱藏，或它所在的頁面沒有看板）"
                       for c in s.also if c not in shown]
        if not page.module:
            continue
        mine = board_indicators(cfg, page.module)
        errors += [f"{where}：{c} 不是這個頁面的指標（不存在、隱藏、由模型生成，或 module 不是 {page.module}）"
                   for c in dict.fromkeys(placed) if c not in mine]
        errors += [f"{where}：{c} 放了兩次（一個指標只有一個主位置；要再出現一次用 also）"
                   for c in sorted({c for c in placed if placed.count(c) > 1})]
    return errors


def _validate_schedule(cfg: Config) -> list[str]:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    errors = []
    try:
        ZoneInfo(cfg.schedule.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        errors.append(f"schedule.yaml：不認識的時區 {cfg.schedule.timezone}")
    seen: set[str] = set()
    for job in cfg.schedule.jobs:
        if job.code in seen:
            errors.append(f"定時任務 {job.code} 重複定義")
        seen.add(job.code)
        if job.source is None:
            continue
        source = cfg.sources.get(job.source)
        wanted = "api" if job.action == "pull" else "excel"
        if source is None:
            errors.append(f"定時任務 {job.code}：數據源 {job.source} 不存在")
        elif source.kind != wanted:
            errors.append(f"定時任務 {job.code}：{job.action} 需要 {wanted} 類型的數據源，"
                          f"{job.source} 是 {source.kind}")
    return errors


def _validate_projection(cfg: Config) -> list[str]:
    p = cfg.projection
    if p is None:
        return []
    errors = []
    if p.anchor not in cfg.series:
        errors.append(f"projection.yaml：anchor {p.anchor} 不是序列")
    if p.balance_indicator not in cfg.indicators:
        errors.append(f"projection.yaml：balance_indicator {p.balance_indicator} 不是指標")
    for key in (p.sensitivity_parameter, *p.module_weights.values()):
        if key not in cfg.parameters:
            errors.append(f"projection.yaml：參數 {key} 不存在")
    codes = [h.code for h in p.horizons]
    repeated = sorted({c for c in codes if codes.count(c) > 1})
    if repeated:           # 結果按期限代碼存：重複的會互相覆蓋
        errors.append(f"projection.yaml：horizons 裡的期限代碼重複：{'、'.join(repeated)}")
    if cfg.backtest.calibration_horizon not in codes:      # 否則會悄悄改用最後一個期限校準
        errors.append(f"backtest.yaml：calibration_horizon {cfg.backtest.calibration_horizon} 不是 projection.yaml 的 "
                      f"horizons 裡定義的期限（{'、'.join(codes)}）")
    if errors:
        return errors
    try:    # 敏感度的單位必須是 價格 ÷（平衡 × 天），這樣 敏感度 × 累積庫存變化（平衡 × 天數）才是價格
        stock = units.multiply(cfg.dim(cfg.indicators[p.balance_indicator].unit), cfg.dim("d"))
        expected = units.divide(cfg.dim(cfg.series[p.anchor].unit), stock)
        if cfg.dim(cfg.parameters[p.sensitivity_parameter].unit) != expected:
            errors.append(f"projection.yaml：{p.sensitivity_parameter} 的單位應該是 {units.format_dim(expected)}")
        est = p.sensitivity_estimate
        if est is not None:
            if est.stocks not in cfg.series:
                errors.append(f"projection.yaml：sensitivity_estimate.stocks {est.stocks} 不是序列")
            elif cfg.dim(cfg.series[est.stocks].unit) != stock:
                errors.append(f"projection.yaml：sensitivity_estimate.stocks 的單位應該是 {units.format_dim(stock)}"
                              "（平衡 × 天，即庫存）")
    except units.UnitError as exc:
        errors.append(f"projection.yaml：{exc}")
    return errors


def _validate_indicators(cfg: Config) -> list[str]:
    errors: list[str] = []
    known = set(cfg.series) | set(cfg.parameters) | set(cfg.indicators) | set(cfg.views)
    broken_views = {code for code, view in cfg.views.items() if view.curve not in cfg.curves}   # 已在引用檢查裡報過
    deps: dict[str, list[str]] = {}
    for ind in cfg.indicators.values():
        owner = f"指標 {ind.code}" + (f"（由模型 {ind.model} 生成）" if ind.model else "")
        try:
            deps[ind.code] = fx.names(ind.formula)
        except fx.FormulaError as exc:
            errors.append(f"{owner}：{exc}")
            continue
        unknown = [n for n in deps[ind.code] if n not in known]
        if unknown:
            errors.append(f"{owner}：公式引用了不存在的名字 {', '.join(unknown)}")
            continue
        if broken_views.intersection(deps[ind.code]):    # 計價視角的曲線寫錯了：單位推不出來，錯誤已經報過一次
            continue
        if not deps[ind.code]:       # 只有常數：結果沒有日期可言，計算時會出錯。固定的數應該做成參數
            errors.append(f"{owner}：公式沒有引用任何序列、參數或指標（只有常數）。固定的數請做成參數")
            continue
        # per_day 是「月度總量 ÷ 當月天數」：裡面只能是月度序列，周度、季度的放進去除數就錯了，單位檢查看不出來
        not_monthly = [n for n in fx.names_inside(ind.formula, "per_day")
                       if n not in cfg.series or cfg.series[n].frequency != "monthly"]
        if not_monthly:
            errors.append(f"{owner}：per_day() 裡只能放月度序列，{', '.join(not_monthly)} 不是")
            continue
        try:
            declared = cfg.dim(ind.unit)
            inferred = fx.infer_unit(ind.formula, lambda name: cfg.dim(cfg.unit_of(name)))
        except (units.UnitError, fx.FormulaError) as exc:
            errors.append(f"{owner}：{exc}")
            continue
        if declared != inferred:
            errors.append(f"{owner}：聲明的單位是 {ind.unit}，但公式算出來的單位是 {units.format_dim(inferred)}")

    state: dict[str, int] = {}

    def visit(code: str, path: list[str]) -> None:
        if state.get(code) == 2:
            return
        if state.get(code) == 1:
            errors.append("指標循環引用：" + " → ".join([*path[path.index(code):], code]))
            return
        state[code] = 1
        for name in deps.get(code, []):
            if name in cfg.indicators:
                visit(name, [*path, code])
        state[code] = 2

    for code in cfg.indicators:
        visit(code, [])
    for rule in cfg.jin10.calendar_rules:
        if rule.series not in cfg.series:
            errors.append(f"jin10.yaml：日曆規則「{rule.match}」寫入的序列 {rule.series} 不存在")
    if any("循環引用" in e for e in errors):
        return errors

    # lag / ma / diff 等按「期」數的函數，是在公式各輸入對齊後的日期上數的：
    # 混了不同頻率時，周度數據會被攤到每天，lag(周度, 1) 就變成錯開 1 天。乾脆不允許這樣寫。
    pure: dict[str, bool] = {}

    def pure_parameter(code: str) -> bool:
        """只由參數算出來的指標（純參數指標）：和參數一樣是階梯函數，不隨日期逐期變化。"""
        if code not in pure:
            pure[code] = code in deps and all(n in cfg.parameters or (n in cfg.indicators and pure_parameter(n))
                                              for n in deps[code])
        return pure[code]

    for ind in cfg.indicators.values():
        if ind.code not in deps or not fx.uses_window(ind.formula):
            continue
        # 純參數指標和參數一樣不算「有頻率的輸入」：它跟着別的輸入的日期走
        dynamic = [n for n in deps[ind.code] if n in cfg.series or n in cfg.views
                   or (n in cfg.indicators and not pure_parameter(n))]
        try:
            freqs = {cfg.frequency_of(n) for n in dynamic}
        except fx.FormulaError:
            # 它引用的某個指標公式本身寫錯了：那個錯上面已經報過。這裡再去解析那條公式會拋 FormulaError，
            # 不接住的話衝出去的不是 ConfigError，「配置寫錯了就繼續用上一份」的保護接不住它，所有請求都變 500
            continue
        if len(freqs) > 1:
            errors.append(f"指標 {ind.code}：公式用了按期數計算的函數（lag / ma / diff 等），但輸入的頻率不同"
                          f"（{'、'.join(sorted(freqs))}）。請先分別算成同一頻率的指標再組合")
    return errors


def calendar_warnings(cfg: Config, today: date) -> list[str]:
    """逐年登記的日曆（例如中國長假）缺了今年、或 12 月了還沒有明年的，提醒補上。"""
    out = []
    for cal in cfg.calendars.values():
        if cal.years is None:
            continue
        wanted = (today.year, today.year + 1) if today.month == 12 else (today.year,)
        missing = [y for y in wanted if not cal.covers(y)]
        if missing:
            out.append(f"交易日曆 {cal.code}（{cal.name_zh}）還沒有登記 {'、'.join(map(str, missing))} 年的假期："
                       "在 config/calendars.yaml 補上（國務院每年 11 月前後公布），沒登記的年份只按周一到周五算")
    return out
