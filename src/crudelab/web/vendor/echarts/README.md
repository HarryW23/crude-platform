# Apache ECharts

赴華到港那四張堆疊圖（按品質、來源國、油種、省和碼頭）和最上面按日的那張圖用的圖表庫：滾輪縮放、按住拖動、
底下的滑塊、鼠標停上去出數。原樣放在這裡，隨平台一起發佈，不需要聯網。

- 版本：6.1.0（2026-05-19 發佈），取自 npm 包 `echarts@6.1.0` 的 `dist/echarts.esm.min.mjs`，沒有改動。
  SHA-256 開頭 `28515f26aa57f87e`（升級時核對新文件用）。約 1.1 MB，用到時才載入，瀏覽器會緩存。
- 許可：Apache License 2.0。同目錄的 `LICENSE`、`NOTICE` 和 `licenses/LICENSE-d3` 是包裡帶的原文
  （它裡面有幾段取自 d3 的代碼，BSD 3-Clause），Apache 2.0 要求轉發時一起帶上。
- 許可沒有要求在頁面上署名（和 TradingView 那個庫不一樣），所以頁腳沒有為它加字。
- 用法在 `web/js/stackchart.js`（四張堆疊圖；庫也是從這裡載入的）和 `web/js/dailychart.js`（按日的那張）。
  算的部分（哪些項上色、怎麼分段、圖例和提示框寫什麼）不在那裡，在 `web/js/charts.js` 的 `stackModel` 一組函數
  和 `arrivalModel` 裡，兩種畫法共用：這個庫載入不了時，頁面退回 `charts.js` 的 `weeklyStack`、`arrivalBars`
  （SVG 畫的，內容一樣，只是不能縮放）。
- 用的是完整的那一份，沒有自己裁剪：平台沒有打包這一步，裁剪要另外引入打包工具，不值得。

## 升級

1. `npm pack echarts@新版本`，取出 `dist/echarts.esm.min.mjs`，連同 `LICENSE`、`NOTICE`、`licenses/`。
   選發佈滿兩周的版本，不追最新。
2. 換掉這裡的 `.mjs`（文件名帶版本號），改 `web/js/stackchart.js` 開頭的路徑，更新上面的版本和校驗碼。
3. 跑頁面測試（`tests/e2e`），在瀏覽器裡淺色、深色各看一眼赴華到港的五張圖。
