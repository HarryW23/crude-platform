// 問答。左邊是對話列表，右邊是當前對話；回答邊查邊顯示（POST /api/chat/stream 推送進度）。
// 對話只存在這個瀏覽器裡（localStorage），服務器不存問答的內容，只在操作日誌裡記下問了什麼、用了哪些工具。
import { api } from "../../api.js";
import { errorBox, esc } from "../../ui.js";
import { loadMarkdown, markdown } from "../../markdown.js";

const STORE = "chat-conversations";   // [{ id, title, at, turns }]，新的在前
const CURRENT = "chat-current";       // 這個分頁正在看的對話（sessionStorage：兩個分頁可以各看各的）
const EFFORT_KEY = "chat-effort";     // 逐題選的思考強度，記在這個瀏覽器裡（空：用後台設的那一檔）
const KEEP = 40;                      // 最多留這麼多個對話，再多就丟最舊的
const RESULT_CHARS = 6000;            // 存檔時單個查詢結果留這麼長：只是給「依據」看的，原樣存幾十萬字會把瀏覽器的存儲佔滿

const EXAMPLES = ["現在 Brent 和 WTI 的價差是多少，處在一年裡的什麼位置？", "美國原油庫存比五年均值高還是低？",
                  "山東燃料型煉廠的毛利是怎麼構成的？", "各模組的方向信號現在是什麼？",
                  "如果 OPEC 從下個月起每天少供應 1 百萬桶，持續三個月，平衡和價格會怎樣？"];

// ---------- 對話的存取 ----------
// 存儲裡的東西不一定是這一版寫的（舊版本、別的程序、手改過）：形狀不對的對話不要，免得整頁因為一個壞值打不開
const listOf = (v) => (Array.isArray(v) ? v : []);
const tidy = (c) => (c && typeof c === "object" && typeof c.id === "string" && Array.isArray(c.turns)
  ? { ...c, title: String(c.title ?? "對話"), turns: c.turns.filter((t) => t && typeof t === "object" && typeof t.role === "string") } : null);
let unsaved = null;      // 存儲寫不進去（滿了、被禁用）時對話先留在這裡：這一頁還看得到，關掉就沒了
const read = () => {
  if (unsaved) return unsaved;
  try { return listOf(JSON.parse(localStorage.getItem(STORE))).map(tidy).filter(Boolean); } catch { return []; }
};
function write(all) {
  let list = all.slice(0, KEEP);
  for (;;) {
    try { localStorage.setItem(STORE, JSON.stringify(list)); unsaved = null; return; }
    catch {
      if (list.length <= 1) { unsaved = all.slice(0, KEEP); return; }      // 連一個對話都存不下：不能讓剛問的、剛答的憑空消失
      list = list.slice(0, -1);                                             // 存儲滿了：從最舊的丟起
    }
  }
}
// 純 http、又不是本機地址（內網用 IP 訪問）時瀏覽器不給 crypto.randomUUID 和剪貼板接口：各備一個不靠它們的做法
const newId = () => crypto.randomUUID?.()
  ?? Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
async function copyText(text) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text);
  const area = document.createElement("textarea");
  area.value = text;
  area.style.cssText = "position:fixed;left:-999px;top:0";
  document.body.append(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("copy");
}
// 截到 n 個字，不把一個字符（表情之類要兩個單位的）從中間切開：切開的半個字符接口不收，那個對話就再也問不了
const clip = (text, n) => {
  const s = String(text ?? "");
  return s.length <= n ? s : s.slice(0, /[\uD800-\uDBFF]/.test(s[n - 1]) ? n - 1 : n);
};
const HISTORY_TURNS = 40, TURN_CHARS = 8000, QUESTION_CHARS = 2000;     // 接口的上限（api/routes/chat.py 的 ChatRequest）
const currentId = () => sessionStorage.getItem(CURRENT);
const find = (id) => read().find((c) => c.id === id) ?? null;
const titleOf = (question) => question.replace(/\s+/g, " ").trim().slice(0, 40);
function saveTurns(id, turns) {
  const all = read(), old = all.find((c) => c.id === id);
  const conv = { id, title: old?.title ?? titleOf(turns.find((t) => t.role === "user")?.content ?? "新對話"),
                 at: new Date().toISOString(), turns };
  write([conv, ...all.filter((c) => c.id !== id)]);
}
// 把回答接在它自己那個問題（qid）後面。同一個對話在兩個分頁裡同時問時，另一個分頁可能已經在後面接了別的問題，
// 或者把這個還沒答的問題清掉了（那就連問題一起補在最後）：不能只是往最後一放，不然答案會配到別的問題上
function addAnswer(id, qid, question, answer) {
  const turns = find(id)?.turns ?? [];
  const at = turns.findIndex((t) => t.role === "user" && t.qid === qid);
  if (at < 0) turns.push({ role: "user", content: question, qid }, answer);
  else turns.splice(at + 1, 0, answer);
  saveTurns(id, turns);
}
const slim = (step) => {
  const text = JSON.stringify(step.result);
  return text.length <= RESULT_CHARS ? step : { ...step, result: text.slice(0, RESULT_CHARS) + "…（存檔時截短了）" };
};

// 等回答的時候可能切到別的頁面再回來（每次回來都是重新畫的一頁），所以這幾樣放在頁面之外：
let live = null;         // 正在等回答的那一題：{ id, question, text, steps, round, started, abort }
let failed = null;       // 上一題失敗了、還沒讓使用者看到：{ id, question, message }
let refresh = null;      // 最近畫出來的那一頁的重畫函數；有進度就叫它（頁面已經不在就什麼都不做）
let fitNow = null;       // 最近那一頁掛在窗口上的「大小變了」處理：換頁時摘掉舊的，不然每進一次這一頁就多掛一個

// ---------- 畫一條消息 ----------
function sourcesHtml(sources) {
  const links = (sources ?? []).filter((s) => /^https?:\/\//.test(s.url));     // 只認 http(s) 的鏈接
  return links.length ? `<div class="sources">來源：${links.map((s) =>
    `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title || s.url)}</a>`).join("")}</div>` : "";
}
const stepLine = (s) => `${esc(s.tool)}(${esc(JSON.stringify(s.args))})`;
// 等回答時列的進度：工具名加幾個參數，不寫成 JSON
const stepBrief = (s) => `<b>${esc(s.tool)}</b> ${esc(Object.entries(s.args ?? {}).map(([k, v]) =>
  `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join("　"))}`;
// 連着查同一個工具的合在一起寫：get_arrivals ×2
const stepChain = (steps) => steps.reduce((out, s) => {
  if (out.at(-1)?.tool === s.tool) out.at(-1).n += 1; else out.push({ tool: s.tool, n: 1 });
  return out;
}, []).map((g) => esc(g.tool) + (g.n > 1 ? ` ×${g.n}` : "")).join(" → ");
const shown = (result) => typeof result === "string" ? result : JSON.stringify(result, null, 1);

const EFFORT = { low: "低", medium: "中", high: "高", xhigh: "很高", max: "最高" };

function turnHtml(t) {
  if (t.role === "user") return `<div class="msg-u">${esc(t.content)}</div>`;
  const steps = listOf(t.steps);
  const meta = [t.model ? esc(t.model) : "", t.effort ? `思考：${esc(EFFORT[t.effort] ?? t.effort)}` : "",
                t.web ? "聯網" : "", t.protocol === "json" ? "通用協議" : ""].filter(Boolean);
  return `<div class="msg-a">${t.guard_passed === false
      ? `<div class="msg bad">數字核對未通過：回答裡的這些數字在查到的數據中找不到，請勿採信：${listOf(t.unknown_numbers).map(esc).join("、")}</div>` : ""}${t.out_of_steps
      ? '<div class="msg warn">查詢次數用完了，下面只根據已經查到的內容回答，可能不完整。</div>' : ""}
    <div class="md">${markdown(t.content)}</div>${sourcesHtml(listOf(t.sources))}
    <details class="steps"><summary>${steps.length ? `依據：查了 ${steps.length} 次數據（${stepChain(steps)}）` : "依據：這個回答沒有查任何數據"}</summary>
      ${steps.map((s, i) => `<div class="mono step">${i + 1}. ${stepLine(s)}</div><pre>${esc(shown(s.result))}</pre>`).join("")}</details>
    <div class="acts"><button class="link" data-copy>複製</button>${meta.length ? `<span class="meta">${meta.join(" · ")}</span>` : ""}</div></div>`;
}

function liveHtml() {
  const seconds = Math.round((Date.now() - live.started) / 1000);
  return `<div class="msg-a live"><div class="progress"><span class="pulse"></span>${live.steps.length ? `已查 ${live.steps.length} 次數據` : "思考中"} · ${seconds} 秒</div>
    ${live.steps.length ? `<ol class="live-steps">${live.steps.map((s) => `<li>${stepBrief(s)}</li>`).join("")}</ol>` : ""}
    ${live.text ? `<div class="md">${markdown(live.text)}</div>` : ""}</div>`;
}

export async function render(main) {
  const [llm] = await Promise.all([api("/llm"), loadMarkdown()]);
  // 等的時候使用者可能又點了一次導航：那一次有它自己的一頁。這一頁已經不在了就到此為止，
  // 不然後回來的這一次會把 refresh 換成畫這張廢頁的函數，真正看着的那一頁就收不到進度了
  if (!main.isConnected) return;
  const old = sessionStorage.getItem("chat-turns");           // 升級前存在分頁裡的對話：搬進對話列表
  if (old) {
    try {
      const turns = listOf(JSON.parse(old)).filter((t) => t && typeof t.role === "string");
      if (turns.length) { const id = newId(); saveTurns(id, turns); sessionStorage.setItem(CURRENT, id); }
    } catch { /* 壞的就不要了 */ }
    sessionStorage.removeItem("chat-turns");
  }
  const effortOptions = llm.configured && llm.supports_effort ? `<select id="effort" title="思考強度" aria-label="思考強度">
        ${llm.effort ? "" : '<option value="">思考：預設</option>'}
        ${llm.efforts.map((e) => `<option value="${e.code === llm.effort ? "" : e.code}" ${e.code === llm.effort ? "selected" : ""}>思考：${esc(e.name)}</option>`).join("")}</select>` : "";
  main.innerHTML = `<div class="chatx">
    <aside class="chatx-side" id="side">
      <button class="btn" id="new">＋ 新對話</button>
      <div class="chatx-list" id="list"></div>
    </aside>
    <section class="chatx-main">
      <div class="chatx-head"><button class="btn icon" id="side-toggle" title="對話列表" aria-label="對話列表">☰</button>
        ${llm.configured ? `<span class="tag ok">${esc(llm.provider)} / ${esc(llm.model)}</span>${llm.web ? ' <span class="tag">聯網搜索開</span>' : ""}`
          : `<div class="msg warn">大模型未配置，問答暫時不能用。${esc(llm.message)}。配置方法見 README 的「大模型」一節。</div>`}
      </div>
      <div class="chatx-scroll" id="scroll"><div class="chatx-col">
        <div class="chatx-empty" id="empty"><h2>問答</h2>
          <p class="sub">數字都來自平台的數據，每個回答可以展開「依據」核對。</p>
          <div class="chips" id="chips" data-write>${EXAMPLES.map((q) => `<button>${esc(q)}</button>`).join("")}</div></div>
        <div id="log"></div>
      </div></div>
      <div class="chatx-foot"><div class="chatx-col">
        <p class="muted" data-readonly-only>只讀帳號不能使用問答（需要研究員權限）。</p>
        <div class="composer" data-write><textarea id="q" rows="1" placeholder="輸入問題，Enter 送出，Shift+Enter 換行" ${llm.configured ? "" : "disabled"}></textarea>
          <div class="bar">${effortOptions}<span class="grow"></span>
            <button class="btn" id="stop" hidden>停止</button>
            <button class="btn primary" id="send" ${llm.configured ? "" : "disabled"}>送出</button></div></div>
        <div id="msg"></div>
      </div></div>
    </section></div>`;
  const $ = (id) => main.querySelector("#" + id);
  const root = main.querySelector(".chatx");
  if ($("effort")) {
    const saved = localStorage.getItem(EFFORT_KEY) ?? "";
    if ([...$("effort").options].some((o) => o.value === saved)) $("effort").value = saved;
    $("effort").addEventListener("change", () => localStorage.setItem(EFFORT_KEY, $("effort").value));
  }
  // 佔滿標題欄以下的整個窗口：對話在中間滾，輸入框固定在底下
  const fit = () => { if (main.isConnected) root.style.height = `${Math.max(360, window.innerHeight - root.getBoundingClientRect().top - 14)}px`; };
  fit();
  if (fitNow) window.removeEventListener("resize", fitNow);
  fitNow = fit;
  window.addEventListener("resize", fit);
  const grow = () => { const q = $("q"); q.style.height = "auto"; q.style.height = `${Math.min(q.scrollHeight, 200)}px`; };

  const drawList = () => {
    const all = read(), on = currentId();
    $("list").innerHTML = all.map((c) => `<div class="conv ${c.id === on ? "on" : ""}" data-id="${esc(c.id)}">
        <button class="open" title="${esc(c.title)}">${esc(c.title)}</button>
        <button class="del" title="刪除這個對話" aria-label="刪除這個對話">×</button></div>`).join("")
      || '<p class="muted">還沒有對話。</p>';
  };
  let drawn = null;        // 畫面上現在是哪個對話：同一個對話重畫時（回答到了）不動使用者正在看的位置
  // bottom：畫完滾到最底（剛問了一題、換了對話）。不給的話：同一個對話、使用者往上翻着看時留在原處，展開的「依據」也照舊展開
  const draw = ({ bottom = false } = {}) => {
    if (!main.isConnected) return;                              // 已經切到別的頁面：不動畫面
    const id = currentId(), busy = live !== null;
    const turns = find(id)?.turns ?? [];
    const here = busy && live.id === id;                       // 正在等的那一題是不是屬於正在看的這個對話
    const box = $("scroll"), same = drawn === id;
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80, top = box.scrollTop;
    const open = same ? [...$("log").querySelectorAll(".msg-a:not(.live) details.steps")].map((d) => d.open) : [];
    $("log").innerHTML = turns.map(turnHtml).join("") + (here ? liveHtml() : "");
    $("log").querySelectorAll(".msg-a:not(.live) details.steps").forEach((d, i) => { if (open[i]) d.open = true; });
    drawn = id;
    $("empty").hidden = turns.length > 0 || here;
    $("send").hidden = busy;
    $("stop").hidden = !busy;
    $("send").disabled = !llm.configured;
    if (failed) {
      // 失敗的那一題不一定屬於正在看的對話（等的時候換了對話、開了新對話）：照樣要讓人看到，不然問題和錯誤都悄悄沒了
      const elsewhere = failed.id !== id;
      if (!elsewhere && !$("q").value) { $("q").value = failed.question; grow(); }
      const said = elsewhere ? `剛才的問題「${clip(failed.question, 60)}」沒有答成` : "";
      $("msg").innerHTML = failed.message ? errorBox(new Error(said ? `${said}：${failed.message}` : failed.message))
        : said ? `<div class="msg warn">${esc(said)}（已停止）。</div>` : "";
      failed = null;
    } else if (busy) $("msg").innerHTML = "";
    if (unsaved) $("msg").insertAdjacentHTML("beforeend", '<div class="msg warn" id="unsaved">瀏覽器的存儲滿了或不能用，對話沒能保存：關掉或刷新這一頁就沒了。刪掉幾個舊對話再試。</div>');
    drawList();
    box.scrollTop = bottom || !same || near ? box.scrollHeight : top;
  };
  // 回答正在往外出字的時候不整頁重畫：只換最後那一塊，一幀最多一次
  let queued = false;
  const drawLive = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (!main.isConnected || !live || live.id !== currentId()) return;
      const box = $("log").querySelector(".msg-a.live"), near = $("scroll").scrollHeight - $("scroll").scrollTop - $("scroll").clientHeight < 80;
      if (!box) { draw(); return; }
      box.outerHTML = liveHtml();
      if (near) $("scroll").scrollTop = $("scroll").scrollHeight;       // 使用者往上翻着看的時候不把他拉回底下
    });
  };
  refresh = (kind) => (kind === "live" ? drawLive() : draw());
  const timer = setInterval(() => { if (!main.isConnected) clearInterval(timer); else if (live) drawLive(); }, 1000);
  draw();

  const ask = async () => {
    const question = $("q").value.trim();
    if (!question || live || !llm.configured) return;
    if (question.length > QUESTION_CHARS) {
      $("msg").innerHTML = errorBox(new Error(`問題太長了（${question.length} 字），最多 ${QUESTION_CHARS} 字。請刪短一些，或者分幾次問`));
      return;
    }
    const id = currentId() ?? newId(), qid = newId();
    sessionStorage.setItem(CURRENT, id);
    // 沒等到回答的問題不帶上：一問一答要交替，連着兩個問題接口會報錯
    const before = (find(id)?.turns ?? []).filter((t, i, all) => t.role !== "user" || all[i + 1]?.role === "assistant");
    saveTurns(id, [...before, { role: "user", content: question, qid }]);  // 先存再動畫面：中途切走也不會丟
    const abort = new AbortController();
    live = { id, question, text: "", steps: [], round: 0, started: Date.now(), abort };
    failed = null;
    $("q").value = "";
    grow();
    draw({ bottom: true });
    try {
      // 接口一次最多收 40 條、每條 8000 字：對話長了只帶最近的（原來整個對話都帶上，問到第 22 題接口就拒收，這個對話從此問不了）
      const r = await stream({ question, effort: $("effort")?.value || null,
        history: before.slice(-HISTORY_TURNS).map((t) => ({ role: t.role, content: clip(t.content, TURN_CHARS) })) }, abort.signal);
      addAnswer(id, qid, question, {
        role: "assistant", content: r.answer, steps: listOf(r.steps).map(slim), guard_passed: r.guard_passed,
        unknown_numbers: r.unknown_numbers, provider: r.provider, model: r.model, protocol: r.protocol,
        effort: r.effort ?? null, web: r.web === true, sources: listOf(r.sources), out_of_steps: r.out_of_steps === true });
    } catch (e) {
      const turns = (find(id)?.turns ?? []).filter((t) => !(t.role === "user" && t.qid === qid));   // 沒答成：問題退回輸入框
      if (turns.length) saveTurns(id, turns); else write(read().filter((c) => c.id !== id));
      failed = { id, question, message: e.name === "AbortError" ? "" : String(e.message ?? e) };   // 自己按的停止不算出錯
    }
    live = null;
    refresh?.();
  };
  $("send").addEventListener("click", ask);
  $("stop").addEventListener("click", () => live?.abort.abort());
  $("q").addEventListener("input", grow);
  $("q").addEventListener("keydown", (ev) => {
    if (ev.isComposing || ev.keyCode === 229) return;       // 輸入法選字時的 Enter 是確認候選字，不是送出
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); ask(); }
  });
  $("new").addEventListener("click", () => {
    sessionStorage.removeItem(CURRENT);
    root.classList.remove("side-open");
    $("msg").innerHTML = "";                                    // 上一個對話裡的提示不帶過來
    draw({ bottom: true });
    $("q").focus();
  });
  $("side-toggle").addEventListener("click", () => root.classList.toggle("side-open"));
  // 窄屏上對話列表是蓋在上面的一塊，會蓋住開它的那個按鈕：點列表外面、按 Esc 都收起來（原來只能選一個對話才關得掉）
  root.addEventListener("click", (ev) => {
    if (root.classList.contains("side-open") && !ev.target.closest("#side, #side-toggle")) root.classList.remove("side-open");
  });
  // 按鍵掛在整個文檔上（焦點不一定在問答這一塊裡）；這一頁換走以後下一次按鍵時自己摘掉
  const onKey = (ev) => {
    if (!root.isConnected) { document.removeEventListener("keydown", onKey); return; }
    if (ev.key === "Escape") root.classList.remove("side-open");
  };
  document.addEventListener("keydown", onKey);
  $("list").addEventListener("click", (ev) => {
    const row = ev.target.closest(".conv");
    if (!row) return;
    if (ev.target.closest(".del")) {
      if (live?.id === row.dataset.id) return;               // 正在等回答的對話不能刪：回答回來會接在被刪掉的對話後面
      if (!confirm("刪除這個對話？")) return;
      write(read().filter((c) => c.id !== row.dataset.id));
      if (currentId() === row.dataset.id) sessionStorage.removeItem(CURRENT);
    } else { sessionStorage.setItem(CURRENT, row.dataset.id); root.classList.remove("side-open"); $("msg").innerHTML = ""; }
    draw();
  });
  $("log").addEventListener("click", async (ev) => {
    const button = ev.target.closest("[data-copy]");
    if (!button) return;
    const index = [...$("log").querySelectorAll(".msg-a:not(.live)")].indexOf(button.closest(".msg-a"));
    const answers = (find(currentId())?.turns ?? []).filter((t) => t.role === "assistant");
    try { await copyText(String(answers[index]?.content ?? "")); button.textContent = "已複製"; }
    catch { button.textContent = "複製不了"; }
    setTimeout(() => { button.textContent = "複製"; }, 1500);
  });
  main.querySelectorAll("#chips button").forEach((b) => b.addEventListener("click", () => { $("q").value = b.textContent; grow(); $("q").focus(); }));
}

// 發一個問題，邊收進度邊更新 live，最後回傳完整的結果。出錯拋 Error（訊息可以直接給使用者看）
async function stream(payload, signal) {
  const response = await fetch("/api/chat/stream", { method: "POST", headers: { "Content-Type": "application/json" },
                                                     body: JSON.stringify(payload), signal });
  if (response.status === 401) window.dispatchEvent(new Event("crudelab:login-required"));
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({})))?.detail;
    throw new Error(typeof detail === "string" ? detail : detail != null ? JSON.stringify(detail) : `服務器出錯（HTTP ${response.status}）`);
  }
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = "", result = null;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    for (let cut = buffer.indexOf("\n\n"); cut >= 0; cut = buffer.indexOf("\n\n")) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      for (const line of block.split("\n")) {
        if (!line.startsWith("data: ")) continue;             // 冒號開頭的是保持連接用的註釋
        const event = JSON.parse(line.slice(6));
        if (event.type === "error") throw new Error(event.message);
        if (event.type === "done") result = event.result;
        else if (live) {
          if (event.type === "round") { live.round = event.n; live.text = ""; }     // 新的一輪：上一輪沒定稿的文字不要了
          else if (event.type === "text") live.text += event.text;
          else if (event.type === "step") live.steps.push(event.step);
          refresh?.("live");
        }
      }
    }
  }
  if (!result) throw new Error("連接中斷了，沒有收到完整的回答。請再試一次");
  return result;
}
