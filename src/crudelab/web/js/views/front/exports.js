// 全球出口：Kpler 按裝貨國的原油出口，月、周、現在三層並排。口徑見 export_flows.py 開頭。
import { api } from "../../api.js";
import { monthWeekChart } from "../../charts.js";
import { adminLink } from "../../site.js";
import { esc, num, signed } from "../../ui.js";

const kbd = (v) => v == null ? "—" : num(v, 0);
const md = (iso) => iso ? iso.slice(5) : "—";
const diff = (a, b) => a == null || b == null ? null : a - b;
// 變化：數值加百分比；基數太小（不到 50 千桶/日）不給百分比
const change = (a, b) => {
  const d = diff(a, b);
  if (d == null) return '<td class="n muted">—</td>';
  const pct = b >= 50 ? `<span class="muted"> ${signed(d / b * 100, 0)}%</span>` : "";
  return `<td class="n">${signed(d, 0)}${pct}</td>`;                 // 不上紅綠：出口多了少了本身不分好壞
};

export async function render(main) {
  const data = await api("/export-flows");
  if (!data.has_data) {
    main.innerHTML = `<h2>全球出口</h2><div class="panel"><p class="muted">還沒有導入過 Kpler 的出口表。</p>
      <p class="sub">在 Kpler 終端 Cargo → Flows：From、To 都選 World，Exports，Crude/Co，Actual，Split 選 Origin countries，
        粒度 Monthly 和 Weekly 各下載一份，在${adminLink("import", "數據導入")}頁上傳。該下哪些、上次哪天下的，看那一頁的「Kpler 下載清單」。</p></div>`;
    return;
  }
  const w = data.world, any = w ?? data.regions[0]?.total;
  const month = any?.month_date ? `${Number(any.month_date.slice(5, 7))} 月` : "上月";
  main.innerHTML = `<h2>全球出口</h2>
    <p class="sub">Kpler 船舶跟蹤，海運原油和凝析油，按裝貨國，千桶/日。三層各管一件事：
      <b>月度</b>是定論，和 IEA、OPEC 月報對照用它；<b>近 ${data.average_weeks} 周</b>看趨勢，不含最新那一周；
      <b>最新一周</b>還沒統計全，多半會被 Kpler 往上改（見過一次少一成半），只當參考。
      周度和月度是同一套數，但一周跨兩個月切不準，兩邊會差 1%–4%，以月度為準。不進指標和信號。</p>
    ${!data.has_weekly ? '<div class="msg warn">還沒有導入周度的出口表（同一個頁面把粒度從 M 改成 W 再下一份），所以只有月度。</div>' : ""}
    ${!data.has_monthly ? '<div class="msg warn">還沒有導入月度的出口表，所以只有周度。</div>' : ""}
    <div class="panel" id="exp-world"></div>
    <div class="panel"><h2>各國 <span class="muted">點一行看走勢</span></h2>
      <p class="sub">${month}是 ${esc((any?.month_date ?? "").slice(0, 7))} 整月；近 ${data.average_weeks} 周是 ${esc(md(any?.four_from))} 至 ${esc(md(any?.four_to))} 開始的四周；
        最新一周從 ${esc(md(any?.latest_date))} 開始。小計按地區，不按 OPEC+（配額管產量不管出口，哈薩克的油從俄羅斯港口裝、算在俄羅斯）。
        中東這一組裡阿曼和阿聯酋富查伊拉的油不經過霍爾木茲。「轉運地」那幾個國家裝的多是別國的油，是平台的判斷。
        全球合計含平台沒單獨列的八十多個小國和來源不明，所以比各組加起來多。</p>
      <div class="scroll"><table id="exp-table">
        <tr><th>國家</th><th class="n">${month}（月度）</th><th class="n">近 ${data.average_weeks} 周</th><th class="n">比${month}</th>
          <th class="n">比去年同期四周</th><th class="n">最新一周（未齊）</th></tr>
        ${data.regions.map((g, gi) => `
          <tr class="group"><td><b>${esc(g.name)}</b></td>${cells(g.total, true)}</tr>
          ${g.rows.map((r, ri) => `<tr class="pick" data-row="${gi}:${ri}" style="cursor:pointer"><td>　${esc(r.name)}
            ${r.noisy ? `<span class="tag warn" title="最近兩年單周標準差是均值的 ${num(r.noise * 100, 0)}%，單周和最新一周幾乎沒法看，只看近 ${data.average_weeks} 周和月度">單周噪音大</span>` : ""}</td>${cells(r)}</tr>
            <tr hidden data-chart="${gi}:${ri}"><td colspan="6"></td></tr>`).join("")}`).join("")}
        ${w ? `<tr class="group"><td><b>全球合計</b></td>${cells(w, true)}</tr>` : ""}
      </table></div></div>`;
  if (w) mountWorld(main.querySelector("#exp-world"), w, data, month); else main.querySelector("#exp-world").remove();
  main.querySelectorAll("tr.pick").forEach((tr) => tr.addEventListener("click", () => {
    const [gi, ri] = tr.dataset.row.split(":").map(Number), row = data.regions[gi].rows[ri];
    const slot = main.querySelector(`[data-chart="${tr.dataset.row}"]`);
    slot.hidden = !slot.hidden;
    if (!slot.hidden && !slot.dataset.drawn) { slot.dataset.drawn = "1"; slot.firstElementChild.append(chartOf(row)); }
  }));
}

const chartOf = (r) => monthWeekChart(r.monthly, r.rolling, r.latest == null ? null : { date: r.latest_date, value: r.latest });

function cells(r, bold = false) {
  const b = (t) => bold ? `<b>${t}</b>` : t;
  return `<td class="n">${b(kbd(r.month))}</td><td class="n">${b(kbd(r.four))}</td>${change(r.four, r.month)}${change(r.four, r.four_year_ago)}
    <td class="n muted">${kbd(r.latest)}</td>`;
}

function mountWorld(panel, w, data, month) {
  const vsMonth = diff(w.four, w.month), vsYear = diff(w.four, w.four_year_ago);
  panel.innerHTML = `<h2>全球合計</h2>
    <div class="stat">
      <div>${month}（月度，定論）<b>${kbd(w.month)} 千桶/日</b>去年同月 ${kbd(w.month_year_ago)}</div>
      <div>近 ${data.average_weeks} 周平均<b>${kbd(w.four)} 千桶/日</b>比${month} ${vsMonth == null ? "—" : signed(vsMonth, 0)}；比去年同期四周 ${vsYear == null ? "—" : signed(vsYear, 0)}</div>
      <div>最新一周（${esc(md(w.latest_date))} 起，未齊）<b>${kbd(w.latest)} 千桶/日</b>還會被往上改，別和前面兩個數直接比</div>
    </div>`;
  panel.append(chartOf(w));
}
