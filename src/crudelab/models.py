"""數據表定義。表結構的變更一律通過 migrations/ 下的遷移腳本，不要直接改庫。

表按用途分組（tests/test_data_model.py 檢查每張表都歸了組）：
  主數據       unit / location / commodity / data_source / series / series_alias / parameter —— 配置文件的鏡像
  事實數據     import_batch / observation / observation_vintage / parameter_version
  外部數據     calendar_event / news_flash / external_call —— 金十財經日曆、快訊、調用記錄
  船貨         kpler_arrival_snapshot / kpler_arrival / kpler_trade_list / kpler_cargo —— Kpler 日度到港表和逐筆清單
  判斷         scenario / adjustment / event / projection / projection_case / market_view —— 人的判斷，和數據分開存
  產出         report / backtest_run —— 生成時刻的快照
  帳號         user_account / user_session / login_failure / front_usage —— 最後一張是每個帳號每天在前台取了多少數
  調度與運行   job_run / scheduler_heartbeat / switch / notification / app_setting
  大模型       llm_call / llm_pause
  修訂歷史     observation_revision
  操作日誌     audit_log
  導入台賬     import_ledger —— 每次文件入庫、撤銷導入、清除數據源各一行，另存文件；數據庫恢復之後照它重做

時間一律存 UTC（不帶時區的 datetime）。

兩條時間軸要分清：
  業務時間   observation.obs_date、parameter_version.valid_from —— 這個值「說的是哪一天」
  記錄時間   created_at / updated_at / replaced_at —— 系統「什麼時候知道的」
有了記錄時間，就能還原任意時點當時看到的數據（as_of），回測時不會偷看到後來的修訂。
"""
from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from . import clock, domain

NAMING = {"ix": "ix_%(column_0_label)s", "uq": "uq_%(table_name)s_%(column_0_name)s",
          "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s", "pk": "pk_%(table_name)s"}


def iso_utc(value: datetime | None) -> str | None:
    """數據庫裡的時間都是不帶時區的 UTC。給頁面時明確標上 Z，由頁面按使用者選的時區顯示。"""
    if value is None:
        return None
    value = value if value.tzinfo is None else value.astimezone(UTC).replace(tzinfo=None)
    return value.isoformat(timespec="seconds") + "Z"


def utcnow() -> datetime:
    """現在的時刻（UTC，不帶時區）。按台賬重做導入時是當時入庫的那一刻（見 clock.py）。"""
    return clock.fixed() or datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


# ----------------------------- 主數據（來源：config/，由 master.sync_to_db 寫入） -----------------------------

class Unit(Base):
    """單位字典（config/master/units.yaml），參與公式的量綱檢查。"""
    __tablename__ = "unit"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(64))
    dimension: Mapped[str] = mapped_column(String(32))


class Location(Base):
    """地區字典（config/master/locations.yaml）。"""
    __tablename__ = "location"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(64))
    region: Mapped[str] = mapped_column(String(32))


class Commodity(Base):
    """品種字典（config/master/commodities.yaml）。"""
    __tablename__ = "commodity"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(32))


class DataSource(Base):
    """數據源（config/master/sources.yaml）：同一序列有多個來源時按優先級取值。"""
    __tablename__ = "data_source"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))        # manual / excel / api
    status: Mapped[str] = mapped_column(String(16))      # active / reserved
    priority: Mapped[int] = mapped_column(Integer)       # 越小越優先
    notes: Mapped[str | None] = mapped_column(Text)


class Series(Base):
    """序列（config/master/series/*.yaml 的鏡像）：一條時間序列的定義，數據在 observation。"""
    __tablename__ = "series"
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(128))
    commodity_code: Mapped[str] = mapped_column(ForeignKey("commodity.code"))
    location_code: Mapped[str] = mapped_column(ForeignKey("location.code"))
    kind: Mapped[str] = mapped_column(String(16))
    unit_code: Mapped[str] = mapped_column(ForeignKey("unit.code"))
    frequency: Mapped[str] = mapped_column(String(16))
    valid_days: Mapped[int] = mapped_column(Integer)                 # 一個值最多沿用幾天
    contract: Mapped[str | None] = mapped_column(String(8))          # 連續合約月序 M1 / M2 …
    benchmark: Mapped[str | None] = mapped_column(String(64))  # 對應的基準品種
    module: Mapped[str] = mapped_column(String(16))
    external_ids: Mapped[dict] = mapped_column(JSON)                 # {"eia": "PET.…"}
    notes: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)      # 已從配置移除的序列置為 False，數據保留
    within_period: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())   # 見 SeriesDef
    vintaged: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())        # 按報告期保存
    data_from: Mapped[date | None] = mapped_column(Date)             # 這天之前的數據不入庫（見 SeriesDef）
    bad_days: Mapped[list | None] = mapped_column(JSON)              # 核對過是錯的日子（ISO 日期），不入庫
    rescale: Mapped[list | None] = mapped_column(JSON)               # 數據商寫錯單位的時段和換算（見 RescaleRule）


class SeriesAlias(Base):
    """列名 → 序列 的對照。導入時自動識別靠它；人工確認過的對應也存回這裡（origin=learned）。"""
    __tablename__ = "series_alias"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alias_norm: Mapped[str] = mapped_column(String(128), unique=True)  # 規範化後的別名（小寫、簡體、去空白，唯一）
    alias: Mapped[str] = mapped_column(String(128))  # 原文
    series_code: Mapped[str] = mapped_column(ForeignKey("series.code"))
    origin: Mapped[str] = mapped_column(String(16))                  # config / learned


class Parameter(Base):
    """參數的說明信息。數值在 parameter_version 裡，帶生效日期。"""
    __tablename__ = "parameter"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(128))
    unit: Mapped[str] = mapped_column(String(32))  # 單位（參與量綱檢查）
    group: Mapped[str] = mapped_column("grp", String(64))           # 分組（後台顯示用；列名 grp 避開 SQL 保留字）
    description: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64))            # 由哪個煉廠模型生成
    verified: Mapped[bool] = mapped_column(Boolean, default=False)   # 數值是否已由人核對
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# ----------------------------- 事實數據 -----------------------------

class ParameterVersion(Base):
    """參數值，只增不改。

    某一天生效的值 = valid_from 不晚於那一天的版本中 valid_from 最新的那個；
    同一個 valid_from 有多條記錄時（更正），以 id 最大的為準。
    """
    __tablename__ = "parameter_version"
    __table_args__ = (Index("ix_parameter_version_key_valid_from", "key", "valid_from"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(ForeignKey("parameter.key"))
    valid_from: Mapped[date] = mapped_column(Date)  # 生效日期（業務時間）
    value: Mapped[float] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ImportBatch(Base):
    """一次文件導入。原文件按 sha256 保存在 data/raw/，批次記下當時用的列對應。"""
    __tablename__ = "import_batch"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_code: Mapped[str] = mapped_column(ForeignKey("data_source.code"))
    filename: Mapped[str] = mapped_column(String(256))  # 上傳時的文件名
    sha256: Mapped[str] = mapped_column(String(64), index=True)  # 文件內容的 SHA-256
    stored_path: Mapped[str] = mapped_column(String(512))  # 原文件保存位置
    status: Mapped[str] = mapped_column(String(16))                  # previewed / committed
    mapping: Mapped[dict | None] = mapped_column(JSON)  # 當時用的列對應
    stats: Mapped[dict | None] = mapped_column(JSON)  # 導入結果統計
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64))
    vintage: Mapped[date | None] = mapped_column(Date)               # 機構報告的發佈日期（補錄歷史報告時填）
    undo: Mapped[dict | None] = mapped_column(JSON)    # 撤銷用：這批對按期保存表的改動（見 import_revert.revert_batch）
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime)   # 撤銷時間（UTC；空 = 沒撤銷）
    reverted_by: Mapped[str | None] = mapped_column(String(64))      # 誰撤銷的


class Observation(Base):
    """一個數據點的當前值：某序列、某天、某來源。同一序列同一天可以並存多個來源。"""
    __tablename__ = "observation"
    __table_args__ = (UniqueConstraint("series_code", "obs_date", "source_code"),
                      Index("ix_observation_series_code_obs_date", "series_code", "obs_date"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_code: Mapped[str] = mapped_column(ForeignKey("series.code"))
    obs_date: Mapped[date] = mapped_column(Date)
    value: Mapped[float] = mapped_column(Float)
    source_code: Mapped[str] = mapped_column(ForeignKey("data_source.code"))
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id"))
    source_ref: Mapped[str | None] = mapped_column(String(256))      # 例如 "Sheet1!C15"
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)   # 第一次入庫
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)   # 當前值入庫


class ObservationVintage(Base):
    """按期保存的序列（機構預測：STEO、IEA、OPEC）每一期報告裡的數字。vintage = 那一期的發佈日期。

    主表 observation 保存最新一期（頁面照常用）；這裡保存每一期，用來還原「某天之前發佈的最新一期是什麼」，
    回測就不會用到後來的修訂。
    帶報告期的導入（補錄報告）每一期都記一行，數字沒變也記：後來補錄更早的一期時，靠它知道之後那期確認過什麼。
    每天自動取數（不帶報告期）數字沒變時不加行，只把 confirmed_at 延到當天：一行代表「從 vintage 到 confirmed_at
    每天取到的都是這個數」。
    """
    __tablename__ = "observation_vintage"
    __table_args__ = (UniqueConstraint("series_code", "obs_date", "source_code", "vintage"),
                      Index("ix_observation_vintage_series_code_vintage", "series_code", "vintage"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_code: Mapped[str] = mapped_column(ForeignKey("series.code"))
    obs_date: Mapped[date] = mapped_column(Date)
    source_code: Mapped[str] = mapped_column(ForeignKey("data_source.code"))
    vintage: Mapped[date] = mapped_column(Date)  # 報告期（機構報告的發佈日期）
    value: Mapped[float] = mapped_column(Float)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id"))
    source_ref: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    confirmed_at: Mapped[date | None] = mapped_column(Date)  # 每天自動取數確認到哪天（空 = 只有 vintage 那一期）


class ScenarioRow(Base):
    """情境：一組有名字的人為調整，疊加在數據之上，不改動數據本身。"""
    __tablename__ = "scenario"
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)


class Adjustment(Base):
    """一條調整：在某段日期裡，給某個序列或指標加上一個數。只增不改；撤銷是填 removed_at。"""
    __tablename__ = "adjustment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scenario_code: Mapped[str] = mapped_column(ForeignKey("scenario.code"), index=True)
    target: Mapped[str] = mapped_column(String(64))                  # 序列或指標代碼
    date_from: Mapped[date] = mapped_column(Date)  # 從哪天起生效
    date_to: Mapped[date | None] = mapped_column(Date)               # 空 = 一直持續
    delta: Mapped[float] = mapped_column(Float)  # 加上的量（單位同目標）
    note: Mapped[str | None] = mapped_column(Text)                   # 依據：為什麼這樣調
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Event(Base):
    """地緣事件。draft=True 的是大模型從文字裡抽取、還沒有人確認的草稿，不參與任何計算。"""
    __tablename__ = "event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(16))
    location_code: Mapped[str | None] = mapped_column(String(32))  # 地區（地區字典的代碼）
    status: Mapped[str] = mapped_column(String(16))      # rumor / confirmed / ongoing / resolved / dismissed
    bias: Mapped[int] = mapped_column(Integer)                       # 對油價的方向判斷：−2 強利空 … +2 強利多
    started_on: Mapped[date | None] = mapped_column(Date)  # 開始日期
    ended_on: Mapped[date | None] = mapped_column(Date)  # 結束日期（空 = 仍在進行）
    summary: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)                 # 出處：連結或原文摘錄
    scenario_code: Mapped[str | None] = mapped_column(ForeignKey("scenario.code"))   # 這個事件的量化影響
    probability: Mapped[float | None] = mapped_column(Float)         # 推演期限內發生 / 持續的機率 0–1（人的判斷）
    price_premium: Mapped[float | None] = mapped_column(Float)       # 發生時直接加在價格上的溢價（錨定價格的單位）
    origin: Mapped[str] = mapped_column(String(16))                  # manual / llm
    draft: Mapped[bool] = mapped_column(Boolean, default=False)  # 大模型抽取、尚未確認的草稿（不參與計算）
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Projection(Base):
    """一次價格推演的設定：若干個情境分支，各有機率。結果每次按當前數據現算。"""
    __tablename__ = "projection"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(128))
    drift_model: Mapped[str | None] = mapped_column(String(64))      # 用哪個公允價值模型給漂移；空 = 不加
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)


class MarketView(Base):
    """一條記下的觀點（判斷）。記下後內容不能改，只能撤銷：這是覆盤可信的前提。
    結果不存，到期後按當時的數據現算（數據修訂了，結果跟著修正）。"""
    __tablename__ = "market_view"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    made_on: Mapped[date] = mapped_column(Date)                       # 判斷的日期（以這天的收盤價為起點）
    horizon: Mapped[str] = mapped_column(String(8))                    # 期限代碼：W1 / M1 / M3
    target_date: Mapped[date] = mapped_column(Date, index=True)        # 到期日 = made_on + 期限的日曆天數
    series_code: Mapped[str] = mapped_column(String(64))               # 看的是哪個價格（推演的錨定價格）
    direction: Mapped[int] = mapped_column(Integer)                    # −1 偏空 / 0 中性 / +1 偏多
    low: Mapped[float | None] = mapped_column(Float)                   # 目標區間（可不填）
    high: Mapped[float | None] = mapped_column(Float)  # 區間上沿
    confidence: Mapped[float | None] = mapped_column(Float)            # 方向判斷對的把握 0.5–1（可不填）
    reasons: Mapped[list] = mapped_column(JSON)                        # 理由的因子標籤
    rationale: Mapped[str | None] = mapped_column(Text)  # 理由
    start_price: Mapped[float] = mapped_column(Float)                  # 起點價格（made_on 當天或之前最近的值）
    start_date: Mapped[date] = mapped_column(Date)
    daily_vol: Mapped[float | None] = mapped_column(Float)            # 當時的日波動率：決定「中性」的範圍
    system: Mapped[dict | None] = mapped_column(JSON)                  # 當時系統信號的快照（綜合與各模組分數）
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)  # 撤回時間（UTC）
    cancel_reason: Mapped[str | None] = mapped_column(Text)  # 撤回原因


class ProjectionCase(Base):
    """推演裡的一個分支。scenario_code 為空 = 基準（只看數據，不加任何調整）。"""
    __tablename__ = "projection_case"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    projection_id: Mapped[int] = mapped_column(ForeignKey("projection.id"), index=True)
    label: Mapped[str] = mapped_column(String(128))  # 分支名稱
    scenario_code: Mapped[str | None] = mapped_column(ForeignKey("scenario.code"))
    probability: Mapped[float] = mapped_column(Float)                # 0–1
    price_adjustment: Mapped[float] = mapped_column(Float, default=0.0)   # 直接加在價格上的判斷（如風險溢價）
    event_id: Mapped[int | None] = mapped_column(ForeignKey("event.id"))     # 由地緣事件同步生成的分支
    event_probability: Mapped[float | None] = mapped_column(Float)          # 同步時事件的機率（用來發現事件改過）
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Report(Base):
    """一份報告 = 生成那一刻的數據快照。生成後不再變化，之後數據怎麼改都不影響已出的報告。"""
    __tablename__ = "report"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))                    # daily / weekly / monthly
    title: Mapped[str] = mapped_column(String(200))
    data_date: Mapped[date | None] = mapped_column(Date)  # 報告的數據截至日
    facts: Mapped[dict] = mapped_column(JSON)                        # 結構化的事實：全部來自指標引擎
    markdown: Mapped[str] = mapped_column(Text)                      # 由 facts 按固定模板排出的正文
    narrative: Mapped[str | None] = mapped_column(Text)              # 大模型寫的解讀（可沒有）
    narrative_meta: Mapped[dict | None] = mapped_column(JSON)        # 哪個模型寫的、數字核對結果
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserAccount(Base):
    """登錄帳號。密碼只存加鹽哈希（auth.py）。帳號不刪除，只停用，這樣歷史記錄裡的操作者始終對得上。"""
    __tablename__ = "user_account"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)  # 用戶名（唯一，不分大小寫）
    password_hash: Mapped[str] = mapped_column(String(256))  # scrypt 加鹽哈希
    role: Mapped[str] = mapped_column(String(16))                    # viewer / analyst / admin
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)  # 上次登錄（UTC）


class UserSession(Base):
    """一次登錄。瀏覽器拿到的是隨機令牌，這裡只存它的 SHA-256，所以數據庫洩漏也冒充不了任何人。"""
    __tablename__ = "user_session"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # 令牌的 SHA-256（不存原文）
    user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)  # 過期時間（UTC）
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)  # 登出或被撤銷的時間（UTC）


class LoginFailure(Base):
    """一次登錄失敗（#36）。存數據庫而不是內存：多進程、重啟後鎖定仍然有效。
    只記小寫用戶名和時間（不記密碼、不記 IP）；過了計數窗口的記錄在下一次失敗時順手清掉。"""
    __tablename__ = "login_failure"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username_key: Mapped[str] = mapped_column(String(128), index=True)  # 小寫的用戶名
    at: Mapped[datetime] = mapped_column(DateTime, index=True)


class JobRun(Base):
    """定時任務的一次執行。(job_code, slot, attempt) 唯一：
    同一個時點的同一次嘗試，不管有幾個進程在跑調度，只會被執行一次。"""
    __tablename__ = "job_run"
    __table_args__ = (UniqueConstraint("job_code", "slot", "attempt"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_code: Mapped[str] = mapped_column(String(64), index=True)
    slot: Mapped[datetime] = mapped_column(DateTime)                 # 這次執行對應的計劃時點（手動觸發時是觸發時刻）
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")   # 同一個時點的第幾次（重試 + 1）
    trigger: Mapped[str] = mapped_column(String(16))                 # schedule / manual
    status: Mapped[str] = mapped_column(String(16))                  # running / ok / skipped / failed / retry / retried
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    message: Mapped[str | None] = mapped_column(Text)                # 給人看的一句話結果（已脫敏）
    detail: Mapped[dict | None] = mapped_column(JSON)


class AppSetting(Base):
    """後台頁面上改的設定（不是開關的那種），例如大模型用哪個型號、開不開思考模式。值是 JSON。不存密鑰。"""
    __tablename__ = "app_setting"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64))


class ExternalCall(Base):
    """一次對外部數據服務的調用（目前是金十）。用來按「每個工具每天」計數、守住對方的額度，也讓人看得到用量。"""
    __tablename__ = "external_call"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    tool: Mapped[str] = mapped_column(String(64))
    day: Mapped[date] = mapped_column(Date, index=True)             # 對方計額度的日曆日（金十按北京時間）
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(16))                  # ok / failed
    message: Mapped[str | None] = mapped_column(Text)


class CalendarEvent(Base):
    """財經日曆的一項（例如 EIA 原油庫存）。預期值會在公佈前變動：實際值第一次出現時，把當時的預期凍結下來，
    「超預期」一律用凍結的預期算，避免事後修改的預期讓歷史看起來更準。"""
    __tablename__ = "calendar_event"
    __table_args__ = (UniqueConstraint("source", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(64))                     # 公佈時間 + 標題的雜湊
    pub_time: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    title: Mapped[str] = mapped_column(String(300))
    star: Mapped[int | None] = mapped_column(Integer)                 # 重要性 1–5
    previous: Mapped[str | None] = mapped_column(String(64))  # 前值
    consensus: Mapped[str | None] = mapped_column(String(64))  # 市場預期（最新）
    actual: Mapped[str | None] = mapped_column(String(64))  # 公佈值
    revised: Mapped[str | None] = mapped_column(String(64))  # 修正後的前值
    affect: Mapped[str | None] = mapped_column(String(64))            # 對方給的「利多 / 利空」說明
    consensus_at_release: Mapped[str | None] = mapped_column(String(64))  # 公佈前凍結的預期（算超預期用）
    released_at: Mapped[datetime | None] = mapped_column(DateTime)    # 我們第一次看到實際值的時間
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NewsFlash(Base):
    """一條收錄的快訊（命中原油相關關鍵詞的才收錄）。可以交給大模型抽取成事件草稿，草稿要人確認。"""
    __tablename__ = "news_flash"
    __table_args__ = (UniqueConstraint("source", "ext_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    ext_id: Mapped[str] = mapped_column(String(64))                  # 對方的編號（沒有時用時間 + 內容的雜湊）
    time: Mapped[datetime] = mapped_column(DateTime, index=True)     # UTC
    content: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(500))
    keywords: Mapped[list] = mapped_column(JSON)                     # 命中的關鍵詞
    important: Mapped[bool] = mapped_column(Boolean, default=False)  # 金十標記的重要快訊
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime)  # 交給大模型抽取的時間
    drafts: Mapped[int] = mapped_column(Integer, default=0)          # 抽出了幾條事件草稿


class LLMCall(Base):
    """一次大模型調用。用來做跨進程的頻率和用量限制，也讓人看得到花了多少。不存發出去的內容和回覆。"""
    __tablename__ = "llm_call"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    purpose: Mapped[str] = mapped_column(String(32))                 # chat / extract / narrative / test
    status: Mapped[str] = mapped_column(String(16))                  # running / ok / failed
    http_status: Mapped[int | None] = mapped_column(Integer)  # 對方返回的 HTTP 狀態碼
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)  # 輸入 token 數
    completion_tokens: Mapped[int | None] = mapped_column(Integer)  # 輸出 token 數
    message: Mapped[str | None] = mapped_column(Text)                # 失敗原因（我們自己的說明，已脫敏）


class LLMPause(Base):
    """某家大模型被自動暫停（密鑰無效、餘額不足、觸發頻率限制、連續出錯）。到期自動恢復，也可以手動解除。"""
    __tablename__ = "llm_pause"
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    until: Mapped[datetime] = mapped_column(DateTime)  # 暫停到（UTC）
    reason: Mapped[str] = mapped_column(Text)  # 暫停原因
    strikes: Mapped[int] = mapped_column(Integer, default=0)         # 連續觸發頻率限制的次數，用來加長暫停


class Switch(Base):
    """後台頁面上的開關。沒有記錄 = 用配置文件裡的預設值；有記錄 = 以這裡為準。

    key 的寫法：scheduler（定時任務總開關）、job:任務代碼、notify（通知總開關）、channel:渠道代碼。
    """
    __tablename__ = "switch"
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)  # 開或關
    updated_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    """發出過的通知，以及每個渠道的發送結果（不含地址）。"""
    __tablename__ = "notification"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    job_code: Mapped[str | None] = mapped_column(String(64), index=True)
    event: Mapped[str] = mapped_column(String(16))                   # failure / reminder / recovery / test / news
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    results: Mapped[dict] = mapped_column(JSON)                      # {渠道代碼: "ok" 或失敗原因}


class BacktestRun(Base):
    """一次回測。結果是生成那一刻的快照，存成 JSON。"""
    __tablename__ = "backtest_run"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16))                  # running / done / failed
    mode: Mapped[str] = mapped_column(String(16))                    # observation / vintage
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    step: Mapped[int] = mapped_column(Integer)  # 每隔幾個交易日評估一次
    message: Mapped[str | None] = mapped_column(Text)
    results: Mapped[dict | None] = mapped_column(JSON)


class SchedulerHeartbeat(Base):
    """調度器的心跳，只有一行。頁面用它判斷調度器是不是在運行。"""
    __tablename__ = "scheduler_heartbeat"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime)
    host: Mapped[str] = mapped_column(String(128))  # 寫心跳的機器名


# ----------------------------- 船貨（Kpler 赴華到港） -----------------------------

class KplerTradeList(Base):
    """一份 Kpler 逐筆清單（一次導入，見 cargo.py）。清單文件裡沒有下載時間：它和哪一份按船貨狀態的到港表逐日對得上，
    就算是和那份表同一次下載的，下載日、下載時間都取自那份表。對不上的清單不收，所以這裡每一份都對得上。"""
    __tablename__ = "kpler_trade_list"
    __table_args__ = (Index("ix_kpler_trade_list_anchor", "anchor_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batch.id"), unique=True)   # 哪一次導入
    zone: Mapped[str] = mapped_column(String(64))                    # 卸貨地：清單裡每一行的目的國（China）
    anchor_id: Mapped[int] = mapped_column(ForeignKey("kpler_arrival_snapshot.id"))    # 核對它用的那份按船貨狀態的表
    as_of: Mapped[date] = mapped_column(Date)                        # 下載日（取自核對用的那份表）
    downloaded: Mapped[str] = mapped_column(String(16))              # 下載時間（取自核對用的那份表，當地時間）
    first_date: Mapped[date] = mapped_column(Date)                   # 核對過的第一天：清單和那份表都排到的日子
    last_date: Mapped[date] = mapped_column(Date)                    # 核對過的最後一天
    cargoes: Mapped[int] = mapped_column(Integer)                    # 清單裡原油的行數
    dropped: Mapped[int] = mapped_column(Integer)                    # 不是原油、沒有算進來的行數（同船順帶的燃料油）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KplerCargo(Base):
    """逐筆清單裡的一筆貨（一行）。按完整清單保存：同一筆貨在每一份清單裡各有一行，互不覆蓋。
    列是 Kpler 導出的原樣（connectors/kpler_trades.py），沒填的字是空字串。"""
    __tablename__ = "kpler_cargo"
    __table_args__ = (UniqueConstraint("batch_id", "trade_id", "shipment_id"),
                      Index("ix_kpler_cargo_batch_day", "batch_id", "destination_date"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batch.id"))    # 哪一次導入（哪一份清單）
    source_row: Mapped[int] = mapped_column(Integer)                 # 原表行號
    trade_id: Mapped[str] = mapped_column(String(32))                # Id (Trade)：一筆交易；裝兩種油時兩行相同
    shipment_id: Mapped[str] = mapped_column(String(32))             # Id (Shipment)：和上一個合起來是貨號
    vessel: Mapped[str] = mapped_column(String(128))                 # 到港那一程的船名
    imo: Mapped[str] = mapped_column(String(16))                     # 船舶 IMO 號
    status: Mapped[str] = mapped_column(String(16))                  # Delivered、In Transit、Loading 或 Scheduled
    destination_date: Mapped[date] = mapped_column(Date)             # 歸到哪一天：Date (destination) 的日期部分
    destination_at: Mapped[datetime] = mapped_column(DateTime)       # Date (destination) 原樣（沒有時區）
    eta: Mapped[datetime | None] = mapped_column(DateTime)           # Eta (destination)
    start: Mapped[datetime | None] = mapped_column(DateTime)         # Start (destination)：開始卸貨
    m3: Mapped[float] = mapped_column(Float)                         # 這一行的體積：Volume (origin m3)，整數立方米
    tonnes: Mapped[float] = mapped_column(Float)                     # 這一行的重量：Cargo (tons)，Kpler 按它的密度折的
    product: Mapped[str] = mapped_column(String(128))                # Product：Crude、Condensate
    grade: Mapped[str] = mapped_column(String(128))                  # 油種，Kpler 沒認出來的是空
    api: Mapped[float | None] = mapped_column(Float)                 # Grade API
    sulfur: Mapped[float | None] = mapped_column(Float)              # Grade Sulfur（%）
    origin: Mapped[str] = mapped_column(String(128))                 # 來源國
    origin_port: Mapped[str] = mapped_column(String(128))            # 裝貨港（Zone Origin）
    origin_terminal: Mapped[str] = mapped_column(String(128))        # 裝貨碼頭（Installation origin）
    port: Mapped[str] = mapped_column(String(128))                   # 目的港（Zone Destination）；港口沒定的寫的是國名
    terminal: Mapped[str] = mapped_column(String(128))               # 卸貨碼頭（Installation Destination）
    sources: Mapped[str] = mapped_column(String(128))                # 貨量的來歷（Cargo Sources：Market、Port…）
    buyer: Mapped[str] = mapped_column(Text)                         # Buyer (destination)，一串公司名
    seller: Mapped[str] = mapped_column(Text)                        # Seller (origin)
    forecast_confidence: Mapped[float | None] = mapped_column(Float)  # 目的地是 Kpler 預測的時候，它給的把握（0–1）


class KplerArrivalSnapshot(Base):
    """Kpler 到港表的一份快照：某個卸貨地、某種拆分方式、某一次下載（見 arrivals.py）。兩種來歷：
    直接讀下載的到港表得來的（derived_from 是空的）：一次導入一份，每次下載各存一份、互不覆蓋，撤銷那次導入時刪掉；
    由逐筆清單算出來的（derived_from 指向核對清單用的那份按船貨狀態的表，見 cargo.py）：那份表名下每種拆分、
    每種單位各一份，清單有增減時原地重算，清單不夠了就拿掉；batch_id 是和那份表對上的清單裡最後導入的那一批。
    不進序列：它是 Predictive 口徑（含 Kpler 預測的在途），和序列裡 Actual 口徑的月度進口不是一回事。"""
    __tablename__ = "kpler_arrival_snapshot"
    __table_args__ = (
        Index("ix_kpler_arrival_snapshot_zone_split", "zone", "split", "as_of"),
        # 直接讀文件的：一次導入只能有一份（同一個批次被入庫兩次的話第二次會被數據庫擋下）
        Index("uq_kpler_arrival_snapshot_file_batch", "batch_id", unique=True,
              sqlite_where=text("derived_from IS NULL"), postgresql_where=text("derived_from IS NULL")),
        # 由清單算出來的：一份表名下每種拆分、每種單位只能有一份（derived_from 是空的不受這一條管）
        UniqueConstraint("derived_from", "split", "unit"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batch.id"), index=True)    # 哪一次導入；算出來的見上
    derived_from: Mapped[int | None] = mapped_column(ForeignKey("kpler_arrival_snapshot.id"), index=True)   # 見上
    zone: Mapped[str] = mapped_column(String(64))                    # 卸貨地，照 Kpler 的寫法（China、Shandong）
    split: Mapped[str] = mapped_column(String(64))                   # 拆分方式（grade、crude_quality…）
    as_of: Mapped[date] = mapped_column(Date)                        # 下載日：之前算已到港，當天和之後算在途
    downloaded: Mapped[str] = mapped_column(String(16))              # 文件名裡的下載時間（下載那台電腦的當地時間）
    # 兩種單位各存各的、各看各的，互不混算。Kpler 庫裡每筆貨存的是整數立方米（2026-12-24 拿真實數據驗過，
    # 見 docs/handoff.md）：桶數是立方米乘一個固定常數，噸數是立方米乘它給那個油種定的密度。
    # 千噸版就是「Kpler 按它自己的密度表折好的噸」：非油種的拆分（碼頭、來源國）只有下這一版才拿得到
    unit: Mapped[str] = mapped_column(String(8), default="kb", server_default="kb")    # 這份表的單位：kb 千桶 / kt 千噸
    first_date: Mapped[date] = mapped_column(Date)                   # 表裡的第一天
    last_date: Mapped[date] = mapped_column(Date)                    # 表裡的最後一天
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KplerArrival(Base):
    """到港表快照裡的一格：某一天、某個油種（或品質、港口）到港多少（千桶，或千噸，看快照的 unit）。0 的不存。"""
    __tablename__ = "kpler_arrival"
    __table_args__ = (UniqueConstraint("snapshot_id", "arrival_date", "key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("kpler_arrival_snapshot.id"))    # 哪一份快照
    arrival_date: Mapped[date] = mapped_column(Date)                 # 到港日（下載日之後的是 Kpler 預測的）
    key: Mapped[str] = mapped_column(String(128))                    # 表頭原名：油種、品質分類、港口
    kb: Mapped[float] = mapped_column(Float)                         # 當天到港量：千桶；快照的 unit 是 kt 時是千噸


# ----------------------------- 修訂歷史與日誌 -----------------------------

class ObservationRevision(Base):
    """數據點被改寫前的舊值。配合 observation 可以還原任意時點的數據。"""
    __tablename__ = "observation_revision"
    __table_args__ = (Index("ix_observation_revision_point", "series_code", "obs_date", "source_code"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_code: Mapped[str] = mapped_column(ForeignKey("series.code"))
    obs_date: Mapped[date] = mapped_column(Date)
    source_code: Mapped[str] = mapped_column(ForeignKey("data_source.code"))
    value: Mapped[float] = mapped_column(Float)                      # 被取代的舊值
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id"))
    source_ref: Mapped[str | None] = mapped_column(String(256))
    recorded_at: Mapped[datetime] = mapped_column(DateTime)          # 舊值當初入庫的時間
    replaced_at: Mapped[datetime] = mapped_column(DateTime)          # 被取代的時間
    replaced_by: Mapped[str] = mapped_column(String(64))  # 被哪個批次替換


class AuditLog(Base):
    """操作日誌：誰在什麼時候改了什麼。只追加，不修改。"""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64))  # 操作者
    action: Mapped[str] = mapped_column(String(32))  # 做了什麼（如 user_create、restore）
    entity: Mapped[str] = mapped_column(String(32))  # 對象類型
    entity_id: Mapped[str] = mapped_column(String(128))  # 對象編號或代碼
    detail: Mapped[dict | None] = mapped_column(JSON)


class ImportLedger(Base):
    """導入台賬：每一次文件入庫、撤銷導入、清除數據源各記一行，內容足夠只憑保存的原文件把這次操作原樣再做一遍
    （見 ledger.py）。和入庫在同一個事務裡寫；提交之後同樣的內容另存一個文件在 data/ledger/（一條一個，寫了不改），
    跟着備份走。數據庫壞了、恢復到昨晚的備份之後，crudelab replay 照這些文件把備份之後的操作補回來。"""
    __tablename__ = "import_ledger"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_id: Mapped[str] = mapped_column(String(32), unique=True)   # 這一條的編號（uuid）：文件裡、換了庫都認它
    op: Mapped[str] = mapped_column(String(8))                       # 做了什麼：入庫、撤銷導入、清除數據源
    at: Mapped[datetime] = mapped_column(DateTime)                   # 當時操作的時刻（UTC，到微秒）；重做時固定在這一刻
    actor: Mapped[str] = mapped_column(String(64))                   # 誰做的
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batch.id"))   # 這個庫裡對應的批次（清除的沒有）
    payload: Mapped[dict] = mapped_column(JSON)                      # 台賬文件的全部內容：原文件、數據源、選項、列對應…
    filed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())   # 台賬文件寫好了沒有


class FrontUsage(Base):
    """前台的取數記錄：每個帳號每天一行（見 access.py）。開了登錄才記。
    用來看有沒有人在批量取數，也讓「每天最多看多少個指標」重啟之後還接得上。"""
    __tablename__ = "front_usage"
    __table_args__ = (UniqueConstraint("day", "actor"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)                 # 哪一天（服務器的日期）
    actor: Mapped[str] = mapped_column(String(64))                      # 帳號
    requests: Mapped[int] = mapped_column(Integer, default=0)           # 這一天發了多少個請求
    histories: Mapped[list] = mapped_column(JSON, default=list)         # 看過歷史數據的指標 / 庫存序列（不重複的代碼）
    limited: Mapped[int] = mapped_column(Integer, default=0)            # 被拒絕了幾次（超過每分鐘或每天的上限）
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ----------------------------- 取值約束 -----------------------------
# 「只能取這幾個值」的列和數值範圍，由 domain.py 統一定義，在這裡掛到表上（遷移 0021 建出同樣的約束）。

def _attach_checks() -> None:
    for table, columns in domain.CHECKED.items():
        for column, values in columns.items():
            Base.metadata.tables[table].append_constraint(
                CheckConstraint(domain.in_list(column, values), name=domain.constraint_name(table, column)))
    for table, rules in domain.RANGES.items():
        for suffix, condition in rules:
            Base.metadata.tables[table].append_constraint(
                CheckConstraint(condition, name=domain.constraint_name(table, suffix)))


_attach_checks()
