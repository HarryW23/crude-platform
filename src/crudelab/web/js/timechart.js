// 可縮放的走勢圖：滾輪縮放、拖動平移、十字線、近 1 月 / 3 月 / 1 年 / 3 年 / 全部。
// 用 TradingView 的 Lightweight Charts（見 web/vendor/lightweight-charts/README.md）。只用它的折線，不帶指標和畫線工具。
// 許可要求的署名在頁面最下面（index.html、admin.html 的 footer），不在每張圖下面重複；頁面上有這種圖時才顯示（credit）。
// 庫是用到時才載入的（約 200 KB，瀏覽器會緩存）；載入失敗就退回原來那幾張固定寬度的圖（charts.js）。
// 顏色取平台自己的 CSS 變量，系統切換深淺色時跟着變。
import { lineChart, pairChart } from "./charts.js";
import { esc, num } from "./ui.js";

const LIBRARY = "/static/vendor/lightweight-charts/lightweight-charts-5.3.0.mjs";
let library = null;
// 載入失敗（服務正在重啟、網絡斷了一下）不記住：下一張圖再試一次，不然整次瀏覽都只剩舊圖
const load = () => (library ??= import(LIBRARY).catch((error) => { library = null; throw error; }));

const RANGES = [["1 月", 31], ["3 月", 92], ["1 年", 366], ["3 年", 1096], ["全部", null]];
const DEFAULT_RANGE = "1 年";            // 打開時先看最近一年：歷史長的序列全畫出來，近端擠成幾個像素
const MIN_POINTS = 6;                    // 一段裡少於這麼多個點的按鈕不給（月度指標看「1 月」只有一兩個點）
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const day = (iso, offset) => { const d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + offset); return d.toISOString().slice(0, 10); };
// 頁腳的署名：頁面上有可縮放的走勢圖才顯示，沒有就藏起來（後台大部分頁面、沒有走勢圖的前台頁面都不顯示）
function credit() {
  const foot = document.querySelector("footer.site-foot");
  if (foot) foot.hidden = !document.querySelector(".chart.tv canvas");
}

// 小數位按量級：幾百以上不要小數；1 以下（持倉佔比這類）留三位，不然 0.178 和 0.182 看起來一樣
const digitsFor = (values) => {
  const peak = values.reduce((m, v) => Math.max(m, Math.abs(v)), 0);
  return peak >= 200 ? 0 : peak >= 1 ? 2 : 3;
};

// 一條線。points: [{date: "YYYY-MM-DD", value}]（日期從早到晚）；
// markers: [{date, label}]：不在線上畫東西，鼠標移到那天時讀數裡寫出 label（例如換月日）。
// memory：同一個位置重畫時（例如切換口徑）沿用上次看的那一段，傳同一個空對象進來即可。
export function timeChart(points, { unit = "", height = 320, markers = [], memory = null } = {}) {
  return timeLines([{ name: "", points, unit }], { height, markers, memory });
}

// 幾條線，共用一條時間軸。lines: [{name, points, unit, dashed, pane}]：
//   同一格（pane）的線共用縱軸，單位要一樣（例如價格和公允價值）；單位不同的放不同的格（例如價格和綜合分數），
//   一格一個縱軸，上下對齊着看，不在一格裡疊兩個縱軸。
// panes：各格的高度（像素），不給就是一格、height 高。
export function timeLines(lines, { height = 320, panes = null, markers = [], memory = null } = {}) {
  // 空值、非數字的點不畫（圖表庫遇到會報錯，整張圖退回舊圖）；一個點都沒有的線不要
  lines = lines.map((l) => ({ ...l, points: l.points.filter((p) => p.value != null && Number.isFinite(p.value)) }))
    .filter((l) => l.points.length);
  const dates = [...new Set(lines.flatMap((l) => l.points.map((p) => p.date)))].sort();
  const heights = panes ?? [height];
  if (dates.length < 2) return fallback(lines, heights, markers);
  const box = document.createElement("div");
  box.className = "chart tv";
  const paneOf = (l) => Math.min(l.pane ?? 0, heights.length - 1);
  const digits = heights.map((_, i) => digitsFor(lines.filter((l) => paneOf(l) === i).flatMap((l) => l.points.map((p) => p.value))));
  const first = dates[0], last = dates.at(-1);
  box.innerHTML = `<div class="row tv-bar"><div class="tabs" role="group" aria-label="看多長一段">
      ${RANGES.map(([label]) => `<button type="button" data-range="${label}">${label}</button>`).join("")}</div>
      <span class="tv-read" aria-live="off"></span></div>
    <div class="tv-plot" style="height:${heights.reduce((a, h) => a + h, 0)}px" role="img"
      aria-label="走勢圖，${esc(first)} 至 ${esc(last)}，可縮放"></div>`;
  const plot = box.querySelector(".tv-plot"), read = box.querySelector(".tv-read");
  // 標記日當天沒有數據點時，算在之後的第一個數據點上
  const placed = new Map();
  for (const m of markers) {
    const hit = dates.find((d) => d >= m.date);
    if (hit) placed.set(hit, [...(placed.get(hit) ?? []), m.label]);
  }
  const at = lines.map((l) => new Map(l.points.map((p) => [p.date, p.value])));
  const colors = lines.map((_, i) => `var(--series-${i + 1})`);
  // 讀數：一條線就是「日期 值 單位」；幾條線每條前面加色塊和名字（當圖例用）。那天沒有值的線寫「—」
  const show = (iso) => {
    const parts = lines.map((l, i) => {
      const v = at[i].get(iso);
      const value = `<b>${v == null ? "—" : num(v, digits[paneOf(l)])}</b>${l.unit ? ` <span class="muted">${esc(l.unit)}</span>` : ""}`;
      return lines.length > 1 ? `<span class="tv-item"><i style="background:${colors[i]}${l.dashed ? ";height:2px;vertical-align:3px" : ""}"></i>${esc(l.name)} ${value}</span>` : value;
    });
    read.innerHTML = `${esc(iso)}　${parts.join("　")}`
      + (placed.has(iso) ? `　<span class="muted">${esc(placed.get(iso).join("、"))}</span>` : "");
  };
  show(last);
  load().then((lwc) => {
    if (!box.isConnected) return;         // 庫還沒載入完就切走了（換指標、換口徑）：這張圖不用畫了
    const theme = () => ({
      layout: { background: { type: lwc.ColorType.Solid, color: "transparent" }, textColor: css("--muted"), fontSize: 11,
        // 圖上不放 TradingView 的標誌（壓在線上）：每頁最下面的署名已經滿足許可的要求（見 vendor 目錄的 README）
        fontFamily: getComputedStyle(document.body).fontFamily, attributionLogo: false,
        panes: { separatorColor: css("--hairline"), separatorHoverColor: css("--hairline"), enableResize: false } },
      grid: { vertLines: { visible: false }, horzLines: { color: css("--hairline") } },
      rightPriceScale: { borderColor: css("--axis"), minimumWidth: 64 },     // 幾格的縱軸一樣寬，上下才對得齊
      timeScale: { borderColor: css("--axis") },
      crosshair: { mode: lwc.CrosshairMode.Magnet, vertLine: { color: css("--axis"), labelBackgroundColor: css("--ink-2") },
        horzLine: { color: css("--axis"), labelBackgroundColor: css("--ink-2") } },
    });
    const chart = lwc.createChart(plot, { autoSize: true, ...theme(),
      localization: { locale: "zh-TW", dateFormat: "yyyy-MM-dd" },
      timeScale: { borderColor: css("--axis"), rightOffset: 3, fixLeftEdge: true, fixRightEdge: false, minBarSpacing: 0.02 },
      handleScale: { axisPressedMouseMove: { time: true, price: false } } });
    const series = lines.map((l, i) => {
      const d = digits[paneOf(l)];
      const s = chart.addSeries(lwc.LineSeries, { color: css(`--series-${i + 1}`), lineWidth: 2, priceLineVisible: false,
        lineStyle: l.dashed ? lwc.LineStyle.Dashed : lwc.LineStyle.Solid, lastValueVisible: true, crosshairMarkerRadius: 4,
        priceFormat: { type: "custom", formatter: (v) => num(v, d), minMove: 10 ** -d } }, paneOf(l));
      s.setData(l.points.map((p) => ({ time: p.date, value: p.value })));
      return s;
    });
    chart.panes().forEach((pane, i) => { if (heights[i]) pane.setHeight(heights[i]); });
    requestAnimationFrame(credit);                // 畫布是圖表庫自己加的，等它加進去再看
    chart.subscribeCrosshairMove((param) => show(typeof param.time === "string" ? param.time : last));
    const buttons = [...box.querySelectorAll("[data-range]")];
    const select = (label) => {
      buttons.forEach((b) => b.classList.toggle("on", b.dataset.range === label));
      if (memory) memory.label = label;
    };
    const zoom = (label) => {
      const days = RANGES.find(([l]) => l === label)?.[1];
      select(label);
      if (days == null || day(last, -days) <= first) chart.timeScale().fitContent();
      else chart.timeScale().setVisibleRange({ from: day(last, -days), to: last });
    };
    buttons.forEach((b) => b.addEventListener("click", () => zoom(b.dataset.range)));
    // 沒意義的按鈕不給：歷史不夠長（只有半年數據時「3 年」和「全部」是同一張圖），或者那一段裡點太少
    const span = (new Date(last) - new Date(first)) / 86400000;
    buttons.forEach((b) => {
      const d = RANGES.find(([l]) => l === b.dataset.range)[1];
      b.hidden = d != null && (d >= span || dates.filter((x) => x >= day(last, -d)).length < MIN_POINTS);
    });
    const usable = (label) => buttons.some((b) => b.dataset.range === label && !b.hidden);
    // 上次看的那一段和這次的數據有沒有重疊（換了個歷史起點晚得多的口徑時可能沒有）：沒有就按預設的看
    const iso = (t) => typeof t === "string" ? t : `${t.year}-${String(t.month).padStart(2, "0")}-${String(t.day).padStart(2, "0")}`;
    // 光有重疊不夠，那一段裡至少要有兩個點：在日度的圖上放大到三天，換成周度的口徑後那三天裡一個點都沒有，
    // 圖會縮成一個空點，還會把記下來的那一段改壞（第五輪審計）
    const overlaps = (range) => dates.filter((d) => d >= iso(range.from) && d <= iso(range.to)).length >= 2;
    // 重畫時沿用上次看的那一段：上次按了按鈕就照那個按鈕（按這次數據的最後一天算），上次是自己拖的就照原來的日期
    if (memory?.label && usable(memory.label)) zoom(memory.label);
    else if (memory?.range && !memory.label && overlaps(memory.range)) {
      try { chart.timeScale().setVisibleRange(memory.range); } catch { zoom(usable(DEFAULT_RANGE) ? DEFAULT_RANGE : "全部"); }
    } else zoom(usable(DEFAULT_RANGE) ? DEFAULT_RANGE : "全部");
    if (memory) chart.timeScale().subscribeVisibleTimeRangeChange((range) => { if (range) memory.range = range; });
    // 自己滾輪縮放、按住拖動之後，哪個按鈕都不算選中（只是點一下看讀數不算）
    const release = () => select(null);
    plot.addEventListener("wheel", release, { passive: true });
    plot.addEventListener("pointermove", (ev) => { if (ev.buttons) release(); });
    const scheme = matchMedia("(prefers-color-scheme: dark)");
    const repaint = () => {
      chart.applyOptions(theme());
      series.forEach((s, i) => s.applyOptions({ color: css(`--series-${i + 1}`) }));
    };
    scheme.addEventListener("change", repaint);
    // 圖被換掉、頁面切走時收拾乾淨：不然每開一次就多留一張畫布
    new MutationObserver((_, observer) => {
      if (!box.isConnected) { observer.disconnect(); scheme.removeEventListener("change", repaint); chart.remove(); credit(); }
    }).observe(document.body, { childList: true, subtree: true });
  }).catch(() => box.replaceWith(fallback(lines, heights, markers)));   // 庫載入不了（文件缺了、瀏覽器太舊）：不讓頁面空着
  return box;
}

// 原來那幾張固定寬度的圖：一條線用 lineChart，同一格的兩條用 pairChart，分格的上下各一張
function fallback(lines, heights, markers) {
  if (!lines.length) return lineChart([], { height: heights[0] });          // 一個點都沒有：顯示「數據點不足」
  if (lines.length === 1) return lineChart(lines[0].points, { unit: lines[0].unit, height: Math.min(heights[0], 260), markers });
  if (heights.length === 1) {
    return pairChart(lines.map((l, i) => ({ name: l.name, color: `var(--series-${i + 1})`, points: l.points })),
      { unit: lines[0].unit, height: heights[0] });
  }
  const box = document.createElement("div");
  for (const l of lines) box.append(lineChart(l.points, { unit: l.unit || l.name, height: heights[l.pane ?? 0] ?? 150 }));
  return box;
}
