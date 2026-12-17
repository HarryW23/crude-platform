// 可縮放的走勢圖：滾輪縮放、拖動平移、十字線、近 1 月 / 3 月 / 1 年 / 全部。
// 用 TradingView 的 Lightweight Charts（見 web/vendor/lightweight-charts/README.md）。只用它的折線，不帶指標和畫線工具。
// 庫是用到時才載入的（約 200 KB，瀏覽器會緩存）；載入失敗就退回原來那張固定寬度的圖（charts.js 的 lineChart）。
// 顏色取平台自己的 CSS 變量，系統切換深淺色時跟着變。
import { lineChart } from "./charts.js";
import { esc, num } from "./ui.js";

const LIBRARY = "/static/vendor/lightweight-charts/lightweight-charts-5.3.0.mjs";
let library = null;
const load = () => (library ??= import(LIBRARY));

const RANGES = [["1 月", 31], ["3 月", 92], ["1 年", 366], ["3 年", 1096], ["全部", null]];
const DEFAULT_RANGE = "1 年";            // 打開時先看最近一年：歷史長的序列全畫出來，近端擠成幾個像素
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const day = (iso, offset) => { const d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + offset); return d.toISOString().slice(0, 10); };

// points: [{date: "YYYY-MM-DD", value}]（日期從早到晚）；markers: [{date, label}] 標在線上（例如換月日）
export function timeChart(points, { unit = "", height = 320, markers = [] } = {}) {
  if (points.length < 2) return lineChart(points, { unit, height, markers });
  const box = document.createElement("div");
  box.className = "chart tv";
  const digits = Math.max(...points.map((p) => Math.abs(p.value))) >= 200 ? 0 : 2;
  box.innerHTML = `<div class="row tv-bar"><div class="tabs" role="group" aria-label="看多長一段">
      ${RANGES.map(([label]) => `<button type="button" data-range="${label}">${label}</button>`).join("")}</div>
      <span class="tv-read" aria-live="off"></span><span class="muted">${esc(unit)}</span></div>
    <div class="tv-plot" style="height:${height}px"></div>
    <p class="muted tv-note">滾輪縮放，按住拖動。圖表：<a href="https://www.tradingview.com/" target="_blank" rel="noopener">TradingView Lightweight Charts™</a></p>`;
  const plot = box.querySelector(".tv-plot"), read = box.querySelector(".tv-read");
  const last = points.at(-1);
  // 標記日當天沒有數據點時，標在之後的第一個數據點上。線上只畫一個點，是什麼寫在上面的讀數裡（字都寫在線上會糊成一片）
  const placed = new Map();
  for (const m of markers) {
    const hit = points.find((p) => p.date >= m.date);
    if (hit) placed.set(hit.date, [...(placed.get(hit.date) ?? []), m.label]);
  }
  const show = (p) => {
    read.innerHTML = `${esc(p.date)}　<b>${num(p.value, digits)}</b>`
      + (placed.has(p.date) ? `　<span class="muted">${esc(placed.get(p.date).join("、"))}</span>` : "");
  };
  show(last);
  load().then((lwc) => {
    const theme = () => ({
      layout: { background: { type: lwc.ColorType.Solid, color: "transparent" }, textColor: css("--muted"), fontSize: 11,
        fontFamily: getComputedStyle(document.body).fontFamily, attributionLogo: true },
      grid: { vertLines: { visible: false }, horzLines: { color: css("--hairline") } },
      rightPriceScale: { borderColor: css("--axis") }, timeScale: { borderColor: css("--axis") },
      crosshair: { mode: lwc.CrosshairMode.Magnet, vertLine: { color: css("--axis"), labelBackgroundColor: css("--ink-2") },
        horzLine: { color: css("--axis"), labelBackgroundColor: css("--ink-2") } },
    });
    const chart = lwc.createChart(plot, { autoSize: true, ...theme(),
      localization: { locale: "zh-TW", dateFormat: "yyyy-MM-dd", priceFormatter: (v) => num(v, digits) },
      timeScale: { borderColor: css("--axis"), rightOffset: 3, fixLeftEdge: true, fixRightEdge: false, minBarSpacing: 0.02 },
      handleScale: { axisPressedMouseMove: { time: true, price: false } } });
    const series = chart.addSeries(lwc.LineSeries, { color: css("--series-1"), lineWidth: 2, priceLineVisible: false,
      lastValueVisible: true, crosshairMarkerRadius: 4, priceFormat: { type: "custom", formatter: (v) => num(v, digits), minMove: 10 ** -digits } });
    series.setData(points.map((p) => ({ time: p.date, value: p.value })));
    if (placed.size) {
      lwc.createSeriesMarkers(series, [...placed.keys()].sort().map((time) =>
        ({ time, position: "inBar", shape: "circle", size: 0.5, color: css("--neutral-bar") })));
    }
    const by = new Map(points.map((p) => [p.date, p]));
    chart.subscribeCrosshairMove((param) => {
      const iso = typeof param.time === "string" ? param.time : null;
      show(iso && by.has(iso) ? by.get(iso) : last);
    });
    const buttons = [...box.querySelectorAll("[data-range]")];
    const zoom = (label) => {
      const days = RANGES.find(([l]) => l === label)?.[1];
      buttons.forEach((b) => b.classList.toggle("on", b.dataset.range === label));
      if (days == null || day(last.date, -days) <= points[0].date) chart.timeScale().fitContent();
      else chart.timeScale().setVisibleRange({ from: day(last.date, -days), to: last.date });
    };
    buttons.forEach((b) => b.addEventListener("click", () => zoom(b.dataset.range)));
    // 歷史不夠長的按鈕不給：只有半年數據時「3 年」和「全部」是同一張圖
    const span = (new Date(last.date) - new Date(points[0].date)) / 86400000;
    buttons.forEach((b) => { const d = RANGES.find(([l]) => l === b.dataset.range)[1]; b.hidden = d != null && d >= span; });
    zoom(span > 366 ? DEFAULT_RANGE : "全部");
    // 自己拖動、縮放之後，哪個按鈕都不算選中
    plot.addEventListener("wheel", () => buttons.forEach((b) => b.classList.remove("on")), { passive: true });
    plot.addEventListener("pointerdown", () => buttons.forEach((b) => b.classList.remove("on")));
    const scheme = matchMedia("(prefers-color-scheme: dark)");
    const repaint = () => { chart.applyOptions(theme()); series.applyOptions({ color: css("--series-1") }); };
    scheme.addEventListener("change", repaint);
    // 圖被換掉、頁面切走時收拾乾淨：不然每開一次指標就多留一張畫布
    new MutationObserver((_, observer) => {
      if (!box.isConnected) { observer.disconnect(); scheme.removeEventListener("change", repaint); chart.remove(); }
    }).observe(document.body, { childList: true, subtree: true });
  }).catch(() => {                        // 庫載入不了（文件缺了、瀏覽器太舊）：退回原來的圖，不讓頁面空着
    box.replaceWith(lineChart(points, { unit, height: Math.min(height, 260), markers }));
  });
  return box;
}
