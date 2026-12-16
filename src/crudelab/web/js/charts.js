// 圖表。全部按容器的實際像素寬度繪製（寬度變了會重畫），所以文字大小不隨圖表縮放。
// 配色：
//   單序列走勢               --series-1
//   正負兩極（瀑布、平衡柱） --series-1 為正 / 加項，--series-2 為負 / 減項，小計與合計用中性灰
//   季節性                   當前值 --series-1；歷史區間與均值用中性灰（它們是背景參照，不是另一個類別）
//   散點                     歷史樣本中性灰，最新一點 --series-2，擬合線 --series-1
//   期貨曲線                 今天 --series-1 實線；1 周前 --series-2 虛線；1 個月前中性灰點線
//   月度柱加周度線           月度柱中性灰（背景，定論）；4 周平均 --series-1 線；最新未齊的一周 --series-2 空心圓
//   到港柱                   已到 --series-1 實心；已裝船在途同色斜紋（和 Kpler 圖上一樣）；排期未裝中性灰斜紋；7 天平均 --series-2 線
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
// bars: [{date, delivered, loaded, planned, forecast}]（千桶）。還沒到的畫成斜紋，並標出從哪天起還沒到；疊一條 7 天滾動平均。
let hatchSeq = 0;
export function arrivalBars(bars, { height = 260 } = {}) {
  if (!bars.length) return empty("沒有可以畫的日子。");
  const id = `hatch${hatchSeq++}`;
  // 每天一根柱，從下往上疊：已到、已裝船在途、排期未裝；沒有船貨狀態的表只分得出已到和 Kpler 預測
  const KINDS = [["delivered", "已到", "var(--series-1)"], ["loaded", "已裝船在途", `url(#${id}-t)`],
    ["forecast", "在途（Kpler 預測，分不出裝船沒有）", `url(#${id}-t)`], ["planned", "排期未裝", `url(#${id}-b)`]];
  const sum = (b) => KINDS.reduce((a, [k]) => a + (b[k] || 0), 0);
  const totals = bars.map(sum);
  const used = KINDS.filter(([k]) => bars.some((b) => b[k] > 0));
  // 7 天滾動平均：當天和前 6 天；湊不齊 7 天的不畫
  const rolling = totals.map((_, i) => i < 6 ? null : totals.slice(i - 6, i + 1).reduce((a, v) => a + v, 0) / 7);
  return responsive((box, W) => {
    const H = height, L = 66, R = 10, T = 22, B = 30;
    const hi = Math.max(...totals, 1) * 1.06;
    const slot = (W - L - R) / bars.length, bw = Math.max(slot - 2, 1);
    const y = (v) => T + (H - T - B) * (1 - v / hi);
    const every = Math.ceil(bars.length / Math.max(Math.floor((W - L - R) / 70), 1));
    const pattern = (suffix, color) => `<pattern id="${id}-${suffix}" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <rect width="5" height="5" fill="${color}" opacity="0.28"/><rect width="2" height="5" fill="${color}"/></pattern>`;
    const swatch = { delivered: "background:var(--series-1)",
      loaded: "background:repeating-linear-gradient(45deg,var(--series-1) 0 2px,transparent 2px 4px)",
      forecast: "background:repeating-linear-gradient(45deg,var(--series-1) 0 2px,transparent 2px 4px)",
      planned: "background:repeating-linear-gradient(45deg,var(--neutral-bar) 0 2px,transparent 2px 4px)" };
    const lastDelivered = bars.map((b) => b.delivered > 0).lastIndexOf(true);
    const firstAhead = lastDelivered >= 0 && lastDelivered + 1 < bars.length ? lastDelivered + 1 : -1;
    const line = rolling.map((v, i) => v == null ? "" : `${rolling[i - 1] == null ? "M" : "L"}${(L + slot * (i + 0.5)).toFixed(1)},${y(v).toFixed(1)}`).join("");
    box.innerHTML = `<div class="legend">${used.map(([k, label]) => `<span><i style="${swatch[k]}"></i>${label}</span>`).join("")}
        <span><i style="background:var(--series-2);height:2px"></i>7 天滾動平均</span><span>千桶/日</span></div>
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
          return `<g><title>${esc(b.date)}　${tip || "0"} 千桶${rolling[i] == null ? "" : `；7 天平均 ${num(rolling[i], 0)}`}</title>${parts}</g>${label}`;
        }).join("")}
        ${firstAhead > 0 ? `<line x1="${L + slot * firstAhead}" x2="${L + slot * firstAhead}" y1="${T - 12}" y2="${H - B}" stroke="var(--axis)" stroke-dasharray="3 3"/>
          <text x="${L + slot * firstAhead + 5}" y="${T - 3}">${esc(bars[firstAhead].date.slice(5))} 起還沒到</text>` : ""}
        <path d="${line}" fill="none" stroke="var(--series-2)" stroke-width="2"/>
        <line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--axis)"/></svg>`;
  });
}

// ------------------------------ 月度柱加周度線（全球出口） ------------------------------
// monthly: [{date（當月 1 日）, value}] 畫成柱（定論）；rolling: [{date（那一周的周一）, value}] 是 4 周平均，畫成線；
// latest: {date, value} 是最新一周，還沒統計全，畫成空心圓。橫軸按日期，從 0 起（柱子不從 0 起會誇大變化）。
export function monthWeekChart(monthly, rolling, latest, { unit = "千桶/日", height = 240, months = 24 } = {}) {
  const bars = monthly.slice(-months);
  if (!bars.length && rolling.length < 2) return empty("數據點不足，無法畫圖。");
  const day = (iso) => Date.parse(iso + "T00:00:00Z") / 86400000;
  const nextMonth = (iso) => { const d = new Date(iso + "T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() + 1); return d.getTime() / 86400000; };
  const t0 = bars.length ? day(bars[0].date) : day(rolling[0].date);
  const line = rolling.filter((p) => day(p.date) >= t0);
  const t1 = Math.max(bars.length ? nextMonth(bars.at(-1).date) : 0, line.length ? day(line.at(-1).date) + 7 : 0,
    latest ? day(latest.date) + 7 : 0);
  return responsive((box, W) => {
    const H = height, L = 66, R = 14, T = 14, B = 26;
    const hi = Math.max(...bars.map((b) => b.value), ...line.map((p) => p.value), latest?.value ?? 0, 1) * 1.08;
    const x = (t) => L + (W - L - R) * (t - t0) / (t1 - t0);
    const y = (v) => T + (H - T - B) * (1 - v / hi);
    const mid = (p) => x(day(p.date) + 3.5);                       // 一周畫在周中
    const path = line.map((p, i) => `${i ? "L" : "M"}${mid(p).toFixed(1)},${y(p.value).toFixed(1)}`).join("");
    const years = bars.filter((b) => b.date.slice(5, 7) === "01");
    box.innerHTML = `<div class="legend"><span><i style="background:var(--neutral-bar)"></i>月度（定論）</span>
        <span><i style="background:var(--series-1);height:2px;vertical-align:3px"></i>近 4 周平均</span>
        ${latest ? '<span><i style="background:transparent;border:2px solid var(--series-2);border-radius:50%;width:8px;height:8px"></i>最新一周（未齊）</span>' : ""}
        <span>${esc(unit)}</span></div>
      <svg width="${W}" height="${H}" role="img" aria-label="月度和周度出口">
        ${ticks(0, hi).map((v) => `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--hairline)"/>
          <text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${num(v, 0)}</text>`).join("")}
        ${bars.map((b) => { const x0 = x(day(b.date)), x1 = x(nextMonth(b.date));
          return `<g><title>${esc(b.date.slice(0, 7))}　月度 ${num(b.value, 0)}</title>
            <rect x="${x0 + 1}" y="${y(b.value)}" width="${Math.max(x1 - x0 - 2, 1)}" height="${Math.max(y(0) - y(b.value), 0)}" fill="var(--neutral-bar)" opacity="0.55"/></g>`; }).join("")}
        ${years.map((b) => `<text x="${x(day(b.date))}" y="${H - 7}">${esc(b.date.slice(0, 4))}</text>`).join("")}
        <path d="${path}" fill="none" stroke="var(--series-1)" stroke-width="2"/>
        ${line.map((p) => `<circle cx="${mid(p)}" cy="${y(p.value)}" r="5" fill="transparent"><title>${esc(p.date)} 那一周為止的 4 周平均 ${num(p.value, 0)}</title></circle>`).join("")}
        ${latest ? `<circle cx="${mid(latest)}" cy="${y(latest.value)}" r="4" fill="var(--panel, #fff)" stroke="var(--series-2)" stroke-width="2"><title>${esc(latest.date)} 那一周 ${num(latest.value, 0)}（未齊，會上修）</title></circle>` : ""}
        <line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="var(--axis)"/></svg>`;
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
