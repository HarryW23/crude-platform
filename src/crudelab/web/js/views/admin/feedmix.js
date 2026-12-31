// 進料配比：煉廠模型按油種算原料成本時，各油種佔多少、成本按什麼口徑算。整組一起試算、一起保存（帶生效日期）。
import { api } from "../../api.js";
import { errorBox, esc, num, signed } from "../../ui.js";

const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
// 0.3 → 30。留的位數和保存時一樣（百分數 6 位小數，見 collect）：少留的話，存進去的 33.33333 / 33.33333 / 33.33334
// 再打開變成三個 33.3333，下次不改配比直接保存，合計差一點點就被拒絕
const pct = (share) => share == null ? "" : String(Math.round(share * 1e8) / 1e6);

export async function render(main) {
  const models = await api("/feed-mix");
  main.innerHTML = `<h2>進料配比</h2>
    <p class="sub">煉廠實際加工的不是一種油。這裡設每個油種佔多少、它的成本怎麼算；模型的幾個口徑（當天、按採購時點、Brent M+2 當日）都用同一組配比。
      先按「試算」看改完的毛利，沒問題再「保存」。保存帶生效日期：只影響那天之後的計算，之前的歷史不變。</p>
    ${models.length ? models.map((m) => `<div class="panel" data-model="${m.code}"></div>`).join("") : '<p class="muted">沒有按油種算原料的煉廠模型。</p>'}`;
  for (const m of models) draw(main.querySelector(`[data-model="${m.code}"]`), m, null);
}

function draw(panel, m, trial, note = "") {
  const feeds = m.feeds, shown = trial?.scenario ?? m;
  const value = (key, fallback) => panel.dataset.ready ? panel.querySelector(`[data-key="${key}"]`)?.value ?? fallback : fallback;
  const row = (f, i) => {
    const g = f.grade, t = shown.feeds[i];
    const input = (key, base, text, label, width = "5.5em") => `<input class="num" style="width:${width}" data-key="${key}" data-base="${base ?? ""}" value="${esc(String(value(key, text)))}" inputmode="decimal" aria-label="${esc(f.name_zh)}${label}">`;
    return `<tr><td>${esc(f.name_zh)}</td>
      <td class="n">${input(f.weight_param, f.weight, pct(f.weight), "配比")} %</td>
      <td>${g ? `<select data-key="${g.mode_param}" data-base="${g.mode}" aria-label="${esc(f.name_zh)}口徑">${g.modes.map((o) =>
        `<option value="${o.value}" ${String(o.value) === String(value(g.mode_param, g.mode)) ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</select>` : '<span class="muted">按 Brent 平價估算</span>'}</td>
      <td class="n">${g ? input(g.diff_param, g.diff, g.diff ?? "", "貼水") : ""}</td>
      <td class="n">${g ? input(g.price_param, g.manual_price, g.manual_price ?? "", "到岸價") : ""}</td>
      <td class="n muted">${g?.assessed_price == null ? "" : `${num(g.assessed_price)}${g.assessed_diff == null ? "" : `（${signed(g.assessed_diff)}）`}`}</td>
      <td class="n">${num(t.price, 0)}</td><td class="n">${num(t.value, 0)}</td></tr>`;
  };
  const margins = [["當天口徑", m.margin, trial?.scenario.margin], ...m.variants.map((v, i) => [v.name_zh, v.margin, trial?.scenario.variants[i]?.margin])];
  const problems = trial?.problems ?? m.problems ?? [];
  panel.innerHTML = `<h2>${esc(m.name_zh)} <span class="muted">${m.date ?? ""}</span></h2>
    ${m.date ? "" : '<div class="msg warn">這個模型目前算不出毛利（缺價格數據），可以先設配比，試算要等有數據。</div>'}
    <div class="scroll"><table><tr><th>原料</th><th class="n">配比</th><th>成本口徑</th><th class="n">手填貼水<div class="muted">美元/桶，對 Brent</div></th>
      <th class="n">手填到岸價<div class="muted">美元/桶</div></th><th class="n">數據商評估<div class="muted">到岸價（升貼水）</div></th>
      <th class="n">每噸到廠成本<div class="muted">${esc(m.unit)}，含稅</div></th><th class="n">計入成本</th></tr>
      ${feeds.map(row).join("")}
      <tr class="total"><td>合計</td><td class="n" id="sum"></td><td colspan="5"></td><td class="n">${num(shown.feed, 0)}</td></tr></table></div>
    <p class="muted">口徑：<b>手填貼水</b> = 各口徑自己的 Brent（當天口徑用近月，M+2 口徑用第三個合約）加上你填的貼水，負數是折價；<b>手填價格</b> = 直接填到岸價，不隨 Brent 動；
      <b>跟評估</b> = 用隆眾每天的到岸價或到岸升貼水（只有它評估的油種能選）。手填的數不會自己更新，行情變了要回來改。伊朗油、混合油沒有數據商評估，只能手填。</p>
    <div class="scroll"><table style="max-width:560px"><tr><th>毛利（${esc(m.unit)}）</th><th class="n">現在</th>${trial ? '<th class="n">試算</th><th class="n">差異</th>' : ""}</tr>
      ${margins.map(([name, a, b]) => `<tr><td>${esc(name)}</td><td class="n">${num(a, 0)}</td>${trial ? `<td class="n">${num(b, 0)}</td>
        <td class="n ${a == null || b == null ? "" : b - a > 0 ? "up" : b - a < 0 ? "down" : ""}">${a == null || b == null ? "—" : signed(b - a, 0)}</td>` : ""}</tr>`).join("")}</table></div>
    ${problems.map((p) => `<div class="msg bad">${esc(p)}</div>`).join("")}
    <div class="row" style="margin-top:10px"><button class="btn" data-act="try">試算</button>
      <label>生效日期 <input type="date" data-act="date" value="${value("__date", today())}" data-key="__date"></label>
      <label>原因 <input size="18" data-key="__note" value="${esc(String(value("__note", "")))}"></label>
      <button class="btn primary" data-act="save">保存</button><button class="btn" data-act="reset">還原</button>
      <span class="muted">生效日期清空 = 更正目前生效的這一組（從它原來的生效日起），不新開一段</span></div><div data-act="msg">${note}</div>`;
  panel.dataset.ready = "1";

  const total = () => {
    const sum = feeds.reduce((a, f) => a + (Number(panel.querySelector(`[data-key="${f.weight_param}"]`).value) || 0), 0);
    const cell = panel.querySelector("#sum");
    cell.textContent = `${num(sum, 2)} %`;
    cell.className = "n " + (Math.abs(sum - 100) < 1e-4 ? "" : "down");
  };
  panel.querySelectorAll("input.num").forEach((i) => i.addEventListener("input", total));
  total();

  // 收集格子裡的值。配比頁面上是百分數，存的是小數。
  // 整組都送：這一組是一起生效的，生效日期填的是以前的日子時，那天的舊值和頁面上「現在的值」不一樣，
  // 只送和現在不同的格子，後台就會拿那天的舊值去補沒送的，合計對不上。changed 記有沒有動過，只用來提示「沒有改動」
  const collect = () => {
    const values = {};
    let changed = 0;
    const shares = new Set(feeds.map((f) => f.weight_param));
    for (const field of panel.querySelectorAll("[data-key]")) {
      const key = field.dataset.key, raw = field.value.trim();
      if (key.startsWith("__")) continue;
      if (raw === "") { if (shares.has(key)) throw new Error("配比不能留空，不用的油種填 0。"); continue; }
      let v = Number(raw);
      if (!Number.isFinite(v)) throw new Error("請填有效的數字。");
      if (shares.has(key)) v = Math.round(v * 1e6) / 1e8;      // 百分數 → 小數；留夠位數，33.33333 這樣的三份加起來才是 100%
      values[key] = v;
      if (field.dataset.base === "" || v !== Number(field.dataset.base)) changed += 1;
    }
    return { values, changed };
  };
  const msg = (html) => { panel.querySelector('[data-act="msg"]').innerHTML = html; };
  panel.querySelector('[data-act="try"]').addEventListener("click", async () => {
    // 生效日期也送：試算和保存按同一天的設定檢查，不然試算說沒問題、保存卻被拒絕
    try {
      draw(panel, m, await api(`/feed-mix/${m.code}/preview`, { json: {
        values: collect().values, valid_from: panel.querySelector('[data-key="__date"]').value || null } }));
    } catch (e) { msg(errorBox(e)); }
  });
  panel.querySelector('[data-act="reset"]').addEventListener("click", () => { delete panel.dataset.ready; draw(panel, m, null); });
  panel.querySelector('[data-act="save"]').addEventListener("click", async () => {
    try {
      const { values, changed } = collect();
      const when = panel.querySelector('[data-key="__date"]').value;
      // 沒動過格子、生效日期也是今天：沒有東西要存。日期填了別的日子時照樣送（把現在這一組補錄到那一天）
      if (!changed && (!when || when === today())) { msg('<div class="msg">沒有改動。</div>'); return; }
      const result = await api(`/feed-mix/${m.code}`, { json: { values, valid_from: panel.querySelector('[data-key="__date"]').value || null,
                                                                note: panel.querySelector('[data-key="__note"]').value || null } });
      const fresh = (await api("/feed-mix")).find((x) => x.code === m.code);
      delete panel.dataset.ready;
      draw(panel, fresh, null, result.changed.length
        ? `<div class="msg ok">已保存 ${result.changed.length} 項，${result.effective_from} 起生效。</div>`
        : '<div class="msg">那一天的設定本來就是這樣，沒有改動。</div>');
    } catch (e) { msg(errorBox(e)); }
  });
}
