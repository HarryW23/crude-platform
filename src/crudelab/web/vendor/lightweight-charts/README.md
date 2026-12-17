# TradingView Lightweight Charts™

走勢圖（可縮放、拖動的那種）用的圖表庫。原樣放在這裡，隨平台一起發佈，不需要聯網。

- 版本：5.3.0（2026-11-10 發佈），取自 npm 包 `lightweight-charts@5.3.0` 的
  `dist/lightweight-charts.standalone.production.mjs`，沒有改動。
  SHA-256 開頭 `0b6d1ed409283a0f`（升級時核對新文件用）。
- 許可：Apache License 2.0（見同目錄的 `LICENSE`）。Copyright (c) 2026 TradingView, Inc.
- 許可要求：頁面上要註明 TradingView 是這個產品的作者，並給出 https://www.tradingview.com/ 的鏈接。
  平台的做法：圖上保留它自帶的 TradingView 標誌（`attributionLogo`，點了會打開 tradingview.com），
  圖下方另有一行「圖表：TradingView Lightweight Charts™」的文字鏈接。**這兩處不要去掉。**
- 只用它的折線：不用它的蠟燭圖、指標、畫線工具（那些也不在這個庫裡）。

## 升級

1. `npm pack lightweight-charts@新版本`，取出 `dist/lightweight-charts.standalone.production.mjs`。
   選發佈滿兩周的版本，不追最新。
2. 換掉這裡的 `.mjs`（文件名帶版本號），改 `web/js/timechart.js` 開頭的路徑，更新上面的版本和校驗碼。
3. 跑頁面測試（`tests/e2e`），在瀏覽器裡淺色、深色各看一眼。
