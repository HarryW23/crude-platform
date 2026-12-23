"""數據來源操作清單：每條數據從哪裡拿、怎麼拿、多久拿一次。由配置生成（crudelab data-sources）。

和 data_needs（數據與接口需求清單）的區別：那份按「數據的種類」分組，回答「要哪些訂閱、哪些憑證」；
這份按「實際去哪裡拿」分組，回答「今天、這周、這個月我要做什麼」，鋼聯的指標逐條列出全名。
"""
from __future__ import annotations

import re
from collections import defaultdict

from .config import Config
from .data_needs import FREQUENCIES, ric_of
from .schema import SeriesDef
from .zh import to_simplified

MYSTEEL_NAME = re.compile(r"：.*（[日周月季年]）$")     # 鋼聯指標的全名：「品種：…：…（日）」
CHANNELS = ("lseg", "mysteel", "kpler", "momr", "iea", "eia", "cftc", "jin10", "none")
WEEKDAYS = {"mon": "一", "tue": "二", "wed": "三", "thu": "四", "fri": "五", "sat": "六", "sun": "日"}


def mysteel_name(s: SeriesDef) -> str | None:
    """鋼聯終端裡的指標全名，簡體（終端裡就是簡體，照這個搜）。配置裡寫繁體、簡體都可以。"""
    name = next((a for a in s.aliases if MYSTEEL_NAME.search(a)), None)
    return to_simplified(name) if name else None


def channel_of(s: SeriesDef) -> str:
    """這條序列實際從哪裡拿。路透和鋼聯都有的（隆眾的數據路透轉發了一部分）算路透：每天隨導出腳本更新。"""
    if s.eia_id:
        return "eia"
    if s.cftc:
        return "cftc"
    if s.jin10 or s.code.startswith("CAL_"):
        return "jin10"
    if s.provider == "kpler":
        return "kpler"
    if s.code.startswith("IEA_"):
        return "iea"
    if s.code.startswith("CRUDE_PROD_") or any(a.startswith("momr:") for a in s.aliases):
        return "momr"
    if s.lseg or ric_of(s):
        return "lseg"
    if s.provider == "mysteel" or mysteel_name(s):
        return "mysteel"
    return "none"


def _when(job) -> str:
    if job.every_minutes:
        return f"每 {job.every_minutes} 分鐘" if job.every_minutes < 120 else f"每 {job.every_minutes // 60} 小時"
    days = {"daily": "每天", "weekdays": "周一至周五"}.get(job.days) if isinstance(job.days, str) else \
        "每周" + "、".join(WEEKDAYS[d] for d in job.days)
    return f"{days} {job.at}"


def _mysteel_group(s: SeriesDef) -> str:
    if s.frequency == "daily":
        return "A" if "_DES_SD" in s.code or s.code == "ESPO_FOB" else "B"
    return {"weekly": "C", "monthly": "D"}.get(s.frequency, "D")


MYSTEEL_GROUPS = {
    "A": ("山東到岸原油（日度）", "每個工作日", "各油種到山東的到岸價、對基準的升貼水、人民幣價。地煉實際付的原料價格"),
    "B": ("其他日度", "每個工作日", "山東成品油和副產品現貨、化工品、運費、倉單等"),
    "C": ("周度", "每周一次，周四之後", "開工率、加工量、庫存、毛利、產量。終端把周度數據記在那一周的周五"),
    "D": ("月度", "每月一次，下旬", "統計局和海關的月度數、檢修損失、出口配額。終端記在月末，平台歸到當月 1 日"),
}


def render(cfg: Config) -> str:
    by: dict[str, list[SeriesDef]] = defaultdict(list)
    for s in cfg.series.values():
        by[channel_of(s)].append(s)
    n = {c: len(by[c]) for c in CHANNELS}
    jobs = {j.code: j for j in cfg.schedule.jobs}
    out: list[str] = []
    w = out.append

    w("# 數據來源清單：從哪裡拿、拿什麼、多久一次\n")
    w("> 這份文檔由 `crudelab data-sources --output docs/data-sources.md` 從 `config/` 生成。不要手改；"
      "加了序列、改了定時任務之後重新生成。\n")
    w(f"平台一共 **{len(cfg.series)} 條序列**，來自 8 個地方。其中 3 個是平台自己定時去取的，不用管；"
      "另外 5 個要人動手。先看日程表，再看各來源的明細。\n")

    w("## 日程表：什麼時候要做什麼\n")
    w("| 多久一次 | 做什麼 | 從哪裡 | 明細 |")
    w("|---|---|---|---|")
    g: dict[str, int] = defaultdict(int)
    for s in by["mysteel"]:
        g[_mysteel_group(s)] += 1
    w(f"| 每個工作日 | 運行導出腳本，把 CSV 導入平台 | 路透（LSEG Workspace） | [路透](#路透)，{n['lseg']} 條 |")
    w(f"| 每個工作日 | 導出「山東到岸原油」「其他日度」兩個模板 | 鋼聯數據終端 | [鋼聯](#鋼聯數據終端)，"
      f"{g['A']} + {g['B']} 條 |")
    w(f"| 每周（周四之後） | 導出「周度」模板 | 鋼聯數據終端 | [鋼聯](#鋼聯數據終端)，{g['C']} 條 |")
    hormuz = sum(1 for s in by["kpler"] if "_HORMUZ_" in s.code)
    w(f"| 每周，最好每天 | 下載出口、進口（國家）、進口（大洲）、庫存四張圖 | Kpler 網頁終端 | [Kpler](#kpler)，"
      f"{n['kpler'] - hormuz} 條 |")
    w(f"| 每周 | 下載霍爾木茲海峽過船記錄 | Kpler 網頁終端 | [Kpler](#kpler)，{hormuz} 條 |")
    w(f"| 每月下旬 | 導出「月度」模板 | 鋼聯數據終端 | [鋼聯](#鋼聯數據終端)，{g['D']} 條 |")
    w(f"| 每月中旬 | 下載 OPEC 月報 PDF 上傳 | opec.org | [OPEC 月報](#opec-月報)，{n['momr']} 條 |")
    w("| 每月，IEA 發佈日 | 報告頁存成 HTML 上傳 | iea.org | [IEA 月報](#iea-月報) |")
    w(f"| 每月，同一天 | 下載三個月前那一期的完整 PDF 上傳 | iea.org | [IEA 月報](#iea-月報)，共 {n['iea']} 條 |")
    w("| 有提醒時 | 更新手填的參數 | 後台「參數」頁 | [手填的參數](#手填的參數) |")
    w("| 每年 11 月 | 把下一年的 IEA 發佈日期抄給負責平台的人 | iea.org | [IEA 月報](#iea-月報) |")
    auto = n["eia"] + n["cftc"] + n["jin10"]
    w(f"| 不用管 | 平台定時自動取 | EIA、CFTC、金十 | [自動取的](#自動取的不用管)，{auto} 條 |")
    w("")
    w("忘了也不會悄悄出錯：平台每個工作日 "
      f"{jobs['CHECK_FRESHNESS'].at if 'CHECK_FRESHNESS' in jobs else '早上'} 檢查數據有沒有斷更，斷了會發通知"
      "（規則在 `config/freshness.yaml`）。哪條序列最新到哪一天，在後台「序列」頁看。\n")

    # ------------------------------ 路透 ------------------------------
    w("## 路透\n")
    w("**怎麼拿**：在能上路透的那台機器（Windows，開著 LSEG Workspace）上運行導出腳本，把寫出來的 `reuters_日期.csv` "
      "放進平台的 `data/inbox/`，或在後台「數據導入」頁上傳。\n")
    w("```bash\npython lseg_export.py export --days 3700\n```\n")
    w("- 要取哪些代碼寫在 `scripts/lseg_rics.txt`，由平台生成：平台加了序列之後，把新的這個文件和 `lseg_export.py` "
      "一起拷到那台機器覆蓋舊的。")
    w("- 每次都重取全部歷史，所以隔幾天沒導也不會缺數；路透事後修訂的數也會跟著改。")
    w("- 當天沒收盤的品種，導出當天那一行是臨時數，下一次導出會改正。")
    w("- 同一台機器上另有一個定時任務盯 IEA 月報的新聞（主題代碼 `IEA/M`），發佈日把快訊和正文推到釘釘，見 "
      "[IEA 月報](#iea-月報)。\n")
    kinds: dict[str, list[SeriesDef]] = defaultdict(list)
    for s in by["lseg"]:
        if mysteel_name(s) or s.provider == "cn_vendor":
            key = "隆眾的數據（路透轉發的部分）"
        elif s.contract or s.kind in ("futures", "swap"):
            key = "期貨和掉期（整條曲線按合約月份取）"
        elif s.kind == "freight":
            key = "油輪運價和運費期貨"
        elif s.kind == "osp" or s.provider == "osp":         # 按當日基準折算的官價類型是 spot，數據源是官價
            key = "官方售價（升貼水和按當日基準折算的價格）"
        elif s.kind == "position":
            key = "ICE 持倉"
        elif s.kind == "fx" or s.code.startswith("MACRO_"):
            key = "匯率、美元指數、美債收益率"
        elif s.kind == "diff":
            key = "原油現貨升貼水"
        else:
            key = "現貨評估價（原油、成品油、化工品）"
        kinds[key].append(s)
    w("| 類別 | 條數 | 包括 |")
    w("|---|---|---|")
    for key in sorted(kinds, key=lambda k: -len(kinds[k])):
        unique = list(dict.fromkeys(re.sub(r"\s*M\d+$", "", s.name_zh) for s in kinds[key]))   # 曲線只寫一次
        names = "、".join(unique[:12]) + (" 等" if len(unique) > 12 else "")
        w(f"| {key} | {len(kinds[key])} | {names} |")
    w("")

    # ------------------------------ 鋼聯 ------------------------------
    w("## 鋼聯數據終端\n")
    w("**怎麼拿**：在鋼聯數據終端裡按下面四組各存一個模板，到時間導出 Excel，**原樣**放進 `data/inbox/` 或在後台"
      "「數據導入」頁上傳（數據源選「鋼聯數據（Excel 導出）」）。平台按表頭裡的指標全名認列：下面的全名就是終端裡的寫法"
      "（簡體），在終端裡照著搜，選名字完全一樣的那一條。\n")
    w("- 導出選項把「單位」「頻率」「指標 ID」勾上：平台會拿單位和頻率核對，認錯指標時不會導入。")
    w("- 時間範圍：第一次選最長，把歷史導全；之後每次帶最近一兩周（月度帶最近幾個月）就行，重複的日子不會重複入庫。")
    w("- 每次至少帶兩行日期，只有一行的文件認不出日期列。")
    w("- 終端裡名字很像的指標很多（遠期現貨 / 現貨、FOB / DES、美元 / 人民幣）。預覽裡顯示「未識別」的列，"
      "說明勾到了平台沒有的指標，對照下面的全名檢查。\n")
    released = {code: r for r in cfg.releases.rules for code in r.series}
    groups: dict[str, list[SeriesDef]] = defaultdict(list)
    for s in by["mysteel"]:
        groups[_mysteel_group(s)].append(s)
    for key, (title, when, what) in MYSTEEL_GROUPS.items():
        rows = groups.get(key, [])
        w(f"### 模板 {key}：{title}（{len(rows)} 條）\n")
        w(f"**多久一次**：{when}。{what}。\n")
        monthly = key == "D"
        w("| 終端裡的指標全名 | 平台裡叫 | 代碼 | 單位 |" + (" 一般什麼時候出 |" if monthly else ""))
        w("|---|---|---|---|" + ("---|" if monthly else ""))
        for s in sorted(rows, key=lambda x: mysteel_name(x) or x.name_zh):
            line = f"| {mysteel_name(s) or '（配置裡還沒寫全名）'} | {s.name_zh} | `{s.code}` | {s.unit} |"
            if monthly:
                r = released.get(s.code)
                due = ""
                if r is not None:
                    month = {0: "當月", 1: "次月"}.get(r.months_after, f"{r.months_after} 個月後")
                    due = f"{month} {r.day} 日前後（{r.publisher}）"
                line += f" {due} |"
            w(line)
        w("")
    both = [s for s in by["lseg"] if mysteel_name(s)]
    if both:
        w("**路透和鋼聯都有的**（每天隨路透更新，鋼聯只用來補長歷史，不用放進模板）：")
        for s in both:
            w(f"- {mysteel_name(s)} → `{s.code}` {s.name_zh}")
        w("")

    # ------------------------------ Kpler ------------------------------
    w("## Kpler\n")
    w("**怎麼拿**：在 Kpler 網頁終端（terminal.kpler.com）把下面四張圖下載成 Excel，**文件名不要改**"
      "（平台靠它認拆分方式），原樣放進 `data/inbox/` 或在後台上傳（數據源選「Kpler（終端下載）」）。"
      "Flows 頁上方的 Actual / Predictive 開關固定選 **Actual**（選 Predictive 會多出未來的月份，"
      "最近幾個月的數也可能不同，和庫裡的歷史不是一個口徑；平台從文件上認不出來）。"
      "逐步操作見 `docs/kpler數據獲取流程.txt`。\n")
    w("**多久一次**：流量是月度的、庫存是周度的，但 Kpler 會隨貨物卸完修訂前幾期，所以盡量每天、至少每周導一次。"
      "還沒結束的這個月、這一周平台不讀。\n")
    w("| 下載 | 在終端裡怎麼選 | 拿到什麼 |")
    w("|---|---|---|")
    kp: dict[str, list[SeriesDef]] = {"EXP": [], "IMP": [], "STK": [], "HORMUZ": []}
    for s in by["kpler"]:
        kp["HORMUZ" if "_HORMUZ_" in s.code else "EXP" if "_EXP_" in s.code else "IMP" if "_IMP_" in s.code
           else "STK"].append(s)
    listed = lambda rows: "、".join(s.name_zh for s in rows)  # noqa: E731
    continent = ("ASIA", "EUROPE", "AMERICAS", "AFRICA", "OCEANIA")           # 按大洲拆的那張表裡的
    europe = [s for s in kp["IMP"] if s.code.removeprefix("KPLER_IMP_") in continent]
    countries = [s for s in kp["IMP"] if s.code.removeprefix("KPLER_IMP_") not in continent]
    w(f"| 出口 | Flows → Crude → Exports → Monthly → kbd → 按 Origin 的 Country 拆分 | {listed(kp['EXP'])} |")
    w("| 進口（國家） | Flows → Crude → Imports → Monthly → kbd → 按 **Destination** 的 Country 拆分 | "
      f"{listed(countries)} |")
    w(f"| 進口（大洲） | 同上，按 **Destination** 的 Continent 拆分 | {listed(europe)} |")
    w("| 庫存 | Inventories → Crude → 勾選含海上（commodities on water）→ Weekly → 按 onshore/offshore status 拆分 | "
      f"{listed(kp['STK'])} |")
    w("")
    w("進口一定按卸貨國（Destination）拆分；按來源國（Origin）拆分的進口表會被拒收。\n")
    w("**霍爾木茲海峽過船記錄**：Strait of Hormuz 頁，Commodity、Deadweight 都不篩，日期範圍從當年 1 月 1 日起，"
      "點右上角 Download，文件名不要改（`2026-12-20_23_20_soh_crossing.xlsx`），一周一次。"
      "表裡一行一次過船，平台按天匯總成序列：" + listed(kp["HORMUZ"]) + "。"
      "Kpler 標為初步數的最新兩天不讀；再往前七天是暫定數，下次導入會更新。"
      "單日的數跳得很大，看指標裡的 7 天、30 天平均。\n")
    w("**赴華到港（前台同名頁面）**：Cargo → Flows，To 選 China、From 留空、Imports、Crude/Co、**Predictive**、"
      "粒度 D（按日）、日期 3 months、單位 kbd、Include intra-country flows 關着，"
      "Split 分別選 Trade status（船貨狀態）、"
      "Crude quality（品質）、Grades（油種）、Origin countries（來源國）、Destination installations（卸貨碼頭），"
      "一周兩次各下載一份，文件名不要改，和上面四個文件一樣上傳或放進收件夾。每次下載另存一份快照，不進指標。"
      "要看萬噸時把單位改成 kt 再各下一份（平台按量級認成千噸版，另存，頁面上切換着看）。"
      "下完把 Predictive 切回 Actual。配套每周各下一份：Oil Inventories 的 Locations 改成 China（下完改回 World），"
      "和 Cargo → Fleet metrics 的 Origins 選 Iran、Metric 選 Commodities on water；這兩份進序列。"
      "逐步操作見 `docs/kpler數據獲取流程.txt` 第八節。\n")
    w("**赴華逐筆船貨（「赴華到港」頁的「逐筆船貨」分頁）**："
      "一行一筆分貨（船名或 IMO、貨號、狀態、桶數、油種、目的港、日期）的清單，Excel 或 CSV 原樣上傳，"
      "平台按表頭認每一列；也可以填後台導入頁的 China Trades 模板。"
      "每份文件是某一刻的完整清單，另存一批快照，不進序列和指標，和上面按日匯總的到港表不相加。"
      "什麼時候有新的清單什麼時候導，沒有固定頻率。"
      "**還沒有拿真實的 Kpler 逐筆導出文件驗過**：在 Kpler 終端哪個頁面導出、表頭叫什麼都沒核實，"
      "第一次導入先看預覽裡認出的列和各狀態的合計對不對，被拒收就把文件和提示發給開發的人。"
      "怎麼用、怎麼判讀見 `docs/china-cargo.md`。\n")

    # ------------------------------ OPEC ------------------------------
    w("## OPEC 月報\n")
    w("**怎麼拿**：每月中旬月報（MOMR）發佈後，在瀏覽器裡從 opec.org 下載 PDF，原樣放進 `data/inbox/` 或在後台上傳。"
      "OPEC 官網有防爬蟲，平台不自己下載。\n")
    w("**多久一次**：每月一次。補傳舊月報直接上傳，順序隨意，報告期取封面上的發佈日期。\n")
    prod = [s for s in by["momr"] if s.code.startswith("CRUDE_PROD_")]
    rest = [s for s in by["momr"] if not s.code.startswith("CRUDE_PROD_")]
    w(f"**拿到什麼**（{n['momr']} 條）：")
    w(f"- OPEC+ 各國原油產量（二手來源，千桶/日，月度）{len(prod)} 條：第 5 章的 DoC crude oil production based on "
      "secondary sources 表。")
    if rest:
        w(f"- 全球平衡表裡的 {len(rest)} 條（季度）：" + "、".join(s.name_zh for s in rest) + "。")
    w("")

    # ------------------------------ IEA ------------------------------
    w("## IEA 月報\n")
    w("IEA 官網（iea.org）的 Oil Market Report，同一期報告分兩次拿，都是在瀏覽器裡手動存下來再上傳，順序隨意：\n")
    w("| 文件 | 什麼時候 | 怎麼存 | 拿到什麼 |")
    w("|---|---|---|---|")
    w("| 報告頁 HTML | 發佈當天（北京時間 16:00 或 17:00） | 打開那一期的報告頁，等表格加載出來，右鍵「另存為」→"
      "「網頁，僅 HTML」 | OPEC+ 表：IEA 估計的各國產量、Implied Target、可持續產能 |")
    w("| 完整 PDF | 發佈三個月後公開 | 報告頁上的 Download PDF | 全球供需平衡表（季度）、主要國家需求、各國產量、"
      "OECD 庫存、煉廠加工量、煉油毛利、俄羅斯出口 |")
    w("")
    w("- **發佈日期**在官網 Oil Market Report 產品頁的 Release schedule 裡，每年公佈下一年的。日期登記在 "
      "`scripts/lseg_export.py` 的 `IEA_RELEASES`，快用完時釘釘會提醒，到時把新一年的日期抄給負責平台的人。")
    w("- **發佈通知**：金十快訊裡出現 IEA 月報時平台推到釘釘；路透那台機器在發佈日把英文快訊和正文也推一次。")
    w("- PDF 是發佈三個月後才公開的，所以每個月其實是傳兩個文件：當月的 HTML 和三個月前那一期的 PDF。")
    w("- 下載 PDF 時留意文件名帶 Free_version 的是刪節版，沒有後面的統計表。\n")
    iea: dict[str, list[SeriesDef]] = defaultdict(list)
    labels = (("IEA_CRUDE_PROD_", "OPEC+ 各國原油產量（HTML 和 PDF）"),
              ("IEA_TARGET_", "Implied Target（HTML 和 PDF）"),
              ("IEA_CAPACITY_", "可持續產能（HTML 兩位小數；PDF 一位小數，同一期以 HTML 為準）"),
              ("IEA_WORLD_", "全球需求、供應（PDF Table 1）"),
              ("IEA_DEM_", "分地區、分國家需求（PDF Table 1、2）"), ("IEA_SUP_", "分地區供應（PDF Table 1、1b）"),
              ("IEA_STKCH_", "庫存變化（PDF Table 1）"), ("IEA_CALL_", "對 OPEC 原油的需求（PDF Table 1）"),
              ("IEA_FC_", "OPEC+ 各國產量預測（PDF Table 1b）"), ("IEA_PROD_", "非 OPEC 各國產量（PDF Table 3）"),
              ("IEA_STK_", "OECD 商業庫存（PDF Table 4）"), ("IEA_GSTK_", "OECD 政府庫存（PDF Table 4）"),
              ("IEA_RUNS_", "煉廠原油加工量（PDF 正文的表）"), ("IEA_MARGIN_", "煉油毛利指標（PDF Table 15）"),
              ("IEA_RU_EXP_", "俄羅斯石油出口（PDF Table 18）"),
              ("IEA_REV_", "各期之間的修訂（平台按庫裡各期報告算出來的，不用另外導）"))
    for s in by["iea"]:
        iea[next((label for prefix, label in labels if s.code.startswith(prefix)), "其他")].append(s)
    w("| 內容 | 條數 | 頻率 |")
    w("|---|---|---|")
    for _, label in labels:
        if iea.get(label):
            freqs = "、".join(sorted({FREQUENCIES[s.frequency] for s in iea[label]}))
            w(f"| {label} | {len(iea[label])} | {freqs} |")
    if iea.get("其他"):
        w(f"| 其他 | {len(iea['其他'])} | |")
    w("")

    # ------------------------------ 自動 ------------------------------
    w("## 自動取的（不用管）\n")
    w("平台開著的時候按 `config/schedule.yaml` 定時去取。平台沒開而錯過的，重新打開後會補跑。"
      "執行情況在後台「定時任務」頁看。\n")
    w("| 來源 | 拿什麼 | 條數 | 什麼時候取 | 要什麼 |")
    w("|---|---|---|---|---|")
    job = lambda code: _when(jobs[code]) if code in jobs else "（沒有定時任務）"  # noqa: E731
    w(f"| EIA（美國能源信息署） | 美國周度庫存、產量、進出口、煉廠開工、表觀需求；短期能源展望（STEO）的月度全球供需 | "
      f"{n['eia']} | {job('PULL_EIA')} | `EIA_API_KEY` |")
    w(f"| CFTC | WTI 管理基金多頭、空頭、總持倉（周度） | {n['cftc']} | {job('PULL_CFTC')} | 不用密鑰 |")
    quotes = [s for s in by["jin10"] if not s.code.startswith("CAL_")]
    w(f"| 金十：報價 | {'、'.join(s.name_zh for s in quotes)} | {len(quotes)} | {job('PULL_JIN10_QUOTES')} | "
      "`JIN10_TOKEN` |")
    w(f"| 金十：財經日曆 | EIA、API 庫存數據相對市場預期的超預期幅度 | {n['jin10'] - len(quotes)} | "
      f"{job('SYNC_JIN10_CALENDAR')} | `JIN10_TOKEN` |")
    w("| 金十：快訊 | 命中原油關鍵詞的快訊（不是序列）；IEA 月報發佈時推到釘釘 | — | "
      f"{job('SYNC_JIN10_FLASH')} | `JIN10_TOKEN` |")
    w("")
    w("金十的報價只保存最近一個交易日，平台那天沒開就永久缺一天。\n")

    # ------------------------------ 參數 ------------------------------
    w("## 手填的參數\n")
    manual = [p for p in cfg.parameters.values() if p.review and not p.model]
    w(f"不是序列，是在後台「參數」頁手填的數，共 {len(manual)} 個要定期看"
      "（煉廠模型的收率、成本另算，在煉廠頁改）。"
      "到期沒更新，平台會在「檢查參數更新」任務裡提醒。\n")
    w("| 參數 | 多久看一次 | 去哪裡查 |")
    w("|---|---|---|")
    seen: dict[tuple[str, str], list[str]] = defaultdict(list)
    for p in manual:
        review = p.review
        assert review is not None
        every = "每年" if review.yearly else {365: "每年", 180: "每半年", 35: "每月"}.get(
            review.days, f"每 {review.days} 天") if review.days else "到期時"
        seen[(every, review.why or "")].append(p.name_zh)
    for (every, why), names_ in seen.items():
        shown = "、".join(names_[:6]) + (f" 等 {len(names_)} 個" if len(names_) > 6 else "")
        w(f"| {shown} | {every} | {why} |")
    w("")
    w("沙特、伊拉克、科威特、阿聯酋的可持續產能會在導入 IEA 報告頁時自動跟著 IEA 的數更新，不用手填。\n")

    # ------------------------------ 沒有來源 ------------------------------
    w("## 還沒有來源的\n")
    if by["none"]:
        w("平台裡留了位置、現在拿不到數的序列。用到它們的指標是空的。\n")
        w("| 序列 | 代碼 | 頻率 |")
        w("|---|---|---|")
        for s in by["none"]:
            w(f"| {s.name_zh} | `{s.code}` | {FREQUENCIES[s.frequency]} |")
        w("")
    else:
        w("沒有。\n")
    return "\n".join(out)
