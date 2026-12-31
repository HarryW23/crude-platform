// 赴華到港最上面那張按日的圖（已到、已裝船在途、排期未裝，疊一條 7 天滾動平均），用 Apache ECharts 畫：
// 滾輪縮放、按住拖動、底下的滑塊看全貌、鼠標停在哪一天就出那一天的數。和下面四張堆疊圖（stackchart.js）是同一個庫、同一種滑塊。
// 算的部分（哪幾種有量、合計、7 天平均、從哪天起還沒到、圖例和提示框寫什麼）在 charts.js 的 arrivalModel，這裡只管畫。
// 庫載入不了時退回 charts.js 的 arrivalBars（SVG 畫的，內容一樣，只是不能縮放，提示是瀏覽器自帶的）。
import { arrivalBars, arrivalModel } from "./charts.js";
import { css, loadCharts, rgba, tend, zoomSlider } from "./stackchart.js";

const SLIDER = 16;                       // 柱比這個多才畫底下的滑塊（和堆疊圖一樣）
const num = (v) => Math.round(v).toLocaleString("en-US");

// slot：放圖的地方。bars：[{date, delivered, loaded, planned, forecast}]（千桶，或千噸）。
// 畫好以後把圖表對象掛在 slot.daily 上（{ engine, chart, model }），頁面測試從那裡讀畫了什麼。
export function dailyView(slot, bars, { height = 300 } = {}) {
  if (!bars.length) { slot.replaceChildren(arrivalBars(bars)); return; }
  const model = arrivalModel(bars), n = bars.length;
  const box = document.createElement("div");
  box.className = "chart daily";
  box.innerHTML = `<div class="legend">${model.legend}</div><div class="plot" style="height:${height}px"></div>`;
  const plot = box.lastElementChild;
  let chart = null;

  function option() {
    const surface = css("--surface"), ink2 = css("--ink-2"), muted = css("--muted"), hair = css("--hairline"), axis = css("--axis");
    const blue = css("--series-1"), grey = css("--neutral-bar"), band = css("--band");
    // 還沒到的畫成斜紋：在途的和已到的同色，排期未裝的中性灰（和下面幾張圖、Kpler 自己的圖一樣）
    const hatch = (c) => ({ color: rgba(c, 0.26), decal: { symbol: "rect", color: c, dashArrayX: [1, 0], dashArrayY: [2, 3], rotation: -Math.PI / 4 } });
    const look = { delivered: { color: blue }, loaded: hatch(blue), forecast: hatch(blue), planned: hatch(grey) };
    // 看不見的一條線：底下滑塊裡的輪廓用它（每天的合計），掛在另一根不顯示的縱軸上
    const series = [{ id: "outline", name: "合計", type: "line", yAxisIndex: 1, silent: true, showSymbol: false, lineStyle: { opacity: 0 },
      tooltip: { show: false }, emphasis: { disabled: true }, data: model.totals }];
    for (const [key, name] of model.kinds) {
      series.push({ id: key, name, type: "bar", stack: "all", barCategoryGap: "16%", itemStyle: look[key],
        data: bars.map((b) => b[key] > 0 ? b[key] : null), emphasis: { disabled: true } });
    }
    series.push({ id: "rolling", name: "7 天滾動平均", type: "line", data: model.rolling, showSymbol: false, z: 4,
      lineStyle: { width: 2, color: css("--series-2") }, itemStyle: { color: css("--series-2") }, emphasis: { disabled: true } });
    // 「從哪天起還沒到」：一條虛線畫在那根柱的左邊線上，上沿寫日期。自己按格子的邊界畫（圖表庫現成的標線對準的是柱子中心）
    if (model.firstAhead > 0) {
      const text = `${bars[model.firstAhead].date.slice(5)} 起還沒到`;
      series.push({ id: "ahead", name: "還沒到", type: "custom", yAxisIndex: 1, silent: true, z: 5, tooltip: { show: false },
        data: [[model.firstAhead, 0]], encode: { x: 0, y: 1 },
        renderItem: (params, api) => {
          const grid = params.coordSys, x = api.coord([api.value(0), 0])[0] - api.size([1, 0])[0] / 2;
          if (x < grid.x - 0.5 || x > grid.x + grid.width + 0.5) return null;
          const tight = grid.x + grid.width - x < 100;       // 靠右邊太近：字往左寫，不伸出圖外
          return { type: "group", children: [
            { type: "line", shape: { x1: x, y1: grid.y - 14, x2: x, y2: grid.y + grid.height }, style: { stroke: axis, lineDash: [3, 3], lineWidth: 1 } },
            { type: "text", style: { text, x: tight ? x - 5 : x + 5, y: grid.y - 4, fill: muted, fontSize: 11,
              align: tight ? "right" : "left", verticalAlign: "bottom" } }] };
        } });
    }
    const slider = n > SLIDER;
    return {
      animationDuration: 450, animationEasing: "cubicOut", aria: { enabled: false },
      textStyle: { fontFamily: getComputedStyle(document.body).fontFamily },
      grid: { left: 6, right: 12, top: 28, bottom: slider ? 54 : 10, containLabel: true },
      xAxis: { type: "category", data: bars.map((b) => b.date), axisTick: { show: false }, axisLine: { lineStyle: { color: axis } },
        axisLabel: { color: ink2, fontSize: 11, hideOverlap: true, margin: 10, formatter: (iso) => iso.slice(5) } },
      yAxis: [{ type: "value", min: 0, splitNumber: 4, axisLabel: { color: ink2, fontSize: 11, formatter: num },
        splitLine: { lineStyle: { color: hair } } }, { type: "value", show: false }],
      tooltip: { trigger: "axis", confine: true, backgroundColor: surface, borderColor: axis, borderWidth: 1, padding: [6, 9],
        axisPointer: { type: "shadow", shadowStyle: { color: rgba(band, 0.55) } },
        extraCssText: "border-radius:6px;box-shadow:0 4px 14px rgba(0,0,0,.12);",
        // 是哪一天按軸上的類別認（就是那一天的日期），不按各序列自己的序號
        formatter: (ps) => {
          const i = bars.findIndex((b) => b.date === ps[0].axisValue);
          return `<div class="stack-tip">${model.tip(i < 0 ? ps[0].dataIndex : i)}</div>`;
        } },
      dataZoom: [
        { type: "inside", filterMode: "weakFilter", zoomOnMouseWheel: true, moveOnMouseMove: true, minValueSpan: Math.min(6, Math.max(n - 1, 0)) },
        zoomSlider(slider),
      ],
      series,
    };
  }

  function draw() {
    // 重畫（深淺色切換）時保留正在看的那一段
    const zoom = chart.getOption()?.dataZoom?.[0];
    const opt = option();
    if (zoom) for (const z of opt.dataZoom) Object.assign(z, { start: zoom.start, end: zoom.end });
    chart.setOption(opt, { replaceMerge: ["series"] });
    slot.daily = { engine: "echarts", chart, model };
  }

  slot.replaceChildren(box);
  let gone = false;                      // 庫還沒載入完頁面就換走了：載入完也不再建圖
  loadCharts().then((echarts) => {
    if (gone || !slot.isConnected) return;
    chart = echarts.init(plot);
    draw();
  }, () => {
    slot.replaceChildren(arrivalBars(bars));
    slot.daily = { engine: "svg", chart: null, model };
  });
  // 寬度變了跟着變；頁面換走了就把圖表釋放掉。深淺色切換時重畫（顏色是畫的時候從 CSS 變量裡讀的）
  const scheme = matchMedia("(prefers-color-scheme: dark)"), recolor = () => { if (chart) draw(); };
  tend(slot, { resize: () => chart?.resize(), cleanup: () => {
    gone = true;
    scheme.removeEventListener("change", recolor);
    chart?.dispose();
    chart = null;
  } });
  scheme.addEventListener("change", recolor);
}
