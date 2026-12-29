import { api } from "../../api.js";
import { waterfall } from "../../charts.js";
import { timeChart } from "../../timechart.js";
import { loadBoard, mountBoard } from "../../indicator-board.js";
import { adminLink } from "../../site.js";
import { errorBox, esc, help, LONG_NOTE, num, paragraphs, signed, statusTag } from "../../ui.js";

const SIMPLE = /^[A-Z][A-Z0-9_]*$/;     // 價格直接就是一條序列或一個指標時，才能在試算裡直接加減
const KIND = { benchmark: "國際基準", fuel: "國內燃料型", integrated: "國內一體化" };

export async function render(main) {
  const [models, board] = await Promise.all([api("/refineries"), loadBoard("refinery", "refinery")]);
  main.innerHTML = `<h2>煉廠盈利</h2>
    <p class="sub">整廠毛利模型（收率 × 產品價 − 原料成本 − 稅費 − 加工費）和單品裂解價差。模型的收率、成本都是參數，可以在下面直接試算，不會保存。</p>
    <div class="tiles" id="models" data-section="models">${models.map((m) => `<button class="tile" data-model="${m.code}" data-anchor="model_${m.code.toLowerCase()}" data-anchor-click>
      <div class="k">${KIND[m.kind]}</div><div><b>${esc(m.name_zh)}</b></div>
      <div class="v">${m.margin.status === "ok" ? num(m.margin.last_value) : "—"}</div>
      <div class="d">${esc(m.unit)}${m.margin.chg_1d == null ? "" : "　日變化 " + signed(m.margin.chg_1d)}</div>
      <div style="margin-top:6px">${statusTag(m.margin)}</div></button>`).join("")}</div>
    <div id="model"></div>
    <h2 style="margin-top:24px">裂解與價差</h2><p class="sub">單品對原油的價差，以及中國口徑的原油到廠成本和化工價差。</p>
    <div id="board"></div>`;
  mountBoard(main.querySelector("#board"), board.list.filter((i) => !i.model), board);

  const model = main.querySelector("#model");
  const select = async (code) => {
    sessionStorage.setItem("refinery-model", code);
    main.querySelectorAll("#models .tile").forEach((t) => t.classList.toggle("on", t.dataset.model === code));
    // 每選一次，畫在自己新的一層裡：切得快時，慢的那個模型後回來，寫的是已經換掉的那一層，蓋不到現在這個
    const box = document.createElement("div");
    box.innerHTML = '<p class="muted">載入中…</p>';
    model.replaceChildren(box);
    try { await renderModel(box, code); } catch (e) { box.innerHTML = errorBox(e); }
  };
  main.querySelectorAll("#models .tile").forEach((t) => t.addEventListener("click", () => select(t.dataset.model)));
  const saved = sessionStorage.getItem("refinery-model");
  if (models.length) await select(models.some((m) => m.code === saved) ? saved : models[0].code);
}

async function renderModel(box, code) {
  const m = await api(`/refineries/${code}`);
  if (!box.isConnected) return;                  // 等的時候已經換了別的模型（或者離開了這一頁）：不畫了
  const b = m.breakdown;
  // 模型的說明：成段的大塊（山東那一段近千字）收進名字後面的問號，一兩行的照舊寫在下面
  const about = m.notes ?? "", long = about.length >= LONG_NOTE;
  box.innerHTML = `<div class="panel"><h2>${esc(m.name_zh)} <span class="tag">${KIND[m.kind]}</span>${long ? help(paragraphs(about)) : ""}</h2>
    ${long ? "" : `<p class="sub">${esc(about)}</p>`}<div id="body"></div></div>`;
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
  root.dataset.want = days;                      // 連着點了幾個窗口：只畫最後點的那個，先點的後回來也不蓋它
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
  if (root.dataset.want !== String(days)) return;
  root.innerHTML = head + content;
  root.querySelectorAll("[data-days]").forEach((btn) => btn.addEventListener("click", () => renderAttribution(root, m, Number(btn.dataset.days))));
}

// 明細和試算。平時只有數（class="read"）；按「試算」才露出填數的格子（class="edit"：收率、配比、價格變動、成本、
// 各油種的口徑），填完按「計算」出結果；再按一次收起格子，結果留着。scenario 為 null 時只顯示基準。
// state：open = 填數的格子是不是露着；shifts = 上一次試算填的價格變動。
function renderTables(root, m, base, scenario, state = { open: false, shifts: {} }) {
  const cmp = scenario !== null;
  const tone = (d) => d > 0 ? "up" : d < 0 ? "down" : "";
  // 試算改過的：「原來 → 現在」
  const arrow = (from, to) => from === to ? from : `${from} → <b>${to}</b>`;
  // 一個能改的數：平時是字，展開後是格子
  const field = (param, baseValue, value, label) => `<span class="read">${arrow(String(baseValue ?? "—"), String(value ?? baseValue ?? "—"))}</span>
    <input class="num edit" data-param="${param}" data-base="${baseValue ?? ""}" value="${value ?? baseValue ?? ""}" inputmode="decimal" aria-label="${esc(label)}">`;
  const shift = (p) => SIMPLE.test(p.price_formula)
    ? `<input class="num" data-price="${p.price_formula}" value="${state.shifts[p.price_formula] ?? ""}" placeholder="0" inputmode="decimal" aria-label="${esc(p.name_zh)}價格變動">`
    : '<span class="muted" title="這個價格由公式折算而來，請改底層序列或參數">—</span>';
  // 價格：試算改過的（填了價格變動、換了口徑）上面是新的，下面一行小字是原來的（寫成一行太寬，表會橫着溢出去）。
  // 比的是顯示出來的數：沒有按油種算的原料、產品，後端用「金額 ÷ 配比」反推價格，只改配比時沒動的價格也會差出浮點尾數。
  // 試算裡算不出價格的（選了手填價格卻沒填）也算改了：寫「—」，不留着基準那個已經用不上的價
  const price = (p, q) => {
    const changed = cmp && q && num(q.price) !== num(p.price);
    return `${changed ? `<b>${num(q.price)}</b>${p.price == null ? "" : `<div class="was">原 ${num(p.price)}</div>`}` : num(p.price)}${
      p.date && p.date !== base.date ? `<div class="muted" title="當天沒有報價，毛利沿用了這一天的價格">${p.date.slice(5)} 的</div>` : ""}`;
  };
  const source = (p) => `<div class="mono muted src" title="${esc(p.price_formula)}">${esc(p.price_formula)}</div>`;
  const taxed = base.products.some((p) => p.consumption_tax != null);
  const hasGrades = base.feeds.some((f) => f.grade);
  const assessed = base.feeds.some((f) => f.grade && (f.grade.assessed_price != null || f.grade.assessed_diff != null));
  const gradeUnit = base.feeds.find((f) => f.grade)?.grade.unit ?? "";
  // 口徑平時寫成一句話：手填的帶上填的數
  const modeText = (g, h) => {
    const label = esc(g.modes.find((o) => o.value === h.mode)?.label ?? "—");
    return h.mode === 1 && h.diff != null ? `${label} ${signed(h.diff)}` : h.mode === 2 && h.manual_price != null ? `${label} ${num(h.manual_price)}` : label;
  };
  const blank = (key, baseValue, value, label, kind) => `<input class="num ${kind}" data-param="${key}" data-base="${baseValue ?? ""}" data-optional="1" value="${value ?? ""}" placeholder="—" inputmode="decimal" aria-label="${esc(label)}">`;

  const productRows = base.products.map((p, i) => {
    const q = scenario?.products[i];
    return `<tr><td>${esc(p.name_zh)}${source(p)}</td>
      <td class="n">${field(p.weight_param, p.weight, q?.weight, `${p.name_zh}收率`)}</td>
      <td class="n">${price(p, q)}</td><td class="n edit">${shift(p)}</td>
      ${taxed ? `<td class="n">${p.consumption_tax == null ? "" : num(p.consumption_tax)}</td>` : ""}
      <td class="n">${num(p.value)}</td>${cmp ? `<td class="n">${num(q.value)}</td>` : ""}</tr>`;
  }).join("");
  // 原料：按油種算的那種（山東）多出口徑、手填貼水、手填到岸價和數據商的評估，一個油種一行
  const feedRows = base.feeds.map((p, i) => {
    const q = scenario?.feeds[i], g = p.grade, h = q?.grade ?? g;
    const grade = !hasGrades ? "" : !g ? `<td></td><td class="edit"></td><td class="edit"></td>${assessed ? "<td></td><td></td>" : ""}`
      : `<td><span class="read">${cmp ? arrow(modeText(g, g), modeText(g, h)) : modeText(g, g)}</span>
          <select class="edit" data-param="${g.mode_param}" data-base="${g.mode}" aria-label="${esc(p.name_zh)}口徑">${g.modes.map((o) =>
            `<option value="${o.value}" ${o.value === h.mode ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select></td>
        <td class="n edit">${blank(g.diff_param, g.diff, h.diff, `${p.name_zh}手填貼水`, "diff")}</td>
        <td class="n edit">${blank(g.price_param, g.manual_price, h.manual_price, `${p.name_zh}手填價格`, "manual")}</td>
        ${assessed ? `<td class="n">${g.assessed_price == null ? "—" : num(g.assessed_price)}</td>
          <td class="n">${g.assessed_diff == null ? "—" : signed(g.assessed_diff)}</td>` : ""}`;
    return `<tr${g ? ` data-mode="${h.mode}"` : ""}><td>${esc(p.name_zh)}${g ? "" : source(p)}</td>
      <td class="n">${field(p.weight_param, p.weight, q?.weight, `${p.name_zh}配比`)}</td>${grade}
      <td class="n">${price(p, q)}</td><td class="n edit">${shift(p)}</td>
      <td class="n">${num(p.value)}</td>${cmp ? `<td class="n">${num(q.value)}</td>` : ""}</tr>`;
  }).join("");
  const shareSum = (scenario ?? base).feeds.reduce((a, f) => a + (f.weight ?? 0), 0);
  const yieldSum = (scenario ?? base).products.reduce((a, p) => a + (p.weight ?? 0), 0);     // 試算改了收率，合計跟着變
  const editable = base.components.some((c) => c.ref_kind === "parameter");                  // 加減項裡有沒有能改的（加工費這類）
  const componentRows = base.components.map((c, i) => {
    const v = c.value, w = scenario?.components[i].value;
    const diff = v != null && w != null ? w - v : null;      // 有一邊算不出來就不給差異：null 當 0 減會畫出假的數
    const prefix = c.category === "subtotal" || c.category === "total" ? "" : c.sign > 0 ? "＋ " : "－ ";
    return `<tr class="${c.category === "total" ? "total" : ""}"><td>${prefix}${esc(c.label)}</td>
      ${editable ? `<td class="n edit">${c.ref_kind === "parameter" ? `<input class="num" data-param="${c.ref}" data-base="${v ?? ""}" value="${w ?? v ?? ""}" inputmode="decimal" aria-label="${esc(c.label)}">` : ""}</td>` : ""}
      <td class="n">${num(v)}</td>${cmp ? `<td class="n">${num(w)}</td><td class="n ${tone(diff)}">${diff == null ? "—" : signed(diff)}</td>` : ""}</tr>`;
  }).join("");
  // 另算的口徑（按採購時點、Brent M+2…）在同一天的毛利：試算時一起比
  const variantRows = (base.variants ?? []).map((v, i) => {
    const w = scenario?.variants?.[i]?.margin, diff = v.margin != null && w != null ? w - v.margin : null;
    return `<tr><td class="muted">毛利（${esc(v.name_zh)}）</td>${editable ? '<td class="edit"></td>' : ""}<td class="n">${num(v.margin)}</td>${cmp ? `<td class="n">${num(w)}</td>
      <td class="n ${tone(diff)}">${diff == null ? "—" : signed(diff)}</td>` : ""}</tr>`;
  }).join("");
  const total = base.components.findIndex((c) => c.category === "total");
  const before = base.components[total]?.value, after = scenario?.components[total]?.value;
  // 算完在最上面那一條寫結果。試算算不出毛利的（缺價格）也寫出來，不然按了「計算」那一條什麼都沒變
  const result = !cmp || before == null ? "" : after == null ? `<span class="whatif-result">毛利 ${num(before)} → <b>—</b></span>`
    : `<span class="whatif-result">毛利 ${num(before)} → <b>${num(after)}</b> <span class="${tone(after - before)}">${signed(after - before)}</span></span>`;

  const components = `<h4>加減項</h4><div class="scroll"><table><tr><th>項目</th>${editable ? '<th class="n edit">改為</th>' : ""}<th class="n">基準</th>${cmp ? '<th class="n">試算</th><th class="n">差異</th>' : ""}</tr>
    ${componentRows}${variantRows}</table></div>`;
  const products = `<h4>產品</h4><div class="scroll"><table><tr><th>產品</th><th class="n">收率</th><th class="n">價格</th><th class="n edit">價格變動</th>${taxed ? '<th class="n">消費稅</th>' : ""}<th class="n">收入</th>${cmp ? '<th class="n">試算</th>' : ""}</tr>
    ${productRows}
    <tr class="total"><td>合計</td><td class="n">${num(yieldSum, 3)}</td><td colspan="${2 + (taxed ? 1 : 0) + (cmp ? 2 : 1)}" class="muted rest">其餘 ${num((1 - yieldSum) * 100, 1)}% 為未列產品、自用和損失</td></tr></table></div>`;
  const feeds = `<h4>原料${hasGrades ? "和進料配比" : ""}</h4>
    <div class="scroll"><table><tr><th>原料</th><th class="n">配比</th>${hasGrades ? `<th>口徑（${esc(gradeUnit)}）</th><th class="n edit">手填貼水</th><th class="n edit">手填價格</th>${assessed ? '<th class="n">評估價</th><th class="n">評估升貼水</th>' : ""}` : ""}
      <th class="n">價格</th><th class="n edit">價格變動</th><th class="n">成本</th>${cmp ? '<th class="n">試算</th>' : ""}</tr>
    ${feedRows}
    ${hasGrades ? `<tr class="total"><td>合計</td><td class="n">${num(shareSum, 3)}</td><td colspan="${6 + (assessed ? 2 : 0) + (cmp ? 1 : 0)}"></td></tr>` : ""}</table></div>`;

  const problems = (scenario ?? base).problems ?? [];
  // 提示（填錯了、算不出、配比之和不對）放在最上面那一條裡：格子露着時那一條是停在頁面頂上的，在表的下半截按「計算」也看得到
  root.innerHTML = `<div class="whatif${state.open ? " open" : ""}">
    <div class="whatif-bar"><h3>明細與試算</h3><span class="muted">${base.date}　${esc(m.unit)}</span>${result}
      <span class="acts"><button class="btn primary edit" id="run">計算</button>
        ${cmp ? '<button class="btn" id="reset">清除試算</button>' : ""}
        <button class="btn" id="fold" aria-expanded="${state.open}">${state.open ? "收起" : "試算"}</button></span>
      <div class="msgs"><div id="smsg" class="edit" aria-live="polite"></div>
        ${problems.map((p) => `<div class="msg bad">${esc(p)}${cmp ? "（試算）" : ""}</div>`).join("")}</div></div>
    <p class="muted whatif-note edit">臨時計算，不保存；「價格變動」填加減多少。永久修改到${adminLink("params", "參數")}${
      hasGrades ? `、${adminLink("feedmix", "進料配比")}。配比填小數，合計為 1；手填貼水加在所選口徑的 Brent 上。` : "。"}</p>
    <div class="whatif-grid"><div>${components}</div><div>${products}</div><div class="wide">${feeds}</div></div></div>`;

  const box = root.querySelector(".whatif"), fold = root.querySelector("#fold");
  fold.addEventListener("click", () => {                       // 只是露出或收起格子，不重畫：填到一半的數還在
    state.open = box.classList.toggle("open");
    fold.setAttribute("aria-expanded", String(state.open));
    fold.textContent = state.open ? "收起" : "試算";
  });
  // 選了哪個口徑，哪個手填的格子才用得上：用不上的變淡（照樣能填，值照樣送出去）
  root.querySelectorAll("tr[data-mode] select").forEach((select) => select.addEventListener("change", () => {
    select.closest("tr").dataset.mode = select.value;
  }));
  // 聽在這一次畫出來的那一層上（每次重畫都是新的），不聽在 root 上：root 一直是同一個，聽在它上面會越加越多
  // 輸入法正在選字時的回車是確認選字，不算
  box.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.isComposing && ev.target.matches("input")) run.click(); });
  root.querySelector("#reset")?.addEventListener("click", () => renderTables(root, m, base, null, { open: state.open, shifts: {} }));
  const run = root.querySelector("#run");
  run.addEventListener("click", async () => {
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
    // 焦點在哪個格子：重畫之後放回去，接着改下一個數不用再拿鼠標點一下
    const at = root.contains(document.activeElement) ? document.activeElement.dataset : null;
    const back = at?.param ? `[data-param="${CSS.escape(at.param)}"]` : at?.price ? `[data-price="${CSS.escape(at.price)}"]` : null;
    run.disabled = true;                       // 答案回來之前再按回車不重複送
    try {
      const result = await api(`/refineries/${m.code}/scenario`, { json: { on: base.date, parameters, shifts } });
      if (!run.isConnected) return;              // 等的時候按了「清除試算」（表已經重畫過）：這次的結果不要了
      renderTables(root, m, base, result.scenario, { open: state.open, shifts });
      if (back) root.querySelector(back)?.focus();
    } catch (e) { run.disabled = false; msg.innerHTML = errorBox(e); }
  });
}
