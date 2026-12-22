// 標題欄的下拉菜單：鼠標停在標題上，從標題欄下面滑出一塊鋪滿整行的毛玻璃面板，列出那一頁的子菜單（config/menu.yaml）。
// 整個頁面只有一塊面板：在標題之間橫着移，面板不關，只換內容、改高度。下面的頁面壓暗。
// 鍵盤：Tab 到標題就開，↓ 進菜單，↑↓ 在裡面移，Esc 關。觸屏：點一下標題開菜單，再點一下才進頁面。
import { loadMenu } from "./menu.js";
import { esc } from "./ui.js";

const OPEN_DELAY = 70;        // 還沒開時停這麼久才開：鼠標路過標題欄不閃
const CLOSE_DELAY = 170;      // 離開後等這麼久才關：從標題移到面板的路上不關

// nav：標題欄裡放標題按鈕的容器（按鈕已經在裡面，data-page 是頁面代號）；go(頁面, 子菜單)：點了子菜單之後做什麼
export async function mountNavMenu(nav, go) {
  const menu = await loadMenu();
  const header = nav.closest("header");
  const sheet = document.createElement("div");
  sheet.className = "nav-sheet noprint";
  sheet.setAttribute("role", "region");
  sheet.setAttribute("aria-label", "子菜單");
  const scrim = document.createElement("div");
  scrim.className = "nav-scrim noprint";
  header.after(scrim, sheet);

  const buttons = {}, bodies = {};
  for (const page of menu) {
    const button = nav.querySelector(`button[data-page="${page.key}"]`);
    if (!button || !page.sections.length) continue;
    buttons[page.key] = button;
    button.setAttribute("aria-haspopup", "true");
    button.setAttribute("aria-expanded", "false");
    const blocks = page.sections.filter((s) => s.block), rest = page.sections.filter((s) => !s.block);
    const groups = blocks.length && rest.length ? [["圖表與模型", blocks], ["指標", rest]] : [["", page.sections]];
    const item = (s) => `<a href="#${page.key}/${s.key}" tabindex="-1" data-page="${page.key}" data-sub="${s.key}">
      <span><strong>${esc(s.title)}</strong>${s.hint ? `<small>${esc(s.hint)}</small>` : ""}</span><i aria-hidden="true">→</i></a>`;
    const body = document.createElement("div");
    body.className = "nav-sheet-body";
    body.innerHTML = `<div class="lead"><b>${esc(page.title)}</b>${page.hint ? `<small>${esc(page.hint)}</small>` : ""}</div>` +
      groups.map(([name, list]) => `<div class="group">${name ? `<b>${name}</b>` : ""}
        <div style="--rows:${list.length > 4 ? Math.ceil(list.length / 2) : list.length}">${list.map(item).join("")}</div></div>`).join("");
    sheet.append(body);
    bodies[page.key] = body;
  }

  const state = { open: null, openTimer: 0, closeTimer: 0, keyboard: false, touch: false };
  const timers = () => { clearTimeout(state.openTimer); clearTimeout(state.closeTimer); };
  const place = (key) => {
    for (const [k, body] of Object.entries(bodies)) body.classList.toggle("on", k === key);
    const bottom = header.getBoundingClientRect().bottom;
    sheet.style.top = `${bottom}px`;
    sheet.style.height = `${bodies[key].offsetHeight}px`;
    sheet.style.maxHeight = `calc(100vh - ${bottom + 16}px)`;
  };
  const mark = (key) => {
    for (const [k, b] of Object.entries(buttons)) { b.classList.toggle("hot", k === key); b.setAttribute("aria-expanded", String(k === key)); }
  };
  const close = () => {
    timers();
    state.open = null;
    sheet.classList.remove("open"); scrim.classList.remove("on"); header.classList.remove("lit");
    mark(null);
  };
  const open = (key) => {
    timers();
    if (!bodies[key]) return close();
    if (state.open === null) {               // 第一次開：高度不做過渡，面板是整塊滑下來的，不是從 0 長出來
      sheet.classList.add("instant"); place(key); void sheet.offsetHeight; sheet.classList.remove("instant");
    } else place(key);
    state.open = key;
    sheet.classList.add("open"); scrim.classList.add("on"); header.classList.add("lit");
    mark(key);
  };
  const later = () => { clearTimeout(state.closeTimer); state.closeTimer = setTimeout(close, CLOSE_DELAY); };

  document.addEventListener("pointerdown", (e) => {
    state.touch = e.pointerType === "touch"; state.keyboard = false;
    if (state.open !== null && !e.target.closest(".nav-sheet") && !e.target.closest("nav")) close();
  }, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Tab" || e.key.startsWith("Arrow")) state.keyboard = true; }, true);
  for (const button of nav.querySelectorAll("button[data-page]")) {
    const key = button.dataset.page;
    button.addEventListener("pointerenter", (e) => {
      if (e.pointerType === "touch") return;
      timers();
      if (state.open !== null) open(key);                               // 已經開着：馬上換過去（沒有子菜單的標題就關掉）
      else if (bodies[key]) state.openTimer = setTimeout(() => open(key), OPEN_DELAY);
    });
    button.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") { clearTimeout(state.openTimer); later(); } });
    button.addEventListener("focus", () => { if (state.keyboard) open(key); });
    button.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" && bodies[key]) { e.preventDefault(); open(key); bodies[key].querySelector("a").focus(); }
      if (e.key === "Escape") close();
    });
    // 捕獲階段：觸屏上第一下只開菜單，不讓原來的「進頁面」處理到；其餘情況點了標題就關菜單、照常進頁面
    button.addEventListener("click", (e) => {
      if (state.touch && bodies[key] && state.open !== key) { e.stopImmediatePropagation(); open(key); } else close();
    }, true);
  }
  sheet.addEventListener("pointerenter", () => clearTimeout(state.closeTimer));
  sheet.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") later(); });
  sheet.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-sub]");
    if (!a) return;
    e.preventDefault();
    close();
    go(a.dataset.page, a.dataset.sub);
  });
  sheet.addEventListener("keydown", (e) => {
    const links = [...(bodies[state.open]?.querySelectorAll("a") ?? [])], i = links.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      links[(i + (e.key === "ArrowDown" ? 1 : links.length - 1)) % links.length]?.focus();
    }
    if (e.key === "Escape") {               // 關掉、焦點回到標題；這一次回到標題不算「鍵盤移到標題」，不然馬上又打開
      const button = buttons[state.open];
      close(); state.keyboard = false; button?.focus();
    }
  });
  window.addEventListener("resize", close);
  window.addEventListener("hashchange", close);
}
