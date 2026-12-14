// 赴華到港：Kpler 到港表的最新一份快照。下載日之前是已到港，之後 4 周是在途（Kpler 預測），更遠的不全、另外列。
import { api } from "../../api.js";
import { arrivalBars } from "../../charts.js";
import { adminLink } from "../../site.js";
import { errorBox, esc, num, signed } from "../../ui.js";

// Kpler 的品質分類 → 中文。不在這裡的（油種名、港口名）照原樣顯示
const QUALITY = {
  "Light Sweet": "輕質低硫", "Light Sour": "輕質含硫", "Medium Sweet": "中質低硫", "Medium Sour": "中質含硫",
  "Heavy Sweet": "重質低硫", "Heavy Sour": "重質含硫", "Condensate": "凝析油", "Unknown": "未知",
};
const TOP = 15;                       // 列多的拆分（油種有九十個）先顯示前這麼多個
const wan = (kb) => kb == null ? "—" : num(kb / 10, 0);              // 千桶 → 萬桶
const pct = (v) => v == null ? "—" : num(v * 100, 1) + "%";
const md = (iso) => iso.slice(5);

export async function render(main) {
  let seq = 0;                        // 切換卸貨地時，後點的那個說了算：先發的請求晚回來不再往頁面上寫
  const draw = async (zone) => {
    const mine = ++seq;
    const data = await api("/arrivals" + (zone ? `?zone=${encodeURIComponent(zone)}` : ""));
    if (mine !== seq) return;
    if (!data.zones.length) {
      main.innerHTML = `<h2>赴華到港</h2>
        <div class="panel"><p class="muted">還沒有導入過 Kpler 的到港表。</p>
        <p class="sub">在 Kpler 終端 Cargo analytics → Flows：To 選 China，Imports，Crude/Co，<b>Predictive</b>，粒度 D（按日），日期 1 month，
          Split 分別選 Grades（油種）和 Crude quality（品質），各下載一份 Excel，文件名不要改，
          在${adminLink("import", "數據導入")}頁上傳或放進收件夾。逐步操作見 docs/kpler數據獲取流程.txt 第八節。</p></div>`;
      return;
    }
    // 上面的總覽用最新下載的那一份：只更新了其中一種拆分時，排在前面的可能是舊的
    const head = data.splits.find((s) => !s.stale) ?? data.splits[0], window = data.transit_window_days;
    if (!head) { main.innerHTML = '<h2>赴華到港</h2><div class="panel"><p class="muted">這個卸貨地的數據剛被撤銷，請重新整理。</p></div>'; return; }
    main.innerHTML = `<h2>赴華到港</h2>
      <p class="sub">Kpler 船舶跟蹤（Predictive 口徑）：下載日之前的是已到港，下載日當天和之後的是在途，到港日是 Kpler 預測的。
        在途只把未來 ${window} 天當正式數字；更遠的船多數還沒裝貨或目的地沒定，量偏低，另外列出。
        品質和油種照 Kpler 的原樣：Unknown、ME / Crude 這類泛稱不攤到別的類裡（伊朗油多半在裡面）。不進指標和信號。</p>
      ${data.zones.length > 1 ? `<div class="tabs" style="margin-bottom:12px">${data.zones.map((z) =>
        `<button data-zone="${esc(z.zone)}" class="${z.zone === data.zone ? "on" : ""}">${esc(z.zone)}</button>`).join("")}</div>` : ""}
      <div class="panel" id="arr-head"></div>
      ${data.splits.map((s, i) => `<div class="panel" data-split="${i}"></div>`).join("")}`;
    main.querySelectorAll("[data-zone]").forEach((b) => b.addEventListener("click", () => draw(b.dataset.zone)
      .catch((e) => { main.querySelector("#arr-head").innerHTML = errorBox(e); })));

    const top = main.querySelector("#arr-head");
    top.innerHTML = `<h2>${esc(data.zone)}：已到港和在途 <span class="muted">按${esc(head.split_name)}的表</span></h2>
      <div class="stat">
        <div>已到港（前 ${head.past_days} 天）<b>${wan(head.arrived_kb)} 萬桶</b>日均 ${num(head.arrived_kbd, 0)} 千桶/日</div>
        <div>在途（未來 ${head.transit_days} 天）<b>${wan(head.transit_kb)} 萬桶</b>日均 ${num(head.transit_kbd, 0)} 千桶/日</div>
        <div>更遠（${md(head.last_date)} 為止，不全）<b>${wan(head.beyond_kb)} 萬桶</b></div>
        <div>下載時間<b>${esc(head.downloaded)}</b>下載那台電腦的當地時間</div>
      </div>`;
    top.append(arrivalBars(head.daily));
    if (head.compare) top.insertAdjacentHTML("beforeend", compareLine(head.compare));

    data.splits.forEach((s, i) => mountSplit(main.querySelector(`[data-split="${i}"]`), s));
  };
  await draw(null);
}

function compareLine(c) {
  const change = c.now_kb - c.before_kb;
  return `<p class="muted">和上一次下載（${esc(c.downloaded)}）比：同一段到港日 ${md(c.from)} 至 ${md(c.to)}，上次看是 ${wan(c.before_kb)} 萬桶，
    現在 ${wan(c.now_kb)} 萬桶（${signed(change / 10, 0)}）。${c.full_window ? "" : (c.cut_by === "now" ? "這次" : "上次") + "的表只排到 " + md(c.to) + "，之後的日子沒法比。"}</p>`;
}

function mountSplit(panel, s) {
  const label = (key) => s.split === "crude_quality" && QUALITY[key] ? `${QUALITY[key]}<span class="muted"> ${esc(key)}</span>` : esc(key);
  const row = (r) => `<tr><td>${label(r.key)}</td>
    <td class="n">${wan(r.arrived_kb)}</td><td class="n">${pct(r.arrived_share)}</td>
    <td class="n">${wan(r.transit_kb)}</td><td class="n">${pct(r.transit_share)}</td>
    <td class="n muted">${wan(r.beyond_kb)}</td>
    ${s.compare ? `<td class="n">${r.change_kb ? signed(r.change_kb / 10, 0) : '<span class="muted">0</span>'}</td>` : ""}</tr>`;
  const headRow = `<tr><th>${esc(s.split_name)}</th><th class="n">已到港（萬桶）</th><th class="n">佔比</th>
    <th class="n">在途 ${s.transit_days} 天（萬桶）</th><th class="n">佔比</th><th class="n">更遠</th>
    ${s.compare ? `<th class="n" title="這次在途窗口裡、上次的表也排到的那段日子（${md(s.compare.from)} 至 ${md(s.compare.to)}），現在減上次">在途較上次（萬桶）</th>` : ""}</tr>`;
  const total = `<tr><td><b>合計${s.rows.length > TOP ? `（全部 ${s.rows.length} 個）` : ""}</b></td><td class="n"><b>${wan(s.arrived_kb)}</b></td><td class="n"></td>
    <td class="n"><b>${wan(s.transit_kb)}</b></td><td class="n"></td><td class="n muted">${wan(s.beyond_kb)}</td>
    ${s.compare ? `<td class="n"><b>${signed((s.compare.now_kb - s.compare.before_kb) / 10, 0)}</b></td>` : ""}</tr>`;
  const shown = s.rows.slice(0, TOP), rest = s.rows.slice(TOP);
  panel.innerHTML = `<h2>按${esc(s.split_name)}
      ${s.stale ? `<span class="tag warn">這份是 ${esc(s.as_of)} 下載的，比其他的舊</span>` : ""}</h2>
    <p class="sub">${s.rows.length} 個${esc(s.split_name)}，按已到港加在途的量排。下載時間 ${esc(s.downloaded)}。</p>
    <div class="scroll"><table>${headRow}${shown.map(row).join("")}${total}</table></div>
    ${rest.length ? `<details><summary class="muted">其餘 ${rest.length} 個</summary>
      <div class="scroll"><table>${headRow}${rest.map(row).join("")}</table></div></details>` : ""}`;
}
