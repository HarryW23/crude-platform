// 赴華到港：Kpler 到港表的最新一份快照。口徑見 arrivals.py 開頭：可信的邊界跟着「船裝了沒有」走，
// 當月預判 = 已到 + 已裝船在途；其他拆分按到港周分；配套看中國庫存和伊朗水上原油。
import { api } from "../../api.js";
import { cutStack, lineChart, quantity } from "../../charts.js";
import { dailyView } from "../../dailychart.js";
import { stackView } from "../../stackchart.js";
import { adminLink } from "../../site.js";
import { errorBox, esc, num, segPick, segmented, signed } from "../../ui.js";

import { research } from "./cargo.js";

// Kpler 的品質分類 → 中文。不在這裡的（油種名、碼頭名）照原樣顯示
const QUALITY = {
  "Light Sweet": "輕質低硫", "Light Sour": "輕質含硫", "Medium Sweet": "中質低硫", "Medium Sour": "中質含硫",
  "Heavy Sweet": "重質低硫", "Heavy Sour": "重質含硫", "Condensate": "凝析油", "Unknown": "未知",
};
// 每種拆分旁邊要寫明的毛病（2026-12-15 逐份核對過的）
const CAVEATS = {
  crude_quality: "照 Kpler 的原樣。三個毛病：輕質含硫有一半以上是 Kpler 用「ME」「Arab」這種泛稱歸進去的；還沒到的船未知品質比已到的多很多；2026 年 10 月 Kpler 改過歸類（原來的未知有一大塊改記輕質含硫），跨 10 月比佔比會錯。",
  grade: "按 Kpler 的品種分類原樣列出。帶 unspec- 前綴的是泛稱，不是具體品種，其貨量不分攤到其他品種。",
  origin_country: "Unknown 是 Kpler 沒認出裝貨港的，叫「來源不明」，不當成伊朗油：逐日對卸貨碼頭驗過，只有四成上下落在煙台、董家口，其餘散在國營煉廠的碼頭。巴拿馬、埃及這類是轉運地。伊朗這塊看下面的伊朗水上原油。",
  destination_installation: "省的數是它下面各碼頭加起來的（碼頭歸哪個省是平台按名字分的，分不準的歸「未分省」）。先卸在一個港再轉走的油記在第一個卸貨港，分省的數會因此偏高或偏低。還沒到的船多半還不知道卸哪個碼頭，所以往後幾周主要看「碼頭不明」，分省只看已到的。",
};
// 每張拆分表的注意事項：收起來放在說明下面，點開才看到
const HOWTO = {
  grade: [
    "帶 unspec- 前綴的行是 Kpler 的泛稱：貨物未對應到具體品種，只按來源地區或國別歸類。全部貨量都已歸入某一行，表內不另設「未知」行。",
    "沙特各等級的數字偏低：部分貨量留在 unspec-Arab，未分到具體等級。巴西、安哥拉按油田細分為十餘行，單行數量小。比較國別總量請用「按來源國」表。",
    "尚未到港的各周，船期越遠品種確認率越低（見表頭「品種未確認佔比」），不宜據此判斷品種結構。",
    "統計範圍是海運原油和凝析油。管道進口應不包括在內（未向 Kpler 核實），表內 ESPO 只是海運裝船部分。",
    "各行按「已到港加未來四周」的合計排序，不是按歷史 30 天排序。",
  ],
};
// 泛稱各類：為什麼沒認出、推斷主要是什麼油（放在「按油種」的注意事項裡）。2026-12-30 用 7 月以來的逐筆船貨
// （裝貨碼頭、過駁、船東、船齡、租家）和兩年的到港表推的，是平台的估計，不是 Kpler 的數。各類的構成會變
// （ME 是 2026 年 9 月才成規模的），隔一陣要重看；依據和算法記在 docs/handoff.md
const UNSPEC_WHY = [
  [["ME"], "裝貨港未識別：船舶駛出海灣後才首次被記錄，約四成另在富查伊拉、蘇哈爾外海經 VLCC 過駁。",
    "海灣阿拉伯產油國原油，不是伊朗原油。阿聯酋（Upper Zakum 為主）和沙特合計約六至七成，其餘為科威特、伊拉克、卡塔爾。"],
  [["Arab"], "裝貨碼頭已識別（多為朱艾馬），該碼頭同時出口四個等級，等級未能區分。", "阿拉伯輕質、中質、重質都有，輕質略多。"],
  [["Iran"], "受制裁貨物，船舶關閉或偽造信號。可確認在伊朗裝船（多為哈爾克島），品種無法區分。",
    "伊朗重質和伊朗輕質。兩者比例沒有數據支持，一般認為重質居多。"],
  [["EOPL"], "受制裁貨物，只記錄到在馬來西亞外海或香港外海過駁，上游裝貨港缺失。", "絕大部分是伊朗原油。"],
  [["Crude"], "已到港的：在巴拿馬太平洋側的轉運碼頭裝船，多國原油經那裡出口。未到港的：預報船期，尚未裝船。",
    "已到港的以哥倫比亞 Castilla 為主，其次是圭亞那、厄瓜多爾原油。"],
  [["Crude/Co"], "預報船期，尚未裝船，是原油還是凝析油也未確定。", "裝船後改記具體品種。"],
  [["Western Russia Crude"], "在摩爾曼斯克換船轉運，轉運後品種未能對應。", "北極原油 Novy Port、Varandey。"],
  [["Ecuador Crude"], "裝貨碼頭已識別（Balao），該碼頭出口兩個品種。", "Napo 約七成，Oriente 約三成。"],
  [["Brazil Crude", "Angola Crude", "Congo Crude", "WAF"], "多為預報船期，尚未裝船。", "裝船後改記具體品種。"],
  [["Syrian"], "裝貨碼頭已識別（塔爾圖斯），品種未區分。", "敘利亞重質原油。"],
  [["Venezuela Crude"], "受制裁貨物，多經轉運或過駁，品種未能確認。", "以 Merey 為主。"],
];
const unspecWhy = (prefix) => `<p>各類泛稱未識別的原因和推斷的主要品種：</p>
  <div class="scroll"><table class="why"><tr><th>泛稱</th><th>未識別原因</th><th>推斷的主要品種</th></tr>
  ${UNSPEC_WHY.map(([names, why, what]) => `<tr><td>${names.map((n) => esc(prefix + n)).join("<br>")}</td><td>${why}</td><td>${what}</td></tr>`).join("")}</table></div>
  <p>${["以上是平台的推斷，不是 Kpler 的數據：依據 2026 年 7 月以來的逐筆船貨（裝貨碼頭、過駁記錄、船東、船齡、租家）和兩年的到港表，",
    "推斷於 2026 年 12 月，各類的構成會隨時間變化。",
    `${esc(prefix)}EOPL 在 2025 年和「按來源國」表的「來源不明」基本是同一批貨；2026 年下半年起「來源不明」還包含 ${esc(prefix)}ME。`].join("")}</p>`;
const TOP = 15;                       // 列多的拆分（油種有九十個）先顯示前這麼多個
const OPEN_GROUPS = new Set();        // 「按省和卸貨碼頭」裡展開着的省（卸貨地|省）：換單位、換卸貨地重畫之後還照原樣開着
const wan = (kb) => kb == null ? "—" : num(kb / 10, 0);              // 千桶 → 萬桶（千噸 → 萬噸也是除以 10）
// 這一頁到港量的叫法：平時看千桶版的表；右上角切到「萬噸」時看千噸版的（下載時單位另選 kt 的那一份）。
// 接口返回裡名字帶 kb、kbd 的數就是當前這個單位的，不用換算，只換叫法。庫存那一塊是序列，一直是桶
const U = { big: "萬桶", small: "千桶" };
const UNIT_KEY = "arrivals-unit";     // 記住上次看的是桶還是噸
const pct = (v) => v == null ? "—" : num(v * 100, 0) + "%";
const pct1 = (v) => v == null ? "—" : num(v * 100, 1) + "%";
const md = (iso) => iso.slice(5);
const kbd = (v) => v == null ? "—" : num(v, 0);
const HOW = `在 Kpler 終端 Cargo analytics → Flows：To 選 China，From 留空，Imports，Crude/Co，<b>Predictive</b>，粒度 D（按日），日期 3 months，
  Split 選 Trade status（船貨狀態）下載一份 Excel（文件名不要改）；再把粒度改成 Q，逐根點柱子、把側欄的 Trades 滾到底導出逐筆清單`;

export async function render(main) {
  let seq = 0;                        // 切換卸貨地時，後點的那個說了算：先發的請求晚回來不再往頁面上寫
  // after：換單位時開關上的滑塊還在滑，等它滑完再重畫（見 segPick）。回傳接口實際用的單位；被後點的請求頂掉、沒畫的回傳 null
  const draw = async (zone, unit = localStorage.getItem(UNIT_KEY) === "kt" ? "kt" : "kb", after = null) => {
    const mine = ++seq;
    let data;
    try {
      [data] = await Promise.all([api(`/arrivals?unit=${unit}` + (zone ? `&zone=${encodeURIComponent(zone)}` : "")), after]);
    } catch (e) {
      if (mine !== seq) return null;               // 被後點的頂掉的那一次失敗了：不報，不然會蓋掉後點的已經畫好的頁面
      throw e;
    }
    if (mine !== seq) return null;
    Object.assign(U, data.unit === "kt" ? { big: "萬噸", small: "千噸" } : { big: "萬桶", small: "千桶" });
    Object.assign(quantity, U);                    // 圖上的叫法跟着換
    if (!data.zones.length) {
      main.innerHTML = `<h2>赴華到港</h2><div id="research"></div><section id="flows">
        <div class="panel"><p class="muted">還沒有導入過 Kpler 的到港表。</p>
        <p class="sub">${HOW}，在${adminLink("import", "數據導入")}頁上傳或放進收件夾。逐步操作見 docs/kpler下載清單.md。</p></div>
        <div class="panel" id="arr-stocks" data-anchor="stocks"></div></section>`;
      mountStocks(main.querySelector("#arr-stocks"), data.stocks);
      research(main, data);
      return data.unit;
    }
    const o = data.overview;
    if (!o) { main.innerHTML = '<h2>赴華到港</h2><div class="panel"><p class="muted">這個卸貨地的數據剛被撤銷，請重新整理。</p></div>'; return data.unit; }
    // 這個卸貨地千桶版、千噸版都有才出這個切換（只有一種就直接看那一種），放在「到港總量與結構」這一頁裡（逐筆船貨一直是桶，山東供需自己挑單位，都不跟這個切換；那兩頁不出）。
    // 切到萬噸時只列導入過千噸版的那幾種拆分
    const units = data.zones.find((z) => z.zone === data.zone)?.units ?? [];
    const unitTabs = units.length > 1 ? segmented([["kb", "桶"], ["kt", "萬噸"]], data.unit,
      { attr: "data-unit", label: "到港量的單位", cls: "unit-tabs", style: "margin-left:auto;flex:none" }) : "";
    main.innerHTML = `<h2>赴華到港</h2><div id="research"></div><section id="flows">
      <div class="row" style="align-items:flex-start;flex-wrap:nowrap">
        <p class="sub" style="flex:1;margin-top:0">Kpler Flows · 船貨狀態、品質、油種、來源國和碼頭分別匯總。表頭百分比只適用於全周合計，不能推算個別油種的在途量。${data.unit === "kt"
          ? "現在看的是噸；下面的庫存仍是桶。" : ""}</p>${unitTabs}</div>
      ${data.zones.length > 1 ? `<div class="tabs" style="margin-bottom:12px">${data.zones.map((z) =>
        `<button data-zone="${esc(z.zone)}" class="${z.zone === data.zone ? "on" : ""}">${esc(z.zone)}</button>`).join("")}</div>` : ""}
      <div class="panel" id="arr-head" data-anchor="arrivals_overview"></div>
      ${data.splits.map((s, i) => `<div class="panel" data-split="${i}" data-anchor="by_${esc(s.split)}"></div>`).join("")}
      <div class="panel" id="arr-stocks" data-anchor="stocks"></div></section>`;
    main.querySelectorAll("[data-zone]").forEach((b) => b.addEventListener("click", () => draw(b.dataset.zone)
      .catch((e) => { main.querySelector("#arr-head").innerHTML = errorBox(e); })));
    main.querySelectorAll("[data-unit]").forEach((b) => b.addEventListener("click", () => {
      const was = b.parentElement.querySelector("button.on");
      const slid = segPick(b);                     // 滑塊先滑過去；已經是這個單位就不用動
      if (!slid) return;
      // 取到了數才記住選的單位；沒取到（服務正在重啟）頁面還是原來的單位：滑塊退回去，不然開關說的和下面畫的對不上，
      // 再點同一格也不會重試（它已經是選中的）
      draw(data.zone, b.dataset.unit, slid).then((drawn) => { if (drawn) localStorage.setItem(UNIT_KEY, b.dataset.unit); }, (e) => {
        if (was?.isConnected && b.classList.contains("on")) segPick(was);
        main.querySelector("#arr-head").innerHTML = errorBox(e);
      });
    }));
    mountOverview(main.querySelector("#arr-head"), data.zone, o);
    data.splits.forEach((s, i) => mountSplit(main.querySelector(`[data-split="${i}"]`), s, data));
    mountStocks(main.querySelector("#arr-stocks"), data.stocks);
    research(main, data);
    return data.unit;
  };
  await draw(null);
}

function mountOverview(top, zone, o) {
  const m = o.month, monthName = `${Number(m.month.slice(5))} 月`;
  const earlier = o.earlier_months.slice().reverse().map((e) => `${Number(e.month.slice(5))} 月 ${kbd(e.kbd)}`).join("，");
  const estimate = o.has_status
    ? (m.covered ? `<b>${kbd(m.estimate_kbd)} ${U.small}/日</b>已到 ${wan(m.delivered_kb)} ${U.big} + 已裝船在途 ${wan(m.loaded_kb)} ${U.big}，除以 ${m.days} 天`
      : `<b>—</b>這份表沒排到月底（日期選 3 months 重新下載）`)
    : `<b>—</b>要有按船貨狀態（Trade status）的表才算得出`;
  const t = o.status_kb;
  top.innerHTML = `<h2>${esc(zone)}：到了多少、路上還有多少
      <span class="muted">按${esc(o.split_name)}的表，${esc(o.downloaded)} 下載</span>
      ${o.stale ? '<span class="tag warn">這份比其他的表舊</span>' : ""}</h2>
    ${o.has_status ? `<div class="stat">
      <div>已到港 · ${U.big}<b>${wan(t.delivered)}</b></div><div>已裝船在途 · ${U.big}<b>${wan(t.loaded)}</b></div>
      <div>排期、裝船中或未識別 · ${U.big}<b>${wan(t.planned)}</b></div></div>
      <p class="sub">批次 #${o.batch_id} · 上列為整張狀態表（${o.first_date} 至 ${o.last_date}）合計，下列為當月及近期視窗。</p>` :
      '<p class="sub">未導入船貨狀態，已到僅按下載日估算，無法辨認已裝船在途。</p>'}
    <div class="stat">
      <div>${monthName}海運到港預判${estimate}</div>
      <div>${monthName}至今已到（${m.elapsed_days} 天）<b>${kbd(m.to_date_kbd)} ${U.small}/日</b>合計 ${wan(m.to_date_kb)} ${U.big}</div>
      <div>最近 7 天日均<b>${kbd(o.last7_kbd)} ${U.small}/日</b>再前 7 天 ${kbd(o.prior7_kbd)}；最近 30 天 ${kbd(o.last30_kbd)}</div>
      <div>連續已到＋在途達標至<b>${o.firm_to ? esc(md(o.firm_to)) : "—"}</b>${o.has_status ? `按連續周門檻 ${pct(o.firm_share_floor)}` : "沒有船貨狀態的表，分不出裝船沒有"}</div>
    </div>
    ${o.has_status && m.covered ? `<p class="muted"><span class="tag warn">未校準，傾向偏低</span>
      最近三四天的已到數事後會被 Kpler 往上改，短途的船出現得晚，所以這個預判多半偏低。偏多少要攢快照才校得出：現在存了 ${o.downloads} 個下載日的船貨狀態表，校準之前只標註、不調數字。
      ${m.planned_kb > 0 ? `另有排期未裝、正在裝的 ${wan(m.planned_kb)} ${U.big}寫着${monthName}內到，沒有計入。` : ""}
      ${earlier ? `同一口徑的前幾個月（${U.small}/日，取自按${esc(splitName(o.earlier_from))}的表）：${earlier}。` : ""}</p>` : ""}
    ${o.unknown_statuses.length ? `<p class="muted">表裡有平台不認得的船貨狀態（${o.unknown_statuses.map(esc).join("、")}），當作未裝船。</p>` : ""}`;
  const daily = document.createElement("div");
  daily.dataset.daily = "";
  top.append(daily);
  dailyView(daily, o.daily);
  if (o.weeks.length) top.insertAdjacentHTML("beforeend", `<div class="scroll"><table>
    <tr><th>下載日起</th>${o.weeks.map((w, i) => `<th class="n">第 ${i + 1} 周<br><span class="muted">${md(w.from)}–${md(w.to)}</span></th>`).join("")}</tr>
    <tr><td>日均（${U.small}/日）</td>${o.weeks.map((w) => `<td class="n">${kbd(w.kbd)}</td>`).join("")}</tr>
    ${o.has_status ? `<tr><td>已到加已裝船的佔比</td>${o.weeks.map((w) => `<td class="n ${w.firm_share != null && w.firm_share < o.firm_share_floor ? "muted" : ""}">${pct(w.firm_share)}</td>`).join("")}</tr>
    <tr><td>排期未裝、正在裝（${U.big}）</td>${o.weeks.map((w) => `<td class="n muted">${wan(w.planned_kb)}</td>`).join("")}</tr>` : ""}
    </table></div>
    <p class="muted">越往後日均越低，不是到港真的變少：更遠的船還沒裝貨或目的地沒定，Kpler 排不進來。中東過來約 20 天，所以已裝船的最遠看到三周左右。</p>`);
}

const SPLIT_LABEL = { trade_status: "船貨狀態", crude_quality: "品質", grade: "油種", origin_country: "來源國", destination_port: "卸貨港", destination_installation: "卸貨碼頭" };
const splitName = (split) => SPLIT_LABEL[split] ?? split;

const TREE_HINT = "點圖例，只看那個省；表裡點省份展開它的碼頭，再點碼頭只看那個碼頭。";
// 按月的圖下面那句話：和按周的分法不一樣的地方都寫在這裡
function monthNote(months, share, focusName, grouped = false, cutNote = null) {
  const ym = (w) => w.from.slice(0, 7);
  const span = (list) => list.length > 1 ? `${ym(list[0])} 至 ${ym(list.at(-1))}` : ym(list[0]);
  const mixed = months.filter((w) => !w.ahead && Object.keys(w.aheadValues).length), ahead = months.filter((w) => w.ahead);
  const borrowed = months.filter((w) => w.as_of);
  const mark = share && focusName ? "虛線" : "斜紋";
  return `${share && focusName ? "每個點" : "每根柱"}是一個自然月（按周的圖從下載日起每 7 天一段，兩者對不上），只畫表裡排滿整月的 ${span(months)}。`
    + (mixed.length ? `${span(mixed)} 是下載日所在的月，${share && focusName ? "含還沒到的量" : "實心是已到的，斜紋是還沒到的"}。` : "")
    + (ahead.length ? `${span(ahead)} 整月還沒到，越往後越不全，${share ? "佔比不可靠" : "不要和左邊比高矮"}。` : "")
    + (cutNote ?? (mixed.length || ahead.length ? `${mark}的部分含未裝船的預排量，和頁面上方的「海運到港預判」（只算已到加已裝船）不是一個口徑。` : ""))
    + (borrowed.length ? `${span(borrowed)} 最新的表已經排不到，取自當時下載的表，之後 Kpler 的修訂沒有計入。` : "")
    + (share ? "" : "各月天數不同，日均看提示框。")
    + (focusName ? `現在只看「${focusName}」；點圖例裡的「看全部」回到堆疊。` : grouped ? TREE_HINT : "點圖例或表裡的一行，只看那一項。");
}

function mountSplit(panel, s, data) {
  // 卸貨碼頭、來源國顯示中文名（接口給的 labels）。鍵還是 Kpler 的英文名：點選、對省、和上次比都按鍵，這裡只換顯示
  const zh = s.labels ?? {};
  // 油種表：泛稱（Kpler 沒對應到具體品種的）前面加 unspec-、後面跟一句灰字；表頭標出各周品種未確認的佔多少
  const generic = s.generic ?? {}, unknown = s.generic_share;
  const tagged = (key) => `${s.generic_prefix}${key}`;
  const unknownLine = (v) => unknown && v != null
    ? `<br><span class="muted" title="Kpler 未對應到具體品種、只按泛稱歸類的貨量佔這一列合計的比例（表內帶 unspec- 前綴的各行）">品種未確認佔比 ${pct(v)}</span>` : "";
  const label = (key) => s.split === "crude_quality" && QUALITY[key] ? `${QUALITY[key]}<span class="muted gloss">${esc(key)}</span>`
    : s.split === "origin_country" && key === "Unknown" ? '來源不明<span class="muted gloss">Unknown</span>'
    : zh[key] ? `<span title="Kpler 上的名字：${esc(key)}">${esc(zh[key])}</span>`
    : generic[key] ? `${esc(tagged(key))}<span class="muted gloss">${esc(generic[key])}</span>` : esc(key);
  const weeks = s.weeks_kb.map((_, i) => i);
  const firm = s.weeks_firm_share ?? [];
  // 圖：每周一根柱，各項分色堆疊。卸貨碼頭那張按省堆（四十個碼頭堆不出東西），點某個碼頭時只看那個碼頭
  const plain = (key) => s.split === "crude_quality" && QUALITY[key] ? QUALITY[key]
    : s.split === "origin_country" && key === "Unknown" ? "來源不明"
    : s.groups && key.trim().toLowerCase() === "unknown" ? groupOf?.[key] ?? key       // 卸貨碼頭裡 Kpler 的 Unknown：叫「碼頭不明」，和表裡那一行同名
    : generic[key] ? tagged(key) : zh[key] ?? key;
  const groupOf = s.groups ? (s.group_of ?? Object.fromEntries(s.rows.map((r) => [r.key, r.group]))) : null;
  // 按周和按月各備兩份：stacked 是圖上堆的那一層（卸貨碼頭那張是省），byKey 是原來的每一項。
  // 按月的柱多一份 aheadValues：下載日所在的那個月裡還沒到的那部分
  const regroup = (kb) => {
    const values = {};
    for (const [key, v] of Object.entries(kb ?? {})) { const name = groupOf ? groupOf[key] ?? key : key; values[name] = (values[name] ?? 0) + v; }
    return values;
  };
  const bars = (list) => ({
    stacked: (list ?? []).map((w) => ({ ...w, values: regroup(w.kb), aheadValues: regroup(w.ahead_kb),
      transit: regroup(w.transit_kb), loading: regroup(w.loading_kb), scheduled: regroup(w.scheduled_kb) })),
    byKey: (list ?? []).map((w) => ({ ...w, values: w.kb, aheadValues: w.ahead_kb ?? {}, transit: w.transit_kb ?? {},
      loading: w.loading_kb ?? {}, scheduled: w.scheduled_kb ?? {} })),
  });
  // 圖上去掉哪幾類還沒到的貨（2026-12-30 他要的：排期未裝的是 Kpler 的預報，四天裡按量三成多整筆消失）。一格比一格多去一類：
  // all 全部（原來的樣子，預設）→ scheduled 去掉排期未裝 → loading 再去掉正在裝 → transit 再去掉已裝船在途（只剩已到）。
  // 只有分得出每筆貨狀態的表才有（s.by_status，要逐筆清單）。去掉以後按每筆貨的狀態分實心和斜紋；all 照舊按到港日分。
  // 只管圖，下面的表不跟着變
  let cut = "all";
  const cutBar = (w) => cut === "all" ? w : cutStack(w, cut);
  const CUT_NOTE = { scheduled: "現在不畫排期未裝的貨（Kpler 的預報，變動大）。", loading: "現在不畫排期未裝和正在裝的貨；斜紋是已裝船在途的。",
    transit: "現在只畫已到港的。" };
  const byPeriod = { week: bars(s.weekly), month: bars(s.monthly) };
  let period = "week";                 // 圖上一根柱是一周還是一個月
  // 這裡只給顯示名和並列時的先後（表的順序）；哪些項上色、什麼順序，圖自己按畫出來的那一整段時間的量定
  const series = (s.groups ?? s.rows).map((r) => ({ name: r.key, label: plain(r.key) }));
  const rowSeries = s.rows.map((r) => ({ name: r.key, label: plain(r.key) }));     // 點了某個碼頭：圖例是碼頭，不是省
  let share = false;                   // 圖上看量還是看佔比
  let hideOther = null;                // 畫不畫「其他」：null = 自動（佔一半以上就不畫），點圖例「其他」切換
  let focus = null;                    // {name, grouped}：只看這一項；grouped = 是省（或沒有分組的拆分裡的一項）
  const pickAttr = (r, grouped) => r.key == null ? "" : ` class="pick" data-focus="${esc(r.key)}" data-grouped="${grouped ? 1 : 0}" tabindex="0" title="點一下：圖上只看這一項；再點一下看全部"`;
  // 一行裡名字後面的那幾格數；first 是第一格（名字）裡放什麼
  const cells = (r, first, bold = false) => { const b = (t) => bold ? `<b>${t}</b>` : t; return `<td>${first}</td>
    <td class="n">${b(wan(r.arrived_kb))}</td><td class="n">${r.arrived_share == null ? "" : pct1(r.arrived_share)}</td>
    ${weeks.map((i) => `<td class="n">${b(wan(r.weeks_kb[i]))}</td>`).join("")}
    <td class="n muted">${wan(r.beyond_kb)}</td>
    ${s.compare ? `<td class="n">${r.change_kb == null ? "" : r.change_kb ? signed(r.change_kb / 10, 0) : '<span class="muted">0</span>'}</td>` : ""}`; };
  const row = (r, bold = false) =>
    `<tr${bold ? "" : pickAttr(r, !s.groups)}>${cells(r, bold ? `<b>${r.label ?? label(r.key)}</b>` : r.label ?? label(r.key), bold)}</tr>`;
  const headRow = (first) => `<tr><th>${esc(first)}</th><th class="n">歷史 ${s.past_days} 天（${U.big}）${unknownLine(unknown?.arrived)}</th><th class="n">佔比</th>
    ${weeks.map((i) => `<th class="n">第 ${i + 1} 周${firm[i] != null ? `<br><span class="muted" title="這一周裡已到加已裝船的佔比，取自同一天下載的船貨狀態表">全周已到＋在途 ${pct(firm[i])}</span>` : ""}${unknownLine(unknown?.weeks[i])}</th>`).join("")}
    <th class="n">更遠</th>
    ${s.compare ? `<th class="n" title="下載日起頭兩周裡、上次的表也排到的那段日子（${md(s.compare.from)} 至 ${md(s.compare.to)}），現在減上次">頭兩周較上次（${U.big}）</th>` : ""}</tr>`;
  const named = s.rows.filter((r) => r.key.trim().toLowerCase() !== "unknown").length;       // 「碼頭不明」不是一個碼頭
  const total = row({ label: `合計${s.groups ? `（${named} 個碼頭）` : s.rows.length > TOP ? `（全部 ${s.rows.length} 個）` : ""}`, arrived_kb: s.arrived_kb, arrived_share: null,
    weeks_kb: s.weeks_kb, beyond_kb: s.beyond_kb, change_kb: s.compare ? s.compare.now_kb - s.compare.before_kb : null }, true);
  const shown = s.rows.slice(0, TOP), rest = s.rows.slice(TOP);
  const detail = `<div class="scroll"><table>${headRow(s.split_name)}${shown.map((r) => row(r)).join("")}${total}</table></div>
    ${rest.length ? `<details><summary class="muted">其餘 ${rest.length} 個</summary>
      <div class="scroll"><table>${headRow(s.split_name)}${rest.map((r) => row(r)).join("")}</table></div></details>` : ""}`;
  // 卸貨碼頭那張：一個省一行，點開才看到它下面的碼頭。省那一行不動圖；點碼頭，圖上只看那個碼頭
  const tree = () => {
    const under = new Map(s.groups.map((g) => [g.key, []]));
    for (const r of s.rows) under.get(r.group)?.push(r);
    const sum = (list) => s.compare ? list.reduce((t, r) => t + (r.change_kb ?? 0), 0) : null;
    return `<div class="scroll"><table>${headRow("省 / 卸貨碼頭")}${s.groups.map((g) => {
      const kids = under.get(g.key), open = OPEN_GROUPS.has(`${data.zone}|${g.key}`);
      // 「碼頭不明」下面只有 Kpler 的 Unknown 一項：不用展開，這一行自己就是那一項，點了圖上看它
      if (kids.length === 1 && kids[0].key.trim().toLowerCase() === "unknown") {
        return `<tr${pickAttr(kids[0], false)}>${cells(kids[0], `<span class="twist-gap"></span><b>${esc(g.key)}</b>`)}</tr>`;
      }
      return `<tr class="grp" data-group="${esc(g.key)}" title="點一下：展開或收起這個省的碼頭">${cells({ ...g, change_kb: sum(kids) },
          `<button type="button" class="twist" aria-expanded="${open}" aria-label="${esc(g.key)}的碼頭"></button><b>${esc(g.key)}</b><span class="muted gloss">${kids.length} 個碼頭</span>`)}</tr>`
        + kids.map((r) => `<tr class="pick child" data-parent="${esc(g.key)}" data-focus="${esc(r.key)}" data-grouped="0" tabindex="0"${open ? "" : " hidden"}
          title="點一下：圖上只看這個碼頭；再點一下看全部">${cells(r, label(r.key))}</tr>`).join("");
    }).join("")}${total}</table></div>`;
  };
  panel.innerHTML = `<h2>按${esc(s.groups ? "省和卸貨碼頭" : s.split_name)}
      ${s.stale ? `<span class="tag warn">這份是 ${esc(s.downloaded)} 下載的，比其他的舊</span>` : ""}</h2>
    <p class="sub">${s.derived && s.split === "crude_quality" ? "分類是平台從「按油種」「按品質」兩張表推的，推不出的列在「未歸類」。" : ""}${esc(CAVEATS[s.split] ?? "")} 按到港日期統計，未核實每筆狀態。歷史為下載日之前 ${s.past_days} 天（日均 ${kbd(s.arrived_kbd)} ${U.small}/日）；
      還沒到的按到港周分，下載日 ${esc(md(s.as_of))} 起每 7 天一周${firm.some((v) => v != null) ? "，表頭為全周已到加在途的比例，含未裝船的預排量只列在各行總數中" : "；和船貨狀態的表不是同一天下載的，沒法標每周裝船的比例"}。
      下載時間 ${esc(s.downloaded)}。</p>
    ${HOWTO[s.split] ? `<details class="howto"><summary class="muted">注意事項</summary><ul>${HOWTO[s.split].map((t) => `<li>${t}</li>`).join("")}</ul>${
      s.split === "grade" ? unspecWhy(s.generic_prefix ?? "unspec-") : ""}</details>` : ""}
    ${s.compare ? compareLine(s.compare) : ""}
    <div class="chart-bar">
      <div class="chart-left"><div class="tabs" role="group" aria-label="圖上看什麼">
        <button type="button" data-measure="amount" class="on">到港量</button><button type="button" data-measure="share">佔比</button></div>
        ${s.by_status ? segmented([["all", "全部", "已到、已裝船在途、正在裝、排期未裝的都畫"],
          ["scheduled", "去除\n排期未裝", "不畫排期未裝的（Kpler 的預報，幾天內常有三成以上整筆消失）；剩下已到、在途、正在裝的"],
          ["loading", "去除\n正在裝", "再去掉正在裝的；剩下已到和已裝船在途的"],
          ["transit", "去除\n在途", "再去掉已裝船在途的；只剩已到港的"]],
          cut, { attr: "data-cut", label: "圖上去掉哪幾類還沒到的貨", cls: "cut-tabs" }) : ""}</div>
      <div class="tabs quiet" role="group" aria-label="看多長時間" data-ranges hidden></div>
      <div class="tabs" role="group" aria-label="一根柱是多長時間">
        <button type="button" data-period="week" class="on">按周</button><button type="button" data-period="month">按月</button></div>
    </div>
    <div data-chart></div>
    <p class="muted" data-chart-note></p>
    ${s.groups ? tree() : detail}`;
  const slot = panel.querySelector("[data-chart]"), note = panel.querySelector("[data-chart-note]");
  const view = stackView(slot, { ranges: panel.querySelector("[data-ranges]") });      // 圖只建一次，之後每次狀態變了更新它
  const drawChart = () => {
    const single = Boolean(focus && !focus.grouped);          // 正在看某個碼頭（卸貨碼頭那張表），不是某個省
    const monthly = period === "month", { stacked, byKey } = byPeriod[period];
    const every = single ? byKey : stacked, data = every.map(cutBar), names = single ? rowSeries : series;
    const cutNote = CUT_NOTE[cut] ?? null;
    // rank：哪些項上色、什麼順序一直按全部的量定，換口徑時同一個國家顏色不變
    view.update(data, names, { share, monthly, rank: every, focus: focus?.name ?? null, focusLabel: focus ? plain(focus.name) : null,
      hideOther, labelOf: plain, neutral: single ? [] : s.neutral ?? [], onToggleOther: (hide) => { hideOther = hide; drawChart(); },
      // 點圖例換一項時留在原來的層級：看碼頭時圖例裡是碼頭，點了還是看碼頭（不然拿碼頭名去省的數裡找，整張圖是空的）
      onPick: (name) => {
        focus = name == null || focus?.name === name ? null : { name, grouped: !single };
        drawChart();
        // 從圖例換到另一個碼頭：它所在的省要開着，不然看不到選中的是哪一行。只在這裡開：切「佔比」「按月」重畫時不動，用戶收起的省不會自己彈開
        if (focus && !focus.grouped && groupOf?.[focus.name]) unfold(groupOf[focus.name], true);
      } });
    const past = stacked.filter((w) => !w.ahead).length, ahead = stacked.length - past, older = stacked.filter((w) => w.as_of).length;
    const shown = stacked.map(cutBar);                         // 圖下那句話照畫出來的說：去掉了還沒到的，就不再提斜紋的幾周
    const coming = shown.some((w) => w.ahead || Object.keys(w.aheadValues ?? {}).length);
    note.textContent = !stacked.length ? "" : monthly ? monthNote(shown, share, focus ? plain(focus.name) : null, Boolean(s.groups), cutNote)
      : `${share && focus ? "每個點" : "每根柱"}是 7 天，從下載日往兩邊數（和表裡的第 1 周、第 2 周是同一個分法）：往回 ${past} 周，往後 ${ahead} 周。`
      + (older ? `更早的 ${older} 周最新的表已經排不到，取自當時下載的表，之後 Kpler 的修訂沒有計入。` : "")
      + (share ? "現在看的是佔比：每一項佔那一周合計的百分之幾。" + (coming ? `${focus ? "虛線" : "斜紋"}的幾周還沒到，船少、又不全，佔比跳得很厲害，只看左邊${focus ? "實線" : "實心"}的幾周。` : "")
        : cutNote ? "" : "斜紋的幾周還沒到，越往後越不全（沒裝船的貨多半還沒出現），不要和左邊的柱比高矮。")
      + (cutNote ?? "")
      + (focus ? `現在只看「${plain(focus.name)}」；點圖例裡的「看全部」回到堆疊。` : s.groups ? TREE_HINT : "點圖例或表裡的一行，只看那一項。");
    panel.querySelectorAll("tr.grp").forEach((tr) => tr.classList.toggle("on", !!focus && focus.grouped && tr.dataset.group === focus.name));
    panel.querySelectorAll("[data-measure]").forEach((b) => b.classList.toggle("on", (b.dataset.measure === "share") === share));
    panel.querySelectorAll("[data-period]").forEach((b) => b.classList.toggle("on", b.dataset.period === period));
    panel.querySelectorAll("tr.pick").forEach((tr) => tr.classList.toggle("on", !!focus && tr.dataset.focus === focus.name && (tr.dataset.grouped === "1") === focus.grouped));
  };
  // 展開或收起一個省：只動表，不動圖
  const unfold = (group, open) => {
    const head = [...panel.querySelectorAll("tr.grp")].find((tr) => tr.dataset.group === group);
    if (!head) return;
    const id = `${data.zone}|${group}`;
    open ??= !OPEN_GROUPS.has(id);
    if (open) OPEN_GROUPS.add(id); else OPEN_GROUPS.delete(id);
    head.querySelector(".twist").setAttribute("aria-expanded", String(open));
    panel.querySelectorAll("tr.child").forEach((tr) => { if (tr.dataset.parent === group) tr.hidden = !open; });
  };
  panel.querySelectorAll("tr.grp").forEach((tr) => tr.addEventListener("click", () => unfold(tr.dataset.group)));
  const pick = (tr) => {
    const name = tr.dataset.focus, grouped = tr.dataset.grouped === "1";
    focus = focus && focus.name === name && focus.grouped === grouped ? null : { name, grouped };
    // 圖例的行數跟着變（看全部 ↔ 只看一項），表會被擠上擠下：把點的這一行留在鼠標底下，不然原地再點一次點到的是別的行
    const was = tr.getBoundingClientRect().top;
    drawChart();
    window.scrollBy(0, tr.getBoundingClientRect().top - was);
  };
  panel.querySelectorAll("[data-measure]").forEach((b) => b.addEventListener("click", () => {
    share = b.dataset.measure === "share";
    drawChart();
  }));
  panel.querySelectorAll("[data-period]").forEach((b) => b.addEventListener("click", () => {
    period = b.dataset.period;
    drawChart();
  }));
  panel.querySelectorAll("[data-cut]").forEach((b) => b.addEventListener("click", () => {
    if (!segPick(b)) return;                       // 滑塊滑過去；圖跟着換（只重畫圖，這一格不會被換掉）
    cut = b.dataset.cut;
    drawChart();
  }));
  panel.querySelectorAll("tr.pick").forEach((tr) => {
    tr.addEventListener("click", () => pick(tr));
    tr.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pick(tr); } });
  });
  drawChart();
}

function compareLine(c) {
  const change = c.now_kb - c.before_kb, r = c.revised;
  return `<p class="muted">和上一次下載（${esc(c.downloaded)}）比：${md(c.from)} 至 ${md(c.to)} 這段到港日，上次看是 ${wan(c.before_kb)} ${U.big}，
    現在 ${wan(c.now_kb)} ${U.big}（${signed(change / 10, 0)}）。${c.full_window ? "" : (c.cut_by === "now" ? "這次" : "上次") + "的表只排到 " + md(c.to) + "，之後的日子沒法比。"}
    ${r ? `上次下載前 7 天（${md(r.from)} 至 ${md(r.to)}）當時算已到 ${wan(r.before_kb)} ${U.big}，現在改成 ${wan(r.now_kb)} ${U.big}（${signed((r.now_kb - r.before_kb) / 10, 0)}）。` : ""}</p>`;
}

function mountStocks(panel, stocks) {
  const cn = stocks.china_onshore, cap = stocks.china_capacity, afloat = stocks.iran_afloat, iran = stocks.iran_onshore;
  if (!cn && !afloat && !iran) {
    panel.innerHTML = `<h2>配套：中國庫存和伊朗水上原油</h2>
      <p class="muted">還沒有導入。每周各下載一份：Oil Inventories（Locations 選 China）和 Cargo → Fleet metrics（Origins 選 Iran，Commodities on water），
        逐步操作見 docs/kpler數據獲取流程.txt 第八節。</p>`;
    return;
  }
  const yi = (kb) => kb == null ? "—" : num(kb / 100000, 2);                         // 千桶 → 億桶
  const rate = (now, then, days) => then == null ? "—" : signed((now - then) / days, 0);   // 千桶/日
  const card = (title, s, extra = "") => s ? `<div>${title}（${esc(md(s.date))} 那一周）<b>${yi(s.kb)} 億桶</b>
      4 周 ${s.kb_4w == null ? "—" : signed((s.kb - s.kb_4w) / 10, 0)} 萬桶（${rate(s.kb, s.kb_4w, 28)} 千桶/日），13 周 ${s.kb_13w == null ? "—" : signed((s.kb - s.kb_13w) / 10, 0)} 萬桶，
      比一年前 ${s.kb_52w == null ? "—" : signed((s.kb - s.kb_52w) / 10, 0)} 萬桶${extra}</div>` : "";
  panel.innerHTML = `<h2>配套：中國庫存和伊朗水上原油 <span class="muted">Kpler 周度，沒過完的這一周不算</span></h2>
    <p class="sub">中國岸上庫存和進口放一起看：同時參考加工量和其他進出流量，不能單憑庫存不變推斷進口油全部被加工。這裡不合成「實際加工量」，缺國產和管道油，算出來誤差太大。
      伊朗水上原油是按來源算的（裝着伊朗原油的船，不管在哪片海），Kpler 稱它是伊朗還能供多少的關鍵指標；伊朗岸上庫存是伊朗境內的罐。</p>
    <div class="stat">
      ${card("中國岸上原油庫存", cn, cn && cap && cap.kb > 0 ? `；庫容 ${yi(cap.kb)} 億桶，用了 ${pct(cn.kb / cap.kb)}` : "")}
      ${card("伊朗原油水上存量", afloat, afloat ? `；兩年內最高 ${yi(afloat.peak_kb)} 億桶（${esc(afloat.peak_date)}）` : "")}
      ${card("伊朗岸上原油庫存", iran)}
    </div><div id="arr-stock-charts"></div>`;
  const box = panel.querySelector("#arr-stock-charts");
  for (const [title, s] of [["中國岸上原油庫存", cn], ["伊朗原油水上存量", afloat]]) {
    if (!s) continue;
    box.insertAdjacentHTML("beforeend", `<p class="sub">${title}，最近兩年（千桶）</p>`);
    box.append(lineChart(s.history, { unit: "千桶", height: 180 }));
  }
}
