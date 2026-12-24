// 標題欄的下拉菜單：鼠標停在標題上，從標題欄下面滑出一塊鋪滿整行的毛玻璃面板，列出那一頁的子菜單（config/menu.yaml）。
// 整個頁面只有一塊面板：在標題之間橫着移，面板不關，只換內容、改高度。下面的頁面壓暗。
// 面板裡分三欄：頁面名 → 子菜單（頁面上的一塊）→ 那一塊裡面的圖表或指標。鼠標停在哪個子菜單上，右邊就列出它裡面的東西；
// 往右邊斜着移過去的路上碰到別的子菜單不會換掉（見 aiming）。
// 子菜單那一欄在面板左邊，靠右的標題（推演、回測）往它斜着往下移時會擦過左邊鄰居的標題：菜單開着、鼠標是往下走的時候，
// 擦過的標題不馬上換，停住了才換（橫着在標題之間移照舊馬上換）。
// 鍵盤：Tab 到標題就開，↓ 進菜單，↑↓ 在一欄裡移，→ 進右邊那一欄，← 回來，Esc 關。
// 觸屏：點一下標題開菜單，再點一下才進頁面；有下一級的子菜單也是點一下先展開，再點一下才過去。
import { loadMenu } from "./menu.js";
import { esc } from "./ui.js";

const OPEN_DELAY = 70;        // 還沒開時停這麼久才開：鼠標路過標題欄不閃
const CLOSE_DELAY = 170;      // 離開後等這麼久才關：從標題移到面板的路上不關
const AIM_DELAY = 320;        // 鼠標正往右邊那一欄去的時候，路過別的子菜單要停這麼久才換過去
const AIM_SLACK = 48;         // 判斷「正往右邊那一欄去」時，那一欄上下各放寬這麼多像素

// nav：標題欄裡放標題按鈕的容器（按鈕已經在裡面，data-page 是頁面代號）；go(頁面, 子菜單, 第三級)：點了菜單項之後做什麼（第三級沒有就是 undefined）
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
    // 有看板的頁面分兩組：頁面自己的圖表和模型在前，一張張指標表在後（和頁面從上到下的順序一樣）
    const groups = rest.length ? [["圖表與模型", blocks], ["指標", rest]].filter(([, list]) => list.length) : [["", page.sections]];
    const nested = page.sections.some((s) => s.children?.length);
    // 只讀帳號看不到的區塊（記一筆、新的回測、新增事件）：菜單裡也不列，點了只會落到空處（CSS 按 data-write 藏）
    const item = (s) => `<a class="l2${s.children?.length ? " parent" : ""}" href="#${page.key}/${s.key}" tabindex="-1" data-page="${page.key}" data-sub="${s.key}"${s.write ? " data-write" : ""}${
        s.children?.length ? ' aria-haspopup="true" aria-expanded="false"' : ""}>
      <span><strong>${esc(s.title)}</strong>${s.hint ? `<small>${esc(s.hint)}</small>` : ""}</span><i aria-hidden="true">${s.children?.length ? "›" : "→"}</i></a>`;
    // 第三級：一個子菜單一塊，只顯示鼠標（或鍵盤）正停着的那個子菜單的
    const kid = (s, c) => `<a class="l3 ${c.kind}" href="#${page.key}/${s.key}/${c.key}" tabindex="-1" data-page="${page.key}" data-sub="${s.key}" data-child="${esc(c.key)}"${c.write ? " data-write" : ""}>
      <strong>${esc(c.title)}</strong>${c.hint ? `<small>${esc(c.hint)}</small>` : ""}</a>`;
    const rows = (n) => Math.ceil(n / Math.ceil(n / 6));
    const pane = nested ? `<div class="nav-l3">${page.sections.filter((s) => s.children?.length).map((s) => `<div class="kids" data-for="${s.key}"${s.write ? " data-write" : ""}>
        <b>${esc(s.title)}</b><div style="--rows:${rows(s.children.length)}">${s.children.map((c) => kid(s, c)).join("")}</div></div>`).join("")}</div>` : "";
    const body = document.createElement("div");
    body.className = `nav-sheet-body${nested ? " nested" : ""}`;
    body.innerHTML = `<div class="lead"><b>${esc(page.title)}</b>${page.hint ? `<small>${esc(page.hint)}</small>` : ""}</div>
      <div class="nav-l2">${groups.map(([name, list]) => `<div class="group">${name ? `<b>${name}</b>` : ""}
        <div style="--rows:${nested || list.length <= 4 ? list.length : Math.ceil(list.length / 2)}">${list.map(item).join("")}</div></div>`).join("")}</div>${pane}`;
    sheet.append(body);
    bodies[page.key] = body;
  }

  const state = { open: null, openTimer: 0, closeTimer: 0, aimTimer: 0, keyboard: false, touch: false, prev: null, last: null, navLast: null };
  const timers = () => { clearTimeout(state.openTimer); clearTimeout(state.closeTimer); clearTimeout(state.aimTimer); };
  const shown = (el) => el.offsetParent !== null;
  // 右邊那一欄換成哪個子菜單的內容；不給就挑第一個有下一級、看得見的子菜單
  const activate = (key, sub) => {
    const body = bodies[key];
    if (!body?.classList.contains("nested")) return;
    const parents = [...body.querySelectorAll("a.l2.parent")].filter(shown);
    const pick = parents.find((a) => a.dataset.sub === sub) ?? (sub ? null : parents.find((a) => a.classList.contains("active")) ?? parents[0]);
    if (!pick) return;
    for (const a of body.querySelectorAll("a.l2.parent")) { a.classList.toggle("active", a === pick); a.setAttribute("aria-expanded", String(a === pick)); }
    for (const k of body.querySelectorAll(".kids")) k.classList.toggle("on", k.dataset.for === pick.dataset.sub);
  };
  // 右邊那一欄留出最高的那一塊的高度：鼠標在子菜單之間移的時候面板不忽高忽低
  const size = (body) => {
    const pane = body.querySelector(".nav-l3");
    if (!pane || pane.dataset.sized) return;
    let height = 0;
    for (const k of pane.children) { k.classList.add("measure"); height = Math.max(height, k.offsetHeight); k.classList.remove("measure"); }
    pane.style.minHeight = `${height}px`;
    pane.dataset.sized = "1";
  };
  const place = (key) => {
    for (const [k, body] of Object.entries(bodies)) body.classList.toggle("on", k === key);
    size(bodies[key]);
    activate(key);
    const bottom = header.getBoundingClientRect().bottom;
    sheet.style.top = `${bottom}px`;
    sheet.style.height = `${bodies[key].offsetHeight}px`;
    sheet.style.maxHeight = `calc(100vh - ${bottom + 16}px)`;
    // 屏幕矮、菜單長的時候面板裝不下：能滾動，不是把下面幾項裁掉
    sheet.classList.toggle("clip", bodies[key].offsetHeight > window.innerHeight - bottom - 16);
    sheet.scrollTop = 0;                  // 換到另一個菜單：從頭看，不停在上一個菜單滾到的位置
  };
  // 菜單裡看得見的項：只讀帳號那幾項（data-write）是藏起來的，鍵盤不能落到上面（落不上去，還會卡在那裡）。
  // 一欄一欄地算：子菜單一欄，右邊正顯示着的那一塊一欄
  const visible = (key, level = "l2") => [...(bodies[key]?.querySelectorAll(level === "l2" ? "a.l2" : ".kids.on a.l3") ?? [])].filter(shown);
  // 鼠標是不是正朝右邊那一欄移過去（從上一個位置到現在，夾在它左邊上下兩個角之間）：是的話路過的子菜單先不換
  const aiming = (pane) => {
    const { prev, last } = state;
    if (!prev || !last || last.x <= prev.x) return false;
    const box = pane.getBoundingClientRect();
    if (last.x >= box.left) return false;
    const slope = (from, x, y) => (y - from.y) / (x - from.x);
    return slope(last, box.left, box.top - AIM_SLACK) < slope(prev, box.left, box.top - AIM_SLACK)
      && slope(last, box.left, box.bottom + AIM_SLACK) > slope(prev, box.left, box.bottom + AIM_SLACK);
  };
  const mark = (key) => {
    for (const [k, b] of Object.entries(buttons)) { b.classList.toggle("hot", k === key); b.setAttribute("aria-expanded", String(k === key)); }
  };
  const close = () => {
    timers();
    state.open = null; state.prev = state.last = null;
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
    if (state.open !== null && !e.target.closest(".nav-sheet") && !e.target.closest("nav")) {
      close();
      // 觸屏上點暗掉的地方是為了關菜單：這一下不該再點到底下的按鈕（刪除、歸檔這類）。鼠標不攔：鼠標點的就是它指着的東西
      if (state.touch) {
        const swallow = (ev) => { ev.preventDefault(); ev.stopPropagation(); };
        document.addEventListener("click", swallow, { capture: true, once: true });
        setTimeout(() => document.removeEventListener("click", swallow, true), 500);
      }
    }
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Tab" || e.key.startsWith("Arrow")) state.keyboard = true;
    // 焦點不在標題欄、面板裡也能用 Esc 關（在裡面的由它們自己處理：還要把焦點送回標題）
    if (e.key === "Escape" && state.open !== null && !nav.contains(e.target) && !sheet.contains(e.target)) close();
  }, true);
  // 焦點離開標題欄和面板（Shift+Tab 退出去、從菜單裡 Tab 到頁面上）：關掉，不然面板和暗掉的背景會一直留着
  const leave = (e) => {
    const to = e.relatedTarget;
    if (state.open !== null && state.keyboard && !(to && (nav.contains(to) || sheet.contains(to)))) close();
  };
  nav.addEventListener("focusout", leave);
  sheet.addEventListener("focusout", leave);
  window.addEventListener("crudelab:login-required", close);           // 登錄過期：別蓋在登錄框上
  nav.addEventListener("pointermove", (e) => { if (e.pointerType !== "touch") state.navLast = { x: e.clientX, y: e.clientY }; });
  for (const button of nav.querySelectorAll("button[data-page]")) {
    const key = button.dataset.page;
    button.addEventListener("pointerenter", (e) => {
      if (e.pointerType === "touch") return;
      state.keyboard = false;                                           // 換成用鼠標了：之後焦點的變動不再當成「鍵盤移出去了」來關菜單
      timers();
      const from = state.navLast;                                       // 進這個標題之前鼠標在哪（還在上一個標題上）
      const down = from && e.clientY - from.y > 0.1 * Math.abs(e.clientX - from.x);
      if (state.open !== null && state.open !== key && down) {          // 正從另一個標題往下面的菜單去，只是擦過這個標題：先不換
        state.openTimer = setTimeout(() => { if (button.matches(":hover")) open(key); }, AIM_DELAY);
      } else if (state.open !== null) open(key);                        // 已經開着、橫着移過來：馬上換過去（沒有子菜單的標題就關掉）
      else if (bodies[key]) state.openTimer = setTimeout(() => open(key), OPEN_DELAY);
    });
    button.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") { clearTimeout(state.openTimer); later(); } });
    button.addEventListener("focus", () => { if (state.keyboard) open(key); });
    button.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" && bodies[key]) { e.preventDefault(); open(key); visible(key)[0]?.focus(); }
      if (e.key === "Escape") close();
    });
    // 捕獲階段：觸屏上第一下只開菜單，不讓原來的「進頁面」處理到；其餘情況點了標題就關菜單、照常進頁面
    button.addEventListener("click", (e) => {
      if (state.touch && bodies[key] && state.open !== key) { e.stopImmediatePropagation(); open(key); } else close();
    }, true);
  }
  sheet.addEventListener("pointerenter", () => clearTimeout(state.closeTimer));
  sheet.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") { clearTimeout(state.aimTimer); later(); } });
  sheet.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return;
    state.prev = state.last; state.last = { x: e.clientX, y: e.clientY };
  });
  // 鼠標移到一個子菜單上：右邊換成它的內容。正往右邊那一欄去的路上碰到的不馬上換，停住了才換
  sheet.addEventListener("pointerover", (e) => {
    if (e.pointerType === "touch" || state.open === null) return;
    if (e.target.closest(".nav-l3")) { clearTimeout(state.aimTimer); return; }
    const a = e.target.closest("a.l2");
    if (!a || a.classList.contains("active")) return;
    clearTimeout(state.aimTimer);
    const pane = bodies[state.open]?.querySelector(".nav-l3");
    if (!a.classList.contains("parent") || !pane) return;       // 沒有下一級的：右邊留着原來的，不清空（不然一路移下來右邊一閃一閃）
    const key = state.open, sub = a.dataset.sub;
    if (aiming(pane)) state.aimTimer = setTimeout(() => { if (state.open === key && a.matches(":hover")) activate(key, sub); }, AIM_DELAY);
    else activate(key, sub);
  });
  sheet.addEventListener("focusin", (e) => {
    const a = e.target.closest("a.l2.parent");
    if (a && state.open !== null) activate(state.open, a.dataset.sub);
  });
  sheet.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-sub]");
    if (!a) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) { close(); return; }      // 按着 Ctrl / Cmd 點：照常開新分頁
    e.preventDefault();
    // 觸屏沒有「停在上面」：有下一級的子菜單點第一下只展開右邊，再點一下才過去
    if (state.touch && a.matches(".l2.parent") && !a.classList.contains("active")) { activate(state.open, a.dataset.sub); return; }
    close();
    // 用鍵盤回車選的：焦點還留在已經關掉的菜單項上。放掉它，不然下次鼠標打開菜單時瀏覽器把它的焦點拿走，會被當成「焦點離開了」把菜單關掉
    if (sheet.contains(document.activeElement)) document.activeElement.blur();
    go(a.dataset.page, a.dataset.sub, a.dataset.child);
  });
  sheet.addEventListener("keydown", (e) => {
    const at = document.activeElement, inPane = Boolean(at?.closest?.(".nav-l3"));
    const links = visible(state.open, inPane ? "l3" : "l2"), i = links.indexOf(at);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      links[(i + (e.key === "ArrowDown" ? 1 : links.length - 1)) % links.length]?.focus();
    }
    if (e.key === "ArrowRight" && !inPane && at?.matches?.("a.l2.parent")) {       // 進右邊那一欄
      e.preventDefault();
      activate(state.open, at.dataset.sub);
      visible(state.open, "l3")[0]?.focus();
    }
    if (e.key === "ArrowLeft" && inPane) {                                         // 回到它所屬的子菜單
      e.preventDefault();
      bodies[state.open]?.querySelector("a.l2.active")?.focus();
    }
    if (e.key === "Escape") {               // 關掉、焦點回到標題；這一次回到標題不算「鍵盤移到標題」，不然馬上又打開
      const button = buttons[state.open];
      close(); state.keyboard = false; button?.focus();
    }
  });
  window.addEventListener("resize", () => {
    close();
    for (const body of Object.values(bodies)) {                 // 窗口寬度變了，右邊那一欄各塊的高度也會變：下次打開重新量
      const pane = body.querySelector(".nav-l3");
      if (pane) { delete pane.dataset.sized; pane.style.minHeight = ""; }
    }
  });
  window.addEventListener("hashchange", close);
}
