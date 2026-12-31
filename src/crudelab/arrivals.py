"""赴華到港：Kpler 到港表（connectors/kpler_arrivals.py）的入庫、撤銷，和給頁面用的匯總。

口徑（2026-12-15 倉庫主人說「你定下最優解」，Claude 定的；依據和代價見 docs/handoff.md「赴華到港」）：
  - 可信的邊界跟着「船裝了沒有」走，不設固定周數。按船貨狀態（Split = Trade status）的表有四列：
    Delivered 已到、In Transit 已裝船在途、Scheduled 排期未裝、Loading 正在裝。
    當月進口預判 =（當月已到 + 當月內到的已裝船在途）÷ 當月天數；排期未裝和正在裝的單獨列，不計入。
    沒有攢夠快照校準之前，預判只標「未校準、傾向偏低」，不調數字。
  - 單日的數噪音很大（一天兩百萬到兩千萬桶），頁面看 7 天滾動和月累計。
  - 其他拆分（品質、油種、來源國、卸貨碼頭）的表裡沒有「裝船沒有」，和船貨狀態是兩份表，沒法精確交叉：
    按到港周分（下載日起每 7 天一周，看 4 周），每一周旁邊標出那一周有多少比例是已到加已裝船的。
    已到港 = 下載日之前 PAST_DAYS 天。
  - 品質分類、油種名、來源國照 Kpler 的原樣：Unknown、ME / Crude 這類泛稱不攤到別的類裡；
    來源國的 Unknown 就叫「來源不明」，不當成伊朗油（逐日對卸貨碼頭驗過，只有四成上下落在山東）。
  - 卸貨碼頭按省加總（PROVINCES，Claude 按碼頭名分的，分不準的歸「未分省」）。先卸在一個港再轉走的油
    Kpler 記在第一個卸貨港，分省的數會因此偏。全國合計不受影響（下載時 Include intra-country flows 要關着）。
  - 每次下載各存一份快照，不覆蓋。同一個卸貨地、同一種拆分，頁面看下載日最新的一份（同一天下了幾次看下載時間
    最晚的，見 NEWEST_FIRST），
    並和上一個下載日的那份比。
不進指標和信號。配套的中國庫存、伊朗水上原油是普通的周度序列（connectors/kpler.py），頁面並排放。
"""
from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from . import cargo
from .connectors import kpler_arrivals, kpler_trades
from .connectors.kpler_arrivals import SPLIT_NAMES, ArrivalFile, ArrivalFileError
from .connectors.kpler_trades import TradeList
from .models import ImportBatch, KplerArrival, KplerArrivalSnapshot

SOURCE = "kpler_xls"
PAST_DAYS = cargo.PAST_DAYS   # 已到港看下載日之前這麼多天（30）
WEEKS = 4                     # 下載日起按周看幾周；再遠的另列
CHART_WEEKS_BACK = 104        # 按周的圖往回最多畫幾周（兩年；最新的表只帶三個月，更早的取自更早的下載，見 _chart_bars）
CHART_MONTHS_BACK = 24        # 按月的圖往回最多畫幾個月（最新的表排不到的月份取自更早的下載，見 _chart_bars）。
#                               他 2026-12-23 補了一份兩年的表（2024-12-23 起），要求上限放到兩年
NEAR_DAYS = 14                # 和上一次下載比、預覽說明用的近端窗口：頭兩周
FIRM_SHARE = 0.8              # 一周裡已到加已裝船的佔到這麼多，才算「基本定了」
SPLIT_ORDER = ("trade_status", "crude_quality", "grade", "origin_country", "destination_installation",
               "destination_port")
# 船貨狀態表的列 → 三類。不認得的列歸「未裝」（寧可少算，不把沒裝船的當成定了的）。
# 調整量（Unidentified discharges (adjustment)）不是狀態：是 Kpler 認不出哪條船卸的、自己補上去的卸貨量，
# 已經卸了，算已到
# （原來沒列在這裡，被當成不認得的狀態歸了「未裝」，頁面上還提示一句；2026-12-30 他看到後定的）
STATUS = {"delivered": "delivered", "in transit": "loaded", "loading": "planned", "scheduled": "planned",
          cargo.ADJUSTMENT.lower(): "delivered"}
# 卸貨碼頭 → 省，和頁面上顯示的中文名。英文名是 Kpler 的原名，也是庫裡、接口裡、頁面邏輯裡用的鍵，一律不改；
# 中文名只在顯示時換上（summary 的 labels），所以改中文名不影響任何數據。空字串 = 還沒有確定的中文名，照原樣顯示英文。
# 省是 Claude 按碼頭名分的（2026-12-15 那份表裡的 41 個）；拿不準的不寫，歸「未分省」。
# 中文名（2026-12-22）：港口、煉廠用通行的叫法；Kpler 的名字裡是公司名的照公司名寫（實華、興中、海業、國投、泰地）。
# 加新碼頭：在它所在的省下面加一行「"Kpler 的英文名": "中文名"」。
PROVINCES = {
    "山東": {
        "Rizhao": "日照",
        "Qingdao Huangdao": "青島黃島",
        "Dongjiakou Oil Terminal": "董家口油碼頭",
        "Dongjiakou": "董家口",      # 以下兩個只在兩年的表裡出現過（2026-12-23）
        "Wanhua Yantai": "萬華煙台",
        "Yantai": "煙台",
        "Dongying": "東營",
        "Shandong Yulong": "山東裕龍",
        "Longkou Chemicals": "龍口化工碼頭",
        "Qingdao Haiye Oil Terminal": "青島海業油碼頭",
        "Laizhou": "萊州",
    },
    "浙江": {
        "Zhejiang Zhoushan Refinery and Petrochemical": "浙江石化（舟山）",
        "Ningbo Shihua Crude Oil Terminal": "寧波實華原油碼頭",
        "Beilun Suansha": "北侖算山",
        "Sinochem Xingzhong Aoshan Oil Terminal": "中化興中岙山油碼頭",
        "Cezixiang": "冊子島",
        "Waidiao": "外釣島",
        "Wanzijiao": "萬字礁",      # 在舟山（他在 Kpler 裡看的）；中文名是他 2026-12-22 告訴的
        # 以下四個只在兩年的表裡出現過，2026-12-23 查的，都在舟山：黃澤山在岱山縣衢山鎮（浙江省交通廳的報道）；
        # 大鼎是上期能源的原油交割庫（Argus）；金潤是舟山市金潤石油轉運有限公司；白蓮山按島名（東白蓮島在六橫港區），
        # Kpler 名字裡的 Huatai Eastern 沒查到是哪家公司，中文名只寫島名
        "Huangze": "黃澤山",
        "Dading Oil Storage Terminal": "大鼎油儲",
        "Jinrun Terminal": "金潤石油轉運",
        "Huatai Eastern Bailianshan Oil Terminal": "白蓮山油碼頭",
    },
    "廣東": {
        "Petrochina Jieyang Terminal": "中石油揭陽碼頭",
        "Zhanjiang Terminal": "湛江港",
        "Sinopec Maoming Oil Terminal": "中石化茂名油碼頭",
        "Sinopec Zhanjiang Zhongke Refinery": "中科煉化（湛江）",
        "Huizhou GPC Terminal": "惠州 GPC 碼頭",      # GPC 沒查到全稱，照字面留着
        "Huaying Storage": "華瀛石化（惠州）",      # 惠州大亞灣華瀛石化的油庫和 30 萬噸碼頭（2026-12-23 查的）
        "Huizhou Refinery": "惠州煉廠",
    },
    "遼寧": {
        "Dalian": "大連",
        "Xian Ren Dao": "仙人島",
        "Jinzhou Port": "錦州港",
        "Dalian Changxing Oil Terminal": "大連長興島油碼頭",
        "Hengli Refinery": "恒力石化（大連）",      # 大連長興島，兩年的表裡佔 0.8%
        "HAPCO Refinery": "華錦阿美（盤錦）",      # Huajin Aramco，2026-12-18 查證（Aramco 公告、首船到港的報道）
    },
    "江蘇": {
        "Shenghong Refinery and Petrochemical": "盛虹煉化",
        "Sinochem Lianyungang": "中化連雲港",
        "Xinhaiwan Terminal": "新海灣碼頭",      # 在連雲港（他在 Kpler 裡看的）
    },
    "福建": {
        "Quanzhou Refinery": "泉州煉廠",
        "FREP Plant": "福建聯合石化",
        "Gulei": "古雷",
    },
    "海南": {
        "SDIC Yangpu Terminal": "國投洋浦碼頭",
        "Sinopec Hainan": "海南煉化",
    },
    "天津": {
        "Sinopec Tianjin": "天津石化",
    },
    "河北": {
        "Caofeidian": "曹妃甸",
    },
    "廣西": {
        "CNPC Qinzhou Refinery": "中石油欽州煉廠",
    },
}
PROVINCE_OF = {name: province for province, names in PROVINCES.items() for name in names}
UNKNOWN_PLACE, NO_PROVINCE = "碼頭不明", "未分省"
# 逐筆清單裡的目的港（Kpler 的 Zone Destination）→ 省。只給「逐筆船貨」頁用：一筆貨的卸貨碼頭還沒定、
# 但港口已經定了的時候，按港口歸省（到港表按卸貨碼頭的那種拆分不受影響，沒定碼頭的照舊是 Unknown）。
# 都是港口、海灣的地名，按地理位置歸；2026-12-24 拿三個季度的清單對過：這些港口下面有碼頭的行，碼頭全在同一個省。
# 不在這裡的歸「未分省」：Lanqiao（Kpler 這個區跨山東日照嵐山和江蘇連雲港，清單裡兩個省的碼頭都有）、
# China（港口也沒定）、Hong Kong Light.（海上過駁區）。
PORT_PROVINCES = {port: province for province, ports in {
    "山東": ("Dongjiakou", "Dongying", "Laizhou", "Longkou", "Qingdao", "Rizhao Area", "Rizhao Port", "Shandong",
           "Yantai", "Yantai Area"),
    "遼寧": ("Bayuquan", "Changxing", "Dalian", "Huludao", "Panjin"),
    "河北": ("Caofeidian",), "天津": ("Tianjin",), "江蘇": ("Lianyungang",),
    "浙江": ("Ningbo", "Ningbo Area", "Zhoushan", "Zhoushan Islands"),
    "福建": ("Dongshan Bay", "Quanzhou"), "廣東": ("Huizhou", "Jieyang", "Maoming", "Zhanjiang"),
    "廣西": ("Qinzhou",), "海南": ("Yangpu",),
}.items() for port in ports}
# 「逐筆船貨」頁上目的港、來源國顯示的中文名（2026-12-29 他要的）。和碼頭的中文名一樣只管顯示：
# 庫裡存的、篩選用的、導入時對的都還是 Kpler 的原名，這裡沒有的名字頁面照原樣顯示英文。
# 港口：他到那時為止的清單裡出現過的 33 個，加上歸省表裡的。China 是港口還沒定（清單裡只寫了國名），
# Hong Kong Light. 是香港外海的過駁區，Lanqiao 是 Kpler 劃的一個區（跨日照嵐山和連雲港）。
PORT_NAMES = {
    "Bayuquan": "鮁魚圈", "Caofeidian": "曹妃甸", "Changxing": "長興島", "China": "港口未定", "Dalian": "大連",
    "Dongjiakou": "董家口", "Dongshan Bay": "東山灣", "Dongying": "東營", "Hong Kong Light.": "香港過駁區",
    "Huizhou": "惠州", "Huludao": "葫蘆島", "Jieyang": "揭陽", "Laizhou": "萊州", "Lanqiao": "嵐橋",
    "Lianyungang": "連雲港", "Longkou": "龍口", "Maoming": "茂名", "Ningbo": "寧波", "Ningbo Area": "寧波地區",
    "Panjin": "盤錦", "Qingdao": "青島", "Qinzhou": "欽州", "Quanzhou": "泉州", "Rizhao Area": "日照地區",
    "Rizhao Port": "日照港", "Shandong": "山東", "Tianjin": "天津", "Yangpu": "洋浦", "Yantai": "煙台",
    "Yantai Area": "煙台地區", "Zhanjiang": "湛江", "Zhoushan": "舟山", "Zhoushan Islands": "舟山群島",
}
# 來源國：兩年的按來源國到港表和清單裡出現過的，再加幾個常見的產油國、中轉地。
# 叫法跟平台別處一致（沙特、阿聯酋、剛果（布））
COUNTRY_NAMES = {
    "Algeria": "阿爾及利亞", "Angola": "安哥拉", "Argentina": "阿根廷", "Australia": "澳大利亞",
    "Azerbaijan": "阿塞拜疆", "Bahrain": "巴林", "Benin": "貝寧", "Brazil": "巴西", "Brunei": "文萊",
    "Cameroon": "喀麥隆", "Canada": "加拿大", "Chad": "乍得", "China": "中國", "Colombia": "哥倫比亞",
    "Curacao": "庫拉索", "Democratic Republic of the Congo": "剛果（金）", "Ecuador": "厄瓜多爾", "Egypt": "埃及",
    "Equatorial Guinea": "赤道幾內亞", "Gabon": "加蓬", "Georgia": "格魯吉亞", "Ghana": "加納", "Guyana": "圭亞那",
    "India": "印度", "Indonesia": "印度尼西亞", "Iran": "伊朗", "Iraq": "伊拉克", "Japan": "日本",
    "Kazakhstan": "哈薩克斯坦", "Kuwait": "科威特", "Libya": "利比亞", "Malaysia": "馬來西亞", "Mexico": "墨西哥",
    "Netherlands": "荷蘭", "New Zealand": "新西蘭", "Niger": "尼日爾", "Nigeria": "尼日利亞", "Norway": "挪威",
    "Oman": "阿曼", "Panama": "巴拿馬", "Papua New Guinea": "巴布亞新幾內亞", "Peru": "秘魯", "Portugal": "葡萄牙",
    "Qatar": "卡塔爾", "Republic of the Congo": "剛果（布）", "Russian Federation": "俄羅斯", "Saudi Arabia": "沙特",
    "Saudi-Kuwaiti Neutral Zone": "沙特—科威特中立區", "Senegal": "塞內加爾", "Singapore": "新加坡",
    "Singapore Republic": "新加坡", "South Korea": "韓國", "South Sudan": "南蘇丹", "Sudan": "蘇丹",
    "Suriname": "蘇里南", "Syria": "敘利亞", "Thailand": "泰國", "Trinidad and Tobago": "特立尼達和多巴哥",
    "Tunisia": "突尼斯", "Turkey": "土耳其", "United Arab Emirates": "阿聯酋", "United Kingdom": "英國",
    "United States": "美國", "Unknown": "來源不明", "Venezuela": "委內瑞拉", "Vietnam": "越南", "Yemen": "也門",
}
# 還分不了省、但知道中文名的：Taidi 是泰地石化（它在溫州、嘉興、連雲港、廈門、黃驊都有碼頭，
# Kpler 上只寫「多用途進口碼頭」，沒寫在哪）
TERMINAL_NAMES = {
    **{name: zh for names in PROVINCES.values() for name, zh in names.items() if zh},
    "Taidi Oil Terminal": "泰地油碼頭",
    "Unidentified discharges (adjustment)": "認不出的卸貨（Kpler 的調整項）",
}


# 油種表裡的泛稱：Kpler 沒對應到具體品種時用的歸類，不是一種油。鍵是 Kpler 的原名（不改），值是頁面上跟在後面的說明。
# 不在這裡的都當具體品種（Kuwait 是科威特出口原油，是具體品種）。
GENERIC_GRADES = {
    "ME": "中東原油（品種未確認）",
    "Arab": "沙特原油（等級未確認）",
    "Basrah": "伊拉克巴士拉原油（等級未確認）",
    "Iran": "伊朗原油（品種未確認）",
    "Syrian": "敘利亞原油（品種未確認）",
    "WAF": "西非原油（品種未確認）",
    "Angola Crude": "安哥拉原油（品種未確認）",
    "Congo Crude": "剛果原油（品種未確認）",
    "Brazil Crude": "巴西原油（品種未確認）",
    "Ecuador Crude": "厄瓜多爾原油（品種未確認）",
    "Western Russia Crude": "俄羅斯西部原油（品種未確認）",
    "Condensate": "凝析油（品種未確認）",
    # 以下只在兩年的表裡出現過（2026-12-23）。EOPL 是馬來西亞柔佛外海的船對船過駁區（East Outer Port Limits），
    # 不是油種：它各月的量和來源國表裡的 Unknown 基本相同（2025 年頭四個月一桶不差），兩年合計佔 4.8%
    "EOPL": "馬來西亞外海過駁原油（來源未確認）",
    "EOPL Heavy": "馬來西亞外海過駁重質原油（來源未確認）",
    "Venezuela Crude": "委內瑞拉原油（品種未確認）",
    "Kuwait Crude": "科威特原油（品種未確認）",
    "APAC": "亞太原油（品種未確認）",
    "S. Amer": "南美原油（品種未確認）",
    "Crude": "原油（品種未確認）",
    "Crude/Co": "原油或凝析油（品種未確認）",
}
GENERIC_PREFIX = "unspec-"   # 頁面上加在泛稱前面（unspec-ME），表和圖例都用
# 到港表的兩種單位（快照的 unit）：(頁面上合計用的叫法, 日均用的叫法)。數除以 10 就是萬桶 / 萬噸
UNIT_NAMES = {"kb": ("萬桶", "千桶"), "kt": ("萬噸", "千噸")}
BBL_PER_T_RANGE = (6.3, 8.3)          # 一整份到港表折合的桶/噸：出了這個範圍，千噸版和千桶版多半不是同樣的篩選條件
CELL_BBL_PER_T = (6.0, 9.5)           # 單獨一格（一天、一個油種）折合的桶/噸：API 5 的重油 6.07，API 80 的凝析油 9.4
TWIN_MATCH = 0.9                      # 千噸版要有這麼大比例的量和千桶版逐格對得上（兩次下載隔幾分鐘，個別船會變）


# Kpler 的油種名 → 它的桶/噸參數（config/parameters/crude_grades.yaml 裡 BBL_PER_T_ 後面那一段）。
# 兩年的到港表裡出現過的 174 個名字都在這裡（2026-12-23）；幾個名字指同一種油的用同一個參數
# （CPC Kazakhstan / CPC Russia）；泛稱（GENERIC_GRADES）用推算的 UNSPEC_ 參數。
# 以後新出現、這裡沒有的名字用通用的 BBL_PER_T_CRUDE（bbl_per_t_key）。
GRADE_BBL_PER_T = {
    "ESPO": "ESPO", "Arab M": "ARAB_MEDIUM", "Arab Lt.": "ARAB_LIGHT", "Bonny Lt.": "BONNY_LIGHT",
    "Midland": "WTI_MIDLAND", "Oman": "OMAN", "Tupi": "TUPI", "Djeno": "DJENO", "Johan Sverdrup": "JOHAN_SVERDRUP",
    "Merey": "MEREY", "Basrah Med.": "BASRAH_MEDIUM", "Basrah Hy.": "BASRAH_HEAVY", "Basrah Lt.": "BASRAH_LIGHT",
    "Qaiyarah": "QAIYARAH", "Arab Hy.": "ARAB_HEAVY", "Arab XLt.": "ARAB_EXTRA_LIGHT", "Khafji": "KHAFJI",
    "Kuwait": "KUWAIT", "Kuwait SLt.": "KUWAIT_SUPER_LIGHT", "Zakum": "UPPER_ZAKUM", "Murban": "MURBAN", "Das": "DAS",
    "Umm Lulu": "UMM_LULU", "Fateh": "DUBAI", "Shaheen": "AL_SHAHEEN", "Qatar Mar.": "QATAR_MARINE",
    "Qatar Land": "QATAR_LAND", "Rayyan": "AL_RAYYAN", "DSW": "DSW", "Khuff Co.": "KHUFF_CONDENSATE",
    "Soroosh": "SOROOSH", "Sirri": "SIRRI", "Lavan": "LAVAN", "South Pars Co.": "SOUTH_PARS_CONDENSATE",
    "Iran Co.": "SOUTH_PARS_CONDENSATE", "Rmeilan": "RMEILAN", "Ras Gharib": "RAS_GHARIB", "Zeit Bay": "ZEIT_BAY",
    "Urals": "URALS", "Sokol": "SOKOL", "Sak Bl.": "SAKHALIN_BLEND", "ARCO": "ARCO", "Varandey": "VARANDEY",
    "Novy Port": "NOVY_PORT", "SBL": "SIBERIAN_LIGHT", "SGC": "SGC", "Kaliningrad": "KALININGRAD",
    "CPC Kazakhstan": "CPC", "CPC Russia": "CPC", "Mars": "MARS", "WTI": "WTI", "US Light Sweet": "WTI_MIDLAND",
    "ANS": "ANS", "Maya": "MAYA", "Zapoteco": "ZAPOTECO", "Pacific Dilbit": "PACIFIC_DILBIT", "TMX": "TMX",
    "Pacific Cold Lake": "COLD_LAKE", "Access western blend": "ACCESS_WESTERN_BLEND", "Synthetic": "SYNTHETIC",
    "Buzios": "BUZIOS", "Mero": "MERO", "Atapu": "ATAPU", "Sururu": "SURURU", "Sepia": "SEPIA",
    "Sapinhoa": "SAPINHOA", "Lapa": "LAPA", "Iracema": "IRACEMA", "Albacora Leste": "ALBACORA_LESTE",
    "Bacalhau": "BACALHAU", "Frade": "FRADE", "Marlim": "MARLIM", "Tartaruga": "TARTARUGA_VERDE",
    "Roncador": "RONCADOR", "Peregrino": "PEREGRINO", "Bauna": "BAUNA", "Itapu": "ITAPU", "Pargo": "PARGO",
    "Castilla": "CASTILLA", "Apiay": "APIAY", "Napo": "NAPO", "Oriente": "ORIENTE", "Boscan": "BOSCAN",
    "Bachaquero": "BACHAQUERO", "Medanito": "MEDANITO", "Escalante": "ESCALANTE", "Liza": "LIZA",
    "Payara Gold": "PAYARA_GOLD", "Unity Gold": "UNITY_GOLD", "Golden Arrowhead": "GOLDEN_ARROWHEAD",
    "Dalia": "DALIA", "Hungo": "HUNGO", "Sangos": "SANGOS", "Pazflor": "PAZFLOR", "Kissanje": "KISSANJE",
    "Plutonio": "PLUTONIO", "Gindungo": "GINDUNGO", "Mostarda": "MOSTARDA", "Mondo": "MONDO", "Nemba": "NEMBA",
    "Olombendo": "OLOMBENDO", "Saxi": "SAXI", "Girassol": "GIRASSOL", "Clov": "CLOV", "Cabinda": "CABINDA",
    "Saturno": "SATURNO", "Agogo": "AGOGO", "Nkossa": "NKOSSA", "Mandji": "MANDJI", "Rabi Lt.": "RABI_LIGHT",
    "Rabi Lt/Mandji Crude": "RABI_MANDJI", "Dussafu": "DUSSAFU", "Doba Blend": "DOBA", "Lokele": "LOKELE",
    "Kole": "KOLE", "Ceiba": "CEIBA", "Zafiro": "ZAFIRO", "Coco": "COCO", "Meleck": "MELECK", "Bravo": "BRAVO",
    "Mares": "MARES", "Qua Iboe": "QUA_IBOE", "Akpo": "AKPO", "Usan": "USAN", "Agbami": "AGBAMI", "Egina": "EGINA",
    "Jubilee": "JUBILEE", "TEN Blend": "TEN_BLEND", "Sangomar": "SANGOMAR", "Dar": "DAR_BLEND", "Nile": "NILE_BLEND",
    "Sarir/Mesla": "SARIR_MESLA", "Es Sider": "ES_SIDER", "Amna": "AMNA", "Attifel": "ABU_ATTIFEL",
    "Sirtica": "SIRTICA", "Algeria Co.": "ALGERIAN_CONDENSATE", "NW Shelf Co.": "NWS_CONDENSATE",
    "Wheatstone Co.": "WHEATSTONE_CONDENSATE", "Cossack": "COSSACK", "Gippsland": "GIPPSLAND", "Kutubu Bl.": "KUTUBU",
    "Seria Lt.": "SERIA_LIGHT", "Kimanis": "KIMANIS", "Bunga Kekwa": "BUNGA_KEKWA", "Belida": "BELIDA",
    "Minas": "MINAS", "Seram": "SERAM", "Senoro Co.": "SENORO_CONDENSATE", "Rong Doi Co.": "RONG_DOI_CONDENSATE",
    "Pohokura Co.": "POHOKURA_CONDENSATE", "Forties": "FORTIES", "Mariner Blend": "MARINER_BLEND", "Gudrun": "GUDRUN",
    "Asgaard": "ASGARD", "ME": "UNSPEC_ME", "Arab": "UNSPEC_ARAB", "Basrah": "UNSPEC_BASRAH", "Iran": "UNSPEC_IRAN",
    "Syrian": "UNSPEC_SYRIAN", "WAF": "UNSPEC_WAF", "Angola Crude": "UNSPEC_ANGOLA", "Congo Crude": "UNSPEC_CONGO",
    "Brazil Crude": "UNSPEC_BRAZIL", "Ecuador Crude": "UNSPEC_ECUADOR",
    "Western Russia Crude": "UNSPEC_WESTERN_RUSSIA", "Condensate": "UNSPEC_CONDENSATE", "EOPL": "UNSPEC_EOPL",
    "EOPL Heavy": "UNSPEC_EOPL_HEAVY", "Venezuela Crude": "UNSPEC_VENEZUELA", "Kuwait Crude": "UNSPEC_KUWAIT",
    "APAC": "UNSPEC_APAC", "S. Amer": "UNSPEC_S_AMER", "Crude": "UNSPEC_CRUDE", "Crude/Co": "UNSPEC_CRUDE",
    "Unidentified discharges (adjustment)": "UNSPEC_CRUDE",
}


def bbl_per_t_key(grade: str) -> str:
    """這個油種（Kpler 的名字）折噸用哪個參數。沒有單獨係數的用通用的。"""
    return f"BBL_PER_T_{GRADE_BBL_PER_T[grade]}" if grade in GRADE_BBL_PER_T else "BBL_PER_T_CRUDE"


def terminal_name(key: str) -> str | None:
    """卸貨碼頭在頁面上顯示的中文名；沒有的回傳 None（照原樣顯示 Kpler 的英文名）。"""
    return UNKNOWN_PLACE if key.strip().lower() == "unknown" else TERMINAL_NAMES.get(key)
STOCK_SERIES = {              # 頁面並排放的周度序列（千桶）
    "china_onshore": "KPLER_ONSHORE_CHINA", "china_capacity": "KPLER_CAPACITY_CHINA",
    "iran_afloat": "KPLER_COW_IRAN", "iran_onshore": "KPLER_ONSHORE_IRAN",
}
# 「山東供需」那一塊並排放的周度序列（鋼聯）：地煉加工量、地煉開工率、主營開工率、港口原油庫存、地煉原油庫容率
SHANDONG_SERIES = ("CN_SD_TEAPOT_RUNS", "CN_SD_TEAPOT_UTIL", "CN_SD_MAJOR_UTIL", "CN_PORT_CRUDE_SD",
                   "CN_SD_TEAPOT_TANK")
SHANDONG_WEEKS = (-14, -7, 0, 7)      # 山東到港按七天一段看：下載日前兩段、後兩段（各段從下載日算起第幾天開始）


def _split_name(split: str) -> str:
    return SPLIT_NAMES.get(split, split.replace("_", " "))


def _twin_check(session: Session, parsed: ArrivalFile, twin: KplerArrivalSnapshot) -> tuple[float, float] | None:
    """千噸版和同一天的千桶版逐格對：兩份都有的日子裡（下載日之前），千噸版的每一格去找千桶版同一天、同一列的數。
    回傳 (對得上的量佔千噸版的比例, 整體折合多少桶/噸)；兩份沒有重疊的日子或千噸版那段沒有量時回傳 None。
    對得上 = 千桶 ÷ 千噸在 CELL_BBL_PER_T 之間（任何原油、凝析油都在這個範圍裡）。
    只比合計不夠：一份留着 From 篩選的千桶表，量剛好是全量的七分之一時合計也「像」7 桶/噸，逐格看則是 1 或者對不上。"""
    start = max(parsed.first_date, twin.first_date)
    barrels = {(d, k): v for d, k, v in session.execute(select(
        KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(
        KplerArrival.snapshot_id == twin.id, KplerArrival.arrival_date >= start,
        KplerArrival.arrival_date < parsed.as_of))}
    tonnes = [(d, k, v) for d, k, v in parsed.points if start <= d < parsed.as_of]
    total = sum(v for _, _, v in tonnes)
    if total <= 0:
        return None
    matched = sum(v for d, k, v in tonnes
                  if CELL_BBL_PER_T[0] <= barrels.get((d, k), 0.0) / v <= CELL_BBL_PER_T[1])
    return matched / total, sum(barrels.values()) / total


def describe(session: Session, parsed: ArrivalFile) -> tuple[dict, list[str], list[str]]:
    """預覽用：這份表的概況、要提醒的事、入庫前要先核對的問題（hold：有的話頁面上要勾選確認，收件夾不自動收）。"""
    end = parsed.as_of + timedelta(days=NEAR_DAYS)
    past_days = (parsed.as_of - parsed.first_date).days
    arrived, transit, beyond = parsed.total(end=parsed.as_of), parsed.total(parsed.as_of, end), parsed.total(start=end)
    info = {"zone": parsed.zone, "split": parsed.split, "split_name": parsed.split_name,
            "as_of": parsed.as_of.isoformat(), "downloaded": parsed.downloaded,
            "first_date": parsed.first_date.isoformat(), "last_date": parsed.last_date.isoformat(),
            "keys": len(parsed.keys), "points": len(parsed.points), "past_days": past_days,
            "arrived_kb": arrived, "transit_kb": transit, "beyond_kb": beyond}
    info["unit"] = parsed.unit
    big, small = UNIT_NAMES[parsed.unit]
    kind = "（千噸版：按量級認出來的，文件裡沒有寫單位）" if parsed.unit == "kt" else ""
    notes = [f"Kpler 到港表{kind}：卸貨地 {parsed.zone}，按{parsed.split_name}拆分（{len(parsed.keys)} 列），"
             f"{parsed.first_date} 至 {parsed.last_date}，下載時間 {parsed.downloaded}（下載那台電腦的當地時間）。"
             f"下載日之前 {past_days} 天已到港 {arrived / 10:,.0f} {big}"
             + (f"（日均 {arrived / past_days:,.0f} {small}/日）" if past_days else "")
             + f"；下載日起 {NEAR_DAYS} 天預排共 {transit / 10:,.0f} {big}（含未裝船），"
             f"更遠的 {beyond / 10:,.0f} {big}（多數還沒裝船，不全，僅供參考）。"
             "這種表另存一份快照，不進序列，在前台「赴華到港」頁看"
             + ("（頁面右上角切到「萬噸」）" if parsed.unit == "kt" else "")]
    hold = [parsed.doubt] if parsed.doubt else []
    same = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.zone == parsed.zone, KplerArrivalSnapshot.split == parsed.split,
        KplerArrivalSnapshot.as_of == parsed.as_of, KplerArrivalSnapshot.unit == parsed.unit,
        KplerArrivalSnapshot.derived_from.is_(None))).all()
    if same:
        notes.append(f"{parsed.as_of} 這一天已經導入過 {parsed.zone} 按{parsed.split_name}的表"
                     f"（批次 {', '.join(str(s.batch_id) for s in same)}）：再導入會另存一份，"
                     "頁面看下載時間最晚的那一份（時間一樣看後導入的）")
    if parsed.unit == "kt":
        # 量級在千噸版的範圍裡，也可能是一份留着篩選條件的千桶表（有千噸版之前這種表是直接拒收的）。
        # 所以要和同一天下載、同一種拆分的千桶版逐格對得上才直接收；對不上、或者沒有千桶版可對，都要人核對
        reset = "如果這份其實是千桶版，那是 From / Vessels 留着別的篩選條件：點 Reset all 重新設、重新下載"
        # 先找 Kpler 自己的千桶版；沒有才用由逐筆清單算出來的（千桶和 Kpler 的表一樣）。算出來的品質那一種不拿來對：
        # 它的分類是平台推的，可能有「未歸類」，和 Kpler 的品質表不是逐列對應的
        twin = session.scalars(select(KplerArrivalSnapshot).where(
            KplerArrivalSnapshot.zone == parsed.zone, KplerArrivalSnapshot.split == parsed.split,
            KplerArrivalSnapshot.as_of == parsed.as_of, KplerArrivalSnapshot.unit == "kb").order_by(
                KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.id.desc())).first()
        if twin is not None and twin.derived_from is not None and parsed.split == "crude_quality":
            twin = None
        checked = _twin_check(session, parsed, twin) if twin is not None else None
        if twin is None:
            hold.append(f"按量級認成了千噸版，但還沒有導入同一天、同一種拆分的千桶版，沒法核對。"
                        f"先導入千桶版，再導這一份。{reset}")
        elif checked is None:
            hold.append(f"按量級認成了千噸版，但同一天的千桶版（批次 {twin.batch_id}）和它沒有重疊的已到港日子，"
                        f"沒法核對。{reset}")
        else:
            share, ratio = checked
            info["bbl_per_t"] = ratio
            low, high = CELL_BBL_PER_T
            if share >= TWIN_MATCH and BBL_PER_T_RANGE[0] <= ratio <= BBL_PER_T_RANGE[1]:
                notes.append(f"和同一天的千桶版（批次 {twin.batch_id}）逐格核對過，已到港的部分折合 {ratio:.2f} 桶/噸")
            else:
                hold.append(f"按量級認成了千噸版，但和同一天的千桶版（批次 {twin.batch_id}）對不上：逐格折合在 "
                            f"{low:g}–{high:g} 桶/噸之間的只佔 {share:.0%}，整體折合 {ratio:.2f} 桶/噸。"
                            f"兩份表多半不是同樣的篩選條件。{reset}")
    return info, notes, hold


def store(session: Session, batch: ImportBatch, parsed: ArrivalFile) -> dict:
    """入庫：一份快照加它的每一格。回傳批次的統計（和一般導入的鍵一樣，導入記錄的表才畫得出來）。"""
    snapshot = KplerArrivalSnapshot(batch_id=batch.id, zone=parsed.zone, split=parsed.split, as_of=parsed.as_of,
                                    downloaded=parsed.downloaded, first_date=parsed.first_date,
                                    last_date=parsed.last_date, unit=parsed.unit)
    session.add(snapshot)
    session.flush()
    if parsed.points:
        session.execute(insert(KplerArrival), [
            {"snapshot_id": snapshot.id, "arrival_date": day, "key": key, "kb": value}
            for day, key, value in parsed.points])
    return {"inserted": len(parsed.points), "updated": 0, "unchanged": 0, "skipped": 0, "learned_aliases": 0,
            "unmapped_columns": 0, "manual_replaced": 0, "manual_kept": 0,
            "arrivals": {"snapshot_id": snapshot.id, "zone": parsed.zone, "split": parsed.split,
                         "as_of": parsed.as_of.isoformat(), "unit": parsed.unit}}


MARK = "__arrivals__"          # 預覽時記在批次的 mapping 裡：入庫、撤銷時據此走這裡，不走序列那一套
EXPECTED = "expected"          # 逐筆清單預覽時對上的是哪一份到港表、對得上沒有，也記在 mapping 裡：入庫時要還是那樣


def is_arrival_batch(batch: ImportBatch) -> bool:
    return bool((batch.mapping or {}).get(MARK))


def revert(session: Session, batch: ImportBatch, dry_run: bool) -> dict:
    """撤銷：這一批存的那份快照整份刪掉（快照之間互不覆蓋，不用恢復什麼）。回傳刪了多少格。
    逐筆清單的批次交給 cargo.revert（連同由它算出來的快照）。有逐筆清單是拿這份到港表對的時候不讓撤銷
    （拋 ArrivalFileError）：清單的下載時間是從它來的，要先撤銷那些清單。"""
    if cargo.trade_list(session, batch) is not None:
        return cargo.revert(session, batch, dry_run)
    found = session.execute(select(KplerArrivalSnapshot.id, KplerArrivalSnapshot.zone).where(
        KplerArrivalSnapshot.batch_id == batch.id)).all()
    ids = [snapshot_id for snapshot_id, _ in found]
    blocked = cargo.anchored(session, ids)
    if blocked:
        raise ArrivalFileError(f"批次 {batch.id} 這份到港表有逐筆清單是拿它核對的（批次 "
                               f"{'、'.join(map(str, blocked))}）：它們的下載時間取自這份表，先撤銷那些清單")
    cells = session.scalar(select(func.count()).select_from(KplerArrival).where(
        KplerArrival.snapshot_id.in_(ids))) if ids else 0
    if not dry_run and ids:
        session.execute(delete(KplerArrival).where(KplerArrival.snapshot_id.in_(ids)),
                        execution_options={"synchronize_session": False})
        session.execute(delete(KplerArrivalSnapshot).where(KplerArrivalSnapshot.id.in_(ids)),
                        execution_options={"synchronize_session": False})
        for zone in {zone for _, zone in found}:        # 按油種、按品質的表沒了：品質分類要重推，算出來的跟着重算
            cargo.rebuild(session, zone)
    return {"arrival_snapshots": len(ids), "arrival_cells": int(cells or 0)}


def count(session: Session) -> int:
    """到港快照（含由逐筆清單算出來的）和逐筆清單一共幾份（清除數據源之前先告訴用戶要刪多少）。"""
    return int((session.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) or 0) + cargo.count(session))


def purge(session: Session) -> int:
    """刪掉全部到港快照和逐筆清單（crudelab purge-source kpler_xls 用）。回傳刪了幾份。"""
    n = session.scalar(select(func.count()).select_from(KplerArrivalSnapshot)) or 0
    n += cargo.purge(session)
    session.execute(delete(KplerArrival), execution_options={"synchronize_session": False})
    session.execute(delete(KplerArrivalSnapshot), execution_options={"synchronize_session": False})
    return int(n)


# ------------------------------ 給頁面的匯總 ------------------------------

# 哪一份算「最新」：先看下載日，再看下載時間（同一天下了兩次的），同一次下載裡 Kpler 自己的表排在
# 由逐筆清單算出來的前面（千桶兩者一樣；千噸的調整量算出來的是近似值），最後才看哪個後導入。
# 文件原表之間同一天、同一分鐘的（同一個文件導了兩次）看最後導入的。
NEWEST_FIRST = (KplerArrivalSnapshot.as_of.desc(), KplerArrivalSnapshot.downloaded.desc(),
                KplerArrivalSnapshot.derived_from.is_not(None), KplerArrivalSnapshot.id.desc())


def _same_download(base: KplerArrivalSnapshot, snapshot: KplerArrivalSnapshot) -> bool:
    """snapshot 和 base（總覽用的那份表）是不是同一次下載。
    由逐筆清單算出來的快照，下載時間就是它核對用的那份按船貨狀態千桶表的：總覽用的正是那份表（或者也是由它算出來的）
    才算同一次，看下載日加下載時間（不看編號：同一份表導了兩次的也算同一次）。
    其餘的只能按下載日認：一次下載的幾張文件原表各差一兩分鐘；總覽用的是 Kpler 自己的千噸版狀態表時也一樣。"""
    anchored = base.split == "trade_status" and (base.derived_from is not None or base.unit == "kb")
    if snapshot.derived_from is not None and anchored:
        return (base.as_of, base.downloaded) == (snapshot.as_of, snapshot.downloaded)
    return base.as_of == snapshot.as_of


def _latest(session: Session, zone: str, split: str, before: date | None = None,
            unit: str = "kb") -> KplerArrivalSnapshot | None:
    """某個卸貨地、某種拆分、某種單位最新的一份快照。千桶和千噸各看各的，不混。"""
    query = select(KplerArrivalSnapshot).where(KplerArrivalSnapshot.zone == zone, KplerArrivalSnapshot.split == split,
                                               KplerArrivalSnapshot.unit == unit)
    if before is not None:
        query = query.where(KplerArrivalSnapshot.as_of < before)
    return session.scalars(query.order_by(*NEWEST_FIRST)).first()


def _cells(session: Session, snapshot_id: int) -> list[tuple[date, str, float]]:
    return [(d, k, v) for d, k, v in session.execute(select(
        KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(KplerArrival.snapshot_id == snapshot_id))]


def zones(session: Session) -> list[dict]:
    """有數據的卸貨地：各有哪幾種單位的快照（units，千桶在前）、每種單位下有哪些拆分（splits_by_unit）、
    最新下載日。China 排最前。"""
    found: dict[str, dict] = {}
    for zone, unit, split, as_of in session.execute(select(
            KplerArrivalSnapshot.zone, KplerArrivalSnapshot.unit, KplerArrivalSnapshot.split,
            func.max(KplerArrivalSnapshot.as_of)).group_by(
            KplerArrivalSnapshot.zone, KplerArrivalSnapshot.unit, KplerArrivalSnapshot.split)):
        entry = found.setdefault(zone, {"zone": zone, "splits_by_unit": {}, "as_of": as_of})
        entry["splits_by_unit"].setdefault(unit, []).append(split)
        entry["as_of"] = max(entry["as_of"], as_of)
    out = sorted(found.values(), key=lambda z: (z["zone"].lower() != "china", z["zone"].lower()))
    for z in out:
        z["units"] = [u for u in UNIT_NAMES if u in z["splits_by_unit"]]
        for splits in z["splits_by_unit"].values():
            splits.sort(key=lambda s: (SPLIT_ORDER.index(s) if s in SPLIT_ORDER else len(SPLIT_ORDER), s))
        z["as_of"] = z["as_of"].isoformat()
    return out


def _bucket(day: date, as_of: date, past_from: date) -> str | int | None:
    """這一天歸哪一格：arrived（下載日之前 PAST_DAYS 天）、0…WEEKS-1（下載日起第幾周）、beyond；更早的不算。"""
    if day < past_from:
        return None
    if day < as_of:
        return "arrived"
    week = (day - as_of).days // 7
    return week if week < WEEKS else "beyond"


def _blank() -> dict:
    return {"arrived": 0.0, "weeks": [0.0] * WEEKS, "beyond": 0.0}


def _add(row: dict, bucket: str | int, kb: float) -> None:
    if isinstance(bucket, int):
        row["weeks"][bucket] += kb
    else:
        row[bucket] += kb


def _next_month(first: date) -> date:
    return date(first.year + first.month // 12, first.month % 12 + 1, 1)


def _chart_bars(session: Session, snapshot: KplerArrivalSnapshot, cells: list[tuple[date, str, float]],
                pending: dict | None = None) -> tuple[list[dict], list[dict]]:
    """畫圖用的兩種分法，各項分開（千桶）：(按周, 按月)。
    按周：每 7 天一段，從下載日往兩邊數（和表裡「第 1 周、第 2 周」同一個分法），往回最多 CHART_WEEKS_BACK 段。
    按月：自然月，從下載日所在的月往回最多 CHART_MONTHS_BACK 個月。兩種分法的數對不上。
    只給表裡排滿的段，湊不滿的頭尾不畫（不然那根柱會矮一截）。
    每一段：kb 是整段的量；下載日落在段裡時 ahead_kb 是其中下載日起還沒到的；整段都沒到的 ahead 為真。
    最新的表排不到的更早的段取自更早的下載：最後一份排滿該段、而且下載時那一段已經過完的快照
    （as_of 是它的下載日，那以後 Kpler 的修訂不計入），一直往回接到接不上（中間缺一段就停，不留空檔）或到上限為止。
    下載時還沒過完的段不借：那裡面是當時的預排量，幾個月後還當歷史畫出來就錯了（第五輪審計）。
    所以「還沒到」的只會出現在最新這份表的右端。
    pending（cargo.pending）：最新這份表裡還沒到的貨按狀態分的三類。給了的話，最新這份表的每一段另帶
    transit_kb（已裝船在途）、loading_kb（正在裝）、scheduled_kb（排期未裝），圖上可以一類一類去掉；
    借來的更早的段都已到港，不帶。"""
    as_of, one = snapshot.as_of, timedelta(days=1)

    def week_span(k: int) -> tuple[date, date]:
        return as_of + timedelta(days=7 * k), as_of + timedelta(days=7 * k + 6)

    def month_span(first: date) -> tuple[date, date]:
        return first, _next_month(first) - one

    def blank(span: tuple[date, date], source: KplerArrivalSnapshot) -> dict:
        return {"from": span[0].isoformat(), "to": span[1].isoformat(), "days": (span[1] - span[0]).days + 1,
                "ahead": span[0] >= source.as_of, "kb": {}, "ahead_kb": {},
                "as_of": None if source.id == snapshot.id else source.as_of.isoformat()}

    def covers(source: KplerArrivalSnapshot, span: tuple[date, date]) -> bool:
        return source.first_date <= span[0] and source.last_date >= span[1]

    def settled(source: KplerArrivalSnapshot, span: tuple[date, date]) -> bool:
        return covers(source, span) and source.as_of > span[1]

    def fill(rows: list[tuple[date, str, float]], source: KplerArrivalSnapshot, weeks: dict, months: dict) -> None:
        for day, key, kb in rows:
            for slot in (weeks.get((day - as_of).days // 7), months.get(day.replace(day=1))):
                if slot is None:
                    continue
                slot["kb"][key] = slot["kb"].get(key, 0.0) + kb
                if day >= source.as_of and not slot["ahead"]:           # 整段都沒到的不用再分
                    slot["ahead_kb"][key] = slot["ahead_kb"].get(key, 0.0) + kb

    # 最新這份表排滿的段
    first_week = -((as_of - snapshot.first_date).days // 7)
    weeks = {k: blank(week_span(k), snapshot)
             for k in range(max(first_week, -CHART_WEEKS_BACK), ((snapshot.last_date - as_of).days + 1) // 7)}
    first_day = snapshot.first_date
    first_month = first_day if first_day.day == 1 else _next_month(first_day.replace(day=1))
    months: dict[date, dict] = {}
    month = first_month
    while covers(snapshot, month_span(month)):
        months[month] = blank(month_span(month), snapshot)
        month = _next_month(month)
    fill(cells, snapshot, weeks, months)
    if pending is not None:
        for bar in (*weeks.values(), *months.values()):
            bar.update({f"{name}_kb": {} for name in pending})
        for name, part in pending.items():
            for (day, key), value in part.items():
                for found in (weeks.get((day - as_of).days // 7), months.get(day.replace(day=1))):
                    if found is not None:
                        found[f"{name}_kb"][key] = found[f"{name}_kb"].get(key, 0.0) + value

    # 更早的段：一段一段往回找，各取最後一份排滿它的下載
    oldest_month = as_of.replace(day=1)
    for _ in range(CHART_MONTHS_BACK):
        oldest_month = (oldest_month - one).replace(day=1)
    earlier = session.scalars(select(KplerArrivalSnapshot).where(
        KplerArrivalSnapshot.zone == snapshot.zone, KplerArrivalSnapshot.split == snapshot.split,
        KplerArrivalSnapshot.unit == snapshot.unit,                       # 千噸的圖只接千噸的舊表，不和千桶的混
        KplerArrivalSnapshot.as_of <= snapshot.as_of, KplerArrivalSnapshot.id != snapshot.id,
        KplerArrivalSnapshot.first_date < max(first_month, week_span(first_week)[0])).order_by(
            *NEWEST_FIRST)).all()
    borrowed: dict[int, tuple[KplerArrivalSnapshot, dict, dict]] = {}       # 快照 id → (快照, 它給的周, 它給的月)
    k = first_week - 1
    while earlier and k >= -CHART_WEEKS_BACK:
        source = next((s for s in earlier if settled(s, week_span(k))), None)
        if source is None:
            break
        borrowed.setdefault(source.id, (source, {}, {}))[1][k] = blank(week_span(k), source)
        k -= 1
    month = (first_month - one).replace(day=1)
    while earlier and month >= oldest_month:
        source = next((s for s in earlier if settled(s, month_span(month))), None)
        if source is None:
            break
        borrowed.setdefault(source.id, (source, {}, {}))[2][month] = blank(month_span(month), source)
        month = (month - one).replace(day=1)
    for source, its_weeks, its_months in borrowed.values():               # 一份快照只查一次，周和月一起填
        spans = [week_span(k) for k in its_weeks] + [month_span(m) for m in its_months]
        rows = session.execute(select(KplerArrival.arrival_date, KplerArrival.key, KplerArrival.kb).where(
            KplerArrival.snapshot_id == source.id, KplerArrival.arrival_date >= min(a for a, _ in spans),
            KplerArrival.arrival_date <= max(b for _, b in spans)))
        fill([(d, key, v) for d, key, v in rows], source, its_weeks, its_months)
        weeks.update(its_weeks)
        months.update(its_months)
    return [weeks[k] for k in sorted(weeks)], [months[m] for m in sorted(months) if m >= oldest_month]


def _split_summary(session: Session, snapshot: KplerArrivalSnapshot, pending: dict | None = None) -> dict:
    as_of = snapshot.as_of
    past_from = max(snapshot.first_date, as_of - timedelta(days=PAST_DAYS))
    near_end = as_of + timedelta(days=NEAR_DAYS)
    cells = _cells(session, snapshot.id)
    if pending is not None and snapshot.derived_from is None:
        # Kpler 自己的拆分表：清單裡還沒到的貨要都能落到表裡有的列上才分。品質那一種最容易對不上：
        # 油種的品質分類還沒學到（沒導過成對的按油種、按品質的表）時，清單這邊全記在「未歸類」，表裡沒有這一列，
        # 減不到任何一項上，圖上的開關就成了擺設（第九輪審計）
        columns = {key for _, key, _ in cells}
        if any(key not in columns for part in pending.values() for _, key in part):
            pending = None
    rows: dict[str, dict] = {}
    for day, key, kb in cells:
        bucket = _bucket(day, as_of, past_from)
        if bucket is not None:
            _add(rows.setdefault(key, _blank()), bucket, kb)
    total = _blank()
    for r in rows.values():
        total["arrived"] += r["arrived"]
        total["beyond"] += r["beyond"]
        total["weeks"] = [a + b for a, b in zip(total["weeks"], r["weeks"], strict=True)]
    past_days = (as_of - past_from).days

    # 和上一個下載日的那份比：同一段到港日（下載日起頭兩周裡、兩份表都排到的日子），上次看是多少、現在是多少
    previous = _latest(session, snapshot.zone, snapshot.split, before=as_of, unit=snapshot.unit)
    compare = None
    changes: dict[str, float] = {}
    if previous is not None:
        # 兩份表都排到的日子才能比：哪一份排得短就到哪天為止。只看上一份的話，這次的表排得短時
        # 會拿這次的幾天去減上次的兩周，算出一個假的大跌
        window_end = near_end - timedelta(days=1)
        last = min(snapshot.last_date, previous.last_date, window_end)
        if last >= as_of:
            before: dict[str, float] = {}
            revised_before = 0.0                       # 上次下載日之前 7 天：當時算已到港的數，現在改成了多少
            revised_from = previous.as_of - timedelta(days=7)
            for day, key, kb in _cells(session, previous.id):
                if as_of <= day <= last:
                    before[key] = before.get(key, 0.0) + kb
                if revised_from <= day < previous.as_of:
                    revised_before += kb
            now: dict[str, float] = {}
            revised_now = 0.0
            for day, key, kb in cells:
                if as_of <= day <= last:
                    now[key] = now.get(key, 0.0) + kb
                if revised_from <= day < previous.as_of:
                    revised_now += kb
            compare = {"as_of": previous.as_of.isoformat(), "downloaded": previous.downloaded,
                       "from": as_of.isoformat(), "to": last.isoformat(),
                       "now_kb": sum(now.values()), "before_kb": sum(before.values()),
                       "full_window": last == window_end,
                       # 沒比滿頭兩周時，是哪一份表排得短
                       "cut_by": None if last == window_end else
                       "now" if snapshot.last_date <= previous.last_date else "before",
                       # 已到港的數事後會被改（卸貨確認得晚）：上次下載日前 7 天，兩份表都有才給
                       "revised": {"from": revised_from.isoformat(),
                                   "to": (previous.as_of - timedelta(days=1)).isoformat(),
                                   "before_kb": revised_before, "now_kb": revised_now}
                       if revised_from >= max(snapshot.first_date, previous.first_date) else None}
            for key in set(now) | set(before):
                rows.setdefault(key, _blank())
                changes[key] = now.get(key, 0.0) - before.get(key, 0.0)

    def share(value: float, whole: float) -> float | None:
        return value / whole if whole > 0 else None

    def line(key: str, r: dict, whole: dict) -> dict:
        near = sum(r["weeks"][:NEAR_DAYS // 7])
        return {"key": key, "arrived_kb": r["arrived"], "arrived_share": share(r["arrived"], whole["arrived"]),
                "weeks_kb": r["weeks"], "near_kb": near,
                "near_share": share(near, sum(whole["weeks"][:NEAR_DAYS // 7])), "beyond_kb": r["beyond"]}

    def size(r: dict) -> float:
        return r["arrived"] + sum(r["weeks"])

    table = [{**line(key, rows[key], total), "change_kb": changes.get(key, 0.0) if compare else None}
             for key in sorted(rows, key=lambda k: -size(rows[k]))]
    out = {"split": snapshot.split, "split_name": _split_name(snapshot.split), "batch_id": snapshot.batch_id,
           "as_of": as_of.isoformat(), "downloaded": snapshot.downloaded,
           "first_date": snapshot.first_date.isoformat(), "last_date": snapshot.last_date.isoformat(),
           "past_days": past_days, "arrived_kb": total["arrived"],
           "arrived_kbd": total["arrived"] / past_days if past_days else None,
           "weeks_kb": total["weeks"], "near_kb": sum(total["weeks"][:NEAR_DAYS // 7]),
           "beyond_kb": total["beyond"], "compare": compare, "rows": table}
    out["weekly"], out["monthly"] = _chart_bars(session, snapshot, cells, pending)
    out["by_status"] = pending is not None                 # 圖上分得出在途、正在裝、排期未裝的（要有逐筆清單）
    if snapshot.split == "grade":           # 泛稱（沒認出具體油種的）：哪幾行是、各佔多少（還沒到的幾周會高得多）
        generic = [key for key in rows if key in GENERIC_GRADES]
        # 說明和前綴也給圖上才有的泛稱（只在更早的周、月出現過，表裡沒有）；佔比照舊只算表裡的
        seen = dict.fromkeys([*generic, *(key for bar in [*out["weekly"], *out["monthly"]] for key in bar["kb"])])
        out["generic"] = {key: GENERIC_GRADES[key] for key in seen if key in GENERIC_GRADES}
        out["generic_prefix"] = GENERIC_PREFIX
        out["generic_share"] = {
            "arrived": share(sum(rows[key]["arrived"] for key in generic), total["arrived"]),
            "weeks": [share(sum(rows[key]["weeks"][i] for key in generic), whole)
                      for i, whole in enumerate(total["weeks"])]}
    if snapshot.split == "destination_installation":           # 卸貨碼頭按省加總
        groups: dict[str, dict] = {}
        for key, r in rows.items():
            name = UNKNOWN_PLACE if key.strip().lower() == "unknown" else PROVINCE_OF.get(key, NO_PROVINCE)
            g = groups.setdefault(name, _blank())
            g["arrived"] += r["arrived"]
            g["beyond"] += r["beyond"]
            g["weeks"] = [a + b for a, b in zip(g["weeks"], r["weeks"], strict=True)]
        for row in table:
            key = row["key"]
            row["group"] = UNKNOWN_PLACE if key.strip().lower() == "unknown" else PROVINCE_OF.get(key, NO_PROVINCE)
        out["groups"] = [line(name, groups[name], total) for name in sorted(
            groups, key=lambda n: (n in (UNKNOWN_PLACE, NO_PROVINCE), -size(groups[n])))]
        # 圖往回畫 13 周（按月的更長），比表（30 天）長：只在更早到過的碼頭也要知道它歸哪個省，不然會被算進「其他」
        out["neutral"] = [UNKNOWN_PLACE, NO_PROVINCE]         # 圖上不單獨上色：不是省，留在「其他」裡
        charted = dict.fromkeys(key for bar in [*out["weekly"], *out["monthly"]] for key in bar["kb"])
        out["group_of"] = {key: UNKNOWN_PLACE if key.strip().lower() == "unknown" else PROVINCE_OF.get(key, NO_PROVINCE)
                           for key in charted}
        # 顯示用的中文名：鍵還是 Kpler 的英文名（表、圖、和上次比都按它對），這裡只給出換哪個名字顯示
        keys = dict.fromkeys([*rows, *charted])
        out["labels"] = {key: shown for key in keys if (shown := terminal_name(key))}
    if snapshot.split == "origin_country":
        # 來源國顯示中文名，做法同上：鍵還是 Kpler 的英文名，沒有中文名的照原樣顯示。
        # Unknown 不在這裡：頁面把它叫「來源不明」，後面還跟一個灰字的原名（見 arrivals.js 的 label）
        names = {**COUNTRY_NAMES, cargo.ADJUSTMENT: TERMINAL_NAMES[cargo.ADJUSTMENT]}
        charted = dict.fromkeys(key for bar in [*out["weekly"], *out["monthly"]] for key in bar["kb"])
        out["labels"] = {key: names[key] for key in dict.fromkeys([*rows, *charted])
                         if key in names and key != "Unknown"}
    return out


def _month_days(first: date) -> int:
    following = date(first.year + first.month // 12, first.month % 12 + 1, 1)
    return (following - first).days


def _overview(session: Session, zone: str, snapshot: KplerArrivalSnapshot) -> dict:
    """到港和在途的總量。snapshot 是按船貨狀態的表時分得出已到 / 已裝船在途 / 未裝；不是的話只能用下載日當分界。"""
    as_of, has_status = snapshot.as_of, snapshot.split == "trade_status"
    daily: dict[date, dict[str, float]] = {}
    unknown: set[str] = set()
    for day, key, kb in _cells(session, snapshot.id):
        if has_status:
            kind = STATUS.get(key.strip().lower())
            if kind is None:
                unknown.add(key)
                kind = "planned"
        else:
            kind = "delivered" if day < as_of else "forecast"      # 沒有船貨狀態：分不出裝船沒有
        slot = daily.setdefault(day, {})
        slot[kind] = slot.get(kind, 0.0) + kb

    def total(start: date, end: date, *kinds: str) -> float:
        """[start, end) 這幾類的合計。"""
        return sum(v for d, slot in daily.items() if start <= d < end for k, v in slot.items() if k in kinds)

    everything = ("delivered", "loaded", "planned", "forecast")
    days = [snapshot.first_date + timedelta(days=i) for i in range((snapshot.last_date - snapshot.first_date).days + 1)]
    series = [{"date": d.isoformat(), **{k: daily.get(d, {}).get(k, 0.0) for k in everything}} for d in days]

    # 這個月：已到 + 已裝船在途。表沒排到月底的話給不出全月的數
    first = as_of.replace(day=1)
    n = _month_days(first)
    month_end = first + timedelta(days=n)
    covered = snapshot.first_date <= first and snapshot.last_date >= month_end - timedelta(days=1)
    delivered, loaded = total(first, month_end, "delivered"), total(first, month_end, "loaded")
    start = max(first, snapshot.first_date)
    elapsed = max((min(as_of, month_end) - start).days, 0)
    to_date = total(start, min(as_of, month_end), *everything)
    month = {"month": first.strftime("%Y-%m"), "days": n, "covered": covered,
             "delivered_kb": delivered, "loaded_kb": loaded,
             "planned_kb": total(first, month_end, "planned"), "forecast_kb": total(first, month_end, "forecast"),
             "elapsed_days": elapsed, "to_date_kb": to_date,
             "estimate_kbd": (delivered + loaded) / n if covered and has_status else None,
             "to_date_kbd": to_date / elapsed if elapsed else None}

    # 表裡完整的前幾個月（同一份表、同一個口徑，拿來和這個月比）
    earlier: list[dict] = []
    cursor = (first - timedelta(days=1)).replace(day=1)
    while cursor >= snapshot.first_date and len(earlier) < 3:
        length = _month_days(cursor)
        earlier.append({"month": cursor.strftime("%Y-%m"),
                        "kbd": total(cursor, cursor + timedelta(days=length), *everything) / length})
        cursor = (cursor - timedelta(days=1)).replace(day=1)

    def average(start: date, end: date) -> float | None:
        return total(start, end, *everything) / (end - start).days if start >= snapshot.first_date else None

    weeks: list[dict] = []
    firm_to, broken = None, False                           # 基本定了的最後一周到哪天：到第一個不夠八成的周為止
    for k in range(WEEKS + 2):                              # 多看兩周：看排期未裝的從哪一周開始多起來
        start = as_of + timedelta(days=7 * k)
        end = start + timedelta(days=7)
        if end - timedelta(days=1) > snapshot.last_date:
            break
        whole = total(start, end, *everything)
        firm = total(start, end, "delivered", "loaded")
        share = (firm / whole if whole > 0 else None) if has_status else None
        weeks.append({"from": start.isoformat(), "to": (end - timedelta(days=1)).isoformat(), "kb": whole,
                      "kbd": whole / 7, "firm_kb": firm, "planned_kb": total(start, end, "planned"),
                      "firm_share": share})
        if share is not None and share >= FIRM_SHARE and not broken:
            firm_to = (end - timedelta(days=1)).isoformat()
        else:
            broken = True
    downloads = session.scalar(select(func.count(func.distinct(KplerArrivalSnapshot.as_of))).where(
        KplerArrivalSnapshot.zone == zone, KplerArrivalSnapshot.split == snapshot.split,
        KplerArrivalSnapshot.unit == snapshot.unit)) or 0
    return {"split": snapshot.split, "split_name": _split_name(snapshot.split), "has_status": has_status,
            "batch_id": snapshot.batch_id,
            "status_kb": {kind: sum(slot.get(kind, 0.0) for slot in daily.values()) for kind in everything},
            "as_of": as_of.isoformat(), "downloaded": snapshot.downloaded,
            "first_date": snapshot.first_date.isoformat(), "last_date": snapshot.last_date.isoformat(),
            "daily": series, "month": month, "earlier_months": earlier,
            "last7_kbd": average(as_of - timedelta(days=7), as_of),
            "prior7_kbd": average(as_of - timedelta(days=14), as_of - timedelta(days=7)),
            "last30_kbd": average(as_of - timedelta(days=30), as_of),
            "weeks": weeks, "firm_to": firm_to, "firm_share_floor": FIRM_SHARE,
            "unknown_statuses": sorted(unknown), "downloads": int(downloads)}


def _stocks(session: Session) -> dict:
    """配套的周度序列：最新一周、4 周前、13 周前、一年前，和最近兩年的線。沒導入過的不出現。"""
    from .ingest import load_points, to_series
    points = load_points(session, list(STOCK_SERIES.values()))
    out: dict[str, dict] = {}
    for name, code in STOCK_SERIES.items():
        series = to_series(points, code)
        if series.empty:
            continue

        # 按日期往回找，不按行數：中間缺過一周的話，往回數 4 行就不是 4 周前了。正好那一周沒有數的留空
        def back(weeks: int, series=series) -> float | None:
            at = series.index[-1] - pd.Timedelta(weeks=weeks)
            return float(series[at]) if at in series.index else None
        recent = series[series.index > series.index[-1] - pd.Timedelta(weeks=104)]      # 最近兩年
        out[name] = {"code": code, "date": series.index[-1].date().isoformat(), "kb": float(series.iloc[-1]),
                     "kb_4w": back(4), "kb_13w": back(13), "kb_52w": back(52),
                     "peak_kb": float(recent.max()),
                     "peak_date": recent.idxmax().date().isoformat(),
                     "history": [{"date": d.date().isoformat(), "value": float(v)} for d, v in recent.items()]}
    return out


def _terminal_table(session: Session) -> KplerArrivalSnapshot | None:
    """「山東供需」用哪一份卸貨碼頭表。旁邊並列的加工量、港口庫存都是萬噸，所以有千噸版就用千噸版
    （Kpler 按它自己的密度表折好的噸，不用我們再折）。千噸版比千桶版舊（最近一次沒下千噸版）時用新的千桶版：
    寧可單位不同，不拿舊數。"""
    barrels = _latest(session, "China", "destination_installation")
    tonnes = _latest(session, "China", "destination_installation", unit="kt")
    if tonnes is not None and (barrels is None or tonnes.as_of >= barrels.as_of):
        return tonnes
    return barrels


def shandong(session: Session) -> dict:
    """「山東供需」那一塊：山東的周度序列（最新值和七天前的值），和卸貨碼頭表裡歸到山東的到港量（按七天一段）。
    序列各按自己的最新觀測日比，正好七天前沒有值就留空；到港只算整七天都在表裡的段，碼頭認不出省的單列、不攤給山東。
    到港量的單位見 supply.unit：kt 千噸（有千噸版的碼頭表時），否則 kb 千桶。"""
    from .ingest import load_points, to_series
    observations = load_points(session, list(SHANDONG_SERIES))
    metrics = {}
    for code in SHANDONG_SERIES:
        series = to_series(observations, code)
        if not series.empty:
            at = series.index[-1]
            prior = series.get(at - timedelta(days=7))
            metrics[code] = {"date": at.date().isoformat(), "value": float(series.iloc[-1]),
                             "prior": float(prior) if prior is not None else None}
    snapshot = _terminal_table(session)
    if snapshot is None:
        return {"metrics": metrics, "supply": None}
    cells = _cells(session, snapshot.id)
    windows = []
    for offset in SHANDONG_WEEKS:
        start = snapshot.as_of + timedelta(days=offset)
        end = start + timedelta(days=6)
        if start < snapshot.first_date or end > snapshot.last_date:
            continue
        span = [(PROVINCE_OF.get(key), v) for day, key, v in cells if start <= day <= end]
        windows.append({"start": start.isoformat(), "end": end.isoformat(), "forecast": offset >= 0,
                        "sd": sum(v for region, v in span if region == "山東"),
                        "unmapped": sum(v for region, v in span if not region), "total": sum(v for _, v in span)})
    return {"metrics": metrics, "supply": {"downloaded": snapshot.downloaded, "batch": snapshot.batch_id,
                                          "unit": snapshot.unit, "windows": windows}}


def _cargo(session: Session, zone: str) -> dict | None:
    """這個卸貨地最新一次下載的逐筆清單（cargo.summary），每筆加上省份：按卸貨碼頭歸；碼頭沒填的按目的港
    （PORT_PROVINCES；清單裡目的港寫的是國名的就是港口也沒定，歸「未分省」）。
    另帶 names：來源國、目的港、碼頭的原名 → 中文名，頁面顯示用。"""
    data = cargo.summary(session, zone)
    if data is None:
        return None
    for row in data["rows"] + data["missing"]:
        row["province"] = (PROVINCE_OF.get(row["terminal"]) or PORT_PROVINCES.get(row["port"])
                           or PROVINCE_OF.get(row["port"], NO_PROVINCE))
    # 來源國、目的港、碼頭的中文名：只給這一次用得到的（這些行現在的值、和上次比改掉的舊值）。行裡的值不動
    tables = {"origin": COUNTRY_NAMES, "port": PORT_NAMES, "terminal": TERMINAL_NAMES}
    data["names"] = {field: {} for field in tables}
    for row in data["rows"] + data["missing"]:
        for field, table in tables.items():
            for raw in (row.get(field), row.get("before", {}).get(field)):
                if raw in table:
                    data["names"][field][raw] = table[raw]
    return data


def summary(session: Session, zone: str | None = None, unit: str = "kb") -> dict:
    """頁面的全部內容：有哪些卸貨地；選中的那個卸貨地的總覽（到港、在途、當月預判）和每種拆分最新一份快照；
    配套的庫存序列；逐筆船貨最新一批；山東供需。
    unit：看千桶的快照（kb，預設）還是千噸的（kt）。總覽和各種拆分裡名字帶 kb、kbd 的數都是這個單位
    （名字是有千噸版之前起的）；庫存序列、逐筆船貨一直是桶，山東供需自己挑單位（_terminal_table），都不跟 unit。
    選中的卸貨地沒有要的那種單位時用它有的那一種（只導過千噸版的庫不會顯示成空的）；返回裡的 unit 是實際用的。
    zones 裡每個卸貨地的 splits 也是它實際會用的那種單位下的。"""
    if unit not in UNIT_NAMES:
        raise ValueError(f"單位只能是 {' / '.join(UNIT_NAMES)}")
    available = zones(session)
    for z in available:
        z["splits"] = z.pop("splits_by_unit")[unit if unit in z["units"] else z["units"][0]]
    stocks = _stocks(session)
    chosen = next((z for z in available if z["zone"] == zone), available[0]) if available else None
    empty = {"cargo": _cargo(session, chosen["zone"] if chosen else "China"), "shandong": shandong(session),
             "unit": unit, "past_days": PAST_DAYS, "weeks": WEEKS, "near_days": NEAR_DAYS, "stocks": stocks}
    if chosen is None:
        return {"zones": [], "zone": None, "overview": None, "splits": [], **empty}
    unit = empty["unit"] = unit if unit in chosen["units"] else chosen["units"][0]
    snapshots = [s for s in (_latest(session, chosen["zone"], split, unit=unit) for split in chosen["splits"])
                 if s is not None]
    if not snapshots:                               # 剛列出來就被撤銷了（查詢和撤銷同時發生）：當作沒有數據
        return {"zones": available, "zone": chosen["zone"], "overview": None, "splits": [], **empty}
    newest = max(s.as_of for s in snapshots)
    status = next((s for s in snapshots if s.split == "trade_status"), None)
    # 總覽用船貨狀態的表；沒有的話用最新下載的那一份（只能按下載日分已到和在途）
    base = status or next(s for s in snapshots if s.as_of == newest)
    overview = _overview(session, chosen["zone"], base)
    overview["stale"] = base.as_of < newest
    if unit == "kt" and base.derived_from is not None:
        # 噸是由清單算的：最新那次下載只導了按船貨狀態的日表、清單還沒導全時，噸還停在上一次，要標出來
        newest_table = _latest(session, chosen["zone"], "trade_status")
        if newest_table is not None and (newest_table.as_of, newest_table.downloaded) > (base.as_of, base.downloaded):
            overview["stale"] = True
    overview["earlier_from"] = base.split
    if not overview["earlier_months"]:              # 這份表往前排得短（日期選了 1 month）：用排得最長的那份算前幾個月
        longest = min(snapshots, key=lambda s: (s.first_date, -s.id))
        if longest.id != base.id:
            # 那份表的下載日可能比這份晚：它眼裡的「前幾個月」可能含這份的當月，只留真的更早的
            borrowed = [m for m in _overview(session, chosen["zone"], longest)["earlier_months"]
                        if m["month"] < overview["month"]["month"]]
            if borrowed:
                overview["earlier_months"], overview["earlier_from"] = borrowed, longest.split
    firm = {w["from"]: w["firm_share"] for w in overview["weeks"]} if overview["has_status"] else {}
    splits = []
    # 圖上還沒到的貨分已裝船在途、排期未裝：靠一份按船貨狀態的表名下的逐筆清單。
    # 由清單算出來的拆分用它自己那份表的（哪怕總覽用的是後來另一次下載，它的清單還是它的）；
    # Kpler 自己的拆分表用總覽那份表的，只有同一次下載才對得上
    shared = cargo.list_owner(session, status)
    rows_once: dict = {}
    for snapshot in snapshots:
        if snapshot.split == "trade_status":        # 船貨狀態的內容都在總覽裡
            continue
        together = _same_download(base, snapshot)
        anchor = (session.get(KplerArrivalSnapshot, snapshot.derived_from) if snapshot.derived_from is not None
                  else shared if base is status and together else None)
        if anchor is not None and snapshot.derived_from is None and snapshot.last_date > anchor.last_date:
            # Kpler 自己的拆分表比船貨狀態表排得遠：多出來的那幾周清單管不到，分不出在途還是排期，
            # 圖上會把它們當成全是已到的畫成實心。這種情況不分
            anchor = None
        s = _split_summary(session, snapshot, cargo.pending(session, anchor, snapshot.split, snapshot.unit, rows_once)
                           if anchor is not None else None)
        # 這種拆分的表沒有跟着最新那次一起下載：頁面要標出來，免得混着看。文件原表只按下載日比（比總覽新的不算舊）；
        # 算出來的還要是總覽那份表算的
        s["stale"] = snapshot.as_of < newest or (snapshot.derived_from is not None and not together)
        s["derived"] = snapshot.derived_from is not None       # 由逐筆清單算出來的，不是直接下載的表
        # 每一周有多少是已到加已裝船的：只有和船貨狀態的表同一次下載的才對得上
        s["weeks_firm_share"] = [firm.get((snapshot.as_of + timedelta(days=7 * k)).isoformat())
                                 if together else None for k in range(WEEKS)]
        for week in s["weekly"]:                    # 圖上還沒到的幾周也標這個比例（船貨狀態的表只算到第 WEEKS + 2 周）
            week["firm_share"] = firm.get(week["from"]) if week["ahead"] and together else None
        splits.append(s)
    return {"zones": available, "zone": chosen["zone"], "overview": overview, "splits": splits, **empty}


def read_stored(batch: ImportBatch) -> ArrivalFile | TradeList | None:
    """入庫時把預覽存下的原文件重讀一遍：預覽時認成逐筆清單的按逐筆清單讀，其餘按到港表讀。
    原文件讀不到、或者內容和預覽時不一樣了（SHA-256 對不上）拋 ArrivalFileError。"""
    path = Path(batch.stored_path)
    mapping = batch.mapping or {}
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest() != batch.sha256:
            raise ArrivalFileError("存下的原文件和預覽時不一樣了，沒有入庫；請重新上傳、預覽")
    except OSError:
        raise ArrivalFileError("存下的原文件讀不到了，沒有入庫；請重新上傳、預覽") from None
    if mapping.get(MARK) == kpler_trades.MARK:
        return kpler_trades.read(path)
    if mapping.get(MARK) == kpler_arrivals.OLD_TRADES:
        raise ArrivalFileError("這是按舊的 China Trades 模板預覽的批次，那個模板已經不用了；"
                               "請導入 Kpler 導出的逐筆清單（export.xlsx）")
    return kpler_arrivals.read(path, batch.filename)
