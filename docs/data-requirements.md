# 數據與接口需求清單

> 這份文檔由 `crudelab data-needs --output docs/data-requirements.md` 從 `config/` 生成。不要手改；改了配置後重新生成。

系統目前定義了 **672 條序列**，供 326 個指標、5 個煉廠模型、3 張平衡表使用。下面按「從哪裡取得」分組。任何序列都可以用 Excel 導入或在後台手動錄入，接口只是省去人工。

## 一覽

| 來源 | 序列數 | 現在怎麼取得 | 需要的憑證 | 狀態 |
|---|---|---|---|---|
| EIA（美國能源信息署）公開數據 | 27 | 接口自動取數：後台「數據源」頁點「立即取數」，或 `crudelab pull eia` | `EIA_API_KEY`，在 eia.gov/opendata 免費申請 | 已接通（2026-11-25 用真實密鑰核對過全部序列號） |
| 國際交易所期貨結算價（ICE、NYMEX、DME / IFAD） | 36 | 路透終端導出 Excel 後在後台導入 | 路透 / LSEG 訂閱；之後可接 LSEG API（`LSEG_*`） | Excel 導入可用；API 預留 |
| 國內交易所期貨結算價（INE、上期所、大商所、鄭商所） | 19 | 路透或 Wind 導出 Excel 後導入 | 路透 / Wind 等任一行情訂閱 | Excel 導入可用 |
| 報價機構的現貨評估價（Platts、Argus 等） | 42 | 路透終端導出 Excel 後導入 | 路透訂閱 **加** 對應報價機構的授權 | Excel 導入可用 |
| 產油國官方售價（沙特、伊拉克等） | 9 | 按當日基準折算的價格（*_OSP_ASIA_DAILY，日度）從路透導出；升貼水每月公佈一次，手動錄入或隨 Excel 導入 | 公開信息；按當日基準折算的價格在路透（貢獻者 RIC） | 折算價導出腳本可用；升貼水手動 / Excel |
| 油輪運價（波羅的海交易所 TD 航線） | 12 | 路透終端導出 Excel 後導入 | 路透訂閱（含波羅的海交易所數據） | Excel 導入可用 |
| 匯率 | 1 | 路透導出 Excel 後導入 | 任一行情訂閱 | Excel 導入可用 |
| 美元指數、美債收益率 | 4 | `scripts/lseg_export.py` 從路透導出後導入 | 路透 / LSEG 訂閱 | 導出腳本可用 |
| 國內現貨價（隆眾、卓創、金聯創等） | 15 | 資訊商網站或終端導出 Excel 後導入 | 國內資訊商訂閱；之後可接其 API（`CN_VENDOR_API_KEY`） | Excel 導入可用；API 預留 |
| 鋼聯數據終端（隆眾的全套，路透上沒有轉發的部分） | 84 | 終端導出 Excel 原樣導入，數據源選「鋼聯數據（Excel 導出）」，見 README 的「鋼聯數據」一節 | 鋼聯數據終端帳號 | Excel 導入可用 |
| 機構月報（IEA、OPEC） | 276 | 從月報的表格整理成 Excel 後導入 | IEA 月報需訂閱；OPEC 月報公開 | Excel 導入可用 |
| 煉廠檢修（諮詢機構） | 1 | 從諮詢機構的報告整理成 Excel 後導入 | IIR、Platts、Energy Aspects 等任一家的訂閱 | Excel 導入可用 |
| Kpler 船舶跟蹤（原油出口、進口、浮倉） | 133 | Kpler 網頁終端把流量、庫存圖下載成 Excel，原樣導入（數據源選「Kpler（終端下載）」） | Kpler 終端訂閱；開通 API 後改為接口自動取（`KPLER_API_TOKEN`，接口已預留） | Excel 導入可用 |
| CFTC / ICE 持倉報告 | 3 | 定時任務自動取（CFTC 公開接口；ICE 由路透導出） | CFTC 不需要；ICE 見路透 | CFTC 接口已接通 |
| 金十數據 | 10 | 定時任務自動取（財經日曆、報價） | `JIN10_TOKEN`（`crudelab secret set JIN10_TOKEN`） | 已接通 |

序列有沒有數據、最新到哪一天，在後台的「序列」頁看。

## 各來源的序列

### EIA（美國能源信息署）公開數據

周度數據最早到 1982 年，STEO 月度含預測到下一年年底。核對取數用 `crudelab coverage eia`。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `EIA_CRUDE_STOCKS`　`PET.WCESTUS1.W` | 美國商業原油庫存 | kb | 周 | 供需 4 |
| `EIA_SPR_STOCKS`　`PET.WCSSTUS1.W` | 美國戰略儲備原油庫存 | kb | 周 | 供需 1 |
| `EIA_CUSHING_STOCKS`　`PET.W_EPC0_SAX_YCUOK_MBBL.W` | 庫欣原油庫存 | kb | 周 | 供需 1 |
| `EIA_GASOLINE_STOCKS`　`PET.WGTSTUS1.W` | 美國汽油庫存 | kb | 周 | 供需 1 |
| `EIA_DISTILLATE_STOCKS`　`PET.WDISTUS1.W` | 美國餾分油庫存 | kb | 周 | 供需 1 |
| `EIA_JET_STOCKS`　`PET.WKJSTUS1.W` | 美國航煤庫存 | kb | 周 | （目前沒有指標用到） |
| `EIA_CRUDE_PRODUCTION`　`PET.WCRFPUS2.W` | 美國原油產量 | kb/d | 周 | 供需 2 |
| `EIA_CRUDE_IMPORTS`　`PET.WCRIMUS2.W` | 美國原油進口 | kb/d | 周 | 供需 2 |
| `EIA_CRUDE_EXPORTS`　`PET.WCREXUS2.W` | 美國原油出口 | kb/d | 周 | 供需 2 |
| `EIA_REFINERY_INPUT`　`PET.WCRRIUS2.W` | 美國煉廠原油加工量 | kb/d | 周 | 供需 4 |
| `EIA_REFINERY_UTIL`　`PET.WPULEUS3.W` | 美國煉廠開工率 | pct | 周 | 煉廠 2 |
| `EIA_REFINERY_GROSS_INPUT`　`PET.WGIRIUS2.W` | 美國煉廠總投入量 | kb/d | 周 | 煉廠 2 |
| `EIA_REFINERY_CAPACITY`　`PET.WOCLEUS2.W` | 美國煉廠可運行產能（常減壓） | kb/d | 周 | 煉廠 2 |
| `EIA_PADD3_REFINERY_UTIL`　`PET.W_NA_YUP_R30_PER.W` | 美灣（PADD 3）煉廠開工率 | pct | 周 | 煉廠 1 |
| `EIA_PRODUCT_SUPPLIED`　`PET.WRPUPUS2.W` | 美國成品油表觀需求（合計） | kb/d | 周 | 供需 2 |
| `EIA_GASOLINE_SUPPLIED`　`PET.WGFUPUS2.W` | 美國汽油表觀需求 | kb/d | 周 | 供需 2 |
| `EIA_DISTILLATE_SUPPLIED`　`PET.WDIUPUS2.W` | 美國餾分油表觀需求 | kb/d | 周 | 供需 2 |
| `EIA_JET_SUPPLIED`　`PET.WKJUPUS2.W` | 美國航煤表觀需求 | kb/d | 周 | （目前沒有指標用到） |
| `STEO_OPEC_SUPPLY`　`STEO.PAPR_OPEC.M` | OPEC 液體燃料產量（EIA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `STEO_NONOPEC_SUPPLY`　`STEO.PAPR_NONOPEC.M` | 非 OPEC 液體燃料產量（EIA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `STEO_OPEC_CRUDE`　`STEO.COPR_OPEC.M` | OPEC 原油產量（EIA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `STEO_US_CRUDE`　`STEO.COPRPUS.M` | 美國原油產量（EIA 月度） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `STEO_OECD_DEMAND`　`STEO.PATC_OECD.M` | OECD 需求（EIA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 4 |
| `STEO_NONOECD_DEMAND`　`STEO.PATC_NON_OECD.M` | 非 OECD 需求（EIA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `STEO_CHINA_DEMAND`　`STEO.PATC_CH.M` | 中國需求（EIA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `STEO_US_DEMAND`　`STEO.PATC_US.M` | 美國需求（EIA 月度） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `STEO_OECD_STOCKS`　`STEO.PASC_OECD_T3.M` | OECD 商業庫存（EIA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |

### 國際交易所期貨結算價（ICE、NYMEX、DME / IFAD）

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `BRENT_M1` | 布倫特期貨 M1 | USD/bbl | 日 | 煉廠 17、地域價差 22 |
| `BRENT_M2` | 布倫特期貨 M2 | USD/bbl | 日 | 地域價差 11 |
| `BRENT_M3` | 布倫特期貨 M3 | USD/bbl | 日 | 煉廠 2、地域價差 11 |
| `BRENT_M4` | 布倫特期貨 M4 | USD/bbl | 日 | 地域價差 10 |
| `BRENT_M5` | 布倫特期貨 M5 | USD/bbl | 日 | 地域價差 10 |
| `BRENT_M6` | 布倫特期貨 M6 | USD/bbl | 日 | 地域價差 13 |
| `BRENT_M7` | 布倫特期貨 M7 | USD/bbl | 日 | （目前沒有指標用到） |
| `BRENT_M8` | 布倫特期貨 M8 | USD/bbl | 日 | （目前沒有指標用到） |
| `BRENT_M9` | 布倫特期貨 M9 | USD/bbl | 日 | （目前沒有指標用到） |
| `BRENT_M10` | 布倫特期貨 M10 | USD/bbl | 日 | （目前沒有指標用到） |
| `BRENT_M11` | 布倫特期貨 M11 | USD/bbl | 日 | （目前沒有指標用到） |
| `BRENT_M12` | 布倫特期貨 M12 | USD/bbl | 日 | 地域價差 3 |
| `WTI_M1` | WTI 期貨 M1 | USD/bbl | 日 | 煉廠 3、地域價差 10 |
| `WTI_M2` | WTI 期貨 M2 | USD/bbl | 日 | 地域價差 5 |
| `WTI_M3` | WTI 期貨 M3 | USD/bbl | 日 | 地域價差 1 |
| `WTI_M4` | WTI 期貨 M4 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M5` | WTI 期貨 M5 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M6` | WTI 期貨 M6 | USD/bbl | 日 | 地域價差 3 |
| `WTI_M7` | WTI 期貨 M7 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M8` | WTI 期貨 M8 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M9` | WTI 期貨 M9 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M10` | WTI 期貨 M10 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M11` | WTI 期貨 M11 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_M12` | WTI 期貨 M12 | USD/bbl | 日 | 地域價差 3 |
| `OMAN_M1` | 阿曼期貨 M1 | USD/bbl | 日 | 煉廠 1、地域價差 8 |
| `MURBAN_M1` | 穆爾班期貨 M1 | USD/bbl | 日 | 地域價差 1 |
| `ICE_BRENT_MM_LONG` | Brent 管理基金多頭 | lots | 周 | 資金持倉 5 |
| `ICE_BRENT_MM_SHORT` | Brent 管理基金空頭 | lots | 周 | 資金持倉 5 |
| `ICE_BRENT_OI` | Brent 總持倉量 | lots | 周 | 資金持倉 1 |
| `GASOIL_ICE_M1` | ICE 柴油期貨 M1 | USD/t | 日 | 煉廠 1 |
| `GASOIL_ICE_M2` | ICE 柴油期貨 M2 | USD/t | 日 | （目前沒有指標用到） |
| `GASOIL_ICE_M3` | ICE 柴油期貨 M3 | USD/t | 日 | （目前沒有指標用到） |
| `RBOB_M1` | RBOB 汽油期貨 M1 | USD/gal | 日 | 煉廠 2 |
| `RBOB_M2` | RBOB 汽油期貨 M2 | USD/gal | 日 | （目前沒有指標用到） |
| `HO_M1` | 取暖油（ULSD）期貨 M1 | USD/gal | 日 | 煉廠 2 |
| `HO_M2` | 取暖油（ULSD）期貨 M2 | USD/gal | 日 | （目前沒有指標用到） |

### 國內交易所期貨結算價（INE、上期所、大商所、鄭商所）

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `SC_M1` | 上海原油期貨 M1 | CNY/bbl | 日 | 煉廠 4、地域價差 9 |
| `SC_M2` | 上海原油期貨 M2 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M3` | 上海原油期貨 M3 | CNY/bbl | 日 | 地域價差 1 |
| `SC_M4` | 上海原油期貨 M4 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M5` | 上海原油期貨 M5 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M6` | 上海原油期貨 M6 | CNY/bbl | 日 | 地域價差 3 |
| `SC_M7` | 上海原油期貨 M7 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M8` | 上海原油期貨 M8 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M9` | 上海原油期貨 M9 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M10` | 上海原油期貨 M10 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M11` | 上海原油期貨 M11 | CNY/bbl | 日 | （目前沒有指標用到） |
| `SC_M12` | 上海原油期貨 M12 | CNY/bbl | 日 | 地域價差 3 |
| `FU_M1` | 上期所燃料油主力 | CNY/t | 日 | （目前沒有指標用到） |
| `LU_M1` | INE 低硫燃料油主力 | CNY/t | 日 | （目前沒有指標用到） |
| `BU_M1` | 上期所瀝青主力 | CNY/t | 日 | 煉廠 1 |
| `PP_CN` | 聚丙烯期貨主力 | CNY/t | 日 | 煉廠 3 |
| `LLDPE_CN` | LLDPE 期貨主力 | CNY/t | 日 | 煉廠 3 |
| `PTA_CN` | PTA 期貨主力 | CNY/t | 日 | 煉廠 1 |
| `MEG_CN` | 乙二醇期貨主力 | CNY/t | 日 | 煉廠 3 |

### 報價機構的現貨評估價（Platts、Argus 等）

即期布倫特、迪拜現貨與掉期、各油種現貨升貼水、新加坡和西北歐成品油、化工品外盤價，多數是報價機構的評估價。它們在路透終端裡通常需要另外訂閱才看得到，**請確認你們的訂閱範圍**，以及授權是否允許把數據存進自建系統。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `DUBAI_SWAP_M1` | 迪拜掉期 M1 | USD/bbl | 日 | 煉廠 6、地域價差 9 |
| `DUBAI_SWAP_M2` | 迪拜掉期 M2 | USD/bbl | 日 | 地域價差 1 |
| `DUBAI_SWAP_M3` | 迪拜掉期 M3 | USD/bbl | 日 | 地域價差 1 |
| `DUBAI_SWAP_M4` | 迪拜掉期 M4 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M5` | 迪拜掉期 M5 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M6` | 迪拜掉期 M6 | USD/bbl | 日 | 地域價差 3 |
| `DUBAI_SWAP_M7` | 迪拜掉期 M7 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M8` | 迪拜掉期 M8 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M9` | 迪拜掉期 M9 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M10` | 迪拜掉期 M10 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M11` | 迪拜掉期 M11 | USD/bbl | 日 | （目前沒有指標用到） |
| `DUBAI_SWAP_M12` | 迪拜掉期 M12 | USD/bbl | 日 | 地域價差 3 |
| `DATED_BRENT` | 即期布倫特 | USD/bbl | 日 | 煉廠 2、地域價差 9 |
| `DUBAI_CASH` | 迪拜現貨 | USD/bbl | 日 | 煉廠 4、地域價差 7 |
| `BRENT_DUBAI_EFS` | Brent-Dubai EFS | USD/bbl | 日 | （目前沒有指標用到） |
| `URALS_DIFF` | 烏拉爾升貼水 | USD/bbl | 日 | 地域價差 2 |
| `UPPER_ZAKUM_DIFF` | 上扎庫姆升貼水 | USD/bbl | 日 | 地域價差 1 |
| `FORTIES_DIFF` | 福蒂斯升貼水 | USD/bbl | 日 | 地域價差 2 |
| `EKOFISK_DIFF` | 埃科菲斯克升貼水 | USD/bbl | 日 | （目前沒有指標用到） |
| `JOHAN_SVERDRUP_DIFF` | 約翰斯維德魯普升貼水 | USD/bbl | 日 | （目前沒有指標用到） |
| `CPC_DIFF` | CPC 升貼水 | USD/bbl | 日 | 地域價差 1 |
| `BONNY_LIGHT_DIFF` | 邦尼輕質升貼水 | USD/bbl | 日 | 地域價差 3 |
| `WTI_MIDLAND_DIFF` | WTI 米德蘭升貼水 | USD/bbl | 日 | （目前沒有指標用到） |
| `WTI_MEH_DIFF` | WTI 休斯頓升貼水 | USD/bbl | 日 | 地域價差 3 |
| `MARS_DIFF` | Mars 升貼水 | USD/bbl | 日 | 地域價差 2 |
| `WCS_HARDISTY_DIFF` | WCS（哈迪斯蒂）升貼水 | USD/bbl | 日 | 地域價差 1 |
| `TUPI_CHINA_DIFF` | Tupi 到中國升貼水（到岸） | USD/bbl | 日 | （目前沒有指標用到） |
| `SG_GASOLINE_92` | 新加坡 92# 汽油 | USD/bbl | 日 | 煉廠 4 |
| `SG_GASOIL_10PPM` | 新加坡 10ppm 柴油 | USD/bbl | 日 | 煉廠 5 |
| `SG_JET_KERO` | 新加坡航煤 | USD/bbl | 日 | 煉廠 5 |
| `SG_NAPHTHA` | 新加坡石腦油 | USD/bbl | 日 | 煉廠 4 |
| `SG_HSFO_380` | 新加坡 380cst 高硫燃料油 | USD/t | 日 | 煉廠 5 |
| `SG_VLSFO` | 新加坡 0.5% 低硫燃料油 | USD/t | 日 | 煉廠 2 |
| `JAPAN_NAPHTHA` | 日本到岸石腦油 | USD/t | 日 | 煉廠 2 |
| `NWE_EUROBOB` | 西北歐 Eurobob 汽油 | USD/t | 日 | 煉廠 3 |
| `NWE_DIESEL_10PPM` | 西北歐 10ppm 柴油 | USD/t | 日 | 煉廠 3 |
| `NWE_JET` | 西北歐航煤 | USD/t | 日 | 煉廠 3 |
| `NWE_NAPHTHA` | 西北歐石腦油 | USD/t | 日 | 煉廠 3 |
| `RDAM_HSFO_35` | 鹿特丹 3.5% 燃料油 | USD/t | 日 | 煉廠 3 |
| `PX_CFR_CHINA` | PX CFR 中國 | USD/t | 日 | 煉廠 6 |
| `BENZENE_FOB_KOREA` | 純苯 FOB 韓國 | USD/t | 日 | （目前沒有指標用到） |
| `ETHYLENE_CFR_NEA` | 乙烯 CFR 東北亞 | USD/t | 日 | 煉廠 1 |

### 產油國官方售價（沙特、伊拉克等）

升貼水（相對阿曼 / 迪拜均價）是產油國的定價決定，路透上沒有，每月阿美、SOMO 公布後錄入 5 個數。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `ARAB_LIGHT_OSP_ASIA` | 沙特輕質官價（亞洲） | USD/bbl | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 地域價差 3 |
| `ARAB_MEDIUM_OSP_ASIA` | 沙特中質官價（亞洲） | USD/bbl | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1、地域價差 3 |
| `ARAB_HEAVY_OSP_ASIA` | 沙特重質官價（亞洲） | USD/bbl | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 地域價差 1 |
| `BASRAH_MEDIUM_OSP_ASIA` | 巴士拉中質官價（亞洲） | USD/bbl | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 地域價差 2 |
| `BASRAH_HEAVY_OSP_ASIA` | 巴士拉重質官價（亞洲） | USD/bbl | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | （目前沒有指標用到） |
| `ARAB_LIGHT_OSP_ASIA_DAILY` | 沙特輕質官價折算價（按當日基準） | USD/bbl | 日 | 地域價差 2 |
| `ARAB_MEDIUM_OSP_ASIA_DAILY` | 沙特中質官價折算價（按當日基準） | USD/bbl | 日 | 地域價差 3 |
| `ARAB_HEAVY_OSP_ASIA_DAILY` | 沙特重質官價折算價（按當日基準） | USD/bbl | 日 | 地域價差 1 |
| `BASRAH_MEDIUM_OSP_ASIA_DAILY` | 巴士拉中質官價折算價（按當日基準） | USD/bbl | 日 | 地域價差 2 |

### 油輪運價（波羅的海交易所 TD 航線）

WS 點折成 美元/桶 還需要 Worldscale 每年的基準費率，見下面「需要外部數據的參數」。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `TD3C_WS` | TD3C 中東→中國 VLCC | WS | 日 | 煉廠 4、地域價差 13 |
| `TD15_WS` | TD15 西非→中國 VLCC | WS | 日 | 地域價差 4 |
| `TD20_WS` | TD20 西非→歐洲 蘇伊士型 | WS | 日 | 地域價差 2 |
| `TD25_WS` | TD25 美灣→歐洲 阿芙拉型 | WS | 日 | 地域價差 2 |
| `FFA_TD3C_WS_M1` | TD3C 中東→中國 運費遠期近月（點數） | WS | 日 | 煉廠 4、地域價差 14 |
| `FFA_TD3C_USD_M1` | TD3C 中東→中國 運費遠期近月（美元/噸） | USD/t | 日 | 煉廠 4、地域價差 14 |
| `FFA_TD15_WS_M1` | TD15 西非→中國 運費遠期近月（點數） | WS | 日 | 地域價差 5 |
| `FFA_TD15_USD_M1` | TD15 西非→中國 運費遠期近月（美元/噸） | USD/t | 日 | 地域價差 5 |
| `FFA_TD20_WS_M1` | TD20 西非→歐洲 運費遠期近月（點數） | WS | 日 | 地域價差 3 |
| `FFA_TD20_USD_M1` | TD20 西非→歐洲 運費遠期近月（美元/噸） | USD/t | 日 | 地域價差 3 |
| `FFA_TD25_WS_M1` | TD25 美灣→歐洲 運費遠期近月（點數） | WS | 日 | 地域價差 3 |
| `FFA_TD25_USD_M1` | TD25 美灣→歐洲 運費遠期近月（美元/噸） | USD/t | 日 | 地域價差 3 |

### 匯率

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `USDCNY` | 美元兌人民幣（1 美元合多少人民幣） | CNY/USD | 日 | 資金持倉 1、煉廠 20、地域價差 5 |

### 美元指數、美債收益率

國債 RIC 同時有價格和收益率字段：配置裡的 lseg.field 要指定收益率那個，否則會取到價格。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `MACRO_DXY` | 美元指數 | idx | 日 | 資金持倉 1 |
| `MACRO_UST2Y` | 美國 2 年期國債收益率 | pct | 日 | 資金持倉 1 |
| `MACRO_UST10Y` | 美國 10 年期國債收益率 | pct | 日 | 資金持倉 3 |
| `MACRO_REAL10Y` | 美國 10 年期實際利率（TIPS） | pct | 日 | 資金持倉 2 |

### 國內現貨價（隆眾、卓創、金聯創等）

山東地煉汽柴油、液化氣、石油焦，華東汽柴油和純苯，航煤出廠價。兩個中國煉廠模型依賴這一組。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `CN_SD_TEAPOT_UTIL` | 山東地煉常減壓開工率 | pct | 周 | 煉廠 2 |
| `LZ_SD_TEAPOT_PROFIT` | 隆眾山東地煉綜合利潤 | CNY/t | 周 | 煉廠 2 |
| `LZ_SD_TEAPOT_PROFIT_FCC` | 隆眾山東地煉催化利潤 | CNY/t | 周 | 煉廠 1 |
| `LZ_SD_TEAPOT_PROFIT_COKING` | 隆眾山東地煉焦化利潤 | CNY/t | 周 | 煉廠 1 |
| `CN_MAJOR_REFINERY_UTIL` | 中國主營煉廠開工率 | pct | 周 | 煉廠 1 |
| `ESPO_FOB` | ESPO 離岸價 | USD/bbl | 日 | 地域價差 5 |
| `SD_GASOLINE_92` | 山東地煉 92# 汽油 | CNY/t | 日 | 煉廠 9 |
| `SD_DIESEL_0` | 山東地煉 0# 柴油 | CNY/t | 日 | 煉廠 2 |
| `SD_LPG` | 山東民用液化氣 | CNY/t | 日 | 煉廠 5 |
| `SD_PETCOKE` | 山東地煉石油焦 | CNY/t | 日 | 煉廠 5 |
| `EC_GASOLINE_92` | 華東 92# 汽油 | CNY/t | 日 | 煉廠 3 |
| `EC_DIESEL_0` | 華東 0# 柴油 | CNY/t | 日 | 煉廠 3 |
| `CN_JET_EXWORKS` | 中國航煤出廠價 | CNY/t | 日 | 煉廠 3 |
| `BENZENE_EC` | 華東純苯 | CNY/t | 日 | 煉廠 3 |
| `MEREY_DES_SD_CNY` | 馬瑞 山東到岸價（人民幣） | CNY/t | 日 | （目前沒有指標用到） |

### 鋼聯數據終端（隆眾的全套，路透上沒有轉發的部分）

各油種到山東的到岸價和升貼水（地煉實際付的原料價格）。路透上搜不到這些，只能從終端導出；是日度數據，每個工作日導一次（超過 3 個工作日沒更新會提醒斷更）。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `SD_DIESEL_0_BZ` | 山東 0# 柴油現匯價（濱州） | CNY/t | 日 | 煉廠 8 |
| `SD_DIESEL_0_DY` | 山東 0# 柴油現匯價（東營） | CNY/t | 日 | 煉廠 1 |
| `SD_BITUMEN_HAIYUN` | 山東 70# 瀝青（海韻） | CNY/t | 日 | 煉廠 6 |
| `SD_BITUMEN_HONGRUN` | 山東 70# 瀝青（弘潤） | CNY/t | 日 | （目前沒有指標用到） |
| `SD_NAPHTHA_SR` | 山東直餾石腦油 | CNY/t | 日 | 煉廠 1 |
| `SD_NAPHTHA_HT` | 山東加氫石腦油 | CNY/t | 日 | 煉廠 1 |
| `SD_RESID_HS` | 山東高硫非標渣油 | CNY/t | 日 | 煉廠 6 |
| `SD_MTBE` | 山東 MTBE | CNY/t | 日 | 煉廠 1 |
| `SD_BENZENE` | 山東純苯 | CNY/t | 日 | 煉廠 1 |
| `FRT_ME_CN` | 中東→中國原油運費（隆眾） | USD/bbl | 日 | 地域價差 1 |
| `FRT_WAF_CN` | 西非→中國原油運費（隆眾） | USD/bbl | 日 | 地域價差 1 |
| `SC_WAREHOUSE_STOCK` | 上海原油期貨倉單庫存 | bbl | 日 | 供需 1 |
| `CN_SD_MAJOR_UTIL` | 山東主營煉廠開工率 | pct | 周 | 煉廠 1 |
| `CN_SD_TEAPOT_RUNS` | 山東地煉原油加工量（周） | wt | 周 | 煉廠 1 |
| `CN_IND_RUNS` | 全國獨立煉廠原油加工量（周） | wt | 周 | 煉廠 1 |
| `CN_MAJOR_RUNS` | 全國主營煉廠原油加工量（周） | wt | 周 | 煉廠 1 |
| `CN_SD_TEAPOT_TANK` | 山東地煉原油庫容率 | pct | 周 | 煉廠 1 |
| `CN_PORT_CRUDE` | 全國港口原油庫存（周） | wt | 周 | 供需 1 |
| `CN_PORT_CRUDE_SD` | 山東港口原油庫存 | wt | 周 | 供需 1 |
| `CN_PORT_CRUDE_HUANGDAO` | 黃島港原油庫存 | wt | 周 | 供需 1 |
| `CN_PORT_CRUDE_LONGKOU` | 龍口港原油庫存 | wt | 周 | 供需 1 |
| `LZ_SD_GM_GASOLINE` | 隆眾山東地煉汽油煉油毛利 | CNY/t | 周 | 煉廠 1 |
| `LZ_SD_GM_DIESEL` | 隆眾山東地煉柴油煉油毛利 | CNY/t | 周 | 煉廠 1 |
| `CN_IND_GASOLINE_OUTPUT` | 獨立煉廠汽油產量（周） | wt | 周 | 煉廠 1 |
| `CN_IND_DIESEL_OUTPUT` | 獨立煉廠柴油產量（周） | wt | 周 | 煉廠 1 |
| `CN_MAJOR_GASOLINE_OUTPUT` | 主營煉廠汽油產量（周） | wt | 周 | 煉廠 1 |
| `CN_MAJOR_DIESEL_OUTPUT` | 主營煉廠柴油產量（周） | wt | 周 | 煉廠 1 |
| `CN_GASDIESEL_STOCK` | 全國汽柴油庫存 | wt | 周 | 煉廠 1 |
| `CN_DIESEL_STOCK` | 全國柴油商業庫存 | wt | 周 | 煉廠 1 |
| `US_OIL_RIGS` | 美國石油鑽機數 | rig | 周 | 供需 2 |
| `CN_MAINT_LOSS` | 全國煉廠檢修損失量 | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_MAINT_LOSS_MAJOR` | 主營煉廠檢修損失量 | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_MAINT_LOSS_IND` | 獨立煉廠檢修損失量 | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_PRODUCT_EXPORT_QUOTA` | 成品油出口配額（年內累計下發） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_PRODUCT_EXPORT_QUOTA_USED` | 成品油出口配額完成率 | pct | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_CRUDE_PRODUCTION` | 中國原油產量 | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_RUNS_NBS` | 中國原油加工量（統計局） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_RUNS_LZ` | 中國原油加工量（隆眾） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_APPARENT` | 中國原油表觀消費量 | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_IMPORTS` | 中國原油進口（海關） | kg | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 6 |
| `CN_CRUDE_EXPORTS` | 中國原油出口（海關） | kg | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_PORT_CRUDE_M` | 全國港口原油庫存（月） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | （目前沒有指標用到） |
| `CN_CRUDE_IMP_RUSSIA` | 中國自俄羅斯進口原油 | t | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_IMP_SAUDI` | 中國自沙特進口原油 | t | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_IMP_KAZAKHSTAN` | 中國自哈薩克斯坦進口原油 | t | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_IMP_KUWAIT` | 中國自科威特進口原油 | t | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_CRUDE_IMP_CANADA` | 中國自加拿大進口原油 | t | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 供需 1 |
| `CN_PRODUCT_EXPORTS` | 中國成品油出口（海關） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_GASOLINE_EXPORTS` | 中國汽油出口（海關） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `CN_DIESEL_EXPORTS` | 中國柴油出口（海關） | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | 煉廠 1 |
| `SD_DIESEL_0_MKT` | 山東 0# 柴油市場價（口徑不明） | CNY/t | 日 | （目前沒有指標用到） |
| `SD_GASOLINE_92_YULONG` | 山東 92# 汽油出廠價（裕龍） | CNY/t | 日 | （目前沒有指標用到） |
| `SD_PROPANE` | 山東 C3（丙烷） | CNY/t | 日 | （目前沒有指標用到） |
| `SD_BITUMEN_DONGHAI` | 山東 70# 瀝青（東海） | CNY/t | 日 | （目前沒有指標用到） |
| `RDAM_JET` | 鹿特丹航煤 | USD/t | 日 | （目前沒有指標用到） |
| `LZ_SD_GM_ACTUAL` | 隆眾山東地煉成品油實際毛利（月） | CNY/t | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | （目前沒有指標用到） |
| `CN_TEAPOT_CRUDE_USE` | 傳統獨立煉廠原油實際消費量 | wt | 月（只對當期生效：日期記適用期間的 1 日，例如官價記裝船月） | （目前沒有指標用到） |
| `PROPYLENE_CFR_CHINA` | 丙烯 CFR 中國 | USD/t | 日 | 煉廠 5 |
| `ESPO_DES_SD` | ESPO 山東到岸價 | USD/bbl | 日 | 煉廠 9、地域價差 5 |
| `ESPO_DES_SD_DIFF` | ESPO 山東到岸升貼水 | USD/bbl | 日 | 煉廠 8、地域價差 1 |
| `ESPO_DES_SD_CNY` | ESPO 山東到岸價（人民幣） | CNY/t | 日 | 煉廠 2、地域價差 1 |
| `ESPO_DES_SD_SPOT` | ESPO 山東現貨到岸價 | USD/bbl | 日 | （目前沒有指標用到） |
| `ESPO_DES_SD_SPOT_CNY` | ESPO 山東現貨到岸價（人民幣） | CNY/t | 日 | 地域價差 1 |
| `DJENO_DES_SD` | Djeno 山東到岸價 | USD/bbl | 日 | 煉廠 8、地域價差 3 |
| `DJENO_DES_SD_DIFF` | Djeno 山東到岸升貼水 | USD/bbl | 日 | 煉廠 8、地域價差 1 |
| `DJENO_DES_SD_CNY` | Djeno 山東到岸價（人民幣） | CNY/t | 日 | 煉廠 2 |
| `DJENO_DES_SD_SPOT` | Djeno 山東現貨到岸價 | USD/bbl | 日 | （目前沒有指標用到） |
| `DJENO_DES_SD_SPOT_CNY` | Djeno 山東現貨到岸價（人民幣） | CNY/t | 日 | （目前沒有指標用到） |
| `JS_DES_SD` | Johan Sverdrup 山東到岸價 | USD/bbl | 日 | 煉廠 8、地域價差 3 |
| `JS_DES_SD_DIFF` | Johan Sverdrup 山東到岸升貼水 | USD/bbl | 日 | 煉廠 8、地域價差 1 |
| `JS_DES_SD_CNY` | Johan Sverdrup 山東到岸價（人民幣） | CNY/t | 日 | 煉廠 2 |
| `JS_DES_SD_SPOT` | Johan Sverdrup 山東現貨到岸價 | USD/bbl | 日 | （目前沒有指標用到） |
| `JS_DES_SD_SPOT_CNY` | Johan Sverdrup 山東現貨到岸價（人民幣） | CNY/t | 日 | （目前沒有指標用到） |
| `OMAN_DES_SD` | 阿曼 山東到岸價 | USD/bbl | 日 | 煉廠 8、地域價差 3 |
| `OMAN_DES_SD_DIFF` | 阿曼 山東到岸升貼水 | USD/bbl | 日 | 煉廠 8、地域價差 1 |
| `OMAN_DES_SD_CNY` | 阿曼 山東到岸價（人民幣） | CNY/t | 日 | 煉廠 2 |
| `OMAN_DES_SD_SPOT` | 阿曼 山東現貨到岸價 | USD/bbl | 日 | （目前沒有指標用到） |
| `OMAN_DES_SD_SPOT_CNY` | 阿曼 山東現貨到岸價（人民幣） | CNY/t | 日 | （目前沒有指標用到） |
| `TUPI_DES_SD` | Tupi 山東到岸價 | USD/bbl | 日 | 煉廠 8、地域價差 4 |
| `TUPI_DES_SD_DIFF` | Tupi 山東到岸升貼水 | USD/bbl | 日 | 煉廠 8、地域價差 1 |
| `TUPI_DES_SD_CNY` | Tupi 山東到岸價（人民幣） | CNY/t | 日 | 煉廠 2 |
| `TUPI_DES_SD_SPOT` | Tupi 山東現貨到岸價 | USD/bbl | 日 | （目前沒有指標用到） |
| `TUPI_DES_SD_SPOT_CNY` | Tupi 山東現貨到岸價（人民幣） | CNY/t | 日 | （目前沒有指標用到） |
| `MEREY_DES_SD_SPOT` | 馬瑞 山東現貨到岸價 | USD/bbl | 日 | 煉廠 8 |

### 機構月報（IEA、OPEC）

IEA / OPEC 的供需只用於和 EIA 口徑對照，不影響平衡表本身。OPEC+ 分國產量（CRUDE_PROD_*，千桶/日）取 OPEC 月報的二手來源表：在後台導入頁直接上傳月報 PDF（數據源選「OPEC 月報（二手來源）」），讀不出時用導入模板貼上；配額和可持續產能是參數（config/parameters/opec.yaml），需要你按 OPEC+ 的決定錄入。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `IEA_WORLD_DEMAND` | 全球需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `IEA_WORLD_SUPPLY` | 全球供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `OPEC_WORLD_DEMAND` | 全球需求（OPEC） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `OPEC_NON_DOC_SUPPLY` | 非 DoC 液體供應 + DoC 天然氣液（OPEC） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `OPEC_CALL_ON_DOC` | 對 OPEC+（DoC）原油的需求（OPEC） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_SAUDI` | 沙特原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 7 |
| `CRUDE_PROD_IRAQ` | 伊拉克原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 7 |
| `CRUDE_PROD_UAE` | 阿聯酋原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 6 |
| `CRUDE_PROD_KUWAIT` | 科威特原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 7 |
| `CRUDE_PROD_IRAN` | 伊朗原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `CRUDE_PROD_RUSSIA` | 俄羅斯原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 4 |
| `CRUDE_PROD_OPEC` | OPEC 原油產量合計（二手來源） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_ALGERIA` | 阿爾及利亞原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `CRUDE_PROD_CONGO` | 剛果（布）原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_EQ_GUINEA` | 赤道幾內亞原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_GABON` | 加蓬原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_LIBYA` | 利比亞原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `CRUDE_PROD_NIGERIA` | 尼日利亞原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `CRUDE_PROD_VENEZUELA` | 委內瑞拉原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `CRUDE_PROD_AZERBAIJAN` | 阿塞拜疆原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_BAHRAIN` | 巴林原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_BRUNEI` | 文萊原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_KAZAKHSTAN` | 哈薩克斯坦原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 4 |
| `CRUDE_PROD_MALAYSIA` | 馬來西亞原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_MEXICO` | 墨西哥原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_OMAN` | 阿曼原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `CRUDE_PROD_SUDAN` | 蘇丹原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_SOUTH_SUDAN` | 南蘇丹原油產量 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_NON_OPEC_DOC` | OPEC+ 非歐佩克國家原油產量合計 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `CRUDE_PROD_DOC` | OPEC+ 原油產量合計 | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_ALGERIA` | 阿爾及利亞原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_CONGO` | 剛果（布）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_EQ_GUINEA` | 赤道幾內亞原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_GABON` | 加蓬原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_IRAQ` | 伊拉克原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_CRUDE_PROD_KUWAIT` | 科威特原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_CRUDE_PROD_NIGERIA` | 尼日利亞原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_CRUDE_PROD_SAUDI` | 沙特原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_CRUDE_PROD_UAE` | 阿聯酋（2026-05 退出前的報告才有）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `IEA_CRUDE_PROD_OPEC8` | OPEC 有配額的成員國合計（OPEC-8）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_OPEC9` | OPEC 有配額的成員國合計（含阿聯酋，2026-05 以前的報告）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_ANGOLA` | 安哥拉（2024-01 退出 OPEC 前的報告才有）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_OPEC10` | OPEC 有配額的成員國合計（含安哥拉、阿聯酋，2024-01 以前的報告）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_IRAN` | 伊朗原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `IEA_CRUDE_PROD_LIBYA` | 利比亞原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `IEA_CRUDE_PROD_VENEZUELA` | 委內瑞拉原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `IEA_CRUDE_PROD_OPEC` | OPEC 合計原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_AZERBAIJAN` | 阿塞拜疆原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_KAZAKHSTAN` | 哈薩克斯坦原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_CRUDE_PROD_MEXICO` | 墨西哥原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_OMAN` | 阿曼原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_RUSSIA` | 俄羅斯原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_CRUDE_PROD_OTHERS` | 其他合作國家（巴林、文萊、馬來西亞、蘇丹、南蘇丹）原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_NON_OPEC` | OPEC+ 裡的非 OPEC 國家合計原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CRUDE_PROD_DEAL18` | 2022 年 11 月協議內的 18 國合計原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CRUDE_PROD_OPECPLUS` | OPEC+ 合計原油產量（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_ALGERIA` | 阿爾及利亞Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_CONGO` | 剛果（布）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_EQ_GUINEA` | 赤道幾內亞Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_GABON` | 加蓬Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_IRAQ` | 伊拉克Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_KUWAIT` | 科威特Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_NIGERIA` | 尼日利亞Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_SAUDI` | 沙特Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_UAE` | 阿聯酋（2026-05 退出前的報告才有）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_OPEC8` | OPEC 有配額的成員國合計（OPEC-8）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_OPEC9` | OPEC 有配額的成員國合計（含阿聯酋，2026-05 以前的報告）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_ANGOLA` | 安哥拉（2024-01 退出 OPEC 前的報告才有）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_OPEC10` | OPEC 有配額的成員國合計（含安哥拉、阿聯酋，2024-01 以前的報告）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_AZERBAIJAN` | 阿塞拜疆Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_KAZAKHSTAN` | 哈薩克斯坦Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_OMAN` | 阿曼Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_RUSSIA` | 俄羅斯Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_TARGET_OTHERS` | 其他合作國家（巴林、文萊、馬來西亞、蘇丹、南蘇丹）Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_NON_OPEC` | OPEC+ 裡的非 OPEC 國家合計Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_TARGET_DEAL18` | 2022 年 11 月協議內的 18 國合計Implied Target（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_CAPACITY_ALGERIA` | 阿爾及利亞可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_CONGO` | 剛果（布）可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_EQ_GUINEA` | 赤道幾內亞可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_GABON` | 加蓬可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_IRAQ` | 伊拉克可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_KUWAIT` | 科威特可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_NIGERIA` | 尼日利亞可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_SAUDI` | 沙特可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_UAE` | 阿聯酋（2026-05 退出前的報告才有）可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_OPEC8` | OPEC 有配額的成員國合計（OPEC-8）可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_OPEC9` | OPEC 有配額的成員國合計（含阿聯酋，2026-05 以前的報告）可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_ANGOLA` | 安哥拉（2024-01 退出 OPEC 前的報告才有）可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_IRAN` | 伊朗可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_LIBYA` | 利比亞可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_VENEZUELA` | 委內瑞拉可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_OPEC` | OPEC 合計可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_AZERBAIJAN` | 阿塞拜疆可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_KAZAKHSTAN` | 哈薩克斯坦可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_MEXICO` | 墨西哥可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_OMAN` | 阿曼可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_RUSSIA` | 俄羅斯可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_OTHERS` | 其他合作國家（巴林、文萊、馬來西亞、蘇丹、南蘇丹）可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_NON_OPEC` | OPEC+ 裡的非 OPEC 國家合計可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_DEAL18` | 2022 年 11 月協議內的 18 國合計可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CAPACITY_OPECPLUS` | OPEC+ 合計可持續產能（IEA） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_REV_DEMAND_CY` | IEA 對當年全球需求的修訂（本期 − 上期） | mb/d | 月 | 供需 2 |
| `IEA_REV_DEMAND_NY` | IEA 對下一年全球需求的修訂（本期 − 上期） | mb/d | 月 | 供需 1 |
| `IEA_REV_SUPPLY_CY` | IEA 對當年全球供應的修訂（本期 − 上期） | mb/d | 月 | 供需 1 |
| `IEA_REV_NONOPEC_CY` | IEA 對當年非 OPEC 供應的修訂（本期 − 上期） | mb/d | 月 | 供需 1 |
| `IEA_REV_BALANCE_CY` | IEA 對當年供需平衡的修訂（本期 − 上期） | mb/d | 月 | 供需 2 |
| `IEA_REV_OECD_STOCKS` | IEA 對上月 OECD 商業庫存初值的修訂 | mb | 月 | 供需 2 |
| `IEA_DEM_OECD_AMERICAS` | OECD 美洲石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OECD_AMERICAS` | OECD 美洲石油供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_OECD_EUROPE` | OECD 歐洲石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OECD_EUROPE` | OECD 歐洲石油供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_OECD_ASIA` | OECD 亞洲大洋洲石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OECD_ASIA` | OECD 亞洲大洋洲石油供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_OECD` | OECD 石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_SUP_OECD` | OECD 石油供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_EURASIA` | 歐亞（前蘇聯）石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_EURASIA` | 歐亞（前蘇聯）石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_NONOECD_EUROPE` | 非 OECD 歐洲石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_NONOECD_EUROPE` | 非 OECD 歐洲石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_CHINA` | 中國石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_OTHER_ASIA` | 亞洲其他石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OTHER_ASIA` | 亞洲其他石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_LATAM` | 拉丁美洲石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_LATAM` | 拉丁美洲石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_MIDEAST` | 中東石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_MIDEAST` | 中東石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_AFRICA` | 非洲石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_AFRICA` | 非洲石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_NONOECD` | 非 OECD 石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_NONOECD` | 非 OECD 石油供應（IEA，不含 OPEC 成員） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_PROCESSING_GAINS` | 煉廠加工增益（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_BIOFUELS` | 全球生物燃料產量（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_NON_OPEC` | 非 OPEC 石油供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OPEC_CRUDE` | OPEC 原油產量（IEA，季度） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OPEC_NGL` | OPEC NGL 產量（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OPEC` | OPEC 石油供應（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STKCH_OECD_INDUSTRY` | OECD 商業庫存變化（IEA，季度） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STKCH_OECD_GOVT` | OECD 政府庫存變化（IEA，季度） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STKCH_OECD` | OECD 庫存變化合計（IEA，季度） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STKCH_FLOATING` | 浮倉和在途原油變化（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STKCH_MISC` | 平衡項（IEA：未報告的庫存變化等） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STKCH_TOTAL` | 全球庫存變化和平衡項（IEA：供應 − 需求） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CALL_OPEC` | 對 OPEC 原油的需求（IEA：需求 − 非 OPEC 供應 − OPEC NGL） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_NON_OPECPLUS` | 非 OPEC+ 石油供應（IEA，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_OPECPLUS` | OPEC+ 原油產量合計（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OPECPLUS_NGL` | OPEC+ NGL 和凝析油（IEA，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_SUP_OPECPLUS` | OPEC+ 石油供應（IEA，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_WORLD_SUPPLY_FC` | 全球供應（IEA，含預測；Table 1b） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_CALL_OPECPLUS` | 對 OPEC+ 原油的需求（IEA，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_ALGERIA` | 阿爾及利亞原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_AZERBAIJAN` | 阿塞拜疆原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_BAHRAIN` | 巴林原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_BRUNEI` | 文萊原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_CONGO` | 剛果（布）原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_EQ_GUINEA` | 赤道幾內亞原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_GABON` | 加蓬原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_IRAN` | 伊朗原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_IRAQ` | 伊拉克原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_KAZAKHSTAN` | 哈薩克斯坦原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_KUWAIT` | 科威特原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_LIBYA` | 利比亞原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_MALAYSIA` | 馬來西亞原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_MEXICO` | 墨西哥原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_NIGERIA` | 尼日利亞原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_OMAN` | 阿曼原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_RUSSIA` | 俄羅斯原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_SAUDI` | 沙特原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_SOUTH_SUDAN` | 南蘇丹原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_SUDAN` | 蘇丹原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_UAE` | 阿聯酋原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_FC_CRUDE_VENEZUELA` | 委內瑞拉原油產量（IEA，季度，含預測） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_US` | 美國石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_EUROPE5` | 歐洲五國石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_CHINA` | 中國石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_JAPAN` | 日本石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_INDIA` | 印度石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_RUSSIA` | 俄羅斯石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_BRAZIL` | 巴西石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_SAUDI` | 沙特石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_CANADA` | 加拿大石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_KOREA` | 韓國石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_MEXICO` | 墨西哥石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_DEM_IRAN` | 伊朗石油需求（IEA） | mb/d | 季（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_US` | 美國石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_PROD_CANADA` | 加拿大石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_PROD_MEXICO` | 墨西哥石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_NORWAY` | 挪威石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_PROD_UK` | 英國石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_OECD` | OECD石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_RUSSIA` | 俄羅斯石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_KAZAKHSTAN` | 哈薩克斯坦石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_CHINA` | 中國石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_INDIA` | 印度石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_BRAZIL` | 巴西石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_PROD_ARGENTINA` | 阿根廷石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_PROD_GUYANA` | 圭亞那石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_PROD_QATAR` | 卡塔爾石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_NONOECD` | 非 OECD（不含 OPEC 成員）石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_PROD_NON_OPEC` | 非 OPEC石油產量（IEA，月度，含凝析油和 NGL） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_STK_AMERICAS_CRUDE` | OECD 美洲商業庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_AMERICAS_GASOLINE` | OECD 美洲商業庫存：汽油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_AMERICAS_DISTILLATE` | OECD 美洲商業庫存：中間餾分油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_AMERICAS_RESID` | OECD 美洲商業庫存：燃料油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_AMERICAS_PRODUCTS` | OECD 美洲商業庫存：成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_AMERICAS_TOTAL` | OECD 美洲商業庫存：原油和成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_GSTK_AMERICAS_CRUDE` | OECD 美洲政府庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_GSTK_AMERICAS_PRODUCTS` | OECD 美洲政府庫存：成品油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_EUROPE_CRUDE` | OECD 歐洲商業庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_EUROPE_GASOLINE` | OECD 歐洲商業庫存：汽油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_EUROPE_DISTILLATE` | OECD 歐洲商業庫存：中間餾分油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_EUROPE_RESID` | OECD 歐洲商業庫存：燃料油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_EUROPE_PRODUCTS` | OECD 歐洲商業庫存：成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_EUROPE_TOTAL` | OECD 歐洲商業庫存：原油和成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_GSTK_EUROPE_CRUDE` | OECD 歐洲政府庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_GSTK_EUROPE_PRODUCTS` | OECD 歐洲政府庫存：成品油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_ASIA_CRUDE` | OECD 亞洲大洋洲商業庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_ASIA_GASOLINE` | OECD 亞洲大洋洲商業庫存：汽油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_ASIA_DISTILLATE` | OECD 亞洲大洋洲商業庫存：中間餾分油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_ASIA_RESID` | OECD 亞洲大洋洲商業庫存：燃料油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_ASIA_PRODUCTS` | OECD 亞洲大洋洲商業庫存：成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_ASIA_TOTAL` | OECD 亞洲大洋洲商業庫存：原油和成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_GSTK_ASIA_CRUDE` | OECD 亞洲大洋洲政府庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_GSTK_ASIA_PRODUCTS` | OECD 亞洲大洋洲政府庫存：成品油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_OECD_CRUDE` | OECD商業庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_STK_OECD_GASOLINE` | OECD商業庫存：汽油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_STK_OECD_DISTILLATE` | OECD商業庫存：中間餾分油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_STK_OECD_RESID` | OECD商業庫存：燃料油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_STK_OECD_PRODUCTS` | OECD商業庫存：成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_STK_OECD_TOTAL` | OECD商業庫存：原油和成品油合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 6 |
| `IEA_GSTK_OECD_CRUDE` | OECD政府庫存：原油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_GSTK_OECD_PRODUCTS` | OECD政府庫存：成品油（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_GSTK_OECD_TOTAL` | OECD 政府庫存合計（IEA） | mb | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_RUNS_OECD_AMERICAS` | OECD 美洲煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_OECD_EUROPE` | OECD 歐洲煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_OECD_ASIA` | OECD 亞洲大洋洲煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_OECD` | OECD煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_EURASIA` | 歐亞（前蘇聯）煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RUNS_NONOECD_EUROPE` | 非 OECD 歐洲煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RUNS_CHINA` | 中國煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_OTHER_ASIA` | 亞洲其他煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_LATAM` | 拉丁美洲煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RUNS_MIDEAST` | 中東煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_AFRICA` | 非洲煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RUNS_NONOECD` | 非 OECD煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_RUNS_WORLD` | 全球煉廠原油加工量（IEA，含未來幾個月的預估） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_MARGIN_NWE_LS_HSK` | IEA 煉油毛利指標：西北歐 輕質低硫簡單型 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_NWE_LS_CRK` | IEA 煉油毛利指標：西北歐 輕質低硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_MARGIN_NWE_LS_CRK_PC` | IEA 煉油毛利指標：西北歐 輕質低硫裂化 + 石化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_NWE_MS_CRK` | IEA 煉油毛利指標：西北歐 中質含硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_NWE_MS_CRK_PC` | IEA 煉油毛利指標：西北歐 中質含硫裂化 + 石化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_MED_LS_HSK` | IEA 煉油毛利指標：地中海 輕質低硫簡單型 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_MED_LS_CRK` | IEA 煉油毛利指標：地中海 輕質低硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_MED_MS_CRK` | IEA 煉油毛利指標：地中海 中質含硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_USGC_LS_CRK` | IEA 煉油毛利指標：美灣 輕質低硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_USGC_MS_CRK` | IEA 煉油毛利指標：美灣 中質含硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_USGC_HS_COK` | IEA 煉油毛利指標：美灣 重質含硫焦化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_USMW_LS_CRK` | IEA 煉油毛利指標：美國中西部 輕質低硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_USMW_HS_COK` | IEA 煉油毛利指標：美國中西部 重質含硫焦化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_SGP_LS_CRK` | IEA 煉油毛利指標：新加坡 輕質低硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_SGP_LS_CRK_PC` | IEA 煉油毛利指標：新加坡 輕質低硫裂化 + 石化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_MARGIN_SGP_MS_CRK` | IEA 煉油毛利指標：新加坡 中質含硫裂化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | 煉廠 1 |
| `IEA_MARGIN_SGP_MS_CRK_PC` | IEA 煉油毛利指標：新加坡 中質含硫裂化 + 石化 | USD/bbl | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_EU` | 俄羅斯石油出口：歐盟（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_UKUS` | 俄羅斯石油出口：英美（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_TURKIYE` | 俄羅斯石油出口：土耳其（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_CHINA` | 俄羅斯石油出口：中國（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_RU_EXP_INDIA` | 俄羅斯石油出口：印度（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 3 |
| `IEA_RU_EXP_OECD_ASIA` | 俄羅斯石油出口：OECD 亞洲（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_MIDEAST` | 俄羅斯石油出口：中東（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_AFRICA` | 俄羅斯石油出口：非洲（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_LATAM` | 俄羅斯石油出口：拉丁美洲（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_OTHER` | 俄羅斯石油出口：其他（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_UNKNOWN` | 俄羅斯石油出口：去向不明（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `IEA_RU_EXP_TOTAL` | 俄羅斯石油出口：合計（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 2 |
| `IEA_RU_EXP_CRUDE` | 俄羅斯石油出口：原油（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |
| `IEA_RU_EXP_PRODUCTS` | 俄羅斯石油出口：成品油（IEA） | mb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | 供需 1 |

### 煉廠檢修（諮詢機構）

全球煉廠停工量（檢修 + 非計劃）。各家口徑不同，固定用一家。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `GLOBAL_REFINERY_OUTAGES` | 全球煉廠停工量（檢修 + 非計劃） | kb/d | 月 | 煉廠 2 |

### Kpler 船舶跟蹤（原油出口、進口、浮倉）

流量月度、庫存周度，都按報告期保存：Kpler 會隨貨物卸完修訂前幾期，盡量每天導入，回測才能按當時看到的數算；還沒結束的這一期不讀。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `KPLER_EXP_SAUDI` | 沙特原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_IRAQ` | 伊拉克原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_UAE` | 阿聯酋原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_KUWAIT` | 科威特原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_IRAN` | 伊朗原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_RUSSIA` | 俄羅斯原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_US` | 美國原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_BRAZIL` | 巴西原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_NORWAY` | 挪威原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_NIGERIA` | 尼日利亞原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_LIBYA` | 利比亞原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_ANGOLA` | 安哥拉原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_OMAN` | 阿曼原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_EGYPT` | 埃及原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_VENEZUELA` | 委內瑞拉原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_GUYANA` | 圭亞那原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_CANADA` | 加拿大原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_MEXICO` | 墨西哥原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_QATAR` | 卡塔爾原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_UK` | 英國原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_TURKEY` | 土耳其原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_ALGERIA` | 阿爾及利亞原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_COLOMBIA` | 哥倫比亞原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_PANAMA` | 巴拿馬原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_ECUADOR` | 厄瓜多爾原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_NEUTRAL_ZONE` | 沙特-科威特中立區原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_CONGO` | 剛果（布）原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_GABON` | 加蓬原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_CAMEROON` | 喀麥隆原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_ARGENTINA` | 阿根廷原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_AUSTRALIA` | 澳大利亞原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_MALAYSIA` | 馬來西亞原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_SUDAN` | 蘇丹原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_GHANA` | 加納原油出口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_CHINA` | 中國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_INDIA` | 印度原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_EUROPE` | 歐洲原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_US` | 美國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_JAPAN` | 日本原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_KOREA` | 韓國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_NETHERLANDS` | 荷蘭原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_ITALY` | 意大利原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_SPAIN` | 西班牙原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_FRANCE` | 法國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_SINGAPORE` | 新加坡原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_EGYPT` | 埃及原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_THAILAND` | 泰國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_TAIWAN` | 中國台灣原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_UK` | 英國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_POLAND` | 波蘭原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_TURKEY` | 土耳其原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_GERMANY` | 德國原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_CANADA` | 加拿大原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_MALAYSIA` | 馬來西亞原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_GREECE` | 希臘原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_PANAMA` | 巴拿馬原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_INDONESIA` | 印尼原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_SWEDEN` | 瑞典原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_VIETNAM` | 越南原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_MYANMAR` | 緬甸原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_BRAZIL` | 巴西原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_ISRAEL` | 以色列原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_PORTUGAL` | 葡萄牙原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_FINLAND` | 芬蘭原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_LITHUANIA` | 立陶宛原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_UAE` | 阿聯酋原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_ROMANIA` | 羅馬尼亞原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_PAKISTAN` | 巴基斯坦原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_SOUTH_AFRICA` | 南非原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_AUSTRALIA` | 澳大利亞原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_OMAN` | 阿曼原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_PHILIPPINES` | 菲律賓原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_CROATIA` | 克羅地亞原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_PERU` | 秘魯原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_BULGARIA` | 保加利亞原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_BRUNEI` | 文萊原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_CHILE` | 智利原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_ASIA` | 亞洲原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_AMERICAS` | 美洲原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_AFRICA` | 非洲原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_IMP_OCEANIA` | 大洋洲原油進口（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_INV_WORLD` | 全球原油庫存合計（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_ONSHORE_WORLD` | 全球原油陸上庫存（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_FLOATING_WORLD` | 全球原油浮倉（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_ON_WATER_WORLD` | 全球原油在途（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_CAPACITY_WORLD` | 全球原油陸上庫容（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_INV_CHINA` | 中國原油庫存合計（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_ONSHORE_CHINA` | 中國原油陸上庫存（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_FLOATING_CHINA` | 中國原油浮倉（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_ON_WATER_CHINA` | 中國附近海上在途原油（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_CAPACITY_CHINA` | 中國原油陸上庫容（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_INV_IRAN` | 伊朗原油庫存合計（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_ONSHORE_IRAN` | 伊朗原油陸上庫存（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_FLOATING_IRAN` | 伊朗原油浮倉（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_ON_WATER_IRAN` | 伊朗附近海上在途原油（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_CAPACITY_IRAN` | 伊朗原油陸上庫容（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_COW_IRAN` | 伊朗原油水上存量（Kpler） | kb | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_SAUDI` | 沙特原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_IRAQ` | 伊拉克原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_UAE` | 阿聯酋原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_KUWAIT` | 科威特原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_IRAN` | 伊朗原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_RUSSIA` | 俄羅斯原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_US` | 美國原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_BRAZIL` | 巴西原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_NORWAY` | 挪威原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_NIGERIA` | 尼日利亞原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_LIBYA` | 利比亞原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_ANGOLA` | 安哥拉原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_OMAN` | 阿曼原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_EGYPT` | 埃及原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_VENEZUELA` | 委內瑞拉原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_GUYANA` | 圭亞那原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_CANADA` | 加拿大原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_MEXICO` | 墨西哥原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_QATAR` | 卡塔爾原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_UK` | 英國原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_TURKEY` | 土耳其原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_ALGERIA` | 阿爾及利亞原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_COLOMBIA` | 哥倫比亞原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_PANAMA` | 巴拿馬原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_ECUADOR` | 厄瓜多爾原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_NEUTRAL_ZONE` | 沙特-科威特中立區原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_CONGO` | 剛果（布）原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_GABON` | 加蓬原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_CAMEROON` | 喀麥隆原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_ARGENTINA` | 阿根廷原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_AUSTRALIA` | 澳大利亞原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_MALAYSIA` | 馬來西亞原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_SUDAN` | 蘇丹原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_GHANA` | 加納原油出口，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXP_WORLD` | 全球原油出口合計（Kpler） | kb/d | 月（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |
| `KPLER_EXPW_WORLD` | 全球原油出口合計，周度（Kpler） | kb/d | 周（按報告期保存：補錄歷史報告時填發佈日期） | （目前沒有指標用到） |

### CFTC / ICE 持倉報告

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `CFTC_WTI_MM_LONG` | WTI 管理基金多頭 | lots | 周 | 資金持倉 5 |
| `CFTC_WTI_MM_SHORT` | WTI 管理基金空頭 | lots | 周 | 資金持倉 5 |
| `CFTC_WTI_OI` | WTI 總持倉量 | lots | 周 | 資金持倉 1 |

### 金十數據

報價只保存最近 1 個交易日，歷史補不了，從接上那天起積累。

| 代碼 | 名稱 | 單位 | 頻率 | 用到它的指標 |
|---|---|---|---|---|
| `CAL_EIA_CRUDE_SURPRISE` | EIA 原油庫存超預期 | kb | 周 | （目前沒有指標用到） |
| `CAL_EIA_GASOLINE_SURPRISE` | EIA 汽油庫存超預期 | kb | 周 | （目前沒有指標用到） |
| `CAL_EIA_DISTILLATE_SURPRISE` | EIA 餾分油庫存超預期 | kb | 周 | （目前沒有指標用到） |
| `CAL_API_CRUDE_SURPRISE` | API 原油庫存超預期 | kb | 周 | （目前沒有指標用到） |
| `MACRO_USDCNH` | 美元兌離岸人民幣 | CNY/USD | 日 | 資金持倉 2 |
| `MACRO_EURUSD` | 歐元兌美元 | USD/EUR | 日 | 資金持倉 1 |
| `MACRO_USDJPY` | 美元兌日元 | JPY/USD | 日 | 資金持倉 1 |
| `MACRO_XAUUSD` | 現貨黃金 | USD/oz | 日 | 資金持倉 2 |
| `JIN10_UKOIL` | 布倫特原油報價（金十） | USD/bbl | 日 | 資金持倉 1 |
| `JIN10_USOIL` | WTI 原油報價（金十） | USD/bbl | 日 | （目前沒有指標用到） |

## 需要外部數據的參數

這些參數沒有預設值，要你提供；沒填時用到它們的指標顯示「缺參數」。在後台「參數」頁錄入。

| 參數 | 名稱 | 單位 | 說明 |
|---|---|---|---|
| `OPEC_QUOTA_SAUDI` | 沙特配額 | kb/d |  |
| `OPEC_QUOTA_IRAQ` | 伊拉克配額 | kb/d |  |
| `OPEC_QUOTA_UAE` | 阿聯酋配額（退出前最後一期） | kb/d | 2026-05-01 退出 OPEC 和 OPEC+。填退出前各期的配額，最後一期是 2026 年 4 月；5 月那一期在退出前定了但沒有生效，不填 |
| `OPEC_QUOTA_KUWAIT` | 科威特配額 | kb/d |  |
| `OPEC_QUOTA_RUSSIA` | 俄羅斯配額 | kb/d |  |
| `OPEC_QUOTA_KAZAKHSTAN` | 哈薩克斯坦配額 | kb/d |  |
| `OPEC_QUOTA_ALGERIA` | 阿爾及利亞配額 | kb/d |  |
| `OPEC_QUOTA_OMAN` | 阿曼配額 | kb/d |  |
| `OPEC_CAPACITY_UAE` | 阿聯酋可持續產能 | kb/d |  |
| `PROJ_PRICE_PER_STOCK` | 庫存對價格的敏感度 | USD/bbl/mb | 全球庫存每多累積 1 百萬桶，Brent 下跌多少美元/桶。推演按期限算累庫：過剩 1 百萬桶/日持續 30 天 = 累庫 30 百萬桶。 這是推演的核心假設，沒有預設值。推演頁會給出從歷史估計的值和它的可信度，可以在這裡採用，也可以自己填 |
| `RM_CN_FUEL_SD_P_ESPO` | ESPO（俄羅斯遠東）到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_IRAN_LIGHT` | 伊朗輕質到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_IRAN_HEAVY` | 伊朗重質到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_BLEND` | 馬來西亞混合油／稀釋瀝青到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_MEREY` | 馬瑞（委內瑞拉）到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_OMAN` | 阿曼到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_TUPI` | Tupi（巴西）到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_DJENO` | Djeno（剛果）到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_JS` | Johan Sverdrup（挪威）到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |
| `RM_CN_FUEL_SD_P_OTHER` | 其他原料（手填）到岸價（手填） | USD/bbl | 到岸價（不含稅）。口徑選「手填價格」時才用到 |

其中運費基準費率（`FLAT_*`）來自 Worldscale 協會的年度費率表，需要訂閱，每年 1 月 1 日更新一次，錄入時按年填生效日期。

## 預留、尚未使用的數據接口

| 接口 | 憑證 | 能提供什麼 | 現狀 |
|---|---|---|---|
| Kpler API | `KPLER_API_TOKEN` | 同上一節的 Kpler 序列，改為每天自動取 | 現在用 Excel 插件導入；開通 API 後換成接口，序列代碼不變。 |
| 路透 / LSEG Workspace | App Key（在 Workspace 裡生成，只在那台電腦上用） | 以 RIC 直接取行情，取代人工導出 Excel | `scripts/lseg_export.py` 在裝了 Workspace 的電腦上導出 CSV，再導入；RIC 清單見 `scripts/lseg_rics.txt` |
| 國內資訊商 API | `CN_VENDOR_API_KEY` | 國內現貨價、開工率、庫存 | 預留 |

## 大模型接口

在後台「大模型」頁選擇用哪一家、哪個型號、開不開思考模式；不選時相關功能停用，其餘不受影響。每次調用都受 `config/llm.yaml` 的頻率和用量上限約束，出錯會自動暫停，不自動重試。

型號不內置預設值，從供應商返回的模型列表裡選（供應商會改名、停用舊名字）。

| 供應商 | 憑證 | 思考模式 | 狀態 |
|---|---|---|---|
| DeepSeek | `DEEPSEEK_API_KEY` | 支持（請求參數 `thinking`） | 請求格式用本機模擬服務驗過；沒有用真實密鑰調用過 |
| OpenAI | `OPENAI_API_KEY` | 不支持 | 與 DeepSeek 共用同一段接入代碼；沒有用真實密鑰調用過 |
| Claude | `ANTHROPIC_API_KEY` | 不支持 | 沒有調用過 |

**用大模型時，數據會離開你的系統。** 發給供應商的內容：

| 功能 | 發出去的內容 |
|---|---|
| 從文字抽取事件 | 你貼進去的那段文字，加上地區字典 |
| 報告解讀 | 整份報告正文：各指標的最新值、平衡表、毛利、事件、推演結果 |
| 問答 | 你的問題、對話歷史，以及它查到的數據（指標值、序列的最近幾個點、平衡表、毛利拆解等） |

報告和問答會把由行情算出來的數字發給第三方。行情數據（尤其是報價機構的評估價）的授權通常限制再分發，**啟用前請確認你們的數據授權是否允許**。只想避開這個問題的話，可以只用「抽取事件」，或不配置大模型。

## 憑證清單與保管

系統認得的全部憑證。除了它們，沒有別的地方需要密鑰。

| 名稱 | 用途 |
|---|---|
| `EIA_API_KEY` | EIA 公開數據（免費申請） |
| `DEEPSEEK_API_KEY` | DeepSeek 大模型 |
| `OPENAI_API_KEY` | OpenAI 大模型 |
| `ANTHROPIC_API_KEY` | Claude 大模型 |
| `CRUDELAB_LLM_API_KEY` | 其他兼容接口的大模型（CRUDELAB_LLM_PROVIDER=compatible） |
| `DATABASE_URL` | 數據庫連接串（用 PostgreSQL 時含密碼） |
| `NOTIFY_WECOM_WEBHOOK` | 通知：企業微信群機器人的地址 |
| `NOTIFY_DINGTALK_WEBHOOK` | 通知：釘釘群機器人的地址 |
| `NOTIFY_DINGTALK_SECRET` | 通知：釘釘群機器人「加簽」的密鑰（SEC 開頭；安全設置用加簽時才要） |
| `NOTIFY_FEISHU_WEBHOOK` | 通知：飛書群機器人的地址 |
| `NOTIFY_SLACK_WEBHOOK` | 通知：Slack 的 incoming webhook 地址 |
| `NOTIFY_WEBHOOK_URL` | 通知：自定義接收地址 |
| `SMTP_PASSWORD` | 通知：發郵件用的郵箱密碼或授權碼 |
| `JIN10_TOKEN` | 金十數據（MCP）的 Bearer token |
| `LSEG_APP_KEY` | 路透 / LSEG 數據 API（預留） |
| `LSEG_USERNAME` | 路透 / LSEG 帳號（預留） |
| `LSEG_PASSWORD` | 路透 / LSEG 密碼（預留） |
| `KPLER_API_TOKEN` | Kpler 數據 API（預留） |
| `CN_VENDOR_API_KEY` | 國內資訊商數據 API（預留） |

通知類的密鑰（`NOTIFY_*`、`SMTP_PASSWORD`）可以加大寫後綴存好幾個群，例如 `NOTIFY_WECOM_WEBHOOK_TRADING`，保管規則完全相同（脫敏、文件權限都一樣適用）。

保管規則：

- **放在哪裡**：密鑰文件 `~/.crudelab/secrets.env`（在項目文件夾之外，權限僅本人可讀寫），或環境變量。用 `crudelab secret set 名稱` 寫入，輸入不回顯，也不會留在終端的歷史記錄裡。
- **不放在哪裡**：git 倉庫、`config/` 下的任何文件、數據庫、`data/` 文件夾、頁面、聊天記錄、郵件。
- **查看狀態**：`crudelab secret list` 只顯示每個憑證設了沒有、來自哪裡，任何時候都不顯示內容。
- **系統怎麼防洩漏**：密鑰不會出現在接口回應、頁面、日誌、錯誤訊息、操作日誌裡；外部服務出錯時只報狀態碼，不轉述對方返回的原文；所有日誌和錯誤回應另有一層自動遮蔽。
- **倉庫怎麼防誤提交**：`.gitignore` 排除常見的密鑰文件；`scripts/check_secrets.py` 在每次推送時由 CI 掃描。
- **一旦懷疑洩漏**：立刻到供應商後台把那個密鑰作廢並重發，再用 `crudelab secret set` 換上新的。不要只是把它從文件裡刪掉——已經洩漏的密鑰刪了也還能用。
- **申請密鑰時**：能限制權限、額度、來源 IP 的都限制上。大模型的密鑰建議設月度消費上限。
