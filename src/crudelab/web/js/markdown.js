// 把模型回答裡的 Markdown 排成版（表格、列表、粗體、代碼）。只有問答頁用。
// 兩步綁在一起，缺一不可：marked 把 Markdown 轉成 HTML，DOMPurify 再濾掉不該有的東西。
// 模型的回答不是可信的內容（開了聯網搜索時更不是）：Markdown 裡可以夾任意 HTML，不濾就是把別人寫的腳本放進頁面。
// 兩個庫見 web/vendor/marked、web/vendor/dompurify 的 README。載入不了時退回純文字（照樣能看，只是沒有排版）。
import { esc } from "./ui.js";

const MARKED = "../vendor/marked/marked-18.4.1.esm.js";
const PURIFY = "../vendor/dompurify/purify-3.5.1.es.mjs";
// 只放行排版用的標籤。不放圖片（一顯示就會向外發請求）、不放表單和任何能執行東西的標籤
const TAGS = ["p", "br", "hr", "strong", "b", "em", "i", "del", "s", "code", "pre", "blockquote", "ul", "ol", "li",
              "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tr", "th", "td", "a", "sub", "sup"];

let tools = null;       // { parse, clean }；載入失敗是 false
let loading = null;

export function loadMarkdown() {
  loading ??= Promise.all([import(MARKED), import(PURIFY)]).then(([m, p]) => {
    const purify = p.default;
    purify.addHook("afterSanitizeAttributes", (node) => {
      if (node.tagName === "A") { node.setAttribute("target", "_blank"); node.setAttribute("rel", "noopener noreferrer"); }
    });
    tools = {
      parse: (text) => m.marked.parse(text, { gfm: true, breaks: true, async: false }),
      // ALLOWED_URI_REGEXP 會拿去檢查每一個屬性的值，不只是鏈接：align、start 不是網址，要另外說明它們不用過這一關，
      // 不然表格的對齊會被一起濾掉
      clean: (html) => purify.sanitize(html, { ALLOWED_TAGS: TAGS, ALLOWED_ATTR: ["href", "title", "align", "start"],
                                               ALLOWED_URI_REGEXP: /^https?:\/\//i, ADD_URI_SAFE_ATTR: ["align", "start"] }),
    };
  }).catch(() => { tools = false; });
  return loading;
}

// 回傳可以直接放進頁面的 HTML。庫還沒載入（或載入不了）時是轉義過的純文字
export function markdown(text) {
  const source = String(text ?? "");
  if (!tools) return `<div class="plain">${esc(source)}</div>`;
  try { return tools.clean(tools.parse(source)); }
  catch { return `<div class="plain">${esc(source)}</div>`; }
}
