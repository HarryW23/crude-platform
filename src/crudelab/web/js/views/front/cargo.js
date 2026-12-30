// 「赴華到港」頁的三個分頁（到港總量與結構、逐筆船貨、山東供需）和後兩個分頁的內容。
// 逐筆船貨是最新一次下載的 Kpler 逐筆清單（和那次的到港表逐日核對過），在同一次下載裡交叉篩選。
// 數據來自 /api/arrivals 的 cargo、shandong。
import { adminLink } from "../../site.js";
import { esc, num, signed } from "../../ui.js";

const STATES = new Map([["Delivered", "已到港"], ["In Transit", "在途"], ["Loading", "裝船中"], ["Scheduled", "排期未裝"]]);
const fields = { status: "狀態", grade: "油種", quality: "品質", origin: "來源國", province: "省份",
  port: "目的港", terminal: "碼頭", sources: "貨量來歷" };
const names = { ...fields, vessel: "船名", imo: "IMO", day: "到港日", barrels: "桶數" };
const value = (r, k) => r[k] || "未知";
// 來源國、目的港、碼頭顯示中文名（服務器給的對照：Kpler 的原名 → 中文）。數據、篩選用的值都還是原名，只是顯示換了；
// 對照裡沒有的照原樣顯示英文
let zh = {};
const shown = (k, v) => k === "status" ? STATES.get(v) : zh[k]?.[v] ?? (v || "未知");
const display = (k, v) => esc(shown(k, v));
// 明細表裡：中文名，鼠標停上去看得到 Kpler 的原名（要回 Kpler 裡對的時候用）
const named = (k, v) => zh[k]?.[v] ? `<span title="${esc(v)}">${esc(zh[k][v])}</span>` : esc(v || "未知");
const byName = new Intl.Collator("zh");
const amount = (b) => num(b / 10000, 2);
const change = (r) => r.new ? "新增" : Object.entries(r.before)
  .map(([k, v]) => names[k] + "原為 " + (k === "barrels" ? amount(v) + " 萬桶" : display(k, v))).join("、") || "—";

// 用戶自己點過的分頁：換卸貨地、換單位重畫時留在那裡。沒點過就開第一個（到港總量與結構），和菜單裡的順序一樣
// （原來有逐筆清單時先開逐筆船貨；2026-12-30 他導入清單後發現默認進了第二頁，讓改成一律第一頁）
let chosen = null;

export function research(main, data) {
  const flows = main.querySelector("#flows");
  const c = data.cargo;
  main.querySelector("#research").innerHTML = `
    <div class="tabs" style="margin:12px 0 16px">
      <button data-view="flows">到港總量與結構</button>
      <button data-view="cargo">逐筆船貨${c ? " · " + c.rows.length : " · 待導入"}</button>
      <button data-view="sd">山東供需</button>
    </div>
    <section id="cargo" hidden></section><section id="sd" hidden></section>`;
  const buttons = main.querySelectorAll("[data-view]");
  function select(id) {
    buttons.forEach((b) => b.classList.toggle("on", b.dataset.view === id));
    for (const view of [flows, main.querySelector("#cargo"), main.querySelector("#sd")]) view.hidden = view.id !== id;
  }
  buttons.forEach((b) => b.addEventListener("click", () => { chosen = b.dataset.view; select(chosen); }));
  board(main.querySelector("#cargo"), c);
  shandong(main.querySelector("#sd"), data.shandong);
  if (chosen === "cargo" && !c) chosen = null;          // 逐筆船貨被清掉了：不停在空分頁
  select(chosen ?? "flows");
}

function board(el, c) {
  if (!c) {
    el.innerHTML = `<div class="panel"><h2>尚未導入逐筆清單</h2>
      <p class="sub">到${adminLink("import", "數據導入")}先傳「按船貨狀態」的到港日表，再傳同一次下載的 Kpler 逐筆清單（export.xlsx）。</p></div>`;
    return;
  }
  zh = c.names ?? {};
  const filters = Object.entries(fields).map(([k, label]) => {
    const options = [...new Set(c.rows.map((r) => value(r, k)))].sort();
    if (zh[k]) options.sort((a, b) => byName.compare(shown(k, a), shown(k, b)));       // 換成中文名的，按中文名排
    return `<label>${label} <select data-field="${k}"><option value="">全部</option>
      ${options.map((v) => `<option value="${esc(v)}">${display(k, v)}</option>`).join("")}</select></label>`;
  }).join("");
  el.innerHTML = `<div class="panel"><h2>赴華原油逐筆 <span class="muted">${esc(c.downloaded)} 下載 · ${esc(c.from)} 至 ${esc(c.to)}</span></h2>
    ${c.gaps.length ? `<p class="sub"><span class="tag warn">${c.gaps.map(([a, b]) => a === b ? a : a + " 至 " + b).join("、")} 這次沒有導入清單</span></p>` : ""}
    <div class="cargo-filters">${filters}
      <label>到港窗口 <select id="window"><option value="">全部日期</option><option value="-7">近 7 日已到</option>
        ${[7,14,30].map((d) => `<option value="${d}">未來 ${d} 日在途</option>`).join("")}
        <option value="late">在途 · 到港日已過</option></select></label>
      <label>船舶或分貨<input type="search" aria-label="船名、IMO 或貨號" placeholder="船名、IMO 或貨號" id="lookup"></label>
      <button class="btn" id="clear">重設</button>
    </div><div class="stat" id="totals" aria-live="polite" style="margin-top:18px"></div>
    </div>
    <div class="panel" data-anchor="cargo_mix"><div class="row"><h2>供應結構</h2><label>按 <select id="group">
    ${Object.entries(fields).filter(([k]) => k !== "status").map(([k, label]) => `<option value="${k}">${label}</option>`).join("")}
    </select> 匯總</label><span class="muted">點名稱篩選下方明細</span></div><div class="scroll" id="pivot"></div></div>
    <div class="panel" data-anchor="cargo_lines"><h2>逐筆明細 <span class="muted">${c.previous ? `對比 ${esc(c.previous)} 下載` : "首次下載"}</span></h2>
    <div class="scroll" id="lines"></div><div id="pages" class="row" style="margin-top:12px"></div>
    ${c.missing.length ? `<details><summary>上次有、這次清單裡沒有 ${c.missing.length} 筆</summary>
      <div class="scroll"><table><tr><th>貨號</th><th>船名</th><th>原狀態</th><th>油種</th><th>萬桶</th><th>原到港日</th><th>原目的港</th></tr>
      ${c.missing.map((r) => `<tr><td>${esc(r.id)}</td><td>${esc(r.vessel)}</td><td>${display("status",r.status)}</td>
      <td>${esc(r.grade)}</td><td>${amount(r.barrels)}</td><td>${esc(r.day)}</td><td>${named("port", value(r,"port"))}</td></tr>`).join("")}</table></div></details>` : ""}
    </div>`;
  const by = (s) => el.querySelector(s);
  const selects = [...el.querySelectorAll("[data-field]")];
  const base = Date.parse(c.as_of);
  function inWindow(r, window) {
    if (!window) return true;
    const days = (Date.parse(r.day) - base) / 86400000;        // 離下載日幾天（清單裡每筆都有到港日）
    if (window === "-7") return r.status === "Delivered" && days > -7 && days <= 0;
    if (r.status !== "In Transit") return false;
    if (window === "late") return days < 0;
    return days >= 0 && days < Number(window);
  }
  function refresh() {
    const q = by("#lookup").value.trim().toLowerCase(), group = by("#group").value, range = by("#window").value;
    const rows = c.rows.filter((r) => selects.every((s) => !s.value || value(r, s.dataset.field) === s.value)
      && inWindow(r, range) && [r.id, r.imo, r.vessel].some((v) => v.toLowerCase().includes(q)))
      .sort((a,b) => a.day.localeCompare(b.day));
    const groups = new Map(), totals = new Map();
    for (const r of rows) {
      const key = value(r, group);
      if (!groups.has(key)) groups.set(key, new Map());
      for (const m of [groups.get(key), totals]) m.set(r.status, (m.get(r.status) || 0) + r.barrels);
    }
    by("#totals").innerHTML = `<div>符合條件<b>${rows.length} 筆</b></div>` +
      [...STATES].map(([key,label]) => `<div>${label} · 萬桶<b>${amount(totals.get(key) || 0)}</b></div>`).join("");
    const size = (m) => (m.get("Delivered") || 0) + (m.get("In Transit") || 0);
    const max = Math.max(1, ...[...groups.values()].map(size));
    by("#pivot").innerHTML = !rows.length ? "<p>沒有符合條件的分貨。</p>" : `<table><tr><th>${fields[group]}</th><th>已到＋在途 · 萬桶</th>
      ${[...STATES.values()].map((label) => `<th class="n">${label}</th>`).join("")}</tr>
      ${[...groups].sort((a,b) => size(b[1])-size(a[1])).map(([k,m]) =>
        `<tr><td><button class="btn" data-pick="${esc(k)}">${display(group, k)}</button></td>
        <td class="cargo-share"><span class="cargo-bar"><i style="width:${100*size(m)/max}%"></i></span>${amount(size(m))}</td>
        ${[...STATES.keys()].map((s) => `<td class="n">${amount(m.get(s) || 0)}</td>`).join("")}</tr>`).join("")}</table>`;
    el.querySelectorAll("[data-pick]").forEach((b) => b.addEventListener("click", () => {
      by(`[data-field="${group}"]`).value = b.dataset.pick; refresh();
    }));
    function page(n) {
      const limit = 50;
      by("#lines").innerHTML = `<table><tr><th>到港日</th><th>船名 / IMO</th><th>狀態</th><th class="n">萬桶</th><th class="n">萬噸</th>
        <th>油種 / 品質</th><th>來源</th><th>省份 / 目的港 / 碼頭</th><th>貨量來歷</th><th>貨號</th><th>較上次</th></tr>
        ${rows.slice(n*limit,(n+1)*limit).map((r) => `<tr><td class="nw">${esc(r.day)}</td>
        <td>${esc(r.vessel)}<br>${esc(r.imo)}</td><td>${display("status",r.status)}</td><td class="n">${amount(r.barrels)}</td>
        <td class="n">${amount(r.tonnes)}</td>
        <td>${esc(value(r,"grade"))}<br>${esc(value(r,"quality"))}</td><td>${named("origin", value(r,"origin"))}</td>
        <td>${esc(r.province)} · ${named("port", value(r,"port"))}<br>${named("terminal", value(r,"terminal"))}</td>
        <td>${esc(value(r,"sources"))}</td><td>${esc(r.id)}</td><td>${change(r)}</td></tr>`).join("")}</table>`;
      by("#pages").innerHTML = rows.length > limit ? `<button class="btn" id="prev" ${n ? "" : "disabled"}>上一頁</button>
        第 ${n+1} / ${Math.ceil(rows.length/limit)} 頁<button class="btn" id="next" ${(n+1)*limit >= rows.length ? "disabled" : ""}>下一頁</button>` : "";
      by("#prev")?.addEventListener("click", () => page(n - 1));
      by("#next")?.addEventListener("click", () => page(n + 1));
    }
    page(0);
  }
  el.querySelectorAll("select,input").forEach((input) => input.addEventListener("input", refresh));
  by("#clear").addEventListener("click", () => {
    for (const s of [...selects, by("#window"), by("#lookup")]) s.value = "";
    refresh();
  });
  refresh();
}

function shandong(el, {metrics, supply}) {
  const labels = [
    ["CN_SD_TEAPOT_RUNS", "地煉加工量", "萬噸／周"], ["CN_SD_TEAPOT_UTIL", "地煉開工率", "%"],
    ["CN_SD_MAJOR_UTIL", "主營開工率", "%"], ["CN_PORT_CRUDE_SD", "港口原油庫存", "萬噸"],
    ["CN_SD_TEAPOT_TANK", "地煉原油庫容率", "%"],
  ];
  // 有千噸版的碼頭表時後端給的是千噸（和下面的加工量、港口庫存同是萬噸），否則千桶
  el.innerHTML = `<div class="panel" data-anchor="sd_supply"><h2>山東港口供應 <span class="muted">${supply?.unit === "kt" ? "萬噸" : "萬桶"} · 按卸貨碼頭</span></h2>
    ${supply ? `<p class="sub">全國碼頭表 #${supply.batch} · ${esc(supply.downloaded)}。按日期劃分，預排包含未裝船；未分省不攤入山東。</p>
      <div class="scroll"><table><tr><th>到港窗口</th><th>日期口徑</th><th class="n">歸入山東</th><th class="n">全國未分省</th><th class="n">全國合計</th><th class="n">全國可分省比例</th></tr>
      ${supply.windows.map((w) => `<tr><td>${w.start} 至 ${w.end}</td><td>${w.forecast ? "預排" : "歷史"}</td>
        <td class="n">${num(w.sd/10,1)}</td><td class="n">${num(w.unmapped/10,1)}</td><td class="n">${num(w.total/10,1)}</td>
        <td class="n">${w.total ? num(100*(1-w.unmapped/w.total),1)+"%" : "—"}</td></tr>`).join("")}</table></div>
        <p class="muted">未來碼頭未定時，已歸入山東的量偏低。零筆已識別不代表沒有船赴山東。</p>` :
      "<p>等待到港數據：導入按船貨狀態的日表和同一次下載的逐筆清單之後，這裡按卸貨碼頭歸省。</p>"}</div>
    <div class="panel" data-anchor="sd_refining"><h2>煉廠需求與庫存</h2><div class="scroll"><table><tr><th>觀測項</th><th>最新日期</th><th class="n">最新值</th><th class="n">七天前</th><th class="n">周變化</th></tr>
    ${labels.map(([code,label,unit]) => {
      const m = metrics[code], pct = unit === "%";
      return `<tr><td>${label}（${unit}）<br><span class="muted">${code}</span></td><td>${m?.date || "待導入"}</td>
      <td class="n">${num(m?.value)}</td><td class="n">${num(m?.prior)}</td>
      <td class="n">${m?.prior == null ? "—" : signed(m.value - m.prior) + (pct ? " 個百分點" : "")}</td></tr>`;
    }).join("")}</table></div>
    <p class="sub">各序列按自身最新觀測日對比，七天前無值就留空。港口來貨含主營、轉運和庫存，地煉加工量僅涵蓋獨立煉廠。缺少管輸、跨區調撥及完整加工量，暫不計算淨缺口。</p></div>`;
}
