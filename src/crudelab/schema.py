"""配置文件的結構定義。config/ 下每一種 YAML 條目對應這裡的一個類。

所有類都禁止未知字段：字段名打錯會在載入時直接報錯，而不是被悄悄忽略。
"""
from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from .credentials import base_name

if TYPE_CHECKING:
    from .calendars import Calendar

Code = Field(pattern=r"^[A-Z][A-Z0-9_]*$", max_length=64)
EPOCH = date(1900, 1, 1)          # 「自始生效」的生效日期

Module = Literal["spread", "balance", "geo", "refinery", "positioning", "common"]
SeriesKind = Literal["futures", "swap", "spot", "diff", "osp", "freight", "fx", "stock", "flow", "ratio", "position"]
# 絕對價格：正好是 0 只會是數據商沒有報價時填的 0（導入時跳過，見 import_checks.screen）。
# 升貼水、官價、比率是 0 是正常的
PRICE_KINDS: tuple[str, ...] = ("futures", "swap", "spot", "freight", "fx")
Frequency = Literal["daily", "weekly", "monthly", "quarterly"]      # 由細到粗
ModuleName = Literal["spread", "balance", "refinery", "positioning", "geo"]      # 方向信號的模組（推演的權重按它分）
FREQUENCY_ORDER: tuple[str, ...] = ("daily", "weekly", "monthly", "quarterly")
DEFAULT_VALID_DAYS: dict[str, int] = {"daily": 0, "weekly": 7, "monthly": 35, "quarterly": 100}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------ 主數據 ------------------------------

class AtomDef(Strict):
    code: str
    name_zh: str


class UnitDef(Strict):
    code: str
    name_zh: str
    dimension: str                 # 給人看的分類：price / fx / volume …


class LocationDef(Strict):
    code: str = Code
    name_zh: str
    region: str


class CommodityDef(Strict):
    code: str = Code
    name_zh: str
    category: Literal["crude", "product", "chem", "freight", "fx", "fundamental", "metals", "rates"]


class SourceDef(Strict):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    kind: Literal["manual", "excel", "api"]
    status: Literal["active", "reserved"]
    priority: int = 50             # 越小越優先
    notes: str | None = None


class CftcRef(Strict):
    """CFTC 公開報告裡的一列：合約代碼（cftc_contract_market_code）和字段名。"""
    market: str = Field(pattern=r"^[0-9A-Z]{6}$")
    field: str = Field(pattern=r"^[a-z0-9_]+$")
    report: Literal["disaggregated_futures"] = "disaggregated_futures"


class LsegRef(Strict):
    """在路透 / LSEG Workspace 上的代碼。由 scripts/lseg_export.py 取數；RIC 也會當作導入時的表頭別名。"""
    # 指數以 . 開頭，例如 .BMEG。可以帶一個 {MY}：導出腳本按月份拼代碼（月份字母 + 年份末位），逐月取當月合約，
    # 用在沒有連續合約代碼、但單月合約取得到的品種（見 scripts/lseg_export.py 的 fetch_monthly）
    ric: str = Field(pattern=r"^[0-9A-Za-z.][0-9A-Za-z#.=/^:_+-]{0,39}(\{MY\}[0-9A-Za-z#.=/^:_+-]{0,8})?$")
    field: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{1,24}$")   # 不寫時依次試 SETTLE、TRDPRC_1…
    # 不是這條序列本身、而是含義接近的替代（例如用掉期代替現貨、用期貨代替評估價）時寫明，數據頁會顯示
    proxy: str | None = None
    # current：這個 RIC 每天給的是「當天所在期間」的數（例如巴士拉的「當月」官價 BSM-OSP-A），
    # 用於只在期間內有效的月度序列：導入時把每天的值歸到所屬期間的第一天（見 import_checks.screen）
    period: Literal["current"] | None = None

    @property
    def alias(self) -> str | None:
        """這個 RIC 能不能當導入時的表頭別名。取「當期」的數（period）的序列和另一條日度序列共用同一個 RIC、只是字段不同
        （官價：折算價是 TRDPRC_1，升貼水是 FUT_BASIS）：表頭寫 RIC 時認的是日度那條，這條不登記。"""
        return None if self.period else self.ric


class RescaleRule(Strict):
    """數據商在一段時間裡把單位寫錯了（例如把百分數寫成小數：0.63 應為 63）：這段時間裡符合條件的值乘以 factor 再用。

    導入時換算，預覽裡寫明換算了多少個；規則加上之前已經入庫的點，同步配置時換算一次，舊值留在修訂記錄裡。
    必須寫條件（below 或 above，二選一）：只換算看得出是寫錯單位的值，同一段時間裡寫對了的不動。
    條件比的是絕對值（升貼水、利潤這類會是負數的序列也適用）：換算過的值落在條件之外，同一條規則不會再乘第二次。
    why 寫清楚依據。後台手動錄入的值不換算。
    """
    from_: date = Field(alias="from")
    to: date
    factor: float = Field(gt=0)
    below: float | None = Field(default=None, gt=0)      # 只換算絕對值小於它的（放大用：factor > 1）
    above: float | None = Field(default=None, gt=0)      # 只換算絕對值大於它的（縮小用：factor < 1）
    why: str = Field(min_length=4)

    @model_validator(mode="after")
    def _check(self):
        if self.to < self.from_:
            raise ValueError("rescale 的 to 不能早於 from")
        if (self.below is None) == (self.above is None):
            raise ValueError("rescale 的 below 和 above 必須寫一個，且只能寫一個")
        if self.below is not None and self.factor <= 1:
            raise ValueError("rescale 寫 below（只換算偏小的值）時 factor 要大於 1")
        if self.above is not None and self.factor >= 1:
            raise ValueError("rescale 寫 above（只換算偏大的值）時 factor 要小於 1")
        return self

    def applies(self, day: date, value: float) -> bool:
        if not self.from_ <= day <= self.to:
            return False
        return abs(value) < self.below if self.below is not None else abs(value) > (self.above or 0.0)

    def stored(self) -> dict:
        """存進 series.rescale 的寫法（導入時按它換算；同步配置時靠它判斷規則是不是新加的）。"""
        return {"from": self.from_.isoformat(), "to": self.to.isoformat(), "factor": self.factor,
                "below": self.below, "above": self.above, "why": self.why}

    @staticmethod
    def identity(stored: dict) -> tuple:
        """規則是不是同一條：只看時段、倍數和條件。改 why 的措辭不算新規則，不會把已經換算過的點再換算一次。"""
        return tuple(stored.get(k) for k in ("from", "to", "factor", "below", "above"))


class SeriesDef(Strict):
    code: str = Code
    name_zh: str
    commodity: str
    location: str
    kind: SeriesKind
    unit: str
    frequency: Frequency = "daily"
    # 一個值最多沿用幾天；缺省按頻率定。月度、季度序列在公式裡不看它：一個值只用於自己那個期間（見 indicators.PERIODIC）
    valid_days: int | None = Field(default=None, ge=0)
    contract: str | None = None                          # 連續合約月序：M1 / M2 …
    benchmark: str | None = None
    module: Module = "common"
    aliases: list[str] = []
    eia_id: str | None = None
    cftc: CftcRef | None = None                          # 由 CFTC 公開報告自動取數
    lseg: LsegRef | None = None                          # 路透 RIC（舊寫法：放在 aliases 裡，仍然認）
    jin10: str | None = Field(default=None, pattern=r"^[A-Z0-9._]{2,20}$")   # 金十報價的品種代碼（quote://codes）
    notes: str | None = None
    # 只在它所屬的期間內有效：月度值只用於那個月，不沿用到下個月；日期必須記在期間第一天（入庫時檢查）。
    # 用於「對某個月生效」的數據，例如官價：12 月裝船的官價記在 2026-12-01，只用於 12 月，不是公布日。
    within_period: bool = False
    calendar: str | None = None          # 交易日曆（config/calendars.yaml），缺省只按周一到周五算
    # 按報告期保存（機構預測：STEO、IEA、OPEC 每期都會修訂過去的數字）：每一期的數字都留著，
    # 回測時按當時已發佈的最新一期取，不會用到後來的修訂。見 models.ObservationVintage
    vintaged: bool = False
    # 這天之前的數據不用（導入時跳過）：合約改過規格、之前的報價和現在不可比。
    # 例：上期所燃料油 2018-07-16 重新上市，之前的老合約幾乎沒有成交，報價九成以上的日子不動。
    data_from: date | None = None
    # 核對過、確實是錯的日子（例如路透把盤中最高價當成了收盤價）：導入時跳過，
    # 已經入庫的在同步配置（crudelab init）時移除，舊值留在修訂記錄裡。後台手動錄入的值不受影響
    bad_days: list[date] = []
    # 數據商在一段時間裡寫錯了單位（見 RescaleRule）：那段時間裡符合條件的值換算後再用
    rescale: list[RescaleRule] = []
    provider: str | None = None          # 從哪裡取得（數據需求清單的分組，見 data_needs.PROVIDERS）；缺省按序列類型推斷

    @model_validator(mode="after")
    def _period(self) -> SeriesDef:
        if self.within_period and self.frequency not in ("monthly", "quarterly"):
            raise ValueError(f"序列 {self.code}：within_period 只用於月度或季度序列")
        if self.lseg and self.lseg.period and not self.within_period:
            raise ValueError(f"序列 {self.code}：lseg.period 只用於只在期間內有效（within_period）的序列")
        if (self.bad_days or self.data_from or self.rescale) and self.vintaged:
            # 清理只動主表；按期保存的每一期還留著，按報告期回測時會把清理掉的點又找回來
            raise ValueError(f"序列 {self.code}：按報告期保存的序列不用 bad_days / data_from / rescale，"
                             "錯了的那一期用撤銷導入或重新導入正確的數字")
        return self

    @property
    def resolved_valid_days(self) -> int:
        return DEFAULT_VALID_DAYS[self.frequency] if self.valid_days is None else self.valid_days


class RollRule(Strict):
    """合約的最後交易日規則（只按周一到周五算工作日，交易所假期用 overrides 修正）。

    最後交易日 = 交割月往前 months_before 個月的那個月裡：
      day = "last_business"  → 該月最後一個工作日，再往前 business_days_before 個工作日
      day = 整數 d           → 該月第 d 日（不是工作日就取它之前最近的工作日），再往前 business_days_before 個工作日
    例：Brent 是交割月前第二個月的最後一個工作日（months_before 2）；
        WTI 是交割月前一個月 25 日之前 3 個工作日（months_before 1, day 25, business_days_before 3）。

    兩種交易所寫法的細節：
      count_from_day  整數 day 不是工作日時怎麼數。false（預設，NYMEX WTI）：先挪到之前最近的工作日，再往前數；
                      true（ICE 柴油「14 日之前第 2 個工作日」）：直接從那個日曆日往前數工作日。
                      兩者只在 d 日不是工作日時不同，差一天
      not_eve_of      ["12-25", "01-01"]：算出來的最後交易日如果正好是這些日子之前的最後一個工作日，再提前一個工作日
                      （ICE Brent：聖誕、元旦前一個工作日不做最後交易日）
    """
    months_before: int = Field(ge=0, le=3)
    day: Literal["last_business"] | int = "last_business"
    business_days_before: int = Field(default=0, ge=0, le=10)
    count_from_day: bool = False
    not_eve_of: list[str] = Field(default=[], max_length=4)
    # 算到期用的工作日日曆（config/calendars.yaml 的代碼）；不寫就用曲線的交易日曆。
    # 交易所在某些假日照常交易、但到期日不算那天時用（ICE：英國銀行假日，見 UK_BANK）
    calendar: str | None = None
    verified: bool = False                        # 規則是否已經和交易所 / 數據商的實際換月日核對過
    note: str | None = None
    overrides: dict[str, date] = {}               # 合約月份 "YYYY-MM" → 實際最後交易日（假期等例外）
    _calendar: Calendar | None = PrivateAttr(default=None)  # 載入配置時按曲線的 calendar 填上

    @model_validator(mode="after")
    def _check(self) -> RollRule:
        if isinstance(self.day, int) and not 1 <= self.day <= 28:
            raise ValueError("day 必須在 1–28 之間，或寫 last_business")
        for md in self.not_eve_of:
            try:
                date(2000, int(md[:2]), int(md[3:]))
                assert len(md) == 5 and md[2] == "-" and (md[:2] + md[3:]).isdigit()
            except (ValueError, AssertionError):
                raise ValueError(f"not_eve_of 的 {md!r} 要寫成 MM-DD，例如 12-25") from None
        if self.count_from_day and not isinstance(self.day, int):
            raise ValueError("count_from_day 只用於整數 day（last_business 沒有「那個日曆日」）")
        for key in self.overrides:
            if (len(key) != 7 or key[4] != "-" or not (key[:4] + key[5:]).isdigit()
                    or not 1 <= int(key[5:]) <= 12):
                raise ValueError(f"overrides 的鍵必須寫成 YYYY-MM：{key}")
        return self


class CurveLseg(Strict):
    """曲線在路透上的 RIC 模板：{n} 換成 月序 + offset。
    offset 用在數據商的月序和這裡的 M1 定義不同時，例如 NYMEX 迪拜日曆掉期 DCBc1 是正在計價的當月，
    這裡的 M1 是下一個月，所以 offset: 1（M1 = DCBc2）。"""
    ric: str = Field(pattern=r"^[0-9A-Za-z.][0-9A-Za-z#.=/^:_+-]{0,30}\{n\}[0-9A-Za-z#.=/^:_+-]{0,8}$")
    field: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{1,24}$")
    offset: int = Field(default=0, ge=0, le=3)


class CurveDef(Strict):
    """期貨曲線模板，展開成 {code}_M{n} 多條連續合約序列。aliases 裡的 {n} 換成月序。

    roll 是合約的換月規則：有了它，系統才知道每天的 Mn 是哪個具體合約，換月日的跳動才能剔除。
    月序必須從 M1 開始連續（每個月都有合約），否則「換月後 M1 是之前的 M2」不成立。
    """
    code: str = Code
    name_zh: str
    commodity: str
    location: str
    kind: SeriesKind
    unit: str
    months: list[int] = Field(min_length=1)
    module: Module = "common"
    aliases: list[str] = []
    roll: RollRule | None = None
    calendar: str | None = None          # 交易日曆：換月的工作日、斷更檢查都按它算
    lseg: CurveLseg | None = None        # 路透 RIC 模板（月序和數據商不一致時用它，不要寫進 aliases）

    @model_validator(mode="after")
    def _months(self) -> CurveDef:
        if sorted(self.months) != list(range(1, len(self.months) + 1)):
            raise ValueError(f"曲線 {self.code} 的月序必須是從 1 開始的連續整數")
        return self

    def expand(self) -> list[SeriesDef]:
        return [SeriesDef(code=f"{self.code}_M{n}", name_zh=f"{self.name_zh} M{n}", commodity=self.commodity,
                          location=self.location, kind=self.kind, unit=self.unit, contract=f"M{n}",
                          module=self.module, aliases=[a.replace("{n}", str(n)) for a in self.aliases],
                          calendar=self.calendar,
                          lseg=LsegRef(ric=self.lseg.ric.replace("{n}", str(n + self.lseg.offset)),
                                       field=self.lseg.field) if self.lseg else None)
                for n in self.months]


class HolidayRule(Strict):
    """每年都有的假期規則，三種寫法選一種：
      month + day（+ observe）     固定日期，例如 7 月 4 日
      month + weekday + nth        第 n 個星期幾（nth = -1 是最後一個），例如 11 月第 4 個星期四；weekday 0 = 周一
      easter_offset                復活節前後幾天，例如耶穌受難日 = -2
    observe（只用於固定日期）：落在周末時怎麼辦
      none 不補 / nearest 周六提前到周五、周日順延到周一 / sunday_to_monday 只有周日順延 /
      next_weekdays 順延到之後的工作日（連著的兩個假期會各佔一天，例如英國聖誕和節禮日）
    """
    name: str
    month: int | None = Field(default=None, ge=1, le=12)
    day: int | None = Field(default=None, ge=1, le=31)
    weekday: int | None = Field(default=None, ge=0, le=6)
    nth: int | None = Field(default=None, ge=-1, le=5)
    easter_offset: int | None = Field(default=None, ge=-7, le=60)
    observe: Literal["none", "nearest", "sunday_to_monday", "next_weekdays"] = "none"
    since: int | None = None             # 從哪一年起有（例如美國六月節 2022 年起交易所休市）
    until: int | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> HolidayRule:
        fixed = self.month is not None and self.day is not None and self.weekday is None and self.nth is None
        nth = self.month is not None and self.weekday is not None and self.nth not in (None, 0) and self.day is None
        easter = self.easter_offset is not None and self.month is None
        if [fixed, nth, easter].count(True) != 1:
            raise ValueError(f"假期規則「{self.name}」要寫成固定日期、第 n 個星期幾、或復活節前後之中的一種")
        if fixed and self.month is not None and self.day is not None:
            try:
                date(2000, self.month, self.day)       # 2000 年是閏年：2 月 29 日也算存在（平年那天沒有假期）
            except ValueError:
                raise ValueError(f"假期規則「{self.name}」：{self.month} 月沒有 {self.day} 日") from None
        if self.observe != "none" and not fixed:
            raise ValueError(f"假期規則「{self.name}」：observe 只用於固定日期")
        return self


class CalendarDef(Strict):
    code: str = Code
    name_zh: str
    rules: list[HolidayRule] = []
    dates: list[date] = []               # 逐年登記的假期（只登記周一到周五的；周末本來就不交易）
    years: list[int] = []                # dates 已經登記全的年份
    verified: bool = False               # 是否已經和交易所公布的假期表核對過
    source: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _years(self) -> CalendarDef:
        if not self.rules and not self.years:
            raise ValueError(f"日曆 {self.code}：只有 dates 時要寫 years（哪幾年已經登記全）")
        stray = sorted({d.year for d in self.dates} - set(self.years)) if not self.rules else []
        if stray:
            raise ValueError(f"日曆 {self.code}：dates 裡有 {stray} 年的日期，但 years 沒寫這幾年")
        return self


class CalendarsFile(Strict):
    calendars: list[CalendarDef] = []


class PricingView(Strict):
    """計價視角：在某條期貨 / 掉期曲線上，每天取「計價月份」那個合約的價格。

    計價月份 = 當天所在月份 + months_ahead；給了 roll_day 時，當天日期大於 roll_day 再加一個月。
      - 中東現貨按裝船月的迪拜均價計價，現貨交易的是兩個月後裝船的貨：DUBAI_SWAP，months_ahead 2
      - 美國管道原油按交割月計價，交易月是「交割月前兩個月 26 日 → 前一個月 25 日」：WTI，months_ahead 1，roll_day 25
    計價月份的合約已經到期（例如 WTI 在 20 日左右到期、交易月到 25 日）時，用它的最後結算價。
    曲線必須有換月規則（roll），否則不知道每天的 Mn 是哪個月份。
    """
    code: str = Code
    name_zh: str
    curve: str
    months_ahead: int = Field(ge=0, le=11)
    roll_day: int | None = Field(default=None, ge=1, le=28)
    notes: str | None = None


class SeriesFile(Strict):
    curves: list[CurveDef] = []
    series: list[SeriesDef] = []
    views: list[PricingView] = []


# ------------------------------ 參數 ------------------------------

class VersionDef(Strict):
    valid_from: date
    value: float
    note: str | None = None


class ReviewRule(Strict):
    """手填的參數多久該看一次（parameters.review）。到期沒有更新、也沒有確認過「沒有變化」，就提醒。

    二選一：
      days    距上一次更新或確認超過這麼多天就提醒（配額、稅率這類不定期調整的）
      yearly  每年這一天（MM-DD）會有新值：過了這天還沒有當年的新版本、也沒確認過，就提醒（Worldscale 基準費率）
    why 寫給看到提醒的人：為什麼要更新、新值上哪裡找。
    until：這一天起不再提醒（這個數不會再有新值了，例如已經退出 OPEC+ 的國家的配額）。最後一期的值照樣用，
    從沒填過的仍然標「待填」。
    """
    days: int | None = Field(default=None, ge=1, le=3650)
    yearly: str | None = Field(default=None, pattern=r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
    until: date | None = None
    why: str | None = None

    @model_validator(mode="after")
    def _one(self):
        if (self.days is None) == (self.yearly is None):
            raise ValueError("review 的 days 和 yearly 必須寫一個，且只能寫一個")
        if self.yearly is not None:
            date(2024, int(self.yearly[:2]), int(self.yearly[3:]))       # 2024 是閏年：02-29 可以，02-30 不行
        return self


class ParameterDef(Strict):
    """參數 = 帶生效日期的常數。

    寫 value（自始生效）或 versions（多個生效日期）二選一；兩個都不寫表示「必填但尚未提供」，
    用到它的指標會顯示「缺參數」。verified=false 表示數值是暫定的，尚待核對。
    """
    key: str = Code
    name_zh: str
    unit: str = "1"
    group: str = "通用"
    description: str | None = None
    value: float | None = None
    versions: list[VersionDef] = []
    verified: bool = False
    model: str | None = None       # 由哪個煉廠模型生成（手寫的參數不填）
    review: ReviewRule | None = None   # 多久該看一次；不寫 = 不會變的常數（換算係數等），不提醒
    # 可以不填：只有選了某種算法才用到的數（例如進料配比裡「手填價格」的價格）。沒有值不算「必填但沒填」
    optional: bool = False

    @model_validator(mode="after")
    def _one_way(self):
        if self.value is not None and self.versions:
            raise ValueError("value 和 versions 只能寫一個")
        return self

    @property
    def seed_versions(self) -> list[VersionDef]:
        if self.value is not None:
            return [VersionDef(valid_from=EPOCH, value=self.value)]
        return sorted(self.versions, key=lambda v: v.valid_from)


# ------------------------------ 指標 ------------------------------

class IndicatorDef(Strict):
    code: str = Code
    name_zh: str
    module: Module
    group: str = "其他"            # 前台分組用
    unit: str
    formula: str
    ffill_limit: int = Field(default=0, ge=0)   # 輸入缺值時最多沿用幾天（跨市場假期）
    # year：這個指標的值只在它所在的那一年有效（每年 1 月 1 日換新的費率）。別的指標引用它、當天缺值要沿用前幾天的時，
    # 不跨過 1 月 1 日：上一年的值在新年裡當作沒有（那天上一層沒有結果，不會用去年的數算出一個錯的）
    valid_within: Literal["year"] | None = None
    notes: str | None = None
    hidden: bool = False           # 中間量：不在列表裡顯示，但可以被引用和追溯
    model: str | None = None       # 由哪個煉廠模型生成


# ------------------------------ 煉廠模型 ------------------------------

class GradeDef(Strict):
    """一個具體油種的原料：成本可以按「基準 + 貼水」或直接按價格算，在後台「進料配比」頁選口徑。

    口徑是一個參數 RM_{模型}_Q_{原料}，值是下面的序號（沒有評估價的油種只有 1、2）：
      1 手填貼水     基準（模型 grades.base，另算的口徑用各自的基準）+ 參數 RM_{模型}_D_{原料}
      2 手填價格     參數 RM_{模型}_P_{原料}（到岸價）
      3 跟評估到岸價 assessed_price 那條序列
      4 跟評估貼水   基準 + assessed_diff 那條序列
    貼水和價格的單位是 grades.unit（美元/桶）；折成模型單位用 grades.to_feed 那條式子。
    """
    diff: float = 0.0                       # 手填貼水的初始值
    price: float | None = None              # 手填價格的初始值（沒填的話選了口徑 2 就沒有結果，要先填價格）
    mode: int = Field(default=1, ge=1, le=4)
    assessed_price: str | None = None       # 數據商評估的到岸價（序列或指標）
    assessed_diff: str | None = None        # 數據商評估的到岸升貼水
    bbl_per_t: str | None = None            # 這個油種的桶/噸參數；不寫用 grades.bbl_per_t

    @model_validator(mode="after")
    def _check(self):
        if self.assessed_diff and not self.assessed_price:
            raise ValueError("寫了 assessed_diff 就要同時寫 assessed_price")
        if self.mode > self.mode_count:
            raise ValueError(f"這個油種只有 {self.mode_count} 種口徑，mode 不能是 {self.mode}")
        return self

    @property
    def mode_count(self) -> int:
        return 4 if self.assessed_diff else 3 if self.assessed_price else 2


class FeedDef(Strict):
    code: str = Code
    name_zh: str
    price: str | None = None       # 公式片段，單位必須等於模型的 unit。和 grade 二選一
    share: float = Field(ge=0, le=1)
    # 另算的口徑（模型 feed_bases 裡的代碼）下用哪個價格；沒寫的口徑沿用 price
    prices: dict[str, str] = {}
    grade: GradeDef | None = None

    @model_validator(mode="after")
    def _check(self):
        if (self.price is None) == (self.grade is None):
            raise ValueError(f"原料 {self.code}：price 和 grade 要寫其中一個（而且只寫一個）")
        if self.grade is not None and self.prices:
            raise ValueError(f"原料 {self.code}：按油種（grade）算的原料不用寫 prices，各口徑的基準在 feed_bases 裡")
        return self


class FeedBasisDef(Strict):
    """另算一條「換一個原油基準」的毛利（例如把當天的近月 Brent 換成遠一點的合約）。產品價不變，稅跟著重算。"""
    code: str = Code
    name_zh: str
    base: str                      # 按油種算的原料在這個口徑下的基準（美元/桶的序列或指標）
    note: str | None = None


class GradesDef(Strict):
    """按油種算原料成本時，全模型共用的設定。"""
    base: str                      # 當天口徑的基準（貼水加在它上面）
    unit: str = "USD/bbl"          # 貼水、價格的單位
    bbl_per_t: str                 # 預設的桶/噸參數
    # 把「美元/桶的到岸價」折成模型單位的式子：{price} 換成到岸價，{bbl_per_t} 換成這個油種的桶/噸參數
    to_feed: str

    @model_validator(mode="after")
    def _check(self):
        if "{price}" not in self.to_feed or "{bbl_per_t}" not in self.to_feed:
            raise ValueError("grades.to_feed 裡要有 {price} 和 {bbl_per_t}")
        return self


class ProductDef(Strict):
    code: str = Code
    name_zh: str
    price: str                     # 公式片段，單位必須等於模型的 unit
    yield_: float = Field(alias="yield", gt=0, le=1)
    consumption_tax: str | None = None   # 從量消費稅的參數 key（單位同模型 unit）


class CostDef(Strict):
    code: str = Code
    name_zh: str
    value: float | None = None
    description: str | None = None


class TaxDef(Strict):
    """中國的增值稅 + 附加。產品價與原料成本都是含增值稅價。"""
    vat_rate: str                  # 參數 key
    surcharge_rate: str            # 參數 key：城建 + 教育附加，計稅基礎是 增值稅 + 消費稅


class RefineryModelDef(Strict):
    code: str = Code
    name_zh: str
    kind: Literal["benchmark", "fuel", "integrated"]
    location: str
    unit: str                      # 模型口徑：每桶原油（USD/bbl）或每噸原油（CNY/t）
    ffill_limit: int = Field(default=5, ge=0)
    # 另算一條「按採購時點」的毛利：原料成本取這麼多期（原料價格的交易日）之前的。0 = 不算。
    # 煉廠今天加工的是一個多月前定價的油，油價大漲大跌時和當天口徑差很多
    feed_lag: int = Field(default=0, ge=0, le=250)
    feed_bases: list[FeedBasisDef] = []
    grades: GradesDef | None = None
    # 單品裂差（產品價 − 消費稅 − 原料總成本）：列在這裡的產品各出一條，另出一條按收率加權的合計；每個口徑各一組
    cracks: list[str] = []
    # 行業口徑的對照指標（例如數據商調查的利潤）：和模型並排顯示。模型的假設還沒核實時，水平以它為準
    reference: str | None = None
    reference_note: str | None = None
    notes: str | None = None
    feedstock: list[FeedDef] = Field(min_length=1)
    products: list[ProductDef] = Field(min_length=1)
    costs: list[CostDef] = []
    tax: TaxDef | None = None

    @model_validator(mode="after")
    def _check(self):
        if abs(sum(f.share for f in self.feedstock) - 1) > 1e-9:
            raise ValueError("原料配比 share 之和必須等於 1")
        if sum(p.yield_ for p in self.products) > 1 + 1e-9:
            raise ValueError("產品收率之和不能超過 1")
        for label, items in (("原料", self.feedstock), ("產品", self.products), ("成本", self.costs)):
            codes = [i.code for i in items]
            if len(codes) != len(set(codes)):
                raise ValueError(f"{label}代碼重複")
        if self.tax is None and any(p.consumption_tax for p in self.products):
            raise ValueError("產品寫了 consumption_tax 但模型沒有 tax 設定")
        bases = [b.code for b in self.feed_bases]
        if len(bases) != len(set(bases)) or "LAGGED" in bases:
            raise ValueError("feed_bases 的代碼重複（LAGGED 留給按採購時點的口徑）")
        for f in self.feedstock:
            if f.grade is not None and self.grades is None:
                raise ValueError(f"原料 {f.code} 按油種算（grade），模型要有 grades 設定")
            if unknown := set(f.prices) - set(bases):
                raise ValueError(f"原料 {f.code} 的 prices 寫了 feed_bases 裡沒有的口徑：{'、'.join(sorted(unknown))}")
        if unknown := set(self.cracks) - {p.code for p in self.products}:
            raise ValueError(f"cracks 裡有不是本模型產品的代碼：{'、'.join(sorted(unknown))}")
        return self


# ------------------------------ 平衡表 ------------------------------

class BalanceLineDef(Strict):
    code: str = Code
    name_zh: str
    value: str                     # 公式片段，單位必須等於平衡表的 unit


class BalanceDef(Strict):
    """供需平衡表：供應各項之和 − 需求各項之和 = 平衡（隱含庫存變化）。"""
    code: str = Code
    name_zh: str
    unit: str
    frequency: Frequency
    ffill_limit: int = Field(default=0, ge=0)
    notes: str | None = None
    supply: list[BalanceLineDef] = Field(min_length=1)
    demand: list[BalanceLineDef] = Field(min_length=1)
    actual_stock_change: str | None = None     # 公式片段：實際觀測到的庫存變化，用來算未解釋項

    @model_validator(mode="after")
    def _check(self):
        codes = [line.code for line in (*self.supply, *self.demand)]
        if len(codes) != len(set(codes)):
            raise ValueError("供應和需求各項的代碼不能重複")
        return self


# ------------------------------ 關係模型 ------------------------------

class RelationDef(Strict):
    """兩個量之間的關係：y = a + b·x（可帶轉折點、穩健回歸、滯後，見 analytics.fit_relation）。
    用來回答「按現在的 x，y 通常在什麼水平」。換寫法之前先看回測裡的樣本外比較。"""
    code: str = Code
    name_zh: str
    y: str                         # 序列或指標代碼
    x: str
    lookback_days: int = Field(default=1095, ge=30)     # 用最近多少天的樣本來擬合
    min_points: int = Field(default=30, ge=10)          # 樣本少於這個數就不擬合
    method: Literal["ols", "huber"] = "ols"             # huber：穩健回歸，少數異常值帶不動整條線
    shape: Literal["linear", "hinge"] = "linear"        # hinge：自動找一個轉折點，兩側斜率不同
    lag_days: int = Field(default=0, ge=0, le=365)      # x 領先 y 幾天：配對 y(t) 和 x(t − lag_days)
    notes: str | None = None


# ------------------------------ 信號 ------------------------------

class SignalDef(Strict):
    """一個方向信號：看某個序列或指標的最新值相對自身歷史偏高還是偏低。

    z = (最新值 − 回看期均值) / 回看期標準差；score = clip(z / 2, −1, 1) × direction。
    detrend = linear 時改成和回看期的線性趨勢比：z = 最新值偏離趨勢線的幅度 / 殘差標準差。
    direction = +1 表示數值越高對油價越利多，−1 表示越高越利空。
    """
    code: str = Code
    name_zh: str
    module: Literal["spread", "balance", "refinery", "positioning"]     # 地緣模組的信號來自事件庫，不在這裡定義
    input: str
    direction: Literal[1, -1]
    lookback_days: int = Field(default=730, ge=30)
    min_points: int = Field(default=30, ge=10)
    weight: float = Field(default=1.0, ge=0)   # 初始權重；之後是參數 W_{code}（可按回測結果採用新版本）
    # none：和回看期均值比；linear：和回看期的線性趨勢比（有趨勢的指標用，否則 z 會長期偏一邊）
    detrend: Literal["none", "linear"] = "none"
    # value：看 input（序列或指標）相對自身歷史的位置（預設）
    # fair_value：input 是公允價值模型代碼（fair_value.yaml），z = 價格偏離公允價值的標準差數；direction 一般是 −1
    #             （價格高於公允價值看空）。lookback_days / min_points / detrend 不用（窗口在模型裡設）
    source: Literal["value", "fair_value"] = "value"
    notes: str | None = None

    @property
    def weight_parameter(self) -> str:
        return f"W_{self.code}"


# ------------------------------ 地緣：事件預案 ------------------------------

EventCategory = Literal["conflict", "chokepoint", "sanction", "opec_policy", "outage", "policy", "demand", "other"]


class ImpactDef(Strict):
    target: str                    # 序列或指標代碼，通常是平衡表的單項
    delta: float                   # 示意值：套用時由使用者確認或修改
    duration_days: int | None = Field(default=None, ge=1)     # 空 = 一直持續
    note: str | None = None


class PlaybookDef(Strict):
    """事件預案：某一類事件通常影響哪些項目。套用到具體事件時生成一個情境，數值可以逐項改。"""
    code: str = Code
    name_zh: str
    category: EventCategory
    description: str
    impacts: list[ImpactDef] = Field(min_length=1)


class AnalogDef(Strict):
    """歷史事件類比：只記事實和出處。市場反應由 analogs.py 用平台裡的價格現算，不寫在配置裡。"""
    code: str = Code
    name_zh: str
    date: date
    category: EventCategory
    region: str | None = None
    supply_loss_mbd: float | None = Field(default=None, gt=0)
    supply_note: str | None = None
    description: str
    sources: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> AnalogDef:
        if any(not s.startswith("https://") for s in self.sources):
            raise ValueError(f"類比 {self.code}：出處要寫 https:// 開頭的完整連結")
        if self.supply_loss_mbd is not None and not self.supply_note:
            raise ValueError(f"類比 {self.code}：寫了供應損失就要在 supply_note 寫明口徑和出處")
        return self


# ------------------------------ 推演設定 ------------------------------

class HorizonDef(Strict):
    code: str = Code
    name_zh: str
    calendar_days: int = Field(ge=1)
    trading_days: int = Field(ge=1)


class SensitivityEstimate(Strict):
    """從歷史估計「庫存變化 → 價格變化」的設定。"""
    stocks: str                                   # 庫存序列（月度，例如 OECD 商業庫存），單位要和 平衡 × 天 一致
    lookback_days: int = Field(default=3650, ge=365)
    min_points: int = Field(default=36, ge=12)


class StatDriftModel(Strict):
    """統計漂移模型（見 stats_models.py）。推演選它之前，最近一次回測裡它必須讓 1 個月的誤差顯著變小。"""
    code: str = Code
    name_zh: str
    kind: Literal["momentum"] = "momentum"
    lookback_days: int = Field(default=63, ge=5, le=252)       # 過去多少個交易日的漲跌當 x
    window_days: int = Field(default=756, ge=126, le=2520)     # 只用最近這麼多個交易日的樣本估計
    min_points: int = Field(default=120, ge=30)
    t_min: float = Field(default=2.0, ge=1.0, le=5.0)          # 斜率的 |t| 低於它不給漂移
    notes: str | None = None


class ProjectionSettings(Strict):
    """價格推演的全局設定。算法見 projection.py。"""
    anchor: str                    # 推演的價格：序列代碼
    balance_indicator: str         # 用哪個平衡指標衡量情境對供需的影響
    sensitivity_parameter: str     # 參數 key：累積庫存每變化一個單位，價格反向變化多少
    sensitivity_estimate: SensitivityEstimate | None = None    # 從歷史估計敏感度的設定（見 sensitivity.py）
    volatility_lookback: int = Field(default=250, ge=20)
    volatility_min_points: int = Field(default=60, ge=20)
    volatility_method: Literal["historical", "ewma"] = "historical"   # 區間用哪種波動率（回測裡並排比較）
    ewma_lambda: float = Field(default=0.94, ge=0.8, le=0.995)
    drift_models: list[StatDriftModel] = []                           # 統計漂移模型，和公允價值模型並列可選
    horizons: list[HorizonDef] = Field(min_length=1)
    module_weights: dict[ModuleName, str]   # 模組 → 權重參數 key


# ------------------------------ 定時任務 ------------------------------

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class JobDef(Strict):
    """一個定時任務：什麼時候、做什麼。

    時間二選一：
      at + days        每逢 days 的 at 時刻（時區見 schedule.yaml 的 timezone）。可再加 day_of_month 限定每月幾號
      every_minutes    每隔幾分鐘
    動作：
      pull             從拉取型數據源取數（source = 數據源代碼）。沒配密鑰時記為「跳過」，不算失敗
      import_folder    導入收件夾裡的 Excel / CSV（folder = data/ 下的文件夾）。記在哪個數據源名下按文件內容認，
                       認不出的不收；source 不用寫（舊配置裡寫了的不報錯，也不再用）
      report           生成報告（kind = daily / weekly / monthly；narrative = 是否讓大模型加解讀）
      check_freshness  檢查數據有沒有斷更（規則在 freshness.yaml）。有斷更時記為失敗，從而觸發通知
      check_parameters 檢查手填的參數有沒有該更新的（每個參數的 review 規則）。有就記為失敗，從而觸發通知
      backup           備份數據庫、配置和原始文件，並按 backup.yaml 清理舊的定時備份
      calendar         同步金十財經日曆（含市場預期），把超預期換算成序列（規則在 jin10.yaml）
      news             同步金十快訊，只收錄命中原油關鍵詞的（關鍵詞在 jin10.yaml）
    """
    code: str = Code
    name_zh: str
    enabled: bool = True
    action: Literal["pull", "import_folder", "report", "check_freshness", "check_parameters", "backup", "calendar",
                    "news"]
    at: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] | Literal["daily", "weekdays"] = "daily"
    day_of_month: int | None = Field(default=None, ge=1, le=28)
    every_minutes: int | None = Field(default=None, ge=1, le=1440)
    catch_up_hours: int = Field(default=12, ge=0, le=168)   # 程序沒開而錯過的任務，多少小時內補跑一次
    source: str | None = None
    folder: str = "inbox"
    kind: Literal["daily", "weekly", "monthly"] | None = None
    narrative: bool = False
    # 失敗重試：上一次開始後隔 retry_minutes 分鐘再試，最多 retries 次。只對「失敗」重試，「跳過」不重試。
    # 還會重試的那次記為「失敗，待重試」，不發失敗通知；全部重試都失敗才算失敗並通知
    retries: int = Field(default=0, ge=0, le=5)
    retry_minutes: int = Field(default=15, ge=1, le=240)
    # 依賴：到點後等 after 裡的任務各自最近一次該跑的那次執行完（完成、跳過或最終失敗）再執行，
    # 最多等 wait_minutes 分鐘；等不到就照常執行，並在結果裡註明。手動運行不等
    after: list[str] = []
    wait_minutes: int = Field(default=120, ge=0, le=720)
    # 通知發到哪些渠道（notifications.yaml 的渠道代碼）。不寫 = 所有 default 為 true 的渠道；寫 [] = 這個任務不發通知
    notify: list[str] | None = None

    @model_validator(mode="after")
    def _check(self):
        if (self.at is None) == (self.every_minutes is None):
            raise ValueError("at 和 every_minutes 必須寫一個，且只能寫一個")
        if self.every_minutes is not None and (self.days != "daily" or self.day_of_month is not None):
            raise ValueError("every_minutes 不能和 days / day_of_month 一起用")
        if self.action == "pull" and not self.source:
            raise ValueError("pull 任務需要 source")
        if self.action == "report" and not self.kind:
            raise ValueError("report 任務需要 kind")
        if ".." in self.folder or self.folder.startswith(("/", "\\")):
            raise ValueError("folder 必須是 data/ 下的相對路徑")
        if self.retries and self.every_minutes is not None and self.retry_minutes * self.retries >= self.every_minutes:
            raise ValueError(f"{self.code}：重試要在下一次定時執行之前做完（retries × retry_minutes < every_minutes）")
        if self.code in self.after:
            raise ValueError(f"{self.code}：after 不能寫自己")
        if self.after and self.at is not None and self.wait_minutes > self.catch_up_hours * 60:
            raise ValueError(f"{self.code}：wait_minutes 不能超過補跑期限（catch_up_hours），否則等完就過期了")
        return self

    @property
    def weekdays(self) -> set[int]:
        if self.days == "daily":
            return set(range(7))
        if self.days == "weekdays":
            return set(range(5))
        return {WEEKDAYS.index(d) for d in self.days}


class ScheduleDef(Strict):
    timezone: str = "Asia/Shanghai"
    jobs: list[JobDef] = []

    @model_validator(mode="after")
    def _dependencies(self) -> ScheduleDef:
        codes = {j.code for j in self.jobs}
        for job in self.jobs:
            unknown = [c for c in job.after if c not in codes]
            if unknown:
                raise ValueError(f"任務 {job.code} 的 after 裡有不存在的任務：{', '.join(unknown)}")
        after = {j.code: j.after for j in self.jobs}

        def visit(code: str, path: list[str]) -> None:
            if code in path:
                raise ValueError("任務依賴成環：" + " → ".join([*path[path.index(code):], code]))
            for dep in after[code]:
                visit(dep, [*path, code])
        for code in after:
            visit(code, [])
        return self


# ------------------------------ 通知 ------------------------------

CHANNEL_CREDENTIALS = {"wecom": "NOTIFY_WECOM_WEBHOOK", "dingtalk": "NOTIFY_DINGTALK_WEBHOOK",
                       "feishu": "NOTIFY_FEISHU_WEBHOOK", "slack": "NOTIFY_SLACK_WEBHOOK",
                       "webhook": "NOTIFY_WEBHOOK_URL", "email": "SMTP_PASSWORD"}


class ChannelDef(Strict):
    """一個通知渠道。地址和密碼不寫在這裡：群機器人的地址本身就是密鑰，一律用 crudelab secret set 保存。

    type 與對應的密鑰名：
      wecom 企業微信群機器人 → NOTIFY_WECOM_WEBHOOK      dingtalk 釘釘群機器人 → NOTIFY_DINGTALK_WEBHOOK
      feishu 飛書群機器人   → NOTIFY_FEISHU_WEBHOOK      slack → NOTIFY_SLACK_WEBHOOK
      webhook 自定義地址（收到一個 JSON）→ NOTIFY_WEBHOOK_URL
      email 郵件 → SMTP_PASSWORD（其餘郵件設定寫在這裡）
    同一種類型有好幾個群時，用 credential 指定帶後綴的密鑰名，例如 NOTIFY_WECOM_WEBHOOK_TRADING（#44）。
    default：沒寫 notify 的任務是否發到這個渠道。只想給個別任務用的群，設成 false，再在那些任務的 notify 裡點名。
    """
    code: str = Code
    name_zh: str
    type: Literal["wecom", "dingtalk", "feishu", "slack", "webhook", "email"]
    enabled: bool = True
    smtp_host: str | None = None
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_security: Literal["ssl", "starttls"] = "ssl"
    smtp_username: str | None = None
    mail_from: str | None = None
    mail_to: list[str] = []
    credential: str | None = None
    default: bool = True

    @model_validator(mode="after")
    def _check(self):
        if self.type == "email" and not (self.smtp_host and self.mail_from and self.mail_to):
            raise ValueError("email 渠道需要 smtp_host、mail_from、mail_to")
        if self.credential is not None:
            base = "SMTP_PASSWORD" if self.type == "email" else CHANNEL_CREDENTIALS[self.type]
            if base_name(self.credential) != base:
                raise ValueError(f"渠道 {self.code}：{self.type} 的 credential 要寫成 {base} 或 {base}_後綴"
                                 f"（後綴用大寫字母和數字），現在是 {self.credential}")
        return self


class NotificationsDef(Strict):
    """什麼時候發通知。目前只針對定時任務：失敗、持續失敗的提醒、恢復。"""
    on_failure: bool = True
    on_recovery: bool = True
    repeat_hours: int = Field(default=6, ge=1, le=168)     # 持續失敗時，隔多久再提醒一次
    channels: list[ChannelDef] = []


# ------------------------------ 數據新鮮度 ------------------------------

class FreshnessRule(Strict):
    """一種頻率的序列多久沒更新算斷更。

    basis   observed：看最新一個數據點的日期（不晚於今天）離今天多遠
            received：看最近一次收到新值或修訂的時間離今天多遠。帶預測期的月度、季度數據用這個，
                      因為它們的「最新日期」本來就在未來，看日期永遠不會斷更
    count   weekdays：只數周一至周五（日度行情用，周末不算）；calendar：日曆天
    """
    max_days: int = Field(ge=1, le=400)
    basis: Literal["observed", "received"] = "observed"
    count: Literal["weekdays", "calendar"] = "calendar"


class FreshnessOverride(FreshnessRule):
    series: str


class RepeatRule(Strict):
    """重複報價：同一個數連續出現 max_run 次以上，當作數據商沿用舊值（見 repeats.py）。
    只看日度序列，只數周一到周五的數據點（有些報價周末也掛，照抄周五的，不算）。
    kinds 是要檢查的序列類型：期貨結算價、匯率在假期或冷門月份不變是正常的，預設不查。
    slow：掛牌價、不是每天評估的價（煉廠出廠價、聽到報盤才改的升貼水）：幾天不動是常態，用更長的期限 slow_max_run。"""
    max_run: int = Field(default=5, ge=2, le=250)
    kinds: list[SeriesKind] = ["spot", "diff"]
    series: list[str] = []          # 另外要檢查的序列（不在 kinds 裡的）
    ignore: list[str] = []          # 不檢查的序列（例如本來就每周才更新一次、每天沿用是正常的）
    slow: list[str] = []            # 幾天不動是常態的序列：期限用 slow_max_run
    slow_max_run: int = Field(default=15, ge=2, le=250)

    def limit(self, code: str) -> int:
        return self.slow_max_run if code in self.slow else self.max_run


class ReleaseRule(Strict):
    """一組月度數據通常什麼時候發佈（config/releases.yaml）。用來分辨「還沒到發佈時間」和「比平時晚了」。

    P 月的數通常在 P + months_after 月的 day 日前後發佈，過了 tolerance_days 天還沒有才算晚。
    late_months   個別月份的數發得更晚：{1: 2} = 1 月的數要晚 2 個月（和 2 月的一起在 3 月發）
    skip_months   這些月份的數根本不單獨發佈（統計局的 1、2 月）：那幾個月不算缺、不提醒
    fallback      沒有數的期間，暫估時改用這條序列的數（單位、頻率要一樣），不是沿用上一期
    verified      發佈時間核對過沒有。沒核對的是按常識寫的，頁面上會標出來
    """
    series: list[str] = Field(min_length=1)
    publisher: str
    months_after: int = Field(default=1, ge=0, le=6)
    day: int = Field(ge=1, le=31)
    tolerance_days: int = Field(default=5, ge=0, le=60)
    late_months: dict[int, int] = {}
    skip_months: list[int] = []
    skip_why: str | None = None
    fallback: str | None = None
    note: str | None = None
    verified: bool = False

    @model_validator(mode="after")
    def _months(self):
        bad = [m for m in (*self.late_months, *self.skip_months) if not 1 <= m <= 12]
        if bad:
            raise ValueError(f"月份要在 1–12 之間：{bad}")
        if any(not 0 <= v <= 6 for v in self.late_months.values()):
            raise ValueError("late_months 的值是晚幾個月，0–6")
        return self


class ReleasesDef(Strict):
    """月度數據的發佈日曆，和「最新一個月缺數時怎麼暫估」的設定。"""
    max_carry: int = Field(default=1, ge=0, le=3)      # 暫估時，缺的那一項最多沿用幾期之前的數
    rules: list[ReleaseRule] = []


class SpikeRule(Strict):
    """單日錯價檢查（見 spikes.py）。confirmed：已經核對過、確實是行情的日子，導入時不再提醒。"""
    confirmed: dict[str, list[date]] = {}


class FreshnessDef(Strict):
    defaults: dict[Literal["daily", "weekly", "monthly", "quarterly"], FreshnessRule] = {
        "daily": FreshnessRule(max_days=3, count="weekdays"),
        "weekly": FreshnessRule(max_days=14),
        "monthly": FreshnessRule(max_days=40, basis="received"),
        "quarterly": FreshnessRule(max_days=45, basis="received"),
    }
    watch: Literal["has_data", "all"] = "has_data"      # has_data：只檢查有過數據的序列
    required: list[str] = []                            # 必須有數據的序列：從沒有過數據也報
    ignore: list[str] = []                              # 不檢查的序列
    overrides: list[FreshnessOverride] = []
    repeats: RepeatRule = RepeatRule()
    spikes: SpikeRule = SpikeRule()


# ------------------------------ 前台菜單 ------------------------------

class MenuChild(Strict):
    """子菜單下面的一項（菜單的第三級）：那一塊裡有名字的圖、表，或要先選一下才看到的東西（某條曲線、某張平衡表、某個模型）。
    落點是頁面裡標了 data-anchor="key" 的元素。放指標的子菜單不用寫：第三級自動列出它常顯的指標。"""
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=40)
    title: str = Field(pattern=r"\S")     # 不能是空的：菜單裡會出現一個沒字的項
    hint: str = ""                 # 一句話說明
    write: bool = False            # 用來改東西的（加入分支）：只讀帳號的菜單裡不列


class MenuSection(Strict):
    """標題欄下面的一個子菜單。有看板的頁面裡，指標放在 core（常顯）或 more（收起）；
    also 是主位置在別處、這裡再放一次的。"""
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=32)
    title: str
    hint: str = ""                 # 一句話說明，給導航的下拉菜單用
    block: bool = False            # 頁面上本來就有的區塊（平衡表、模型、圖），不放指標
    write: bool = False            # 這一塊是用來改東西的（記一筆、新增事件）：只讀帳號的菜單裡不列
    core: list[str] = []
    more: list[str] = []
    also: list[str] = []
    children: list[MenuChild] = []     # 第三級：這一塊裡面的圖、表、選項


class MenuPage(Strict):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=32)     # 前台頁面的代號（網址 # 後面那一段）
    title: str
    hint: str = ""                 # 一句話說明，顯示在下拉菜單裡
    module: Module | None = None   # 寫了就是有指標看板的頁面：這個 module 的指標按 sections 排
    sections: list[MenuSection] = []


class MenuDef(Strict):
    pages: list[MenuPage] = []


# ------------------------------ 回測 ------------------------------

DEFAULT_PUBLICATION_LAGS: dict[Frequency, int] = {"daily": 0, "weekly": 5, "monthly": 40, "quarterly": 60}


class BacktestSettings(Strict):
    """回測的設定。算法見 backtest.py。"""
    anchor: str | None = None                  # 用哪個價格算之後的收益；不填就用 projection.yaml 的 anchor
    # 按數據日期回測時，每種頻率的數據在它的日期之後幾天才算「已知」（發佈延遲）
    publication_lag_days: dict[Frequency, int] = Field(default_factory=lambda: dict(DEFAULT_PUBLICATION_LAGS))
    neutral_band: float = Field(default=0.15, gt=0, lt=1)    # 分數絕對值小於它算「中性」，不計入命中率
    min_effective_samples: int = Field(default=30, ge=5)      # 有效樣本少於它就標為樣本不足
    vintage_max_dates: int = Field(default=400, ge=10)        # 按入庫時間回測最多評估多少個日期（每個日期都要重算一遍）
    calibration_horizon: str = "M1"                           # 用哪個期限的預測力校準權重（見 backtest.calibrate）

    @field_validator("publication_lag_days")
    @classmethod
    def _all_frequencies(cls, value: dict) -> dict:
        """配置裡只寫了幾種頻率時，其餘用預設值補上：否則那種頻率的數據一回測就因為查不到延遲而中斷。"""
        return {**DEFAULT_PUBLICATION_LAGS, **value}


# ------------------------------ 大模型的調用限制 ------------------------------

class LLMSettings(Strict):
    """用哪一家大模型（見 llm/registry.py）和調用限制（見 llm/limits.py）。密鑰不在這裡。

    所有計數都按「最近 60 秒 / 最近 24 小時」滾動計算，前台、後台、調度器幾個進程共用（記在數據庫裡）。
    """
    provider: Literal["none", "deepseek", "openai", "anthropic", "compatible"] = "none"
    model: str | None = None
    base_url: str | None = Field(default=None, pattern=r"^https://")     # 只允許 https：密鑰不走明文
    max_requests_per_minute: int = Field(default=10, ge=1, le=600)
    max_requests_per_day: int = Field(default=300, ge=1, le=100000)
    max_tokens_per_day: int = Field(default=1_500_000, ge=1000)
    max_concurrent: int = Field(default=2, ge=1, le=20)
    min_interval_seconds: float = Field(default=1.0, ge=0, le=60)
    timeout_seconds: float = Field(default=120, ge=10, le=600)
    # 問答怎麼調用工具（#42，見 llm/chat.py 開頭）：auto / native（各家原生工具調用）/ json（通用協議）
    chat_protocol: Literal["auto", "native", "json"] = "auto"


# ------------------------------ 金十數據 ------------------------------

class CalendarRule(Strict):
    """財經日曆的一項怎麼變成序列：標題包含 match（以及 require，如果給了）時，
    把「實際 − 公佈時凍結的預期」乘以 scale 寫進 series（日期 = 公佈的北京時間日期）。"""
    match: str
    require: str | None = None          # 例如單位「万桶」：標題裡沒有它就不換算，免得單位錯了還照算
    series: str
    scale: float = 1.0
    note: str | None = None


class FlashAlert(Strict):
    """快訊提醒：快訊裡同時出現 all 裡的每個詞（寫了 any 的話，還要出現其中至少一個），
    就通過通知渠道發給運維（例如機構月報發佈）。看的是快訊的標題和正文。"""
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    name_zh: str
    all: list[str] = Field(min_length=1)    # 要同時出現的詞（簡體，不分大小寫）
    any: list[str] = []                     # 幾種寫法裡出現一種就行（同一件事金十有不同的叫法）
    notify: list[str] | None = None         # 發到哪些渠道（notifications.yaml 的 code）；不寫 = 所有預設渠道


class Jin10Settings(Strict):
    """金十數據（MCP）的設定。token 不在這裡：用 crudelab secret set JIN10_TOKEN 保存。"""
    url: str = Field(default="https://mcp.jin10.com/mcp", pattern=r"^https://")
    protocol_version: str = "2025-11-25"
    max_calls_per_tool_per_day: int = Field(default=1000, ge=1, le=1500)   # 對方的上限是 1500，留出餘量
    calendar_rules: list[CalendarRule] = []
    flash_keywords: list[str] = []
    flash_pages: int = Field(default=3, ge=1, le=10)
    flash_alerts: list[FlashAlert] = []
    term_overrides: dict[str, str] = {}      # 繁→簡逐字轉不出來的用詞（例如 日圓 → 日元），見 zh.py


# ------------------------------ 前台的取數限制 ------------------------------

class AccessSettings(Strict):
    """前台防批量取數（做法見 access.py）。只在開了登錄時起作用，只管前台，管理員帳號不受限。

    requests_per_minute   一個帳號一分鐘最多發多少個請求。把 13 個前台頁面各開一遍是 40 個；
                          很快地連點 40 個指標是 93 個。
    histories_per_day     一個帳號一天最多看多少個「不同的」指標（或庫存序列）的歷史數據。看過的再看不算。
                          前台看得到的指標有三百多個：這個數決定了一個帳號最快幾天能把它們取完。
    0 = 不限。每個帳號每天發了多少請求、看了多少個指標、被拒絕幾次，記在 front_usage 表裡，後台「帳號」頁看。
    """
    requests_per_minute: int = Field(default=240, ge=0, le=100000)
    histories_per_day: int = Field(default=150, ge=0, le=100000)


# ------------------------------ 備份 ------------------------------

class BackupSettings(Strict):
    """備份的設定。做法見 backup.py。

    directory 相對路徑時在數據目錄（data/）下；絕對路徑可以指向另一塊硬盤、NAS 或雲同步文件夾。
    放在和數據同一塊磁盤上只防誤刪、防改壞，防不了硬盤損壞：正式使用時務必指到別處。
    環境變量 CRUDELAB_BACKUP_DIR 優先於這裡（不同機器的路徑不同時用）。
    保留：定時備份按「每天最後一份留 keep_daily 天、每周最後一份留 keep_weekly 周、
    每月最後一份留 keep_monthly 月」清理。
    手動備份和恢復前自動做的備份不會被自動刪除。
    """
    directory: str = "backups"
    keep_daily: int = Field(default=14, ge=1, le=366)
    keep_weekly: int = Field(default=8, ge=0, le=520)
    keep_monthly: int = Field(default=12, ge=0, le=240)
    include_raw: bool = True                 # 是否備份原始文件（data/raw；在備份目錄 raw-store/ 只存一份）
    max_age_hours: int = Field(default=36, ge=1, le=24 * 31)   # 最近一次成功備份超過這個時間，後台顯示警告


# ------------------------------ 公允價值 ------------------------------

class FairValueFactor(Strict):
    input: str                          # 序列或指標代碼
    name_zh: str | None = None          # 不寫就用序列或指標的名字


class FairValueModel(Strict):
    """基本面公允價值模型：在滾動窗口裡把價格回歸到幾個基本面因子上。算法見 fair_value.py。"""
    code: str = Code
    name_zh: str
    target: str                                         # 價格序列
    transform: Literal["log", "level"] = "log"          # log：回歸對數價格，偏離按百分比理解
    factors: list[FairValueFactor] = Field(min_length=1, max_length=6)
    window_days: int = Field(default=1095, ge=180)      # 只用最近這麼多天的數據擬合
    min_points: int = Field(default=120, ge=30)         # 樣本少於它不擬合
    min_r2: float = Field(default=0.3, ge=0, lt=1)      # 擬合優度低於它：只展示，不作為推演的漂移
    notes: str | None = None

    @model_validator(mode="after")
    def _check(self):
        inputs = [f.input for f in self.factors]
        if len(inputs) != len(set(inputs)):
            raise ValueError("因子不能重複")
        if self.min_points < 10 * (len(self.factors) + 1):
            raise ValueError("min_points 至少要是 10 ×（因子數 + 1），否則擬合不穩定")
        return self
