// 入口：導覽與頁面切換。前台和後台各有自己的一組頁面（views/front、views/admin），由 <body data-site> 決定載入哪一組。
import { api } from "./api.js";
import { mountNavMenu } from "./nav-menu.js";
import { loadSite, SITE } from "./site.js";
import { currentZone, errorBox, esc, setZone, ZONES } from "./ui.js";

const PAGES = {
  front: [["overview", "總覽"], ["spreads", "地域價差"], ["balance", "供需平衡"], ["arrivals", "赴華到港"], ["refinery", "煉廠盈利"], ["positioning", "資金與宏觀"],
          ["events", "地緣事件"], ["calendar", "財經日曆"], ["outlook", "推演"], ["journal", "觀點覆盤"], ["backtest", "回測"], ["reports", "報告"],
          ["chat", "問答"]],
  admin: [["import", "數據導入"], ["series", "序列"], ["indicators", "指標"], ["params", "參數"], ["feedmix", "進料配比"],
          ["sources", "數據源"], ["schedule", "定時任務"], ["backups", "備份"], ["llm", "大模型"], ["users", "帳號"], ["audit", "日誌"]],
}[SITE.site];
const IDS = PAGES.map(([id]) => id);
const main = document.getElementById("main");
const nav = document.getElementById("nav");
// 標題欄實際多高，告訴樣式（--bar）：落點、右邊的詳情欄、試算那一條都要讓出它。平時是 51 像素；
// 窗口窄、標題欄要橫着滾、系統又一直顯示滾動條時，它會被滾動條撐高十幾像素，寫死 51 就會被它蓋住一截
const bar = nav.closest("header");
new ResizeObserver(() => document.documentElement.style.setProperty("--bar", `${bar.getBoundingClientRect().height}px`)).observe(bar);

// 指標頁右邊的詳情欄（.split > .detail）黏在標題欄下面，最高按窗口定。頁面滾到最底下時它會被頂進標題欄下面
// （標題和頭幾行被蓋住，最多七八十像素），兩種情況都是因為這一塊下面還有東西（頁面底部的留白、走勢圖的署名）：
//   左邊那一欄比它高：左欄的底邊升進了窗口，詳情欄比剩下的地方高，瀏覽器把它整個往上頂；
//   左邊那一欄比它矮（行少的頁、窗口矮的筆記本）：這一塊的高度是它撐起來的，沒有地方讓它黏，頁面一滾它就跟着上去。
// 所以告訴樣式它最高能到哪（--room），取兩個數裡大的那個：
//   room：左欄的底邊離它的頂還有多高（左欄高的時候，到了最底下它變矮，底邊和左欄對齊）；
//   cap ：窗口裡扣掉標題欄和這一塊下面那些東西之後還剩多高（它撐着這一塊時，最高到這裡，滾到底正好停在標題欄下面）。
// 平時 room 很大，樣式裡另有按窗口定的上限，不受影響。cap 只和窗口、下面那些東西有關，不隨滾動變，頁面不會來回跳。
const DETAIL_GAP = 11, DETAIL_FLOOR = 160;       // 詳情欄離標題欄多遠（和樣式裡的一樣）；再矮也留這麼高
function fitDetail() {
  for (const detail of main.querySelectorAll(".split > .detail")) {
    const left = detail.previousElementSibling;
    const top = bar.getBoundingClientRect().bottom + DETAIL_GAP;
    // 這一塊下面還有多高：拿兩個框的底邊相減（都是量出來的小數）。用 scrollHeight 的話它是取整過的，
    // 和帶小數的滾動位置一減會差出不到一像素，詳情欄跟着一點一點地變，停不下來
    const below = document.documentElement.getBoundingClientRect().bottom - detail.parentElement.getBoundingClientRect().bottom;
    const cap = innerHeight - top - below;
    const room = left ? left.getBoundingClientRect().bottom - top : 0;
    const most = `${Math.round(Math.max(room, cap, DETAIL_FLOOR))}px`;      // 取整：差不到一像素的不來回改
    if (detail.style.getPropertyValue("--room") !== most) detail.style.setProperty("--room", most);
  }
}
let fitting = 0;
const fitSoon = () => { fitting ||= requestAnimationFrame(() => { fitting = 0; fitDetail(); }); };
addEventListener("scroll", fitSoon, { passive: true });
addEventListener("resize", fitSoon);
new ResizeObserver(fitSoon).observe(main);         // 頁面內容變高變矮（數據回來、展開「其餘」）也要重算

// 每次切換頁面都給頁面一個新的容器，換掉 main 裡上一個容器。頁面只往自己的容器裡寫：
// 切得快時，慢的那一頁（或它還沒回來的請求）之後寫的是已經拿掉的舊容器，不會蓋掉現在這一頁。
// 網址是 #頁面、#頁面/子菜單 或 #頁面/子菜單/第三級（例如 #balance/stocks、#arrivals/flows/by_grade）：
//   子菜單  頁面裡標了 data-section 的區塊，或頁面自己的分頁（data-view）
//   第三級  那一塊裡標了 data-anchor 的元素；放指標的子菜單裡是指標代碼（落到那一行並打開它的走勢），more 是收起的「其餘 N 個」
// 第三級的元素另外標了 data-anchor-click 的，是要先點一下才看到內容的切換鈕（某條曲線、某張平衡表、某個模型）：
// 沒選中就點它，再落到它所在的那個子菜單。找不到第三級（數據沒導入，那一塊不存在或藏着）就留在子菜單。
let release = null;                 // 正在「跟住落點」或「等落點出現」的那一次怎麼停（見 hold、arrive）
const WAIT = 4000;                  // 落點是後到的（平衡表、模型、回測結果）：最多等這麼久
function jump(page, sub, child, smooth = true) {
  release?.();
  const q = (attr, key) => page.querySelector(`[data-${attr}="${CSS.escape(key)}"]`);
  // 落點在沒顯示的分頁裡（赴華到港的三個分頁）、在收起的折疊裡：先打開
  const reveal = (el) => {
    const tab = el.closest("section[id][hidden]");
    if (tab) q("view", tab.id)?.click();
    for (let fold = el.closest("details"); fold; fold = fold.parentElement?.closest("details")) fold.open = true;
  };
  const land = (target, flashing = true) => {
    reveal(target);
    target.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
    hold(page, target);
    if (flashing) flash(target);
  };
  let section = q("section", sub);
  const tab = section ? null : q("view", sub);
  if (!section && !tab) {
    // 原來是子菜單、現在歸到某個子菜單下面的（#arrivals/stocks）：舊網址照樣落得到
    const moved = q("anchor", sub);
    if (moved) land(moved);
    return;
  }
  if (tab) {
    // 子菜單是頁面自己的分頁（赴華到港的逐筆船貨、山東供需）：切過去。沒有第三級就回到頁面頂上（原來停在上一個分頁滾到的位置）
    tab.click();
    if (!child) { window.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" }); return; }
    section = page.querySelector(`section[id="${CSS.escape(sub)}"]`);
  }
  if (!child) { land(section); return; }
  // 能落的：看得見的，或者只是收在還沒切過去的分頁、沒打開的折疊裡（reveal 會打開）。頁面自己藏起來的那一塊（沒有數據）不算
  const usable = (el) => el && (el.getClientRects().length > 0 || el.closest("section[id][hidden], details:not([open])")) ? el : null;
  const find = () => usable(q("anchor", child))
    ?? (child === "more" ? section?.querySelector(":scope > details") : null)
    ?? section?.querySelector(`tr[data-ind="${CSS.escape(child)}"]`) ?? null;
  const arrive = (el) => {
    if (el.matches("tr[data-ind]")) {                 // 看板上的一個指標：露出那一行，選中它（右邊出走勢和追溯）
      reveal(el);
      el.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "center" });
      hold(page, el, "center");                       // 它上面的平衡表、圖是後到的：到了把這一行擠下去，再對準
      if (!el.classList.contains("sel")) el.click();
    } else if ("anchorClick" in el.dataset) {         // 切換鈕：沒選中才點（選中的再點一次會重畫，丟掉正在做的試算）；內容是之後才畫出來的，落到子菜單並跟住
      // 手改的網址把別的子菜單的切換鈕寫到這個子菜單下面：不按，留在網址說的子菜單
      if (section && !section.contains(el)) { land(section); return; }
      reveal(el);
      if (!el.classList.contains("on")) el.click();
      land(section ?? el);
    } else {
      if (el.tagName === "DETAILS") el.open = true;
      land(el);
    }
  };
  const el = find();
  if (el) { arrive(el); return; }
  // 還沒畫出來：先落到子菜單，等它出現再過去。用戶自己動了（滾輪、點擊、按鍵）或等太久就不再管。
  // 等了一小會還沒有（多半是沒有數據、不會有了）：子菜單的邊閃一下，不然頁面短、不用滾的時候像是什麼都沒發生。
  // 子菜單是頁面的分頁時回到頁面頂上（落到分頁那一塊的話，頁面標題和分頁按鈕會被標題欄蓋住）
  if (tab) window.scrollTo({ top: 0, behavior: smooth ? "smooth" : "auto" });
  else if (section) land(section, false);
  const watch = new MutationObserver(() => {
    const late = find();
    if (late) { stop(); section?.classList.remove("landed"); arrive(late); }     // 子菜單要是已經閃了：停掉，只閃落點
  });
  const events = ["wheel", "touchstart", "pointerdown", "keydown"];
  const outer = release;                              // land 剛設的「跟住落點」：一起停
  const soon = setTimeout(() => { if (section?.isConnected) flash(section); }, 600);
  const stop = () => {
    watch.disconnect(); clearTimeout(timer); clearTimeout(soon);
    for (const name of events) window.removeEventListener(name, stop, true);
    outer?.();
    if (release === stop) release = null;
  };
  const timer = setTimeout(stop, WAIT);
  for (const name of events) window.addEventListener(name, stop, { capture: true, passive: true });
  watch.observe(page, { childList: true, subtree: true });
  release = stop;
}

// 落到一塊之後閃一下它的邊：頁面短、不用滾的時候（總覽、觀點覆盤）也看得出菜單點的是哪一塊
const FLASHING = new WeakMap();     // 正在閃的元素 → 到時候拿掉 landed 的定時器
function flash(target) {
  const box = target.matches(".panel, .tiles, .chart, [data-anchor]") ? target : target.closest(".panel") ?? target;
  clearTimeout(FLASHING.get(box));
  box.classList.remove("landed");
  if (!box.offsetHeight) {
    // 這一塊現在是空的（回測結果、報告內容還在載入，或者根本沒有）：有內容了再閃；一直是空的就不閃（閃出來只是一條橫線）
    const grown = new ResizeObserver(() => { if (box.offsetHeight) { grown.disconnect(); flash(box); } });
    grown.observe(box);
    FLASHING.set(box, setTimeout(() => grown.disconnect(), WAIT));
    return;
  }
  void box.offsetWidth;                               // 連着點兩次同一塊：重新閃
  box.classList.add("landed");
  // 到時間就拿掉，不等動畫結束的事件：閃到一半這一塊被藏起來（切了分頁）時那個事件不會來，再顯示時會又閃一次
  FLASHING.set(box, setTimeout(() => box.classList.remove("landed"), 1600));
}

// 剛換到一頁就跳到某一塊時，頁面上面的圖表往往還沒回來（平衡表、公允價值圖、歷史類比、歸因表都是後到的），
// 它們一到，頁面變高，落點就被擠到屏幕外面。頭幾秒裡頁面一變高就再對準一次；用戶自己動了（滾輪、點擊、按鍵）就不再管。
// 頁面已經畫完的時候高度不會變，這裡什麼都不做。
// 看的是落點外面的每一層容器（一直到整個網頁）：後到的圖只撐高了落點所在的那一欄、整頁沒變高時（回測結果右邊那一欄），
// 或者變高的東西在頁面容器外面（圖表的版權頁腳），只看頁面容器是看不到的
function hold(page, target, block = "start") {
  let primed = false;                 // 剛開始看的時候會先報一次現在的大小：那一次不算變高（不然會打斷正在滾的動畫）
  const watch = new ResizeObserver(() => {
    if (primed && target.isConnected) target.scrollIntoView({ block });
    primed = true;
  });
  const events = ["wheel", "touchstart", "pointerdown", "keydown"];
  const stop = () => {
    watch.disconnect(); clearTimeout(timer); release = null;
    for (const name of events) window.removeEventListener(name, stop, true);
  };
  const timer = setTimeout(stop, 4000);
  for (const name of events) window.addEventListener(name, stop, { capture: true, passive: true });
  for (let box = target.parentElement; box; box = box.parentElement) watch.observe(box);
  release = stop;
}

// 標題欄下拉菜單裡點了子菜單（或它下面的第三級）：已經在那一頁就只滾過去，不重畫；不在就換頁（換完會落到那一塊）
function goSub(id, sub, child) {
  if (!ready) return;                          // 登錄過期後菜單還開着：別把登錄框換掉
  const page = main.querySelector(".page"), route = [id, sub, child].filter(Boolean).join("/");
  if (page?.dataset.page === id && page.dataset.loading) {            // 這一頁還在載入：記下要去哪一塊，載入完落過去
    page.dataset.sub = route.slice(id.length + 1);
    history.replaceState(null, "", `#${route}`);
  } else if (page?.dataset.page === id && !page.querySelector(":scope > .msg.bad")) {
    history.replaceState(null, "", `#${route}`);
    jump(page, sub, child);
  } else if (location.hash === `#${route}`) show(route);
  else location.hash = `#${route}`;
}

export async function show(route) {
  let [id, sub, child] = String(route ?? "").split("/");
  if (!IDS.includes(id)) { id = IDS[0]; sub = undefined; }
  if (!sub) child = undefined;
  const hash = [id, sub, child].filter(Boolean).join("/");
  if (location.hash.slice(1) !== hash) history.replaceState(null, "", "#" + hash);
  nav.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.page === id));
  const page = document.createElement("div");
  page.className = "page";
  page.dataset.page = id;
  page.innerHTML = '<p class="muted">載入中…</p>';
  page.dataset.loading = "1";
  main.replaceChildren(page);
  try {
    const view = await import(`./views/${SITE.site}/${id}.js`);
    await view.render(page);
    delete page.dataset.loading;
    if (page.dataset.sub) [sub, child] = page.dataset.sub.split("/");      // 載入的時候又點了這一頁的另一個子菜單：去後點的那個
    if (sub && page.isConnected) jump(page, sub, child, false);
  } catch (e) {
    delete page.dataset.loading;
    page.innerHTML = errorBox(e);
  }
}

for (const [id, name] of PAGES) {
  const button = document.createElement("button");
  button.dataset.page = id;
  button.textContent = name;
  button.addEventListener("click", () => show(id));
  nav.append(button);
}

// ------------------------------ 登錄 ------------------------------
// 登錄功能由伺服器的設定決定開不開。沒開時 SITE.auth.enabled 為 false，下面這些都不會出現。

function showLogin(message = "") {
  nav.hidden = true;
  document.getElementById("account").innerHTML = "";
  main.innerHTML = `<form class="panel login" id="login"><h2>登錄${SITE.site === "admin" ? "後台" : ""}</h2>
    ${message ? `<div class="msg warn">${esc(message)}</div>` : ""}
    <label>用戶名<input id="l-user" autocomplete="username" required autofocus></label>
    <label>密碼<input id="l-pass" type="password" autocomplete="current-password" required></label>
    <button class="btn primary">登錄</button><div id="l-msg"></div></form>`;
  main.querySelector("#login").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/auth/login", { json: { username: main.querySelector("#l-user").value, password: main.querySelector("#l-pass").value } });
      location.reload();
    } catch (e) { main.querySelector("#l-msg").innerHTML = errorBox(e); }
  });
}

function showAccount() {
  nav.querySelectorAll("button").forEach((b) => b.classList.remove("on"));
  const u = SITE.auth.user;
  main.innerHTML = `<form class="panel login" id="pw"><h2>${esc(u.username)} <span class="tag">${esc(u.role_name)}</span></h2>
    <p class="sub">修改密碼後，這個帳號在其他瀏覽器和設備上的登錄都會失效。</p>
    <label>目前的密碼<input id="p-old" type="password" autocomplete="current-password" required></label>
    <label>新密碼（至少 10 個字符）<input id="p-new" type="password" autocomplete="new-password" minlength="10" required></label>
    <label>再輸入一次新密碼<input id="p-again" type="password" autocomplete="new-password" required></label>
    <button class="btn primary">修改密碼</button><div id="p-msg"></div></form>`;
  main.querySelector("#pw").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = main.querySelector("#p-msg"), fresh = main.querySelector("#p-new").value;
    if (fresh !== main.querySelector("#p-again").value) { msg.innerHTML = errorBox(new Error("兩次輸入的新密碼不一樣。")); return; }
    try {
      await api("/auth/password", { json: { current_password: main.querySelector("#p-old").value, new_password: fresh } });
      msg.innerHTML = '<div class="msg ok">密碼已修改。</div>';
      ev.target.reset();
    } catch (e) { msg.innerHTML = errorBox(e); }
  });
}

let ready = false;
try {
  await loadSite();
  const other = document.getElementById("other-site");
  other.href = SITE.site === "front" ? SITE.admin_url : SITE.front_url;
  other.textContent = SITE.site === "front" ? "後台 ↗" : "前台 ↗";
  // 時區切換：頁面上的時間都按這裡選的時區顯示，換了之後當前頁面重畫
  const tz = document.createElement("select");
  tz.id = "tz";
  tz.className = "tz";
  tz.title = "頁面上的時間按哪個時區顯示";
  tz.setAttribute("aria-label", "顯示時區");
  tz.innerHTML = ZONES.map(([z, name]) => `<option value="${z}" ${z === currentZone() ? "selected" : ""}>${name === "UTC" ? "UTC" : name + "時間"}</option>`).join("");
  tz.addEventListener("change", () => setZone(tz.value));
  other.before(tz);
  window.addEventListener("crudelab:timezone", () => { if (ready) show(location.hash.slice(1)); });
  if (SITE.config_error) {
    document.getElementById("banner").innerHTML = `<div class="msg bad" style="margin:12px 28px 0;white-space:pre-wrap">config/ 裡的配置有錯，目前沿用上一份正確的配置：\n${esc(SITE.config_error)}</div>`;
  }
  const { enabled, user } = SITE.auth;
  if (enabled && !user) {
    showLogin();
  } else if (enabled && SITE.site === "admin" && user.role !== "admin") {
    nav.hidden = true;
    main.innerHTML = `<div class="panel login"><h2>沒有權限</h2><p class="sub">後台只有管理員能進入。你目前以「${esc(user.username)}」（${esc(user.role_name)}）登錄。</p>
      <div class="row"><a class="btn" style="text-decoration:none" href="${esc(SITE.front_url)}">回到前台</a><button class="btn" id="out">登出</button></div></div>`;
    main.querySelector("#out").addEventListener("click", async () => { await api("/auth/logout", { method: "POST" }); location.reload(); });
  } else {
    ready = true;
    if (user) {
      const account = document.getElementById("account");
      account.innerHTML = `<button class="link" id="me" title="修改密碼">${esc(user.username)}（${esc(user.role_name)}）</button><button class="link" id="logout">登出</button>`;
      account.querySelector("#me").addEventListener("click", showAccount);
      account.querySelector("#logout").addEventListener("click", async () => { await api("/auth/logout", { method: "POST" }); location.reload(); });
      window.addEventListener("crudelab:login-required", () => { ready = false; showLogin("登錄已過期，請重新登錄。"); });
      if (user.role === "viewer") markReadOnly();           // 放在帳號顯示之後：就算這裡出錯，登錄狀態也看得到
    }
  }
} catch (e) {
  document.getElementById("banner").innerHTML = errorBox(e);
}
// 後台：有定時任務最近一次是失敗時，在「定時任務」的導覽上顯示紅點（不用配置任何通知渠道也有）
async function refreshAlerts() {
  if (SITE.site !== "admin" || !ready) return;
  const button = nav.querySelector('button[data-page="schedule"]');
  try {
    const status = await api("/schedule");
    button.querySelector(".dot")?.remove();
    if (status.failing.length) {
      button.insertAdjacentHTML("beforeend", `<span class="dot" title="有 ${status.failing.length} 個任務最近一次執行失敗"></span>`);
    }
  } catch { /* 取不到就不顯示，不打擾 */ }
}
window.addEventListener("crudelab:refresh-alerts", refreshAlerts);
refreshAlerts();
setInterval(refreshAlerts, 60000);

window.addEventListener("hashchange", () => { if (ready) show(location.hash.slice(1)); });
if (ready) show(location.hash.slice(1));
if (ready && SITE.site === "front") mountNavMenu(nav, goSub).catch(() => { /* 菜單取不到：標題照樣能點，只是沒有下拉 */ });

// 只讀帳號：前台會改東西的控件不顯示。頁面裡標了 data-write 的元素由 CSS 隱藏；
// 標了 data-write-field 的（表格裡可就地修改的值，例如事件狀態、分支機率）照樣顯示但不能改。
// 權限真正的把關在服務器（api/security.py）：這裡只是不讓人看到點了也沒用的按鈕。
function markReadOnly() {
  document.body.classList.add("readonly");
  const lock = (root) => root.querySelectorAll?.("[data-write-field]").forEach((el) => {
    el.disabled = true;
    el.title = "只讀帳號不能修改";
  });
  lock(document);
  new MutationObserver((changes) => changes.forEach((c) => c.addedNodes.forEach((n) => n.nodeType === 1 && lock(n.parentNode ?? n))))
    .observe(document.getElementById("main") ?? document.body, { childList: true, subtree: true });
}
