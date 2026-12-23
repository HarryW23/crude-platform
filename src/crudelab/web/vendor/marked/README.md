# marked

問答頁把模型回答裡的 Markdown（表格、列表、粗體、代碼）排成版用的解析器。原樣放在這裡，隨平台一起發佈，不需要聯網。

- 版本：18.4.1（2026-12-08 發佈），取自 npm 包 `marked@18.4.1` 的 `lib/marked.esm.js`，沒有改動。
  SHA-256 開頭 `3a488bed1b0b13e2`。約 59 KB，打開問答頁時才載入。
- 許可：MIT（同目錄的 `LICENSE` 是包裡帶的原文）。沒有要求在頁面上署名。
- 用法在 `web/js/markdown.js`。**它的輸出不能直接放進頁面**：Markdown 裡可以夾 HTML，模型的回答（尤其是開了聯網搜索時）
  不是可信的內容，一定要先過同目錄旁邊的 DOMPurify。`markdown.js` 把這兩步綁在一起，別處不要單獨用它。

## 升級

`npm pack marked@新版本`，取出 `lib/marked.esm.js` 和 `LICENSE`，換掉這裡的文件（文件名帶版本號），改 `web/js/markdown.js`
開頭的路徑和上面的版本、校驗碼。選發佈滿兩周的版本。跑頁面測試（`tests/e2e`）。
