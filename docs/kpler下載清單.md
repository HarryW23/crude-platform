# Kpler 下載清單

每次要下哪些文件、各自怎麼設、下完怎麼核對。照着做就行，不用懂 Kpler。
逐步的界面操作、每個攔截提示的含義，在 [kpler數據獲取流程.txt](kpler數據獲取流程.txt)；這一份是日常對着打勾用的。

最後核對：2026-12-17，對着 main 上的讀表規則和 2026-12-13 下載的四份全球文件核對過。
赴華到港的五份和 B1、B2 兩份的設置是 2026-12-15 用當天下載的文件核對的。
B3（霍爾木茲過船記錄）是 2026-12-21 加的，用 12-20 下載的文件核對過。

## 一共 12 個文件，三種頻率

| 頻率 | 文件 | Kpler 頁面 | 口徑 | 去哪裡 |
|---|---|---|---|---|
| 每個工作日，至少每周 | 1 原油出口，按裝貨國 | Cargo → Flows | **Actual**，月度 | 序列（34 條） |
| 同上 | 2 原油進口，按卸貨國 | Cargo → Flows | **Actual**，月度 | 序列（42 條） |
| 同上 | 3 原油進口，按卸貨大洲 | Cargo → Flows | **Actual**，月度 | 序列（5 條） |
| 同上 | 4 全球原油庫存 | Oil Inventories | 周度 | 序列（5 條） |
| 一周兩次，例如周一、周四 | A1–A5 中國按日到港，五種拆分 | Cargo → Flows | **Predictive**，按日 | 「赴華到港」頁，不進序列 |
| 一周一次 | B1 中國原油庫存 | Oil Inventories | 周度 | 序列（5 條） |
| 一周一次 | B2 伊朗原油在水上的量 | Cargo → Fleet metrics | 周度 | 序列（1 條） |
| 一周一次 | B3 霍爾木茲海峽過船記錄 | Strait of Hormuz | 逐條過船，平台按天匯總 | 序列（13 條） |

漏幾天不會壞事。前四個導得勤，是因為 Kpler 會隨着貨卸完修訂前幾個月的數，平台每次導入單獨存一期，
以後回測才能還原「當時看到的數字」。

## 每次都要守的規矩

- **商品一律 Crude/Co**（原油和凝析油）。
- **文件名不要改**。平台靠文件名認是哪種表、按什麼拆分、哪天下載的。後面多了 `(1)` 不影響。
- **不要用 Excel 打開後保存**。看過就選「不保存」。
- **下完赴華到港的五份，把四個開關改回全球文件要的狀態**：Actual、粒度 M、日期 All data、From 和 To 都是 World
  （見下文第 4 步）。忘了改，平台從文件上看不出來。
- 上傳：後台「數據導入」頁一次一個，數據源不用選；或者原樣放進 `data/inbox/`，十分鐘內自動導入。

## 每個工作日：四個全球文件

### 文件 1–3（Cargo → Flows）

三個文件共用的設置：

| 項目 | 選什麼 |
|---|---|
| Products | Crude/Co |
| From / To | 都選 World |
| Actual / Predictive | **Actual** |
| 粒度 | M（月度） |
| 單位 | kbd |
| 日期 | 最長（All data，2016 年起） |
| Include intra-region flows | 開着（預設） |
| Include intra-country flows | 關着（預設） |

三個文件各自不同的兩項：

| 文件 | 方向 | Split | 下載後的文件名 | 數量級 |
|---|---|---|---|---|
| 1 | Exports | Origin → Country | `World_monthly_exports_Crude_Co_by_origin_country___日期_時間.xlsx` | 沙特 6,000–7,500 |
| 2 | Imports | **Destination** → Country | `World_monthly_imports_Crude_Co_by_destination_country___日期_時間.xlsx` | 中國 9,000–11,500 |
| 3 | Imports | **Destination** → Continent | `World_monthly_imports_Crude_Co_by_destination_continent___日期_時間.xlsx` | 歐洲 9,000–11,000 |

打開後第一列是 `date`（2016-01、2016-02……），之後一列一個國家或大洲，最後一行是當月，不該有未來的月份。

最容易錯的一處：進口要按 **Destination**（卸貨方）拆，出口要按 **Origin**（裝貨方）拆。
拆反了文件名裡會是 `imports…by_origin_country`，平台拒收。

### 文件 4（Oil Inventories）

| 項目 | 選什麼 |
|---|---|
| Products | Crude/Co（文件名裡看不出商品，下載前看一眼） |
| Locations | World |
| Commodities-on-water | 開着 |
| Split by | Onshore/Offshore status |
| 浮倉天數門檻 | 7 天（Kpler 的預設值），不要改 |
| 粒度 | W（周度） |
| 單位 | **kb**（千桶）。不要選 mmbbl，差 1000 倍，平台會攔下 |
| 日期 | All data |

文件名：`World_weekly_inventories_including_commodities-on-water_by_onshore_offshore_status.xlsx`（沒有日期，正常）。
打開後是 `date`（2016-W52 這樣的寫法）、Level (Kb)、Onshore、Oil in Transit on Ships、Floating Storage、Capacity (Kb)、
Revisit Rate。Level 在 4,500,000–4,800,000 之間。

## 一周兩次：赴華到港的五個文件

和上面四個是兩回事：這五份是中國按日的到港量，含還沒到的船，只在前台「赴華到港」頁看。

1. 進 Cargo → Flows，先點篩選條右邊的 **Reset all**。
2. 照下表設：

   | 項目 | 選什麼 |
   |---|---|
   | To | China |
   | From | **留空**（選 World 反而只剩幾百，是錯的） |
   | Via、Vessels | 都不選 |
   | 方向 | Imports |
   | Products | Crude/Co |
   | Actual / Predictive | **Predictive**（只有這一節選它：還沒到的船只有 Predictive 才有） |
   | Destination forecast | 開着 |
   | Include intra-region flows | 開着 |
   | Include intra-country flows | **關着**。每次看一眼：開了的話國內港口之間轉運的油會被算成進口 |
   | 粒度 | D（按日） |
   | 日期 | 3 months |
   | 單位 | kbd |

3. 看一眼圖：過去的日子每天在 2,000–20,000 之間跳，平均 10,000 上下；今天往右是斜紋柱，越往後越矮。
   整張圖只有幾百的話，回到第 1 步重設。然後 Split 依次選下面五項，每選一項下載一次。**五份要同一次下完**。

   | 文件 | Split | 文件名裡的字樣 | 表裡大概幾列 |
   |---|---|---|---|
   | A1 | Trade status（最要緊的一份） | `by trade status` | 4 列：Delivered、In Transit、Scheduled、Loading |
   | A2 | Crude quality | `by crude quality` | 8 列上下 |
   | A3 | Grades | `by grade` | 幾十到九十列 |
   | A4 | Origin countries | `by origin country` | 三十多列，有一列 Unknown |
   | A5 | Destination installations | `by destination installation` | 四十列上下（Rizhao、Yantai……） |

   完整的文件名像 `China daily imports Crude_Co, by trade status - 2026-12-15 00h46.xlsx`，
   後面是下載那台電腦的當地時間，平台靠它分已到和還沒到。

4. **下完把這幾項改回全球文件要的狀態**（下次下四個全球文件時就是對的）：

   | 項目 | 下赴華到港時 | 下完改成 |
   |---|---|---|
   | Actual / Predictive | Predictive | **Actual** |
   | 粒度 | D | **M** |
   | 日期 | 3 months | **All data** |
   | 單位 | kbd（下千噸版時是 kt） | **kbd** |
   | To | China | **World** |
   | From | 留空 | **World** |

   不改回去，下次下四個全球文件會帶着 Predictive 口徑；文件名和表頭都一樣，平台認不出來，
   最近幾個月的數會被當成 Kpler 的修訂存下來。

預覽時這五份不列一列一列的對應，只有一段說明。看「日均」是不是 10,000 千桶/日上下，是就入庫。

### 千噸版（要看萬噸時多下五份）

和海關、國內的萬噸口徑比的時候用。千噸版是 Kpler 按它自己的密度表（每個油種一個固定密度）折好的噸，
省得我們自己折；按碼頭、按來源國這些拆分裡混着各種油，只有下這一版才拿得到噸數。
它並不比桶數「更原始」：Kpler 存的是立方米，桶數只是換了單位，噸數多了一層它對密度的假設。

做法：上面五份下完之後，**別的都不動，只把單位從 kbd 改成 kt**，A1–A5 再各下一次，然後把單位改回 kbd。
十份一起導入。

- 文件名、表頭和千桶版一模一樣，文件裡也沒有寫單位，平台按量級認（千桶版日均一萬上下，千噸版一千多）。
  預覽的說明開頭會寫「千噸版」，並且和同一天的千桶版逐格核對，寫出「折合 7.2 幾桶/噸」。
- **千噸版要有同一天、同一種拆分的千桶版才直接收**（所以先導千桶版）。對不上、或者沒有千桶版可對時，
  預覽會列在「入庫前要先核對的問題」裡，要勾選確認才入庫；放在收件夾裡的不會自動導入，會移到 failed/。
  原因：一份留着 From 篩選條件的千桶表，量級也在千噸版的範圍裡，光看大小分不出來。
  提示「對不上」多半是兩次下載之間別的選項動過了，或者這份其實是千桶版：點 Reset all 重新設、重下。
- 導入過千噸版之後，「赴華到港」頁右上角多一個「桶 / 萬噸」的切換。兩種各存各的，互不覆蓋。
- 「山東供需」分頁的到港量會自動改用千噸版的 A5（卸貨碼頭）：和旁邊的加工量、港口庫存同是萬噸，可以直接比。
  只想要這一項的話，千噸版只下 A5 一份也行。哪次沒下千噸版，那一頁就用當次的千桶版，標題會寫「萬桶」。
- 問答裡問「和海關比」這類問題時，模型會按噸去查千噸版；沒導入過千噸版它會照實說查不到噸數。
- 只想偶爾對一次海關，下那一次就行，不用每次都下。往回補長歷史的做法和下面一樣（日期改長，A2–A5 各下一次）。
- 這一頁下面的庫存、另外七個全球文件都還是桶，沒有千噸版。
- 千噸版只認 To 選 China 的表：平台是靠中國的量級分辨單位的，別的卸貨地下成千噸版會被當成千桶，不要下。

**想讓「按月」的圖往回更長（不是日常要做的）**：照上面的設置，只把日期從 3 months 改成更長的（仍要包含今天往後的日子），
把 A2–A5 四份各下一次導入就行，A1 不用。之後照常按 3 months 下載：近三個月用最新的表，更早的月份用那份長表。
2026-12-22 這樣補過一次兩年的（2024-12-23 起），頁面最多往回畫 24 個月；要更長得先讓 Claude 把上限調高。

## 一周一次：中國庫存和伊朗水上原油

### B1 中國原油庫存

在 Oil Inventories 頁（和文件 4 同一個頁面）：

| 項目 | 選什麼 |
|---|---|
| Products | Crude/Co |
| Locations | **China**（下完改回 **World**，文件 4 要的是 World） |
| Commodities-on-water | 開着 |
| Split by | Onshore/Offshore status |
| 浮倉天數門檻 | 7 天，不要改 |
| 粒度 | W（周度） |
| 單位 | kb |
| 日期 | All data |

文件名：`China weekly inventories including commodities-on-water by onshore_offshore status.xlsx`。
Onshore 在 1,100,000–1,300,000 之間（千桶）。

伊朗的岸上庫存也收（Locations 選 Iran 再下一份，文件名是 `Iran weekly inventories…`），想看才下。

### B2 伊朗原油在水上的量

進 Cargo → Fleet metrics（在 Flows 右邊）：

| 項目 | 選什麼 |
|---|---|
| Origins | Iran |
| Destinations | 留空 |
| Products | Crude/Co |
| Vessels | 不選 |
| Metric | Commodities on water（下拉裡另一個是 Floating Storage，不要選） |
| Split | Total |
| Quantity / Count | Quantity |
| 粒度 | W |
| 單位 | Kb |
| 日期 | 能選的最長 |

下完把 Origins 清掉。文件名：`Weekly Commodities on water from Iran Crude_Co - 2026-12-15 01h24.xlsx`，
只有 `date` 和 `Total` 兩列，一行一周。2026 年 1 月最高約 165,000，12 月約 41,000（千桶）。

### B3 霍爾木茲海峽過船記錄

在 Strait of Hormuz 頁（每天過船數的柱圖，下面是一行一條船的表）：

| 項目 | 選什麼 |
|---|---|
| 日期 | 當年 1 月 1 日到今天（短一點也行，平台只更新文件裡有的日子） |
| Commodity | **不篩** |
| Deadweight | **不篩** |
| Split by | 隨意，不影響下載的表 |

點右上角 Download。文件名：`2026-12-20_23_20_soh_crossing.xlsx`，工作表叫 `SoH Crossing`，一行一次過船。
預覽時看「出海灣的原油」：2026 年 1–2 月約 16,000 千桶/日，9–11 月約 8,000–9,000。

最新兩天 Kpler 標為初步數，平台不讀；再往前七天是暫定數，之後常往上修，下次導入自動更新。
所以 7 天平均的最後幾個點偏低，別當成出口掉了。

## 平台會攔下的錯

整份不入庫，提示裡會說怎麼重新下載。

| 情況 | 適用 |
|---|---|
| 進口按來源國拆、出口按卸貨國拆 | 文件 1–3 |
| 區域不是 World；粒度不對（流量不是月度、庫存不是周度） | 文件 1–4 |
| 文件名裡看不出原油或拆分方式（文件名被改過，或 Split 選了 Total） | 文件 1–3、A1–A5 |
| 單位不對：庫存選了 mmbbl，或數字和上次差 20 倍以上 | 文件 1–4、B1、B2 |
| 舊的月份和庫裡已有的普遍差 10% 以上（篩選條件和上次不一樣） | 文件 1–4、B1、B2 |
| 下載日之後一個數都沒有（選成了 Actual） | A1–A5 |
| 下載日之前日均不在 2,000–30,000 千桶/日之間 | A1–A5 |
| 文件中間缺一天（只看這一份文件裡的日期連不連續，和隔幾天導一次無關） | A1–A5 |
| 表裡有 Excel 的錯誤值（`#N/A`、`#NAME?` 之類） | A1–A5 |
| Fleet metrics 的 Origins 不是 Iran，或 Split 不是 Total | B2 |
| 過船記錄篩過 Commodity（表裡沒有空載船或沒有乾散貨船）；少了要用的列 | B3 |

## 平台攔不住的

- **四個全球文件選成了 Predictive**。發現了就在導入記錄裡撤銷那一批，用 Actual 重新下載。
- **赴華到港時 Include intra-country flows 開着**。文件上看不出來。
- **第一次導入**時庫裡沒有可以比的數：條件選錯但數量級合理的話分辨不出來，要對着上面的「數量級」逐項看。
- **過船記錄篩了 Deadweight**（只下了某個噸位的船）。文件上看不出來。
- 同一天下了兩次、兩次篩選不一樣：兩份都存，頁面看後導入的那份；導錯的那批點「撤銷」。

## 還沒有納入日常的

逐筆船貨清單（哪條船、什麼油、多少桶、卸哪個港）：平台能收，但還沒有拿真實文件驗過，
在 Kpler 終端哪個頁面能導出也沒核實。說明見 [china-cargo.md](china-cargo.md)。
