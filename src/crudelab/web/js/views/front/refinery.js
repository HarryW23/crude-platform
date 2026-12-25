import { api } from "../../api.js";
import { waterfall } from "../../charts.js";
import { timeChart } from "../../timechart.js";
import { loadBoard, mountBoard } from "../../indicator-board.js";
import { adminLink } from "../../site.js";
import { errorBox, esc, num, signed, statusTag } from "../../ui.js";

const SIMPLE = /^[A-Z][A-Z0-9_]*$/;     // 價格直接就是一條序列或一個指標時，才能在試算裡直接加減
const KIND = { benchmark: "國際基準", fuel: "國內燃料型", integrated: "國內一體化" };

export async function render(main) {
  const [models, board] = await Promise.all([api("/refineries"), loadBoard("refinery", "refinery")]);
  main.innerHTML = `<h2>煉廠盈利</h2>
    <p class="sub">整廠毛利模型（收率 × 產品價 − 原料成本 − 稅費 − 加工費）和單品裂解價差。模型的收率、成本都是參數，可以在下面直接試算，不會保存。</p>
    <div class="tiles" id="models" data-section="models" data-title="毛利模型">${models.map((m) => `<button class="tile" data-model="${m.code}" data-anchor="model_${m.code.toLowerCase()}" data-anchor-click>
      <div class="k">${KIND[m.kind]}</div><div><b>${esc(m.name_zh)}</b></div>
      <div class="v">${m.margin.status === "ok" ? num(m.margin.last_value) : "—"}</div>
      <div class="d">${esc(m.unit)}${m.margin.chg_1d == null ? "" : "　日變化 " + signed(m.margin.chg_1d)}</div>
      <div style="margin-top:6px">${statusTag(m.margin)}</div></button>`).join("")}</div>
    <div id="model"></div>
    <h2 style="margin-top:24px">裂解與價差</h2><p class="sub">單品對原油的價差，以及中國口徑的原油到廠成本和化工價差。</p>
    <div id="board"></div>`;
  mountBoard(main.querySelector("#board"), board.list.filter((i) => !i.model), board);

  const box = main.querySelector("#model");
  const select = async (code) => {
    sessionStorage.setItem("refinery-model", code);
    main.querySelectorAll("#models .tile").forEach((t) => t.classList.toggle("on", t.dataset.model === code));
    box.innerHTML = '<p class="muted">載入中…</p>';
    try { await renderModel(box, code); } catch (e) { box.innerHTML = errorBox(e); }
  };
  main.querySelectorAll("#models .tile").forEach((t) => t.addEventListener("click", () => select(t.dataset.model)));
  const saved = sessionStorage.getItem("refinery-model");
  if (models.length) await select(models.some((m) => m.code === saved) ? saved : models[0].code);
}

async function renderModel(box, code) {
  const m = await api(`/refineries/${code}`);
  const b = m.breakdown;
  box.innerHTML = `<div class="panel"><h2>${esc(m.name_zh)} <span class="tag">${KIND[m.kind]}</span></h2>
    <p class="sub">${esc(m.notes ?? "")}</p><div id="body"></div></div>`;
  const body = box.querySelector("#body");
  const s = m.margin;
  if (s.unverified_parameters.length) {
    body.insertAdjacentHTML("beforeend", `<div class="msg warn">這個模型有 ${s.unverified_parameters.length} 項假設是暫定值，尚待核對（收率、加工費、稅率等）。結果僅供參考，請到${adminLink("params", "參數")}核對。</div>`);
  }
  const ref = m.reference;
  if (ref) {
    const r = ref.summary;
    body.insertAdjacentHTML("beforeend", `<div class="msg"><b>行業口徑：${esc(ref.name_zh)} ${r.status === "ok" ? `${num(r.last_value)} ${esc(m.unit)}（${r.last_date}）` : "還沒有數據"}</b>。${esc(ref.note ?? "")}</div>`);
  }
  if (!b) {
    const why = s.status === "missing_parameter" ? `缺參數：${s.missing_parameters.join("、")}`
      : s.status === "missing_data" ? `缺數據：${s.missing_series.join("、")}` : "各輸入序列的日期沒有重疊";
    body.insertAdjacentHTML("beforeend", `<div class="msg">目前算不出毛利。${esc(why)}。</div>`);
    return;
  }
  const variants = m.variants ?? [];
  const last = (x) => x.status === "ok" ? num(x.last_value) : "—";
  if (m.cracks?.length) body.insertAdjacentHTML("beforeend", '<div id="cracks"></div>');
  body.insertAdjacentHTML("beforeend", `<div class="cols"><div data-anchor="margin_history"><h3>毛利走勢</h3>
      ${variants.length || ref ? `<div class="row" style="margin-bottom:6px"><div class="tabs" id="basis">
        <button class="on" data-basis="spot">當天口徑 ${num(s.last_value)}</button>
        ${variants.map((v) => `<button data-basis="${v.code}">${esc(v.name_zh)} ${last(v.summary)}</button>`).join("")}
        ${ref ? `<button data-basis="reference">${esc(ref.name_zh)} ${last(ref.summary)}</button>` : ""}</div>
        <span class="muted" id="basis-note"></span></div>` : ""}
      <div id="hist"></div></div>
    <div data-anchor="margin_breakdown"><h3>毛利拆解 <span class="muted" style="font-weight:400">${b.date}　當天口徑</span></h3><div id="fall"></div></div></div>
    <div id="tables" data-anchor="margin_whatif"></div><div id="attr" data-anchor="margin_attribution"></div>`);
  const hist = body.querySelector("#hist");
  const memory = {};                   // 切換口徑時沿用上次看的那一段
  const draw = (points) => hist.replaceChildren(timeChart(points, { unit: m.unit, height: 290, memory }));
  draw(m.history);
  const notes = Object.fromEntries(variants.map((v) => [v.code, `${v.name_zh}：${v.note ?? ""}`]));
  const note = body.querySelector("#basis-note");
  if (note) note.textContent = variants.map((v) => notes[v.code]).join("　");
  body.querySelectorAll("#basis button").forEach((btn) => btn.addEventListener("click", () => {
    body.querySelectorAll("#basis button").forEach((x) => x.classList.toggle("on", x === btn));
    const basis = btn.dataset.basis;
    draw(basis === "reference" ? m.history_reference : m.history_variants?.[basis] ?? m.history);
  }));
  if (m.cracks?.length) renderCracks(body.querySelector("#cracks"), m, "SPOT");
  body.querySelector("#fall").append(waterfall(b.components, { unit: m.unit }));
  renderTables(body.querySelector("#tables"), m, b, null);
  renderAttribution(body.querySelector("#attr"), m, 30);
}

// 單品裂差表：成品油 / 汽油 / 柴油，最新一天和一周前比（隆眾周報「成品油裂解價差」那張表的排法）。可以換原料口徑
function renderCracks(root, m, basis) {
  const group = m.cracks.find((g) => g.code === basis) ?? m.cracks[0];
  const cell = (v, digits = 0) => v == null ? "—" : num(v, digits);
  const tone = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
  const first = group.rows.find((r) => r.date);
  root.innerHTML = `<h3>成品油裂解價差 <span class="muted" style="font-weight:400">${esc(m.unit)}</span></h3>
    <div class="row" style="margin-bottom:6px"><div class="tabs">${m.cracks.map((g) =>
      `<button class="${g.code === group.code ? "on" : ""}" data-crack="${g.code}">${esc(g.name_zh)}</button>`).join("")}</div>
      <span class="muted">裂差 = 產品價 − 消費稅 − 每噸原料成本（含稅口徑，沒有再扣增值稅和加工費）。成品油 = 汽、柴油按收率加權</span></div>
    <div class="scroll"><table><tr><th>裂解價差</th><th class="n">${first?.prev_date ?? "一周前"}</th><th class="n">${first?.date ?? "最新"}</th><th class="n">漲跌值</th><th class="n">漲跌幅</th></tr>
      ${group.rows.map((r) => `<tr><td>${esc(r.name_zh)}</td><td class="n">${cell(r.prev)}</td><td class="n">${cell(r.value)}</td>
        <td class="n ${tone(r.change)}">${r.change == null ? "—" : signed(r.change, 0)}</td>
        <td class="n ${tone(r.change)}">${r.pct == null ? "—" : signed(r.pct, 2) + "%"}</td></tr>`).join("")}</table></div>
    ${first ? "" : '<p class="muted">這個口徑還算不出裂差（歷史不夠，或缺汽柴油、原油的價格）。</p>'}`;
  root.querySelectorAll("[data-crack]").forEach((btn) => btn.addEventListener("click", () => renderCracks(root, m, btn.dataset.crack)));
}

// 毛利變動歸因：和幾天之前比，各項各貢獻多少（相加等於毛利的變化）
const WINDOWS = [[7, "一周"], [30, "一個月"], [90, "三個月"], [365, "一年"]];
const CATEGORY = { revenue: "產品", feed: "原料", tax: "稅", cost: "成本" };

async function renderAttribution(root, m, days) {
  const head = `<h3 style="margin-top:16px">毛利變動歸因</h3><div class="row" style="margin-bottom:6px">
    <div class="tabs">${WINDOWS.map(([d, label]) => `<button class="${d === days ? "on" : ""}" data-days="${d}">${label}</button>`).join("")}</div>
    <span class="muted">和這麼久之前比，毛利變了多少、各項各貢獻多少。正 = 把毛利推高（產品漲價、成本或稅下降）</span></div>`;
  let content;
  try {
    const a = await api(`/refineries/${m.code}/attribution?days=${days}`);
    const rows = a.rows.filter((r) => r.effect !== 0).sort((x, y) => Math.abs(y.effect ?? 0) - Math.abs(x.effect ?? 0));
    content = `<div class="scroll"><table><tr><th>項目</th><th>類別</th><th class="n">${a.start}</th><th class="n">${a.end}</th><th class="n">對毛利的貢獻</th><th class="n">其中價格變動</th></tr>
      ${rows.map((r) => `<tr><td>${esc(r.label)}</td><td class="muted">${CATEGORY[r.category]}</td>
        <td class="n">${num(r.price_from ?? r.from)}</td><td class="n">${num(r.price_to ?? r.to)}</td>
        <td class="n ${r.effect > 0 ? "up" : r.effect < 0 ? "down" : ""}">${r.effect == null ? "—" : signed(r.effect)}</td>
        <td class="n">${r.price_effect == null ? "" : signed(r.price_effect)}</td></tr>`).join("")}
      <tr class="total"><td>毛利</td><td></td><td class="n">${num(a.from)}</td><td class="n">${num(a.to)}</td>
        <td class="n">${a.change == null ? "—" : signed(a.change)}</td><td></td></tr></table></div>
      <p class="muted">產品和原料兩列是價格（${esc(m.unit)}），稅和成本是金額；沒有變化的項目不列。貢獻 = 收率 × 價格變化，原料、稅、成本取負號。</p>`;
  } catch (e) { content = `<div class="msg">${esc(e.message ?? String(e))}</div>`; }
  root.innerHTML = head + content;
  root.querySelectorAll("[data-days]").forEach((btn) => btn.addEventListener("click", () => renderAttribution(root, m, Number(btn.dataset.days))));
}

// 明細表 + 試算。scenario 為 null 時只顯示基準。state 記住上一次試算填的價格變動。
function renderTables(root, m, base, scenario, state = { shifts: {} }) {
  const cmp = scenario !== null;
  // 按油種算的原料：口徑（下拉）、手填貼水、手填價格都可以試算；右邊是數據商的評估值作參考
  const gradeCell = (p, q) => {
    const g = p.grade, h = q?.grade ?? g;
    const field = (key, baseValue, value, label) => `<input class="num" style="width:5.5em" data-param="${key}" data-base="${baseValue ?? ""}" data-optional="1" value="${value ?? ""}" placeholder="${label}" inputmode="decimal" aria-label="${esc(p.name_zh)}${label}">`;
    return `<div class="row" style="gap:4px;flex-wrap:wrap;margin-top:4px">
      <select data-param="${g.mode_param}" data-base="${g.mode}" aria-label="${esc(p.name_zh)}口徑">${g.modes.map((o) =>
        `<option value="${o.value}" ${o.value === h.mode ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select>
      ${field(g.diff_param, g.diff, h.diff, "貼水")}${field(g.price_param, g.manual_price, h.manual_price, "價格")}
      <span class="muted">${esc(g.unit)}${g.assessed_price == null ? "" : `　評估 ${num(g.assessed_price)}`}${g.assessed_diff == null ? "" : `（升貼水 ${signed(g.assessed_diff)}）`}</span></div>`;
  };
  const lineRows = (baseLines, scenLines, weightLabel) => baseLines.map((p, i) => {
    const q = scenLines?.[i];
    return `<tr><td>${esc(p.name_zh)}${p.grade ? gradeCell(p, q) : `<div class="mono muted">${esc(p.price_formula)}</div>`}</td>
      <td class="n"><input class="num" data-param="${p.weight_param}" data-base="${p.weight ?? ""}" value="${q?.weight ?? p.weight ?? ""}" inputmode="decimal" aria-label="${esc(p.name_zh)}${weightLabel}"></td>
      <td class="n">${num(p.price)}${p.date && p.date !== base.date ? `<div class="muted" title="當天沒有報價，毛利沿用了這一天的價格">${p.date.slice(5)} 的</div>` : ""}</td>
      <td class="n">${SIMPLE.test(p.price_formula)
        ? `<input class="num" data-price="${p.price_formula}" value="${state.shifts[p.price_formula] ?? ""}" placeholder="0" inputmode="decimal" aria-label="${esc(p.name_zh)}價格變動">`
        : '<span class="muted" title="這個價格由公式折算而來，請改底層序列或參數">—</span>'}</td>
      <td class="n">${p.consumption_tax == null ? "" : num(p.consumption_tax)}</td>
      <td class="n">${num(p.value)}</td>${cmp ? `<td class="n">${num(q.value)}</td>` : ""}</tr>`;
  }).join("");
  const hasGrades = base.feeds.some((f) => f.grade);
  const shareSum = (scenario ?? base).feeds.reduce((a, f) => a + (f.weight ?? 0), 0);
  // 另算的口徑（按採購時點、Brent M+2…）在同一天的毛利：試算時一起比
  const variantRows = (base.variants ?? []).map((v, i) => {
    const w = scenario?.variants?.[i]?.margin, diff = v.margin != null && w != null ? w - v.margin : null;
    return `<tr><td class="muted">毛利（${esc(v.name_zh)}）</td><td class="n">${num(v.margin)}</td>${cmp ? `<td class="n">${num(w)}</td>
      <td class="n ${diff > 0 ? "up" : diff < 0 ? "down" : ""}">${diff == null ? "—" : signed(diff)}</td>` : ""}</tr>`;
  }).join("");
  const yieldSum = (scenario ?? base).products.reduce((a, p) => a + (p.weight ?? 0), 0);     // 試算改了收率，合計跟着變

  const problems = (scenario ?? base).problems ?? [];
  root.innerHTML = `${problems.map((p) => `<div class="msg bad">${esc(p)}${cmp ? "（試算）" : ""}</div>`).join("")}<div class="cols" style="margin-top:8px">
    <div><h3>加減項</h3><div class="scroll"><table><tr><th>項目</th><th class="n">基準</th>${cmp ? '<th class="n">試算</th><th class="n">差異</th>' : ""}</tr>
      ${base.components.map((c, i) => {
        const v = c.value, w = scenario?.components[i].value;
        const diff = v != null && w != null ? w - v : null;      // 有一邊算不出來就不給差異：null 當 0 減會畫出假的數
        const prefix = c.category === "subtotal" || c.category === "total" ? "" : c.sign > 0 ? "＋ " : "－ ";
        return `<tr class="${c.category === "total" ? "total" : ""}"><td>${prefix}${esc(c.label)}
          ${c.ref_kind === "parameter" ? `<input class="num" style="margin-left:8px" data-param="${c.ref}" data-base="${v ?? ""}" value="${w ?? v ?? ""}" inputmode="decimal" aria-label="${esc(c.label)}">` : ""}</td>
          <td class="n">${num(v)}</td>${cmp ? `<td class="n">${num(w)}</td><td class="n ${diff > 0 ? "up" : diff < 0 ? "down" : ""}">${diff == null ? "—" : signed(diff)}</td>` : ""}</tr>`;
      }).join("")}${variantRows}</table></div></div>
    <div><h3>產品</h3><div class="scroll"><table><tr><th>產品</th><th class="n">收率</th><th class="n">價格</th><th class="n">價格變動</th><th class="n">消費稅</th><th class="n">收入</th>${cmp ? '<th class="n">試算</th>' : ""}</tr>
      ${lineRows(base.products, scenario?.products, "收率")}
      <tr class="total"><td>合計</td><td class="n">${num(yieldSum, 3)}</td><td colspan="${cmp ? 5 : 4}" class="muted" style="font-weight:400">其餘 ${num((1 - yieldSum) * 100, 1)}% 為未列產品、自用和損失</td></tr></table></div>
      <h3>原料${hasGrades ? "和進料配比" : ""}</h3>
      ${hasGrades ? `<p class="muted">每個油種可以選口徑：手填貼水（加在這個口徑的 Brent 上）、手填到岸價，或跟數據商的評估。配比填小數（0.3 = 三成），加起來要等於 1。
        這裡改了按「試算」只是看結果；要正式採用，到${adminLink("feedmix", "進料配比")}保存。</p>` : ""}
      <div class="scroll"><table><tr><th>原料</th><th class="n">配比</th><th class="n">價格</th><th class="n">價格變動</th><th></th><th class="n">成本</th>${cmp ? '<th class="n">試算</th>' : ""}</tr>
      ${lineRows(base.feeds, scenario?.feeds, "配比")}
      ${hasGrades ? `<tr class="total"><td>合計</td><td class="n">${num(shareSum, 3)}</td><td colspan="${cmp ? 5 : 4}"></td></tr>` : ""}</table></div></div></div>
    <div class="row" style="margin-top:12px"><button class="btn primary" id="run">試算</button>
      ${cmp ? '<button class="btn" id="reset">清除試算</button>' : ""}
      <span class="muted">改收率、配比、成本，或在「價格變動」填加減多少（單位 ${esc(m.unit)}），然後按試算。只是臨時計算，不會保存；要永久修改請到${adminLink("params", "參數")}。</span></div>
    <div id="smsg"></div>`;

  root.querySelector("#reset")?.addEventListener("click", () => renderTables(root, m, base, null));
  root.querySelector("#run").addEventListener("click", async () => {
    const msg = root.querySelector("#smsg");
    const parameters = {}, shifts = {};
    let bad = false;
    root.querySelectorAll("input[data-param], select[data-param]").forEach((input) => {
      const v = Number(input.value), blank = input.value.trim() === "";
      if (blank && input.dataset.optional) return;                 // 手填貼水、價格可以留空（沒用到就不用填）
      if (blank || !Number.isFinite(v)) bad = true;
      else if (input.dataset.base === "" || v !== Number(input.dataset.base)) parameters[input.dataset.param] = v;
    });
    root.querySelectorAll("input[data-price]").forEach((input) => {
      if (input.value.trim() === "") return;
      const v = Number(input.value), name = input.dataset.price;
      if (!Number.isFinite(v)) bad = true;
      else if (v !== 0) shifts[name] = v;
    });
    if (bad) { msg.innerHTML = '<div class="msg bad">請填有效的數字。</div>'; return; }
    try {
      const result = await api(`/refineries/${m.code}/scenario`, { json: { on: base.date, parameters, shifts } });
      renderTables(root, m, base, result.scenario, { shifts });
    } catch (e) { msg.innerHTML = errorBox(e); }
  });
}
