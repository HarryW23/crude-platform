// 赴華到港的堆疊圖，用 Apache ECharts 畫：滾輪縮放、按住拖動、底下的滑塊看全貌、鼠標停在一段上同一項一起亮、切換時有過渡。
// 算的部分（哪些項上色、每根柱怎麼分段、佔比、圖例和提示框寫什麼）都在 charts.js 的 stackModel / stackLegend / stackTip，
// 這裡只管畫，所以改口徑不用動這個文件。
// 庫是用到時才載入的（約 1.1 MB，瀏覽器會緩存；見 web/vendor/echarts/README.md）。載入失敗就退回 charts.js 的 weeklyStack
// （SVG 畫的，內容一樣，只是不能縮放）。顏色取平台自己的 CSS 變量，系統切換深淺色時跟着變。
import { stackEmpty, stackLegend, stackLegendClicks, stackModel, stackTip, weeklyStack } from "./charts.js";

const LIBRARY = "/static/vendor/echarts/echarts-6.1.0.esm.min.mjs";
let library = null;
// 載入失敗（服務正在重啟、網絡斷了一下）不記住：下一張圖再試一次。按日的那張圖（dailychart.js）也從這裡取
export const loadCharts = () => (library ??= import(LIBRARY).catch((error) => { library = null; throw error; }));

const RANGES = [["近 3 個月", 3], ["近 6 個月", 6], ["近 1 年", 12], ["全部", null]];
const LONG = 34;                         // 柱比這個多才值得先只看近半年（按周看兩年有一百多根）
const SLIDER = 16;                       // 柱比這個多才畫底下的滑塊
const OTHER = "\u0000other";             // 「其他」那一段的序列名（不會和真的名字撞上）
export const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
export const rgba = (hex, a) => {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) return hex;
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
};
const num = (v) => Math.round(v).toLocaleString("en-US");
// 放圖的地方離開頁面時叫 cleanup 一次；尺寸變了叫 resize。赴華到港的幾張圖共用。
// 光靠 ResizeObserver 不夠：圖所在的分頁被隱藏着（切到「逐筆船貨」）的時候尺寸已經是 0，之後整頁換走尺寸沒有變，
// 它不會再叫，圖表對象和深淺色的監聽就一直留在內存裡。所以另外盯着頁面上元素的增減
export function tend(slot, { resize, cleanup }) {
  const done = () => { sizes.disconnect(); nodes.disconnect(); cleanup(); };
  const sizes = new ResizeObserver(() => { if (slot.isConnected) resize(); else done(); });
  const nodes = new MutationObserver(() => { if (!slot.isConnected) done(); });
  sizes.observe(slot);
  nodes.observe(document.body, { childList: true, subtree: true });
}
// 圖底下那條滑塊的樣子：赴華到港的幾張圖共用
export const zoomSlider = (show) => {
  const surface = css("--surface"), axis = css("--axis"), accent = css("--accent");
  return { type: "slider", filterMode: "weakFilter", show, height: 20, bottom: 10, borderColor: "transparent", backgroundColor: css("--soft"),
    fillerColor: rgba(accent, 0.16), showDetail: false, brushSelect: false, moveHandleSize: 0, handleSize: "110%",
    handleStyle: { color: surface, borderColor: accent, borderWidth: 1.5 },
    dataBackground: { lineStyle: { color: axis, width: 1 }, areaStyle: { color: axis, opacity: 0.35 } },
    selectedDataBackground: { lineStyle: { color: accent, width: 1 }, areaStyle: { color: accent, opacity: 0.25 } } };
};

// slot：放圖的地方。ranges：放「近 3 個月 / 近 6 個月 / 近 1 年 / 全部」那排按鈕的地方（可以不給）。
// 回傳 { update(weeks, series, options) }：參數和 weeklyStack 一樣，每次狀態變了調一次；同一種分法之間切換時保留正在看的那一段。
export function stackView(slot, { height = 340, ranges = null } = {}) {
  const box = document.createElement("div");
  box.className = "chart stack";
  box.innerHTML = `<div class="legend"></div><div class="plot" style="height:${height}px"></div>`;
  const legend = box.firstElementChild, plot = box.lastElementChild;
  let chart = null, fallback = false, args = null, model = null;
  let shape = null;                      // 上次畫的是哪種分法、幾根柱：變了就重新定看哪一段
  let range;                             // 看哪一段：月數；null = 全部；"custom" = 自己縮放、拖動過
  let applying = false;                  // 正在由代碼改看的那一段（不算用戶自己拖的）

  // 「近 N 個月」從哪根柱數起：最新那份表裡第一根還沒到（或一部分沒到）的柱，往後的都帶上
  const anchor = () => {
    const k = model.weeks.findIndex((w) => !w.as_of && (w.future || model.unsettled(w)));
    return k < 0 ? model.weeks.length - 1 : k;
  };
  const back = (months) => model.monthly ? months : Math.round(months * 4.345);
  const windowOf = (value) => {
    const end = model.weeks.length - 1;
    return { startValue: typeof value === "number" ? Math.max(0, anchor() - back(value)) : 0, endValue: end };
  };
  function drawRanges() {
    if (!ranges) return;
    const usable = fallback || !model ? [] : RANGES.filter(([, months]) => months != null && back(months) < anchor());
    ranges.hidden = !usable.length;                          // 歷史不比最短的那一檔長：這排按鈕沒有用
    ranges.innerHTML = usable.length ? [...usable, RANGES.at(-1)].map(([text, months]) =>
      `<button type="button" data-range="${months ?? "all"}" class="${range === months ? "on" : ""}">${text}</button>`).join("") : "";
    ranges.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      range = b.dataset.range === "all" ? null : Number(b.dataset.range);
      applying = true;
      chart.dispatchAction({ type: "dataZoom", ...windowOf(range) });
      applying = false;
      drawRanges();
    }));
  }

  function option() {
    const m = model, weeks = m.weeks, n = weeks.length;
    const surface = css("--surface"), ink2 = css("--ink-2"), muted = css("--muted"), hair = css("--hairline"), axis = css("--axis");
    const band = css("--band");
    const colour = (i) => i < 0 ? css("--other-fill") : css(`--stack-${i + 1}`);
    const long = !m.monthly && n > 60;                       // 跨了一年多：周的標籤帶上年份
    const tick = (iso) => m.monthly ? iso.slice(0, 7) : long ? iso.slice(2) : iso.slice(5);
    const cells = weeks.map(m.parts);                        // 每根柱的各段；段數和順序每根柱都一樣
    const columns = n ? cells[0].map(([name, label, ci]) => ({ name, label, ci })) : [];
    const stacked = !m.asLine;
    // 看不見的一條線：底下滑塊裡的輪廓用它（各柱的合計），掛在另一根不顯示的縱軸上，不影響主軸的刻度
    const series = [{ id: "outline", name: "合計", type: "line", yAxisIndex: 1, silent: true, showSymbol: false, lineStyle: { opacity: 0 },
      tooltip: { show: false }, emphasis: { disabled: true }, data: weeks.map((w) => m.whole(w) / 10) }];
    // 「還沒到」的底色：從最新那份表裡第一根整段還沒到的柱起，到最右邊，上沿寫一行字。
    // 自己按格子的邊界畫：圖表庫現成的區域標記在類別軸上對準的是柱子的中心，頭尾兩根各被切掉一半，只有一根時寬度是 0、整塊不見
    // future：去掉幾類還沒到的貨之後（charts.js 的 cutStack），柱還在下載日之後、但不一定整根是斜紋，底色照舊從它起
    const aheadFrom = weeks.findIndex((w) => (w.future ?? w.ahead) && !w.as_of);
    if (aheadFrom >= 0) {
      const text = m.monthly ? "整月還沒到" : `${weeks[aheadFrom].from.slice(5)} 下載，往右還沒到`;
      series.push({ id: "ahead", name: "還沒到", type: "custom", yAxisIndex: 1, silent: true, z: 1, tooltip: { show: false },
        data: [[aheadFrom, n - 1, 0]], encode: { x: [0, 1], y: 2 },
        renderItem: (params, api) => {
          const grid = params.coordSys, half = api.size([1, 0])[0] / 2;
          const left = Math.max(api.coord([api.value(0), 0])[0] - half, grid.x);
          const right = Math.min(api.coord([api.value(1), 0])[0] + half, grid.x + grid.width);
          if (!(right > left)) return null;
          const narrow = right - left < 150;                 // 窄的時候字靠右邊線往左寫，不伸出圖外
          return { type: "group", children: [
            { type: "rect", shape: { x: left, y: grid.y, width: right - left, height: grid.height }, style: { fill: rgba(band, 0.5) } },
            { type: "text", style: { text, x: narrow ? right : (left + right) / 2, y: grid.y - 6, fill: muted, fontSize: 11,
              align: narrow ? "right" : "center", verticalAlign: "bottom" } }] };
        } });
    }
    if (stacked) {
      // 兩層：下面一層是各項已到的（實心），上面一層是各項還沒到的（同色斜紋）。整根都沒到的柱只有上面一層
      for (const layer of ["arrived", "coming"]) columns.forEach(({ name, ci }, j) => {
        const c = colour(ci), hatched = layer === "coming";
        series.push({ id: `${layer}:${name}`, name: name || OTHER, type: "bar", stack: "all", barMaxWidth: m.monthly ? 56 : 30, barCategoryGap: "26%",
          data: weeks.map((w, i) => {
            const [, , , kb, coming] = cells[i][j];
            const v = m.size(w, hatched ? coming ?? kb : coming == null ? 0 : kb - coming);
            return v > 0 ? v : null;
          }),
          itemStyle: hatched
            ? { color: ci < 0 ? c : rgba(c, 0.26), borderColor: surface, borderWidth: 0.6,
                decal: { symbol: "rect", color: ci < 0 ? rgba(css("--neutral-bar"), 0.45) : c, dashArrayX: [1, 0], dashArrayY: [2, 3], rotation: -Math.PI / 4 } }
            : { color: c, borderColor: surface, borderWidth: 0.6 },
          // 鼠標停在一段上：同一項在所有柱裡一起亮，別的變淡（「其他」不這樣，不然整張圖都淡了）
          emphasis: { focus: ci < 0 ? "none" : "series", itemStyle: { borderColor: surface } }, blur: { itemStyle: { opacity: 0.3 } },
          animationDurationUpdate: 400 });
      });
      // 柱頂寫合計：只在按月看量、而且每一項都畫出來的時候（「其他」沒畫時柱頂不是合計；按周太擠）
      series.push({ id: "total", name: "合計", type: "bar", stack: "all", silent: true, tooltip: { show: false }, data: weeks.map(() => 0),
        label: { show: m.monthly && !m.share && m.focus == null && !m.hidden, position: "top", distance: 4, color: muted, fontSize: 11,
          // 空的柱（只看已到時還沒到的月）不寫「0」
          formatter: (p) => m.whole(weeks[p.dataIndex]) > 0 ? num(m.whole(weeks[p.dataIndex]) / 10) : "" },
        labelLayout: { hideOverlap: true } });
    } else {
      // 只看一項的佔比：折線。已到的實線、實心點；還沒到的（含一部分沒到的）從前一個點接着畫虛線、空心點
      const c = colour(columns[0].ci), dots = n <= 40;
      const value = (i) => m.whole(weeks[i]) > 0 ? m.heights[i] : null;
      const open = weeks.map(m.unsettled);
      series.push({ id: "line:arrived", name: m.focus, type: "line", data: weeks.map((_, i) => open[i] ? null : value(i)),
        symbol: "circle", showSymbol: dots, symbolSize: 7, lineStyle: { width: 2, color: c }, itemStyle: { color: c }, emphasis: { disabled: true } });
      // 虛線要從最後一個已到的點接出來，所以那個點也在這條線的數據裡，但不畫記號（不然空心圈會蓋住它本來的實心點）。
      // 空心點是「底色的心 + 有色的邊」：圖表庫自帶的空心圈心是寫死的白色，深色底上是一顆白點
      series.push({ id: "line:coming", name: m.focus, type: "line",
        data: weeks.map((_, i) => open[i] ? value(i) : open[i + 1] ? { value: value(i), symbol: "none" } : null),
        symbol: "circle", showSymbol: dots, symbolSize: 7, lineStyle: { width: 2, type: [5, 4], color: c },
        itemStyle: { color: surface, borderColor: c, borderWidth: 2 }, emphasis: { disabled: true } });
    }
    const slider = n > SLIDER;
    return {
      animationDuration: 450, animationEasing: "cubicOut", aria: { enabled: false },
      textStyle: { fontFamily: getComputedStyle(document.body).fontFamily },
      grid: { left: 6, right: 12, top: 26, bottom: slider ? 54 : 10, containLabel: true },
      xAxis: { type: "category", data: weeks.map((w) => w.from), axisTick: { show: false }, axisLine: { lineStyle: { color: axis } },
        axisLabel: { color: ink2, fontSize: 11, hideOverlap: true, margin: 10, formatter: tick } },
      // 堆疊的佔比每根柱都到 100%：刻度固定 0、25、50、75、100（不畫「其他」時到不了 100，照常自動定）
      yAxis: [{ type: "value", min: 0, ...(m.share && m.focus == null && !m.hidden ? { max: 100, interval: 25 } : { max: null, interval: null }), splitNumber: 4,
        axisLabel: { color: ink2, fontSize: 11, formatter: (v) => m.share ? `${v}%` : num(v) }, splitLine: { lineStyle: { color: hair } } },
        { type: "value", show: false }],
      tooltip: { trigger: "axis", confine: true, backgroundColor: surface, borderColor: axis, borderWidth: 1, padding: [6, 9],
        axisPointer: { type: stacked ? "shadow" : "line", shadowStyle: { color: rgba(band, 0.55) }, lineStyle: { color: axis } },
        extraCssText: "border-radius:6px;box-shadow:0 4px 14px rgba(0,0,0,.12);",
        // 是哪一根柱按軸上的類別認（就是那根柱的起始日），不按各序列自己的序號
        formatter: (ps) => `<div class="stack-tip">${stackTip(m, weeks.find((w) => w.from === ps[0].axisValue) ?? weeks[ps[0].dataIndex])}</div>` },
      dataZoom: [
        // weakFilter：「還沒到」的底色跨好幾根柱，只要有一部分在看的那一段裡就留着（柱子只有一個橫坐標，和普通的過濾一樣）
        { type: "inside", filterMode: "weakFilter", zoomOnMouseWheel: true, moveOnMouseMove: true, minValueSpan: Math.min(3, Math.max(n - 1, 0)) },
        zoomSlider(slider),
      ],
      series,
    };
  }

  function draw() {
    if (!args) return;
    const [weeks, series, options] = args;
    if (fallback || !weeks.length) {                         // 沒有圖表庫，或者這種分法一根柱都湊不出來
      slot.replaceChildren(fallback ? weeklyStack(weeks, series, options) : Object.assign(document.createElement("div"),
        { className: "chart", innerHTML: `<p class="muted">${stackEmpty(options.monthly)}</p>` }));
      slot.stack = { engine: fallback ? "svg" : "echarts", chart: null, model: null };
      shape = null;
      model = null;
      drawRanges();
      return;
    }
    if (!chart) return;                                      // 庫還在載入，載入完會再畫
    model = stackModel(weeks, series, options);
    if (box.parentNode !== slot) { slot.replaceChildren(box); chart.resize(); }
    const opt = option(), now = `${model.monthly}:${weeks.length}`;
    if (shape !== now) {                                     // 換了分法（或數據變了）：重新定看哪一段
      shape = now;
      range = !model.monthly && anchor() > LONG ? 6 : null;  // 按周有一百多根時先看近半年，其餘拖滑塊
      for (const zoom of opt.dataZoom) Object.assign(zoom, { rangeMode: ["value", "value"], ...windowOf(range) });
    }
    // 先收起提示框：它記着鼠標底下是第幾條序列，序列一換（例如點了柱裡的一段）它再去找就找不到，圖表庫會報錯
    chart.dispatchAction({ type: "hideTip" });
    chart.setOption(opt, { replaceMerge: ["series"] });
    legend.innerHTML = stackLegend(model, options);
    stackLegendClicks(legend, model, options);
    slot.stack = { engine: "echarts", chart, model };
    drawRanges();
  }

  slot.replaceChildren(box);
  let gone = false;                      // 庫還沒載入完頁面就換走了：載入完也不再建圖
  loadCharts().then((echarts) => {
    if (gone || !slot.isConnected) return;
    chart = echarts.init(plot);
    // 點柱裡的一段：只看那一項；正在只看一項時再點一下回到全部
    chart.on("click", (p) => {
      const pick = args?.[2]?.onPick;
      if (pick && p.componentType === "series" && p.seriesType === "bar" && p.seriesName && p.seriesName !== OTHER) {
        pick(model.focus === p.seriesName ? null : p.seriesName);
      }
    });
    // 鼠標停在一段上：圖表庫只會亮那一條序列，而同一項有兩條（已到的實心、還沒到的斜紋），另一條會跟着別的項一起變淡。
    // 按名字再亮一次，兩條就一起亮了（停在圖例上本來就是按名字亮的）
    const together = (type) => (p) => {
      if (p.componentType === "series" && p.seriesType === "bar" && p.seriesName && p.seriesName !== OTHER) {
        chart.dispatchAction({ type, seriesName: p.seriesName });
      }
    };
    chart.on("mouseover", together("highlight"));
    chart.on("mouseout", together("downplay"));
    chart.on("datazoom", () => { if (!applying && range !== "custom") { range = "custom"; drawRanges(); } });
    draw();
  }, () => { fallback = true; draw(); });
  // 鼠標停在圖例上：那一項在所有柱裡一起亮
  legend.addEventListener("pointerover", (ev) => {
    const b = ev.target.closest("button[data-focus]");
    if (b?.dataset.focus && model?.focus == null) chart?.dispatchAction({ type: "highlight", seriesName: b.dataset.focus });
  });
  legend.addEventListener("pointerout", (ev) => {
    const b = ev.target.closest("button[data-focus]");
    if (b?.dataset.focus) chart?.dispatchAction({ type: "downplay", seriesName: b.dataset.focus });
  });
  // 寬度變了跟着變；頁面換走了就把圖表釋放掉。深淺色切換時重畫（顏色是畫的時候從 CSS 變量裡讀的）
  const scheme = matchMedia("(prefers-color-scheme: dark)"), recolor = () => { if (chart && model) draw(); };
  tend(slot, { resize: () => chart?.resize(), cleanup: () => {
    gone = true;
    scheme.removeEventListener("change", recolor);
    chart?.dispose();
    chart = null;
  } });
  scheme.addEventListener("change", recolor);
  return { update(weeks, series, options = {}) { args = [weeks, series, options]; draw(); } };
}
