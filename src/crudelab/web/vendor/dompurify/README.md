# DOMPurify

問答頁在把模型的回答放進頁面之前，用它濾掉不該有的 HTML（腳本、事件屬性、圖片、表單、非 http(s) 的鏈接）。
原樣放在這裡，隨平台一起發佈，不需要聯網。

- 版本：3.5.1（2026-12-02 發佈），取自 npm 包 `dompurify@3.5.1` 的 `dist/purify.es.mjs`，沒有改動。
  SHA-256 開頭 `28fc777156fb3fcd`。約 89 KB，打開問答頁時才載入。
- 許可：Apache License 2.0 或 Mozilla Public License 2.0（二選一；同目錄的 `LICENSE`、`LICENSE-MPL` 是包裡帶的原文）。
  沒有要求在頁面上署名。
- 用法在 `web/js/markdown.js`：只放行排版用的那幾種標籤和 http(s) 鏈接，鏈接一律新分頁打開。
  **這是安全用途的庫，要跟着它的安全更新走**：看到它發了修補繞過的版本就升級。

## 升級

`npm pack dompurify@新版本`，取出 `dist/purify.es.mjs`、`LICENSE`、`LICENSE-MPL`，換掉這裡的文件（文件名帶版本號），
改 `web/js/markdown.js` 開頭的路徑和上面的版本、校驗碼。跑頁面測試（`tests/e2e`，裡面有一條專門測濾掉腳本和壞鏈接）。
