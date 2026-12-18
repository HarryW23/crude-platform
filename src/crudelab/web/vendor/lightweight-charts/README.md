# TradingView Lightweight Charts™

走勢圖（可縮放、拖動的那種）用的圖表庫。原樣放在這裡，隨平台一起發佈，不需要聯網。

- 版本：5.3.0（2026-11-10 發佈），取自 npm 包 `lightweight-charts@5.3.0` 的
  `dist/lightweight-charts.standalone.production.mjs`，沒有改動。
  SHA-256 開頭 `0b6d1ed409283a0f`（升級時核對新文件用）。
- 許可：Apache License 2.0（見同目錄的 `LICENSE`）。同目錄的 `NOTICE` 是它倉庫裡 v5.3.0 那個標籤下的原文
  （npm 包裡沒帶，2026-12-17 從 GitHub 取的），Apache 2.0 要求轉發時一起帶上。
- 許可要求：頁面上要寫明 NOTICE 裡的聲明，並給出 https://www.tradingview.com/ 的鏈接。
  平台的做法：每頁最下面（`web/index.html`、`web/admin.html` 的 `footer.site-foot`）一行
  「走勢圖：TradingView Lightweight Charts™，Copyright (c) 2025 TradingView, Inc.」，帶鏈接。**這一行不能去掉。**
  原來寫在每張圖下面，他嫌囉嗦，挪到了頁腳（許可要求的是頁面上有，不是每張圖下面都有）；
  頁面上有可縮放的走勢圖時才顯示（`timechart.js` 的 `credit`），沒有走勢圖的頁面不顯示。
  圖上它自帶的 TradingView 標誌（`attributionLogo`）按它的說明是另一種給鏈接的辦法，有了文字鏈接可以不要；
  壓在線上不好看，關掉了（2026-12-17）。
- 只用它的折線：不用它的蠟燭圖、指標、畫線工具（那些也不在這個庫裡）。

## 升級

1. `npm pack lightweight-charts@新版本`，取出 `dist/lightweight-charts.standalone.production.mjs`。
   選發佈滿兩周的版本，不追最新。
2. 換掉這裡的 `.mjs`（文件名帶版本號），改 `web/js/timechart.js` 開頭的路徑，更新上面的版本和校驗碼；
   從 GitHub 同一個版本標籤取 `NOTICE`，聲明變了的話圖下方那一行跟着改。
3. 跑頁面測試（`tests/e2e`），在瀏覽器裡淺色、深色各看一眼。
