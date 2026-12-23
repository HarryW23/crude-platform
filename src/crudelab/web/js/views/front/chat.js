import { api } from "../../api.js";
import { errorBox, esc } from "../../ui.js";

// 對話只保存在這個瀏覽器分頁裡；關掉分頁就沒有了。伺服器只在操作日誌裡記下問了什麼、用了哪些工具。
const KEY = "chat-turns";
const EFFORT_KEY = "chat-effort";     // 逐題選的思考強度，記在這個瀏覽器裡（空：用後台設的那一檔）
const load = () => { try { return JSON.parse(sessionStorage.getItem(KEY)) ?? []; } catch { return []; } };
const save = (turns) => sessionStorage.setItem(KEY, JSON.stringify(turns.slice(-40)));

// 等回答的時候可能切到別的頁面再回來（每次回來都是重新畫的一頁），所以這三樣放在頁面之外：
let busy = false;        // 有一題正在等回答
let failed = null;       // 上一題失敗了、還沒讓使用者看到：{ question, message }
let refresh = null;      // 最近畫出來的那一頁的重畫函數；回答到了就叫它（頁面已經不在就什麼都不做）

const EXAMPLES = ["現在 Brent 和 WTI 的價差是多少，處在一年裡的什麼位置？", "美國原油庫存比五年均值高還是低？",
                  "山東燃料型煉廠的毛利是怎麼構成的？", "各模組的方向信號現在是什麼？",
                  "如果 OPEC 從下個月起每天少供應 1 百萬桶，持續三個月，平衡和價格會怎樣？"];

// 回答引用的網頁（開了聯網搜索才有）。只認 http(s) 的鏈接
function sourcesHtml(sources) {
  const links = (sources ?? []).filter((s) => /^https?:\/\//.test(s.url));
  return links.length ? `<div class="sources">來源：${links.map((s) =>
    `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title || s.url)}</a>`).join("")}</div>` : "";
}

function turnHtml(t) {
  if (t.role === "user") return `<div class="bubble q">${esc(t.content)}</div>`;
  const steps = t.steps ?? [];
  return `<div class="bubble">${t.guard_passed === false
      ? `<div class="msg bad" style="white-space:normal">數字核對未通過：回答裡的這些數字在查到的數據中找不到，請勿採信：${t.unknown_numbers.map(esc).join("、")}</div>` : ""}${t.out_of_steps
      ? '<div class="msg warn" style="white-space:normal">查詢次數用完了，下面只根據已經查到的內容回答，可能不完整。</div>' : ""}${esc(t.content)}${sourcesHtml(t.sources)}
    <details><summary>${steps.length ? `依據：查了 ${steps.length} 次數據（${steps.map((s) => esc(s.tool)).join(" → ")}）` : "依據：這個回答沒有查任何數據"}
      ${t.model ? ` · ${esc(t.provider)} / ${esc(t.model)}` : ""}${t.effort ? ` · 思考強度 ${esc(t.effort)}` : ""}${t.web ? " · 聯網" : ""}${t.protocol ? ` · ${t.protocol === "native" ? "原生工具調用" : "通用協議"}` : ""}</summary>
      ${steps.map((s, i) => `<div class="mono" style="margin-top:8px">${i + 1}. ${esc(s.tool)}(${esc(JSON.stringify(s.args))})</div>
        <pre>${esc(JSON.stringify(s.result, null, 1))}</pre>`).join("")}</details></div>`;
}

export async function render(main) {
  const llm = await api("/llm");
  main.innerHTML = `<div class="chat"><h2>問答</h2>
    <p class="sub">用自然語言提問。回答時，大模型只能調用系統的查詢工具取數，「如果…會怎樣」也是交給系統去算；回答裡的每個數字都會和查到的數據核對，展開「依據」可以看到每一步查了什麼。問答只能查詢和試算，不會修改任何數據。</p>
    ${llm.configured ? `<p class="ink2"><span class="tag ok">${esc(llm.provider)} / ${esc(llm.model)}</span>${llm.web ? ' <span class="tag">聯網搜索開</span>' : ""}</p>`
      : `<div class="msg warn">大模型未配置，問答暫時不能用。${esc(llm.message)}。配置方法見 README 的「大模型」一節。</div>`}
    <div id="log"></div>
    <p class="muted" data-readonly-only>只讀帳號不能使用問答（需要研究員權限）。</p>
    <div class="chips" id="chips" data-write>${EXAMPLES.map((q) => `<button>${esc(q)}</button>`).join("")}</div>
    <div class="row" data-write><textarea id="q" rows="2" placeholder="輸入問題，Enter 送出，Shift+Enter 換行" style="flex:1" ${llm.configured ? "" : "disabled"}></textarea>
      ${llm.configured && llm.supports_effort ? `<select id="effort" title="思考強度" aria-label="思考強度">
        ${llm.effort ? "" : '<option value="">思考：預設</option>'}
        ${llm.efforts.map((e) => `<option value="${e.code === llm.effort ? "" : e.code}" ${e.code === llm.effort ? "selected" : ""}>思考：${esc(e.name)}</option>`).join("")}</select>` : ""}
      <button class="btn primary" id="send" ${llm.configured ? "" : "disabled"}>送出</button>
      <button class="btn" id="clear">清空對話</button></div><div id="msg"></div></div>`;
  const $ = (id) => main.querySelector("#" + id);
  if ($("effort")) {
    const saved = localStorage.getItem(EFFORT_KEY) ?? "";
    if ([...$("effort").options].some((o) => o.value === saved)) $("effort").value = saved;
    $("effort").addEventListener("change", () => localStorage.setItem(EFFORT_KEY, $("effort").value));
  }
  const draw = () => {
    if (!main.isConnected) return;                  // 已經切到別的頁面：不動畫面，內容都在 sessionStorage 裡，回來會重畫
    const turns = load();
    $("log").innerHTML = turns.map(turnHtml).join("");
    $("chips").hidden = turns.length > 0;
    $("send").disabled = busy || !llm.configured;
    $("clear").disabled = busy;                     // 等回答時不能清空：回答回來會接在被清掉的對話後面
    if (busy) $("msg").innerHTML = `<div class="msg" data-busy>查詢中… 需要查幾次數據，${llm.supports_effort ? "思考強度高時可能要幾分鐘。" : "可能要十幾秒。"}</div>`;
    else if (failed) {
      if (!$("q").value) $("q").value = failed.question;
      $("msg").innerHTML = errorBox(new Error(failed.message));
      failed = null;
    } else if ($("msg").querySelector("[data-busy]")) $("msg").innerHTML = "";
    $("log").lastElementChild?.scrollIntoView({ block: "nearest" });
  };
  refresh = draw;
  draw();

  const ask = async () => {
    const question = $("q").value.trim();
    if (!question || busy || !llm.configured) return;
    // 沒等到回答的問題（等回答時刷新了頁面）不帶上：一問一答要交替，連着兩個問題接口會報錯
    const before = load().filter((t, i, all) => t.role !== "user" || all[i + 1]?.role === "assistant");
    // 先存再動畫面：問題和回答都以 sessionStorage 為準，中途切走也不會丟
    save([...before, { role: "user", content: question }]);
    busy = true;
    failed = null;
    $("q").value = "";
    draw();
    try {
      const r = await api("/chat", { json: { question, effort: $("effort")?.value || null,
        history: before.map((t) => ({ role: t.role, content: String(t.content ?? "").slice(0, 8000) })) } });   // 接口每輪最多收 8000 字
      save([...load(), { role: "assistant", content: r.answer, steps: r.steps, guard_passed: r.guard_passed,
                         unknown_numbers: r.unknown_numbers, provider: r.provider, model: r.model, protocol: r.protocol,
                         effort: r.effort ?? null, web: r.web === true, sources: r.sources ?? [],
                         out_of_steps: r.out_of_steps === true }]);
    } catch (e) {
      const turns = load();
      if (turns.at(-1)?.role === "user" && turns.at(-1).content === question) turns.pop();     // 沒答成：問題退回輸入框
      save(turns);
      failed = { question, message: String(e.message ?? e) };
    }
    busy = false;
    refresh?.();
  };
  $("send").addEventListener("click", ask);
  $("q").addEventListener("keydown", (ev) => {
    if (ev.isComposing || ev.keyCode === 229) return;       // 輸入法選字時的 Enter 是確認候選字，不是送出
    if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); ask(); }
  });
  $("clear").addEventListener("click", () => { if (busy) return; save([]); draw(); });
  main.querySelectorAll("#chips button").forEach((b) => b.addEventListener("click", () => { $("q").value = b.textContent; $("q").focus(); }));
}
