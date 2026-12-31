// 通用的小工具：轉義、數字格式、狀態標籤。不含業務邏輯。
export const MODULES = { spread: "地域價差", balance: "供需", geo: "地緣", refinery: "煉廠", positioning: "資金持倉", common: "公用" };

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const num = (v, digits = 2) => v == null || Number.isNaN(v) ? "—"
  : Number(v).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });

export const signed = (v, digits = 2) => v == null ? "" : (v > 0 ? "+" : v < 0 ? "−" : "") + num(Math.abs(v), digits);

// note：給這個變化量加一個標記和說明（例如「含換月跳動」）
export const deltaCell = (v, digits = 2, note = "") =>
  `<td class="n ${v > 0 ? "up" : v < 0 ? "down" : ""}"${note ? ` title="${esc(note)}"` : ""}>${signed(v, digits)}${note ? '<sup class="muted">†</sup>' : ""}</td>`;

// ------------------------------ 時間與時區 ------------------------------
// 接口給的時間都是 UTC（帶 Z；舊接口不帶時區的也按 UTC 理解），這裡按使用者選的時區顯示。
// 選擇記在瀏覽器裡（每個站點各記各的），預設北京時間。洛杉磯時間會自動處理夏令時。
export const ZONES = [["Asia/Shanghai", "北京"], ["America/Los_Angeles", "洛杉磯"], ["UTC", "UTC"]];
const ZONE_KEY = "crudelab.tz";
let zone = ZONES[0][0];
try {
  const saved = localStorage.getItem(ZONE_KEY);
  if (ZONES.some(([z]) => z === saved)) zone = saved;
} catch { /* 瀏覽器不讓用本地存儲時就用預設 */ }

export const currentZone = () => zone;

export function setZone(z) {
  if (!ZONES.some(([k]) => k === z)) return;
  zone = z;
  try { localStorage.setItem(ZONE_KEY, z); } catch { /* 同上 */ }
  window.dispatchEvent(new Event("crudelab:timezone"));
}

function toDate(iso) {
  const s = String(iso);
  return new Date(/(Z|[+-]\d\d:?\d\d)$/.test(s) ? s : s + "Z");
}

// 時區的縮寫，例如 PST / PDT / GMT+8。at 決定是不是夏令時。
export function zoneAbbr(at = new Date(), z = zone) {
  return new Intl.DateTimeFormat("en-US", { timeZone: z, timeZoneName: "short" })
    .formatToParts(at).find((p) => p.type === "timeZoneName")?.value ?? z;
}

// 例如「北京時間」「洛杉磯時間（PST）」「UTC」：放在表頭說明這一列按什麼時區顯示
export function zoneLabel(z = zone) {
  const name = ZONES.find(([k]) => k === z)?.[1] ?? z;
  if (z === "UTC") return "UTC";
  return z === "Asia/Shanghai" ? `${name}時間` : `${name}時間（${zoneAbbr(new Date(), z)}）`;
}

// "2026-11-18 15:20"；seconds 為 true 時帶秒。無效值原樣返回。
export function time(iso, seconds = false) {
  if (iso == null || iso === "") return "";
  const d = toDate(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    second: seconds ? "2-digit" : undefined, hourCycle: "h23" }).formatToParts(d).map((p) => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}${seconds ? ":" + parts.second : ""}`;
}

export function el(html) {
  const t = document.createElement("template");
  t.innerHTML = html.trim();
  return t.content.firstElementChild;
}

// 指標狀態標籤。缺什麼就把缺的東西列出來。
// 月度、季度指標最新一期還不能完整計算時（summary.pending）接在日期下面的一小行：「10 月暫估 24.49」。
// 還沒到發佈時間是常態，用灰色；過了平時的發佈日還沒出才用提醒色。完整的說明放在 title 裡。
export function pendingLine(s, digits = 2) {
  const p = s.pending;
  if (!p) return "";
  const short = p.period.slice(0, 4) === String(new Date().getFullYear()) ? p.label.replace(/^\d+ 年 /, "") : p.label;   // 不是今年的帶上年份
  const tip = p.text + (p.estimate == null ? "。" : `。暫估是這樣補的：${p.how}。${p.final ? "" : "真數出來後自動換成正式值。"}`);
  return `<div class="est-line${p.late ? " late" : ""}" title="${esc(tip)}">${short}${p.estimate == null ? "的數還不全" : `暫估 ${num(p.estimate, digits)}`}</div>`;
}

export function statusTag(s) {
  if (s.status === "ok") {
    return s.unverified_parameters.length
      ? `<span class="tag warn" title="${esc(s.unverified_parameters.join(", "))}">含 ${s.unverified_parameters.length} 項待核對假設</span>`
      : '<span class="tag ok">正常</span>';
  }
  if (s.status === "missing_parameter") {
    return `<span class="tag warn">缺參數</span><div class="mono muted">${esc(s.missing_parameters.join(", "))}</div>`;
  }
  if (s.status === "missing_data") {
    return `<span class="tag warn">缺數據</span><div class="mono muted">${esc(s.missing_series.join(", "))}</div>`;
  }
  return '<span class="tag warn">輸入日期對不上</span>';
}

export const errorBox = (e) => `<div class="msg bad">${esc(e.message ?? e)}</div>`;

// 同一個地方先後畫了幾次（連點了兩個篩選、兩行）：turn(box) 記下「這是第幾次」，回傳一個函數問「我還是不是最後那一次」。
// 先發的請求晚回來（或者晚失敗）時不再往頁面上寫，免得蓋掉後點的內容
export function turn(box) {
  const mine = (box.__turn = (box.__turn ?? 0) + 1);
  return () => box.__turn === mine;
}

// ---- 說明：名字後面一個圓圈問號 ----
// 只給頁面上成段的大塊解釋用（一百五十字以上、佔四五行的那種，比如煉廠模型的說明）：收在問號裡，平時不佔地方。
// 鼠標停上去出一句提示，點一下出整段；再點一下、點別處、按 Esc 收起。
// 一兩行的說明照舊寫在頁面上，不收；當前數據的狀態、警告和報錯、空着時告訴人下一步做什麼的話更不收。
// 2026-12-25 第一版按 40 字的線鋪了 66 處，連後台也鋪了，他明確說太寬、後台不要動：別再把線放低，別動後台。
//   body  正文，HTML（裡面的變量自己 esc）。幾段話給數組，一段一項；也可以直接給 <ul>…</ul>
//   hint  停上去的那一句，不給就取正文的第一句
// 分段開關：一個膠囊裡幾格，選中的那一格上蓋着滑塊（樣式和做法見 app.css 的 .seg）。
// options 是 [[值, 顯示名, 鼠標停上去的說明（可以不給）], …]；attr 是每格上放值的屬性名（例如 data-unit）。
// 顯示名裡的換行符是「擠的時候從這裡折成兩行」：平時不折（樣式裡把 <br> 藏了），窄屏上才折。上下兩層字折在同一個地方
export function segmented(options, selected, { attr, label, cls = "", style = "" }) {
  const at = Math.max(0, options.findIndex(([value]) => value === selected));
  const text = (name) => esc(name).replace(/\n/g, "<br>");
  return `<div class="seg ${cls}" role="group" aria-label="${esc(label)}" style="--seg-n:${options.length};--seg-i:${at};${style}">${
    options.map(([value, name, hint], i) => `<button type="button" ${attr}="${esc(value)}" class="${i === at ? "on" : ""}"
      aria-pressed="${i === at}"${hint ? ` title="${esc(hint)}"` : ""}>${text(name)}</button>`).join("")}<div class="seg-thumb" aria-hidden="true">${
    options.map(([, name]) => `<span>${text(name)}</span>`).join("")}</div></div>`;
}
// 點了分段開關的某一格：滑塊馬上滑過去、字跟着換，不等數據。回傳一個 Promise，滑完才兌現：點了之後頁面要整個重畫的，
// 等它兌現再畫（開關自己也在被重畫的範圍裡，滑到一半被換掉會跳）。本來就選着這一格：回傳 null，什麼都不用做
export function segPick(button) {
  if (button.classList.contains("on")) return null;
  const seg = button.closest(".seg"), all = [...seg.querySelectorAll("button")];
  all.forEach((b) => { b.classList.toggle("on", b === button); b.setAttribute("aria-pressed", String(b === button)); });
  seg.style.setProperty("--seg-i", all.indexOf(button));
  const ms = parseFloat(getComputedStyle(seg.querySelector(".seg-thumb")).transitionDuration) * 1000 || 0;   // 關了動態效果時是 0
  return new Promise((done) => setTimeout(done, ms));
}

export function help(body, hint) {
  const parts = (Array.isArray(body) ? body : [body]).filter(Boolean);
  if (!parts.length) return "";
  const html = parts.map((p) => /^\s*<(p|ul|ol|div|table)\b/.test(p) ? p : `<p>${p}</p>`).join("");
  return `<button type="button" class="help noprint" aria-label="說明" aria-expanded="false" data-hint="${esc(hint ?? firstSentence(html))}">?</button><template class="help-body">${html}</template>`;
}
// 配置裡寫的一長段說明（煉廠模型、平衡表的 notes）：配置裡是一行一個意思，讀進來行尾成了空格。按「句號 + 空格」分回段落
export const paragraphs = (text) => esc(text ?? "").replace(/。\s+/g, "。\n").split("\n").filter(Boolean);
// 配置裡的說明多長才收進問號：這麼多字以上（在頁面上是四五行以上的一大塊）。短的照舊寫在頁面上
export const LONG_NOTE = 150;

function firstSentence(html) {
  const t = document.createElement("template");
  t.innerHTML = html;
  const text = (t.content.querySelector("p, li") ?? t.content).textContent.replace(/\s+/g, " ").trim();
  // 到第一個句讀為止，括號裡面的不算：「隱含庫存變動（正 = 累庫：…）」斷在括號裡的冒號上，提示就少半個括號
  let depth = 0, end = text.length, open = -1;        // open：最外層那個還沒關上的括號從哪裡開始
  for (let i = 0; i < text.length && i <= 45; i++) {
    if ("（(".includes(text[i])) { if (!depth++) open = i; }
    else if ("）)".includes(text[i])) { depth = Math.max(0, depth - 1); if (!depth) open = -1; }
    else if (!depth && "。！？；：".includes(text[i])) { end = i; break; }
  }
  if (end <= 46) return text.slice(0, end);
  // 太長：截到 45 個字。正截在一對括號中間的，連括號一起不要（前面夠長的話），不留半句括號裡的話
  return open >= 8 ? text.slice(0, open) : `${text.slice(0, 45)}…`;
}

const helping = { tip: null, alive: 0, pop: null, button: null, timer: 0, watch: null, quiet: false };
const clamp = (v, low, high) => Math.max(low, Math.min(v, high));
// 停在頂上的標題欄的下沿：提示和說明不放到它下面去
const ceiling = () => (document.querySelector("header")?.getBoundingClientRect().bottom ?? 0) + 5;
function hideTip() { clearTimeout(helping.timer); clearInterval(helping.alive); helping.tip?.remove(); helping.tip = null; }
function showTip(button) {
  hideTip();
  // 鼠標剛移上來、提示還沒出，問號所在的那一塊就被重畫掉了：不出了（出的話量不到位置，會閃在頁面左上角）
  if (!button.isConnected || !button.dataset.hint || button.getAttribute("aria-expanded") === "true") return;
  const tip = helping.tip = document.createElement("div");
  tip.className = "help-tip noprint";
  tip.setAttribute("role", "tooltip");
  tip.textContent = button.dataset.hint;
  document.body.append(tip);
  const at = button.getBoundingClientRect(), box = tip.getBoundingClientRect();
  const above = at.top - box.height - 7;
  tip.style.left = `${clamp(at.left + at.width / 2 - box.width / 2, 8, innerWidth - box.width - 8)}px`;
  tip.style.top = `${above < ceiling() ? at.bottom + 7 : above}px`;
  // 問號所在的那一塊被重畫掉了、鼠標又沒動（等不到「移開」）：提示跟着收
  helping.alive = setInterval(() => { if (!button.isConnected) hideTip(); }, 300);
}
function closeHelp(refocus = false) {
  if (!helping.pop) return;
  helping.pop.remove(); helping.watch?.disconnect();
  helping.button.setAttribute("aria-expanded", "false");
  if (refocus && helping.button.isConnected) {          // 焦點送回問號：這一下不算「鍵盤移到問號上」，不出提示
    helping.quiet = true; helping.button.focus(); helping.quiet = false;
  }
  helping.pop = helping.button = helping.watch = null;
}
// 面板放在問號下面；下面放不下、上面放得下就放上面；兩邊都放不下就挑空得多的一邊、把面板壓矮（裡面能滾）。左右不出窗口。
// 絕對定位、按整頁的坐標放：頁面滾的時候自己跟着走。問號要是放進會「停住」的區塊裡（看板右邊的詳情欄那種），
// 它相對整頁會動，面板就跟不上了：現在沒有這樣放的，以後要放得在滾動時重新放一次
function placeHelp() {
  const { pop, button } = helping, at = button.getBoundingClientRect();
  const below = innerHeight - 12 - (at.bottom + 8), above = at.top - 8 - ceiling(), tall = pop.offsetHeight;
  const side = tall <= below ? "below" : tall <= above ? "above" : below >= above ? "below" : "above";
  const room = side === "below" ? below : above;
  if (tall > room) pop.style.maxHeight = `${Math.max(room, 160)}px`;
  pop.style.left = `${clamp(at.left - 12, 12, document.documentElement.clientWidth - pop.offsetWidth - 12) + scrollX}px`;
  pop.style.top = `${(side === "below" ? at.bottom + 8 : at.top - 8 - pop.offsetHeight) + scrollY}px`;
}
function openHelp(button) {
  const body = button.nextElementSibling;
  closeHelp(); hideTip();
  if (!body?.matches("template.help-body")) return;
  const pop = helping.pop = document.createElement("div");
  pop.className = "help-pop noprint";
  pop.setAttribute("role", "note");
  pop.innerHTML = body.innerHTML;
  document.body.append(pop);
  helping.button = button;
  button.setAttribute("aria-expanded", "true");
  placeHelp();
  // 頁面重畫、換頁把問號拿掉了：說明跟着收
  helping.watch = new MutationObserver(() => { if (!button.isConnected) closeHelp(); });
  helping.watch.observe(document.body, { childList: true, subtree: true });
}
if (typeof document !== "undefined" && !document.documentElement.dataset.help) {
  document.documentElement.dataset.help = "1";                  // 這個文件被每個頁面引用，只聽一次
  const from = (e) => e.target instanceof Element ? e.target.closest("button.help") : null;
  // 捕獲階段處理並攔住：問號常常放在點了有別的動作的地方（可點的行、折疊的標題），點問號只出說明
  document.addEventListener("click", (e) => {
    const button = from(e);
    if (button) {
      e.preventDefault(); e.stopPropagation();
      if (helping.button === button) closeHelp(); else openHelp(button);
    } else if (helping.pop && !helping.pop.contains(e.target)) closeHelp();
  }, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && helping.pop) { e.stopPropagation(); closeHelp(true); } }, true);
  document.addEventListener("pointerover", (e) => {
    const button = from(e);
    if (button && e.pointerType === "mouse") { clearTimeout(helping.timer); helping.timer = setTimeout(() => showTip(button), 120); }
  });
  document.addEventListener("pointerout", (e) => { if (from(e)) hideTip(); });
  document.addEventListener("focusin", (e) => { const button = from(e); if (!helping.quiet && button?.matches(":focus-visible")) showTip(button); });
  document.addEventListener("focusout", (e) => { if (from(e)) hideTip(); });
  window.addEventListener("resize", () => { closeHelp(); hideTip(); });
  window.addEventListener("hashchange", () => { closeHelp(); hideTip(); });
}
