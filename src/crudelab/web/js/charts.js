// 圖表。全部按容器的實際像素寬度繪製（寬度變了會重畫），所以文字大小不隨圖表縮放。
// 配色：
//   單序列走勢               --series-1
//   正負兩極（瀑布、平衡柱） --series-1 為正 / 加項，--series-2 為負 / 減項，小計與合計用中性灰
//   季節性                   當前值 --series-1；歷史區間與均值用中性灰（它們是背景參照，不是另一個類別）
//   散點                     歷史樣本中性灰，最新一點 --series-2，擬合線 --series-1
//   期貨曲線                 今天 --series-1 實線；1 周前 --series-2 虛線；1 個月前中性灰點線
//   到港柱                   已到 --series-1 實心；已裝船在途同色斜紋（和 Kpler 圖上一樣）；排期未裝中性灰斜紋；7 天平均 --series-2 線
//   堆疊柱（各項分色）       最多 16 項，依次 --stack-1 … --stack-16（Tableau 10 去灰，加 Tableau 20 的 7 個配對色）；哪些項上色、
//                            什麼順序見 stackModel。其餘合成「其他」，用很淺的 --other-fill，退在背景裡；還沒到的同色斜紋
// 數值一律同時用文字或提示標出，不只靠顏色區分。
import { esc, num } from "./ui.js";

// 建一個隨容器寬度重畫的圖表容器。draw(box, width) 負責填內容。
function responsive(draw, minWidth = 320) {
  const box = document.createElement("div");
  box.className = "chart";
  let last = 0;
  new ResizeObserver(() => {
    const width = Math.max(Math.floor(box.clientWidth), minWidth);
    if (width !== last) { last = width; draw(box, width); }
  }).observe(box);
  return box;
}

function empty(message) {
  const box = document.createElement("div");
  box.className = "chart";
  box.innerHTML = `<p class="muted">${esc(message)}</p>`;
  return box;
}

function scale(values, pad = 0.06) {
  let lo = Math.min(...values), hi = Math.max(...values);
  if (lo === hi) { lo -= 1; hi += 1; }
  const margin = (hi - lo) * pad;
  return [lo - margin, hi + margin];
}

// 數值範圍大時不顯示小數，避免軸標籤過長
const axisDigits = (lo, hi) => Math.max(Math.abs(lo), Math.abs(hi)) >= 200 ? 0 : 2;

function ticks(lo, hi, count = 4) {
  return Array.from({ length: count + 1 }, (_, i) => lo + (hi - lo) * i / count);
}

// 豎線旁邊的那行字放哪邊：平時在線的右邊；線太靠右、字會伸出圖外時放到左邊
const beside = (x, width, room = 150) => x > width - room ? `x="${x - 5}" text-anchor="end"` : `x="${x + 5}"`;

function placeTip(tip, box, x, y) {
  tip.hidden = false;
  tip.style.left = `${Math.min(Math.max(x - tip.offsetWidth / 2, 0), box.clientWidth - tip.offsetWidth)}px`;
  tip.style.top = `${Math.max(y - tip.offsetHeight - 10, 0)}px`;
}

// ------------------------------ 走勢線 ------------------------------
// points: [{date, value}]；markers: [{date, label}] 畫成豎虛線（例如換月日），提示框裡也會寫出來
export function lineChart(points, { unit = "", height = 240, markers = [] } = {}) {
  if (points.length < 2) return empty("數據點不足，無法畫圖。");
  return responsive((box, W) => {
    const H = height, L = 66, R = 14, T = 14, B = 26;
    const [lo, hi] = scale(points.map((p) => p.value)), d = axisDigits(lo, hi);
    const x = (i) => L + (W - L - R) * i / (points.length - 1);
    const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join("");
    const at = Object.fromEntries(points.map((p, i) => [p.date, i]));
    const marks = {};
    for (const m of markers) {                 // 標記日當天沒有數據點時，標在之後的第一個數據點上
      const hit = points.find((p) => p.date >= m.date);
      if (hit && (hit.date === m.date || at[hit.date] > 0)) (marks[hit.date] ??= []).push(m.label);
    }
    box.innerHTML = `<svg width="${W}" height="${H}" role="img" aria-label="走勢圖，${points[0].date} 至 ${points.at(-1).date}">
        ${Object.keys(marks).map((d) => `<line x1="${x(at[d])}" x2="${x(at[d])}" y1="${T}" y2="${H - B}" stroke="var(--neutral-bar)" stroke-dasharray="2 3" opacity="0.6"/>`).join("")}
        ${ticks(lo, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, d)}</text>`).join("")}
        ${lo < 0 && hi > 0 ? `<line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--axis)"/>` : ""}
        <path d="${path}" fill="none" stroke="var(--series-1)" stroke-width="2" stroke-linejoin="round"/>
        <line class="cross" y1="${T}" y2="${H - B}" stroke="var(--axis)" visibility="hidden"/>
        <circle class="dot" r="4" fill="var(--series-1)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>
        <text x="${L}" y="${H - 7}">${points[0].date}</text>
        <text x="${W - R}" y="${H - 7}" text-anchor="end">${points.at(-1).date}</text>
        <text x="${W - R}" y="${T - 3}" text-anchor="end">${esc(unit)}</text>
        <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg><div class="tip" hidden></div>`;
    const cross = box.querySelector(".cross"), dot = box.querySelector(".dot"), tip = box.querySelector(".tip");
    const hit = box.querySelector(".hit");
    hit.addEventListener("pointermove", (ev) => {
      const px = ev.clientX - box.getBoundingClientRect().left;
      const i = Math.max(0, Math.min(points.length - 1, Math.round((px - L) / (W - L - R) * (points.length - 1))));
      const p = points[i];
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", x(i)); dot.setAttribute("cy", y(p.value)); dot.setAttribute("visibility", "visible");
      tip.innerHTML = `${p.date}　<b>${num(p.value)}</b> ${esc(unit)}` +
        (marks[p.date] ? `<br><span class="muted">${esc(marks[p.date].join("、"))}</span>` : "");
      placeTip(tip, box, x(i), y(p.value));
    });
    hit.addEventListener("pointerleave", () => {
      cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true;
    });
  });
}

// ------------------------------ 瀑布（毛利拆解） ------------------------------
// components: [{label, sign, category, value}]。加項向右、減項向左，小計與合計從零起算。
export function waterfall(components, { unit = "" } = {}) {
  if (components.some((c) => c.value == null)) return empty("有項目缺值，無法畫拆解圖。缺的項目見下表。");
  const rows = [];
  let running = 0;
  for (const c of components) {
    const total = c.category === "subtotal" || c.category === "total";
    const to = total ? c.value : running + c.sign * c.value;
    rows.push({ ...c, from: total ? 0 : running, to, shown: total ? c.value : c.sign * c.value,
                fill: total ? "var(--neutral-bar)" : c.sign > 0 ? "var(--series-1)" : "var(--series-2)" });
    running = to;
  }
  const lo = Math.min(0, ...rows.map((r) => Math.min(r.from, r.to)));
  const hi = Math.max(0, ...rows.map((r) => Math.max(r.from, r.to)));
  return responsive((box, W) => {
    const rowH = 30, L = 150, R = 78, T = 4, H = T + rows.length * rowH + 4;
    const x = (v) => L + (W - L - R) * (v - lo) / ((hi - lo) || 1);
    box.innerHTML = `<div class="legend"><span><i style="background:var(--series-1)"></i>加項</span>
        <span><i style="background:var(--series-2)"></i>減項</span>
        <span><i style="background:var(--neutral-bar)"></i>小計 / 毛利</span><span>${esc(unit)}</span></div>
      <svg width="${W}" height="${H}" role="img" aria-label="毛利拆解">
        <line x1="${x(0)}" x2="${x(0)}" y1="${T}" y2="${H - 4}" stroke="var(--axis)"/>
        ${rows.map((r, i) => {
          const y0 = T + i * rowH + 6, a = Math.min(x(r.from), x(r.to)), w = Math.max(Math.abs(x(r.to) - x(r.from)), 1);
          return `<g><title>${esc(r.label)}：${num(r.shown)} ${esc(unit)}</title>
            <text x="${L - 10}" y="${y0 + 13}" text-anchor="end" style="fill:var(--ink-2)">${esc(r.label)}</text>
            <rect x="${a}" y="${y0}" width="${w}" height="${rowH - 12}" rx="3" fill="${r.fill}"/>
            <text x="${a + w + 8}" y="${y0 + 13}" style="fill:var(--ink)">${num(r.shown, 0)}</text>
            ${i < rows.length - 1 && r.category !== "total" ? `<line x1="${x(r.to)}" x2="${x(r.to)}" y1="${y0 + rowH - 12}" y2="${y0 + rowH}" stroke="var(--axis)"/>` : ""}</g>`;
        }).join("")}</svg>`;
  });
}

// ------------------------------ 正負柱（各期平衡） ------------------------------
// bars: [{label, value, base, forecast}]。base 與 value 不同時畫一條細線標出基準位置。
export function balanceBars(bars, { unit = "", height = 220 } = {}) {
  const usable = bars.filter((b) => b.value != null);
  if (!usable.length) return empty("沒有可以畫的期間。");
  return responsive((box, W) => {
    const H = height, L = 66, R = 10, T = 22, B = 38;
    const all = usable.flatMap((b) => [b.value, b.base ?? b.value, 0]);
    const [lo, hi] = scale(all, 0.1), d = axisDigits(lo, hi);
    const slot = (W - L - R) / bars.length, bw = Math.min(Math.max(slot - 6, 4), 46);
    const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const firstForecast = bars.findIndex((b) => b.forecast);
    box.innerHTML = `<div class="legend"><span><i style="background:var(--series-1)"></i>累庫（供應 > 需求）</span>
        <span><i style="background:var(--series-2)"></i>去庫</span>
        ${bars.some((b) => b.base != null && b.base !== b.value) ? '<span><i style="background:var(--ink);height:2px;vertical-align:3px"></i>基準</span>' : ""}
        <span>${esc(unit)}</span></div>
      <svg width="${W}" height="${H}" role="img" aria-label="各期平衡">
        ${firstForecast >= 0 ? `<rect x="${L + slot * firstForecast}" y="${T - 14}" width="${W - R - L - slot * firstForecast}" height="${H - T - B + 14}" fill="var(--soft)"/>
          <text x="${L + slot * firstForecast + 6}" y="${T - 3}">預測期</text>` : ""}
        ${ticks(lo, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, d)}</text>`).join("")}
        <line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--axis)"/>
        ${bars.map((b, i) => {
          const cx = L + slot * (i + 0.5);
          const label = i % Math.ceil(bars.length / Math.max(Math.floor((W - L - R) / 62), 1)) === 0
            ? `<text x="${cx}" y="${H - B + 16}" text-anchor="middle">${esc(b.label)}</text>` : "";
          if (b.value == null) return label;
          const top = Math.min(y(b.value), y(0)), h = Math.max(Math.abs(y(b.value) - y(0)), 1);
          return `<g><title>${esc(b.label)}：${num(b.value)} ${esc(unit)}${b.base != null && b.base !== b.value ? `（基準 ${num(b.base)}）` : ""}</title>
            <rect x="${cx - bw / 2}" y="${top}" width="${bw}" height="${h}" rx="3" fill="${b.value >= 0 ? "var(--series-1)" : "var(--series-2)"}"/>
            ${b.base != null && b.base !== b.value ? `<line x1="${cx - bw / 2 - 2}" x2="${cx + bw / 2 + 2}" y1="${y(b.base)}" y2="${y(b.base)}" stroke="var(--ink)" stroke-width="2"/>` : ""}</g>${label}`;
        }).join("")}</svg>`;
  });
}

// ------------------------------ 到港柱（按日：已到、已裝船在途、排期未裝） ------------------------------
// 到港量的叫法：平時是桶；赴華到港頁切到千噸版的表時換成噸（views/front/arrivals.js 在畫之前設好）。
// 數本身不用換算：千桶、千噸除以 10 就是萬桶、萬噸
export const quantity = { big: "萬桶", small: "千桶" };

// bars: [{date, delivered, loaded, planned, forecast}]（千桶，或千噸）。還沒到的畫成斜紋，並標出從哪天起還沒到；疊一條 7 天滾動平均。
// 平時頁面上這張圖是 dailychart.js 用 ECharts 畫的（能縮放拖動，鼠標停上去出當天的數）；下面是兩種畫法共用的算法，
// 和圖表庫載入不了時用的 SVG 畫法。
// 每天一根柱，從下往上疊：已到、已裝船在途、排期未裝；沒有船貨狀態的表只分得出已到和 Kpler 預測
const ARRIVAL_KINDS = [["delivered", "已到"], ["loaded", "已裝船在途"], ["forecast", "在途（Kpler 預測，分不出裝船沒有）"], ["planned", "排期未裝"]];
const ARRIVAL_SWATCH = { delivered: "background:var(--series-1)",
  loaded: "background:repeating-linear-gradient(45deg,var(--series-1) 0 2px,transparent 2px 4px)",
  forecast: "background:repeating-linear-gradient(45deg,var(--series-1) 0 2px,transparent 2px 4px)",
  planned: "background:repeating-linear-gradient(45deg,var(--neutral-bar) 0 2px,transparent 2px 4px)" };
const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

// kinds：這份表裡有量的幾種 [鍵, 名字]（從下往上疊的順序）；totals / rolling：每天的合計、7 天滾動平均（當天和前 6 天，湊不齊的是 null）；
// firstAhead：第一根還沒到的柱的序號（沒有是 -1）；legend：圖例的 HTML；tip(i)：第 i 天的提示（HTML，ECharts 的提示框用）。
export function arrivalModel(bars) {
  const totals = bars.map((b) => ARRIVAL_KINDS.reduce((a, [k]) => a + (b[k] || 0), 0));
  const kinds = ARRIVAL_KINDS.filter(([k]) => bars.some((b) => b[k] > 0));
  const rolling = totals.map((_, i) => i < 6 ? null : totals.slice(i - 6, i + 1).reduce((a, v) => a + v, 0) / 7);
  const lastDelivered = bars.map((b) => b.delivered > 0).lastIndexOf(true);
  const firstAhead = lastDelivered >= 0 && lastDelivered + 1 < bars.length ? lastDelivered + 1 : -1;
  const legend = `${kinds.map(([k, label]) => `<span><i style="${ARRIVAL_SWATCH[k]}"></i>${label}</span>`).join("")}
    <span><i style="background:var(--series-2);height:2px"></i>7 天滾動平均</span><span>${quantity.small}/日</span>`;
  const dot = (style) => `<i style="display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px;${style}"></i>`;
  const tip = (i) => {
    const b = bars[i], day = new Date(`${b.date}T00:00:00Z`).getUTCDay();
    // 從上往下列，和柱裡疊的順序一樣（最上面那段在最前）
    const lines = kinds.filter(([k]) => b[k] > 0).reverse().map(([k, name]) => `${dot(ARRIVAL_SWATCH[k])}${name}　<b>${num(b[k], 0)}</b>`);
    return `${esc(b.date)}（${WEEKDAYS[day]}）${firstAhead >= 0 && i >= firstAhead ? "（還沒到）" : ""}　合計 <b>${num(totals[i], 0)}</b> ${quantity.small}`
      + (lines.length ? "<br>" + lines.join("<br>") : "")
      + (rolling[i] == null ? "" : `<br><span class="muted">${dot("background:var(--series-2);height:2px;vertical-align:middle")}7 天平均 ${num(rolling[i], 0)}</span>`);
  };
  return { kinds, totals, rolling, firstAhead, legend, tip };
}

let hatchSeq = 0;
export function arrivalBars(bars, { height = 260 } = {}) {
  if (!bars.length) return empty("沒有可以畫的日子。");
  const id = `hatch${hatchSeq++}`;
  const FILL = { delivered: "var(--series-1)", loaded: `url(#${id}-t)`, forecast: `url(#${id}-t)`, planned: `url(#${id}-b)` };
  const KINDS = ARRIVAL_KINDS.map(([k, name]) => [k, name, FILL[k]]);
  const { totals, rolling, firstAhead, legend } = arrivalModel(bars);
  return responsive((box, W) => {
    const H = height, L = 66, R = 10, T = 22, B = 30;
    const hi = Math.max(...totals, 1) * 1.06;
    const slot = (W - L - R) / bars.length, bw = Math.max(slot - 2, 1);
    const y = (v) => T + (H - T - B) * (1 - v / hi);
    const every = Math.ceil(bars.length / Math.max(Math.floor((W - L - R) / 70), 1));
    const pattern = (suffix, color) => `<pattern id="${id}-${suffix}" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <rect width="5" height="5" fill="${color}" opacity="0.28"/><rect width="2" height="5" fill="${color}"/></pattern>`;
    const line = rolling.map((v, i) => v == null ? "" : `${rolling[i - 1] == null ? "M" : "L"}${(L + slot * (i + 0.5)).toFixed(1)},${y(v).toFixed(1)}`).join("");
    box.innerHTML = `<div class="legend">${legend}</div>
      <svg width="${W}" height="${H}" role="img" aria-label="按日到港量">
        <defs>${pattern("t", "var(--series-1)")}${pattern("b", "var(--neutral-bar)")}</defs>
        ${ticks(0, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, 0)}</text>`).join("")}
        ${bars.map((b, i) => {
          const x0 = L + slot * i + (slot - bw) / 2;
          const label = i % every === 0 ? `<text x="${L + slot * (i + 0.5)}" y="${H - B + 16}" text-anchor="middle">${esc(b.date.slice(5))}</text>` : "";
          let base = 0;
          const parts = KINDS.map(([k, , fill]) => {
            const v = b[k] || 0;
            if (!(v > 0)) return "";
            const rect = `<rect x="${x0}" y="${y(base + v)}" width="${bw}" height="${Math.max(y(base) - y(base + v), 0)}" fill="${fill}"/>`;
            base += v;
            return rect;
          }).join("");
          const tip = KINDS.filter(([k]) => b[k] > 0).map(([k, name]) => `${name} ${num(b[k], 0)}`).join("，");
          return `<g><title>${esc(b.date)}　${tip || "0"} ${quantity.small}${rolling[i] == null ? "" : `；7 天平均 ${num(rolling[i], 0)}`}</title>${parts}</g>${label}`;
        }).join("")}
        ${firstAhead > 0 ? `<line x1="${L + slot * firstAhead}" x2="${L + slot * firstAhead}" y1="${T - 12}" y2="${H - B}" stroke="var(--axis)" stroke-dasharray="3 3"/>
          <text ${beside(L + slot * firstAhead, W, 90)} y="${T - 3}">${esc(bars[firstAhead].date.slice(5))} 起還沒到</text>` : ""}
        <path d="${line}" fill="none" stroke="var(--series-2)" stroke-width="2"/>
        <line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--axis)"/></svg>`;
  });
}

// ------------------------------ 堆疊柱（到港量按品質 / 油種 / 來源國 / 省分色，按周或按月） ------------------------------
// 平時頁面上這張圖是 stackchart.js 用 ECharts 畫的；下面是兩種畫法共用的算法，和圖表庫載入不了時用的 SVG 畫法。
// weeks: [{from, to, ahead, firm_share, values: {名字: 千桶}}]；series: [{name, label}]：顯示名，和合計相同時的先後。
// focus：只看這一項（柱只畫它，提示裡給它佔當周合計的比例）。onPick(name | null)：點圖例時回調。
// share：false 畫量（萬桶 / 周），true 畫佔比（每段是它佔當周合計的百分比；堆疊時每根柱都是 100%）。
// 量和佔比是兩種看法，切換着看，不疊在一張圖上：一張圖只有一個縱軸。
// 只看一項的佔比畫成折線（一個比例隨時間怎麼走，線比柱順眼）：已到的幾周實線實心點，還沒到的幾周虛線空心點；
// 那一周全國合計是 0 的沒有點。
// hideOther：不畫「其他」（null = 自動：「其他」佔過去各周合計一半以上就不畫，例如九十個油種）；onToggleOther(藏不藏)：點圖例「其他」時回調。
// labelOf(名字)：提示框裡列「其他」裡最大的幾項時用的顯示名。
export const STACK_COLORS = 16;      // 堆疊圖最多幾種顏色（app.css 的 --stack-1 … --stack-16）
const STACK_PER_BAR = 3;            // 每根柱裡最大的這麼多項一定上色
const stackColor = (i) => i < 0 ? "var(--other-fill)" : `var(--stack-${i + 1})`;
export const stackEmpty = (monthly) => monthly ? "這份表排不滿一個整月，畫不出按月的圖。" : "這份表排的日子不夠一整周，畫不出按周的圖。";

// 堆疊圖裡不碰頁面的那部分：哪些項上色、每根柱怎麼分段、佔比怎麼算。兩種畫法共用
// （下面的 weeklyStack 自己用 SVG 畫，stackchart.js 用 ECharts 畫），改口徑只改這裡。
// weeks：[{from, to, days, ahead, values: {名字: 千桶}, aheadValues: {名字: 其中還沒到的千桶}, as_of, firm_share}]
// monthly：每根柱是一個自然月。下載日落在柱裡時一部分已到、一部分還沒到（aheadValues），整根都沒到的 ahead 為真
// 一根柱去掉幾類還沒到的貨之後的樣子（赴華到港四張分類圖上方那個四格的開關，一格比一格多去一類）：
// cut = scheduled 去掉排期未裝 → loading 再去掉正在裝 → transit 再去掉已裝船在途（只剩已到）。
// w 除了 values 還帶 transit / loading / scheduled（各項裡這三類各多少，由逐筆清單算的）。
// 回傳的柱：values 是留下的量，aheadValues 是其中還沒到的（按每筆貨的狀態分，不按到港日）。
// - 三類各自不超過這一項在這根柱裡的量，柱裡沒有的項不算：Kpler 自己的拆分表和清單差一兩筆時（同一天兩次下載之間
//   Kpler 改了一筆貨的來源國），不能讓斜紋比整根柱還高（看佔比時會衝出 100%）
// - 整段都在下載日之後的柱（w.ahead）裡也可能有已到的：Kpler 把下載日當天到的記成已到。有的話這根柱不能整根畫斜紋，
//   只看已到時也不能把它清空。future 記下「這一段在下載日之後」（底色和「往右還沒到」那行字跟它走），ahead 只管整根是不是斜紋
export function cutStack(w, cut) {
  const values = {}, coming = {};
  let arrivedAny = false;
  for (const [k, v] of Object.entries(w.values)) {
    const transit = Math.min(v, w.transit?.[k] ?? 0), loading = Math.min(v - transit, w.loading?.[k] ?? 0);
    const scheduled = Math.min(v - transit - loading, w.scheduled?.[k] ?? 0);
    const arrived = v - transit - loading - scheduled;
    const ahead = cut === "scheduled" ? transit + loading : cut === "loading" ? transit : 0;
    if (arrived + ahead > 1e-6) values[k] = arrived + ahead;
    if (ahead > 1e-6) coming[k] = ahead;
    arrivedAny ||= arrived > 1e-6;
  }
  const drawn = Object.keys(values).length > 0;
  // firm_share（這一周已到加已裝船的佔比）說的是沒去掉任何一類時的整周：去掉幾類以後柱裡的量變了，
  // 提示框裡再寫它會對不上（空的柱寫「合計 0……佔 100%」），不帶
  return { ...w, values, aheadValues: coming, future: w.ahead, ahead: w.ahead && drawn && !arrivedAny, firm_share: null };
}

// rank：按哪一組柱的量定「哪些項上色、什麼順序」（不給就按畫出來的 weeks）。同一張圖換着看幾種口徑
// （含不含排期未裝的）時給同一組，顏色和圖例的順序就不跟着換
export function stackModel(weeks, series, { focus = null, focusLabel = null, share = false, hideOther = null,
  labelOf = (name) => name, monthly = false, neutral = [], rank = null } = {}) {
  const span = monthly ? "月" : "周";
  const long = !monthly && weeks.length > 60;              // 按周跨了一年多：刻度帶上年份
  const tick = (w) => monthly ? w.from.slice(0, 7) : long ? w.from.slice(2) : w.from.slice(5);
  const comingOf = (w, pick) => w.ahead ? null : Object.entries(w.aheadValues ?? {}).reduce((a, [k, v]) => a + (pick(k) ? v : 0), 0);
  const unsettled = (w) => w.ahead || comingOf(w, () => true) > 0;        // 整根或一部分還沒到
  // 哪些項上色（最多 STACK_COLORS 個）：看圖上這一整段時間，不看表。每根柱裡最大的 STACK_PER_BAR 項一定有
  // （不然那根柱大半是「其他」），其餘按整段的合計從大到小補；圖例和堆疊的順序也按整段的合計。
  // 合計相同的照 series 的順序（表的順序）。只在早先出現過、表裡沒有的項也能上色；neutral 裡的（碼頭不明這類）不上色
  const totals = new Map(), must = new Set(), skip = new Set(neutral);
  for (const w of rank ?? weeks) {
    for (const [k, v] of Object.entries(w.values)) totals.set(k, (totals.get(k) ?? 0) + v);
    Object.entries(w.values).filter(([k, v]) => v > 0 && !skip.has(k)).sort((a, b) => b[1] - a[1])
      .slice(0, STACK_PER_BAR).forEach(([k]) => must.add(k));
  }
  const listed = new Map(series.map((s) => [s.name, s.label]));
  const bySize = (a, b) => totals.get(b.name) - totals.get(a.name);
  const top = [...new Set([...listed.keys(), ...totals.keys()])]
    .filter((name) => totals.get(name) > 0 && !skip.has(name))
    .map((name) => ({ name, label: listed.get(name) ?? labelOf(name) }))
    .sort((a, b) => (must.has(b.name) - must.has(a.name)) || bySize(a, b)).slice(0, STACK_COLORS).sort(bySize);
  const named = new Set(top.map((s) => s.name));
  const whole = (w) => Object.values(w.values).reduce((a, v) => a + v, 0);
  const other = (w) => Object.entries(w.values).reduce((a, [k, v]) => a + (named.has(k) ? 0 : v), 0);
  const hasOther = weeks.some((w) => other(w) > 0);
  // 「其他」佔已到的量的比例：一半以上（油種這種九十個名字的）默認不畫，不然整張圖是一大塊。
  // 只算已到的：還沒到的船多半不知道卸哪個碼頭、認不出油種，下載日所在的那根柱裡這部分全在「其他」，
  // 算進去的話月初下載時會被它帶過一半。一根已到的都沒有（剛開始用、只有預排）就按全部算
  const settledOf = (w, pick) => w.ahead ? 0
    : Object.entries(w.values).reduce((a, [k, v]) => a + (pick(k) ? v - (w.aheadValues?.[k] ?? 0) : 0), 0);
  let base = weeks.reduce((a, w) => a + settledOf(w, () => true), 0);
  let rest = weeks.reduce((a, w) => a + settledOf(w, (k) => !named.has(k)), 0);
  if (!(base > 0)) { base = weeks.reduce((a, w) => a + whole(w), 0); rest = weeks.reduce((a, w) => a + other(w), 0); }
  const otherShare = base > 0 ? rest / base : 0;
  // 一項上色的都沒有（卸貨地的碼頭全沒歸省）時不能藏「其他」：藏了整張圖是空的
  const hidden = focus == null && hasOther && (hideOther ?? (top.length > 0 && otherShare > 0.5));
  // 每根柱從下往上的各段：[名字, 顯示名, 顏色序號（-1 = 其他）, 千桶, 其中還沒到的千桶（整根都沒到的柱是 null）]
  // 每根柱的段數和順序都一樣（沒有量的是 0），所以也能一段一段橫着取成序列
  const parts = (w) => focus != null
    ? [[focus, focusLabel ?? focus, Math.max(top.findIndex((s) => s.name === focus), 0), w.values[focus] || 0, comingOf(w, (k) => k === focus)]]
    : [...top.map((s, i) => [s.name, s.label, i, w.values[s.name] || 0, comingOf(w, (k) => k === s.name)]),
       ...(hasOther && !hidden ? [["", "其他", -1, other(w), comingOf(w, (k) => !named.has(k))]] : [])];
  // 柱高用的數：量是萬桶，佔比是百分數（那一周合計是 0 就沒有柱）
  const size = (w, kb) => share ? (whole(w) > 0 ? kb / whole(w) * 100 : 0) : kb / 10;
  const heights = weeks.map((w) => parts(w).reduce((a, p) => a + size(w, p[3]), 0));
  return { weeks, focus, focusLabel, share, monthly, labelOf, span, tick, comingOf, unsettled, top, named, whole, other, hasOther,
    otherShare, hidden, parts, size, heights, asLine: share && focus != null, anyComing: weeks.some(unsettled) };
}

// 圖例（.legend 裡面的 HTML）。有 onPick / onToggleOther 時各項是按鈕，點擊由 stackLegendClicks 接上
export function stackLegend(m, { onPick = null, onToggleOther = null } = {}) {
  const { focus, focusLabel, top, named, hasOther, otherShare, hidden, asLine, anyComing, share, span } = m;
  const chip = (name, label, i) => {
    const swatch = `<i style="background:${stackColor(i)}"></i>`;
    if (i < 0) {                       // 「其他」：點一下畫 / 不畫，旁邊寫它佔多少
      const text = `${esc(label)} ${num(otherShare * 100, 0)}%`;
      return onToggleOther ? `<button type="button" class="${hidden ? "off" : ""}" data-other aria-pressed="${!hidden}"
        title="${hidden ? "沒畫在圖上，點一下畫出來" : "點一下不畫"}">${swatch}${text}</button>` : `<span>${swatch}${text}</span>`;
    }
    if (!onPick) return `<span>${swatch}${esc(label)}</span>`;
    const state = focus == null ? "" : focus === name ? "on" : "off";
    return `<button type="button" class="${state}" data-focus="${esc(name)}" aria-pressed="${focus === name}">${swatch}${esc(label)}</button>`;
  };
  return `${top.map((s, i) => chip(s.name, s.label, i)).join("")}${hasOther && focus == null ? chip("", "其他", -1) : ""}
    ${focus != null && !named.has(focus) ? `<button type="button" class="on" data-focus="${esc(focus)}"><i style="background:${stackColor(0)}"></i>${esc(focusLabel ?? focus)}</button>` : ""}
    ${anyComing ? (asLine ? `<span><i style="height:0;border-top:2px dashed var(--ink-2);border-radius:0;vertical-align:3px"></i>還沒到的（虛線）</span>`
      : `<span><i style="background:repeating-linear-gradient(45deg,var(--ink-2) 0 2px,transparent 2px 4px)"></i>還沒到的（斜紋）</span>`) : ""}
    ${focus != null && onPick ? `<button type="button" data-focus="">看全部</button>` : ""}<span>${share ? `佔當${span}合計 %` : `${quantity.big} / ${span}`}</span>`;
}
export function stackLegendClicks(box, m, { onPick = null, onToggleOther = null } = {}) {
  box.querySelectorAll("[data-focus]").forEach((b) => b.addEventListener("click", () => onPick?.(b.dataset.focus || null)));
  box.querySelector("[data-other]")?.addEventListener("click", () => onToggleOther?.(!m.hidden));
}

// 提示框（HTML）：鼠標停在某一根柱上時寫什麼
export function stackTip(m, w) {
  const { focus, focusLabel, monthly, labelOf, span, tick, comingOf, named, whole, hidden, parts, weeks } = m;
  const all = whole(w);
  const years = weeks.length > 1 && weeks[0].from.slice(0, 4) !== weeks.at(-1).to.slice(0, 4);
  const dot = (bg) => `<i style="display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px;background:${bg}"></i>`;
  const pct = (kb) => all > 0 ? num(kb / all * 100, 0) + "%" : "";
  const lines = parts(w).filter((p) => p[3] > 0 && p[2] >= 0).reverse().map(([, label, ci, kb]) =>
    `${dot(stackColor(ci))}${esc(label)}　<b>${num(kb / 10, 0)}</b>　<span class="muted">${pct(kb)}</span>`);
  // 「其他」不管畫沒畫都列出來，並寫它裡面最大的幾項
  const rest = focus == null ? Object.entries(w.values).filter(([k, v]) => !named.has(k) && v > 0).sort((a, b) => b[1] - a[1]) : [];
  if (rest.length) {
    const sum = rest.reduce((a, [, v]) => a + v, 0);
    lines.push(`${dot("var(--other-fill)")}其他 ${rest.length} 項${hidden ? "（沒畫）" : ""}　<b>${num(sum / 10, 0)}</b>　<span class="muted">${pct(sum)}</span>`
      + `<br><span class="muted">　最大：${rest.slice(0, 3).map(([k, v]) => `${esc(labelOf(k))} ${num(v / 10, 0)}`).join("、")}</span>`);
  }
  const coming = comingOf(w, () => true);
  return (monthly ? `${esc(tick(w))}（${w.days} 天）${w.ahead ? "（還沒到）" : ""}　合計 <b>${num(all / 10, 0)}</b> ${quantity.big}　日均 ${num(all / w.days, 0)} ${quantity.small}/日`
    // 圖跨了年（按周能往回看兩年）：起始日帶上年份，不然兩個 3 月分不清；這一周跨年底時結束日也帶
    : `${esc(years ? w.from : w.from.slice(5))} 至 ${esc(years && w.to.slice(0, 4) !== w.from.slice(0, 4) ? w.to : w.to.slice(5))}${w.ahead ? "（還沒到）" : ""}　合計 <b>${num(all / 10, 0)}</b> ${quantity.big}`)
    // 只看一項時圖上畫的是那一項（或它的佔比折線），合計裡還沒到的那部分不在圖上，不寫「斜紋」
    + (coming > 0 ? `<br><span class="muted">其中還沒到的 ${num(coming / 10, 0)} ${quantity.big}${focus == null ? "（斜紋）" : ""}</span>` : "")
    + (w.as_of ? `<br><span class="muted">取自 ${esc(w.as_of)} 下載的表</span>` : "")
    + (w.firm_share != null ? `<br><span class="muted">這一周已到加已裝船的佔 ${num(w.firm_share * 100, 0)}%</span>` : "")
    + (lines.length ? "<br>" + lines.join("<br>")
      : `<br><span class="muted">${focus != null ? `${esc(focusLabel ?? focus)}這一${span}沒有到港` : "沒有量"}</span>`);
}

// 用 SVG 畫的堆疊圖。平時頁面用的是 stackchart.js（ECharts，能縮放拖動）；圖表庫載入不了時退回這一張，內容一樣，只是不能縮放。
export function weeklyStack(weeks, series, { height = 260, onPick = null, onToggleOther = null, ...rest } = {}) {
  const m = stackModel(weeks, series, rest);
  const { focus, focusLabel, share, monthly, span, tick, unsettled, top, hidden, whole, parts, size, heights, asLine } = m;
  if (!weeks.length) return empty(stackEmpty(monthly));
  const id = `stack${hatchSeq++}`;
  const color = stackColor;
  return responsive((box, W) => {
    const H = height, L = 58, R = 10, T = 24, B = 30;
    // 縱軸頂取整（1、1.5、2、2.5、3、4、5 × 10 的幾次方的 4 倍）：刻度是 500、1,000 這樣的整數，不是 1,586
    const raw = Math.max(...heights, 1) / 4, unit = 10 ** Math.floor(Math.log10(raw));
    const hi = share && focus == null && !hidden ? 100                // 堆疊的佔比：每根柱都到 100%（不畫「其他」時到不了）
      : Math.min(4 * unit * [1, 1.5, 2, 2.5, 3, 4, 5, 10].find((m_) => m_ * unit >= raw), share ? 100 : Infinity);
    const slot = (W - L - R) / weeks.length, bw = Math.min(Math.max(slot * 0.72, 3), monthly ? 64 : 46);
    const y = (v) => T + (H - T - B) * (1 - v / hi);
    const every = Math.ceil(weeks.length / Math.max(Math.floor((W - L - R) / 64), 1));
    const fill = (i, ahead) => i < 0 ? (ahead ? `url(#${id}-o)` : "var(--other-fill)") : ahead ? `url(#${id}-${i})` : color(i);
    const pattern = (suffix, c) => `<pattern id="${id}-${suffix}" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <rect width="5" height="5" fill="${c}" opacity="0.28"/><rect width="2" height="5" fill="${c}"/></pattern>`;
    const firstAhead = weeks.findIndex((w) => w.future ?? w.ahead);
    // 折線（只看一項的佔比）：實線連已到的幾周，虛線從最後一個已到的點接着連到還沒到的幾周
    const trace = () => {
      const ink = color(Math.max(top.findIndex((s) => s.name === focus), 0));
      const pts = weeks.map((w, i) => whole(w) > 0 ? { x: L + slot * (i + 0.5), y: y(heights[i]), ahead: unsettled(w) } : null).filter(Boolean);
      const path = (list) => list.map((q, k) => `${k ? "L" : "M"}${q.x.toFixed(1)},${q.y.toFixed(1)}`).join("");
      const past = pts.filter((q) => !q.ahead), ahead = pts.filter((q) => q.ahead);
      return `<g class="trace"><path d="${path(past)}" fill="none" stroke="${ink}" stroke-width="2" stroke-linejoin="round"/>
        <path d="${path([...past.slice(-1), ...ahead])}" fill="none" stroke="${ink}" stroke-width="2" stroke-dasharray="5 4"/>
        ${pts.map((q) => `<circle cx="${q.x.toFixed(1)}" cy="${q.y.toFixed(1)}" r="4" fill="${q.ahead ? "var(--surface)" : ink}" stroke="${q.ahead ? ink : "var(--surface)"}" stroke-width="2"/>`).join("")}</g>`;
    };
    box.innerHTML = `<div class="legend">${stackLegend(m, { onPick, onToggleOther })}</div>
      <svg width="${W}" height="${H}" role="img" aria-label="按${span}到港${share ? "佔比" : "量"}${focus != null ? "：" + esc(focusLabel ?? focus) : "，各項堆疊"}">
        <defs>${(top.length ? top : [null]).map((_, i) => pattern(i, color(i))).join("")}<pattern id="${id}-o" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="5" height="5" fill="var(--other-fill)"/><rect width="1.5" height="5" fill="var(--neutral-bar)" opacity="0.45"/></pattern></defs>
        ${ticks(0, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, hi < 10 ? 1 : 0)}${share ? "%" : ""}</text>`).join("")}
        <rect class="mark" y="${T}" width="${slot}" height="${H - T - B}" fill="var(--band)" opacity="0.55" visibility="hidden"/>
        ${weeks.map((w, i) => {
          const x0 = L + slot * i + (slot - bw) / 2;
          let base = 0;
          // 整根都沒到的柱（coming 是 null）全是斜紋。下載日所在的那個月分兩層：下面一層是各項已到的（實心），
          // 上面一層是各項還沒到的（斜紋），一眼看得出這個月還有多少沒到
          const list = parts(w);
          const layers = w.ahead ? [list.map((p) => [p[2], p[3], true])]
            : [list.map((p) => [p[2], p[3] - p[4], false]), list.map((p) => [p[2], p[4], true])];
          const rects = asLine ? "" : layers.flat().map(([ci, kb, hatched]) => {
            const v = size(w, kb);
            if (!(v > 0)) return "";
            const top_ = y(base + v), h = Math.max(y(base) - top_, 0);
            base += v;                       // 段與段之間留一條底色的縫，相鄰兩色不靠顏色硬分
            return `<rect x="${x0}" y="${top_}" width="${bw}" height="${h}" fill="${fill(ci, hatched)}" stroke="var(--surface)" stroke-width="${h > 3 ? 1 : 0}"/>`;
          }).join("");
          const label = i % every === 0 ? `<text x="${L + slot * (i + 0.5)}" y="${H - B + 16}" text-anchor="middle">${esc(tick(w))}</text>` : "";
          return `<g>${rects}</g>${label}`;
        }).join("")}
        ${asLine ? trace() : ""}
        ${firstAhead > 0 && !monthly ? `<line x1="${L + slot * firstAhead}" x2="${L + slot * firstAhead}" y1="${T - 12}" y2="${H - B}" stroke="var(--axis)" stroke-dasharray="3 3"/>
          <text ${beside(L + slot * firstAhead, W)} y="${T - 3}">${esc(weeks[firstAhead].from.slice(5))} 下載，往右還沒到</text>` : ""}
        <line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--axis)"/>
        <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg><div class="tip" hidden></div>`;
    const tip = box.querySelector(".tip"), mark = box.querySelector(".mark"), hit = box.querySelector(".hit");
    hit.addEventListener("pointermove", (ev) => {
      const px = ev.clientX - box.getBoundingClientRect().left;
      const i = Math.max(0, Math.min(weeks.length - 1, Math.floor((px - L) / slot)));
      mark.setAttribute("x", L + slot * i); mark.setAttribute("visibility", "visible");
      tip.innerHTML = stackTip(m, weeks[i]);
      placeTip(tip, box, L + slot * (i + 0.5), box.querySelector("svg").offsetTop + y(heights[i]));   // 圖例在圖上面，佔着高度
    });
    hit.addEventListener("pointerleave", () => { mark.setAttribute("visibility", "hidden"); tip.hidden = true; });
    stackLegendClicks(box, m, { onPick, onToggleOther });
  });
}

// ------------------------------ 季節性區間 ------------------------------
// points: [{date, value, min, max, avg}]；min / max / avg 可能為 null（湊不齊年數）。
export function seasonalChart(points, { unit = "", years = 5, height = 260 } = {}) {
  const usable = points.filter((p) => p.value != null);
  if (usable.length < 2) return empty("數據點不足，無法畫圖。");
  const banded = usable.filter((p) => p.avg != null);
  return responsive((box, W) => {
    const H = height, L = 66, R = 14, T = 14, B = 26;
    const [lo, hi] = scale(usable.flatMap((p) => p.avg == null ? [p.value] : [p.value, p.min, p.max]));
    const x = (i) => L + (W - L - R) * i / (usable.length - 1);
    const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const line = (key, rows) => rows.map((p, k) => `${k ? "L" : "M"}${x(usable.indexOf(p)).toFixed(1)},${y(p[key]).toFixed(1)}`).join("");
    const band = banded.length > 1
      ? `M${banded.map((p) => `${x(usable.indexOf(p)).toFixed(1)},${y(p.max).toFixed(1)}`).join("L")}L${[...banded].reverse().map((p) => `${x(usable.indexOf(p)).toFixed(1)},${y(p.min).toFixed(1)}`).join("L")}Z` : "";
    box.innerHTML = `<div class="legend"><span><i style="background:var(--series-1)"></i>當前</span>
        <span><i style="background:var(--muted)"></i>前 ${years} 年同期均值</span>
        <span><i style="background:var(--band)"></i>前 ${years} 年同期區間</span><span>${esc(unit)}</span></div>
      <svg width="${W}" height="${H}" role="img" aria-label="季節性走勢">
        ${ticks(lo, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, 0)}</text>`).join("")}
        ${band ? `<path d="${band}" fill="var(--band)"/>
          <path d="${line("avg", banded)}" fill="none" stroke="var(--muted)" stroke-width="1.5" stroke-dasharray="5 4"/>` : ""}
        <path d="${line("value", usable)}" fill="none" stroke="var(--series-1)" stroke-width="2" stroke-linejoin="round"/>
        <line class="cross" y1="${T}" y2="${H - B}" stroke="var(--axis)" visibility="hidden"/>
        <circle class="dot" r="4" fill="var(--series-1)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>
        <text x="${L}" y="${H - 7}">${usable[0].date}</text><text x="${W - R}" y="${H - 7}" text-anchor="end">${usable.at(-1).date}</text>
        <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg><div class="tip" hidden></div>
      ${banded.length ? "" : `<p class="muted">歷史不足 ${years} 年，無法給出同期區間。</p>`}`;
    const cross = box.querySelector(".cross"), dot = box.querySelector(".dot"), tip = box.querySelector(".tip");
    const hit = box.querySelector(".hit"), svgTop = () => box.querySelector("svg").getBoundingClientRect().top - box.getBoundingClientRect().top;
    hit.addEventListener("pointermove", (ev) => {
      const px = ev.clientX - box.getBoundingClientRect().left;
      const i = Math.max(0, Math.min(usable.length - 1, Math.round((px - L) / (W - L - R) * (usable.length - 1))));
      const p = usable[i];
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", x(i)); dot.setAttribute("cy", y(p.value)); dot.setAttribute("visibility", "visible");
      tip.innerHTML = `${p.date}　<b>${num(p.value, 0)}</b>` + (p.avg == null ? "" :
        `　均值 ${num(p.avg, 0)}　區間 ${num(p.min, 0)} – ${num(p.max, 0)}`);
      placeTip(tip, box, x(i), svgTop() + y(p.value));
    });
    hit.addEventListener("pointerleave", () => {
      cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true;
    });
  });
}

// ------------------------------ 散點 + 擬合線 ------------------------------
// fit: /relations/{code} 的結果。
export function scatterChart(fit, { height = 300 } = {}) {
  const pts = fit.points;
  if (pts.length < 2) return empty("樣本不足，無法畫圖。");
  return responsive((box, W) => {
    const H = height, L = 60, R = 16, T = 14, B = 40;
    const [xlo, xhi] = scale(pts.map((p) => p.x)), [ylo, yhi] = scale(pts.map((p) => p.y));
    const x = (v) => L + (W - L - R) * (v - xlo) / (xhi - xlo);
    const y = (v) => T + (H - T - B) * (1 - (v - ylo) / (yhi - ylo));
    const last = pts.at(-1);
    // 有 curve（擬合線經過的點，帶轉折點時是折線）就照它畫；否則按截距和斜率畫直線
    const curve = fit.curve?.length >= 2 ? fit.curve : [{ x: xlo, y: fit.intercept + fit.slope * xlo }, { x: xhi, y: fit.intercept + fit.slope * xhi }];
    const fitLine = fit.status === "ok"
      ? `<polyline points="${curve.map((c) => `${x(c.x).toFixed(1)},${y(c.y).toFixed(1)}`).join(" ")}" fill="none" stroke="var(--series-1)" stroke-width="2"/>` : "";
    const xd = xhi - xlo < 2 ? 2 : xhi - xlo < 20 ? 1 : 0;      // 橫軸的小數位跟着範圍走：信號分數在 −1 到 +1 之間，不能都取整
    box.innerHTML = `<div class="legend"><span><i style="background:var(--muted);border-radius:50%"></i>歷史樣本</span>
        <span><i style="background:var(--series-2);border-radius:50%"></i>最新（${last.date}）</span>
        ${fit.status === "ok" ? '<span><i style="background:var(--series-1);height:2px;vertical-align:3px"></i>擬合線</span>' : ""}</div>
      <svg width="${W}" height="${H}" role="img" aria-label="散點圖">
        <defs><clipPath id="clip-${fit.code}"><rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/></clipPath></defs>
        ${ticks(ylo, yhi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v)}</text>`).join("")}
        ${ticks(xlo, xhi).map((v) => `<text x="${x(v)}" y="${H - B + 16}" text-anchor="middle">${num(v, xd)}</text>`).join("")}
        <text x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle">${esc(fit.x.name_zh)}（${esc(fit.x.unit)}）</text>
        <text x="${L}" y="${T - 3}">${esc(fit.y.name_zh)}（${esc(fit.y.unit)}）</text>
        <g clip-path="url(#clip-${fit.code})">${fitLine}</g>
        ${pts.slice(0, -1).map((p) => `<circle cx="${x(p.x)}" cy="${y(p.y)}" r="3.5" fill="var(--muted)" fill-opacity=".55"><title>${p.date}：x ${num(p.x, xd)}，y ${num(p.y)}</title></circle>`).join("")}
        <circle cx="${x(last.x)}" cy="${y(last.y)}" r="6" fill="var(--series-2)" stroke="var(--surface)" stroke-width="2"><title>${last.date}：x ${num(last.x, xd)}，y ${num(last.y)}</title></circle>
      </svg>`;
  });
}

// ------------------------------ 兩條線（價格與公允價值） ------------------------------
// lines: [{name, color, points: [{date, value}]}]，各條線的日期相同或是子集。第一條畫實線，其餘虛線。
export function pairChart(lines, { unit = "", height = 260 } = {}) {
  const dates = [...new Set(lines.flatMap((l) => l.points.map((p) => p.date)))].sort();
  if (dates.length < 2) return empty("數據點不足，無法畫圖。");
  const at = Object.fromEntries(dates.map((d, i) => [d, i]));
  return responsive((box, W) => {
    const H = height, L = 66, R = 14, T = 14, B = 26;
    const [lo, hi] = scale(lines.flatMap((l) => l.points.map((p) => p.value)));
    const x = (i) => L + (W - L - R) * i / (dates.length - 1);
    const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const path = (pts) => {
      let out = "", gap = true;
      for (const p of pts) { out += `${gap ? "M" : "L"}${x(at[p.date]).toFixed(1)},${y(p.value).toFixed(1)}`; gap = false; }
      return out;
    };
    box.innerHTML = `<div class="legend">${lines.map((l, k) => `<span><i style="background:${l.color};${k ? "height:2px;vertical-align:3px" : ""}"></i>${esc(l.name)}</span>`).join("")}<span>${esc(unit)}</span></div>
      <svg width="${W}" height="${H}" role="img" aria-label="${esc(lines.map((l) => l.name).join("與"))}">
        ${ticks(lo, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v)}</text>`).join("")}
        ${lines.map((l, k) => `<path d="${path(l.points)}" fill="none" stroke="${l.color}" stroke-width="2" ${k ? 'stroke-dasharray="6 4"' : ""}/>`).join("")}
        <line class="cross" y1="${T}" y2="${H - B}" stroke="var(--axis)" visibility="hidden"/>
        <text x="${L}" y="${H - 7}">${dates[0]}</text><text x="${W - R}" y="${H - 7}" text-anchor="end">${dates.at(-1)}</text>
        <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg><div class="tip" hidden></div>`;
    const cross = box.querySelector(".cross"), tip = box.querySelector(".tip"), hit = box.querySelector(".hit");
    const svgTop = () => box.querySelector("svg").getBoundingClientRect().top - box.getBoundingClientRect().top;
    const byDate = lines.map((l) => Object.fromEntries(l.points.map((p) => [p.date, p.value])));
    hit.addEventListener("pointermove", (ev) => {
      const px = ev.clientX - box.getBoundingClientRect().left;
      const i = Math.max(0, Math.min(dates.length - 1, Math.round((px - L) / (W - L - R) * (dates.length - 1))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      tip.innerHTML = `${dates[i]}` + lines.map((l, k) => `　${esc(l.name)} <b>${num(byDate[k][dates[i]])}</b>`).join("");
      placeTip(tip, box, x(i), svgTop() + T + 20);
    });
    hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; });
  });
}

// ------------------------------ 期貨曲線 ------------------------------
// snapshots: [{label, date, points: [{month, value|null}]}]。橫軸是合約月份。
// 缺的月份不畫點、不插值；線只把有數據的點按月份順序連起來，每個有數據的點都畫出來，看得出哪裡是缺口。
const CURVE_STYLE = [
  { color: "var(--series-1)", dash: "", width: 2.5 },
  { color: "var(--series-2)", dash: "6 4", width: 2 },
  { color: "var(--neutral-bar)", dash: "2 4", width: 2 },
];

export function curveChart(snapshots, months, { unit = "", height = 280 } = {}) {
  const values = snapshots.flatMap((s) => s.points.map((p) => p.value)).filter((v) => v !== null);
  if (values.length < 2 || months.length < 2) return empty("數據點不足，無法畫曲線。");
  return responsive((box, W) => {
    const H = height, L = 66, R = 14, T = 14, B = 26;
    const [lo, hi] = scale(values), d = axisDigits(lo, hi);
    const x = (i) => L + (W - L - R) * i / (months.length - 1);
    const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const idx = Object.fromEntries(months.map((m, i) => [m, i]));
    const path = (pts) => {
      const have = pts.filter((p) => p.value !== null);
      return have.map((p, i) => `${i ? "L" : "M"}${x(idx[p.month]).toFixed(1)},${y(p.value).toFixed(1)}`).join("");
    };
    const style = (k) => CURVE_STYLE[Math.min(k, CURVE_STYLE.length - 1)];
    box.innerHTML = `<div class="legend">${snapshots.map((s, k) => `<span><i style="background:${style(k).color};${k ? "height:2px;vertical-align:3px" : ""}"></i>${esc(s.label)}（${s.date}）</span>`).join("")}<span>${esc(unit)}</span></div>
      <svg width="${W}" height="${H}" role="img" aria-label="期貨曲線，${esc(snapshots.map((s) => s.label).join("、"))}">
        ${ticks(lo, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, d)}</text>`).join("")}
        ${months.map((m, i) => `<text x="${x(i)}" y="${H - 7}" text-anchor="middle">M${m}</text>`).join("")}
        ${snapshots.map((s, k) => `<path d="${path(s.points)}" fill="none" stroke="${style(k).color}" stroke-width="${style(k).width}" stroke-dasharray="${style(k).dash}" stroke-linejoin="round"/>`).reverse().join("")}
        ${snapshots.map((s, k) => s.points.filter((p) => p.value !== null).map((p) => `<circle cx="${x(idx[p.month])}" cy="${y(p.value)}" r="${k ? 2.5 : 3.5}" fill="${style(k).color}" stroke="var(--surface)" stroke-width="1.5"/>`).join("")).reverse().join("")}
        <line class="cross" y1="${T}" y2="${H - B}" stroke="var(--axis)" visibility="hidden"/>
        <rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
      </svg><div class="tip" hidden></div>`;
    const cross = box.querySelector(".cross"), tip = box.querySelector(".tip"), hit = box.querySelector(".hit");
    const svgTop = () => box.querySelector("svg").getBoundingClientRect().top - box.getBoundingClientRect().top;
    hit.addEventListener("pointermove", (ev) => {
      const px = ev.clientX - box.getBoundingClientRect().left;
      const i = Math.max(0, Math.min(months.length - 1, Math.round((px - L) / (W - L - R) * (months.length - 1))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      tip.innerHTML = `<b>M${months[i]}</b>` + snapshots.map((s) => {
        const pt = s.points.find((p) => p.month === months[i]), v = pt?.value ?? null;
        const contract = pt?.contract ? ` <span class="muted">${pt.contract}</span>` : "";
        return `<br>${esc(s.label)}${contract}　${v === null ? '<span class="muted">無數據</span>' : `<b>${num(v)}</b>`}`;
      }).join("");
      const anchor = snapshots[0].points.find((p) => p.month === months[i])?.value ?? null;
      placeTip(tip, box, x(i), svgTop() + (anchor === null ? (H - B) / 2 : y(anchor)));
    });
    hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; });
  });
}
