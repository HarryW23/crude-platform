import { api } from "../../api.js";
import { errorBox, esc, num, time, zoneLabel } from "../../ui.js";

const since = (d) => d == null ? "" : d === "1900-01-01" ? "自始" : d;

export async function render(main) {
  const rows = await api("/parameters");
  main.innerHTML = `<h2>參數</h2>
    <p class="sub">公式和模型裡用到的所有常數。每個值都帶生效日期：填了生效日期，只影響那天之後的計算，歷史結果不變；不填則視為更正目前的值。所有改動都保留。</p>
    <div class="row" style="margin-bottom:14px"><input id="q" placeholder="搜尋" size="20" aria-label="搜尋">
      <label><input type="checkbox" id="todo"> 只看待處理（缺值、待核對或該更新）</label></div><div id="due"></div><div id="calib"></div><div id="editor"></div><div id="list"></div><div id="kpler"></div>`;
  const $ = (id) => main.querySelector("#" + id);
  calibration($("calib"), () => render(main));
  kplerFactors($("kpler"));

  const late = (p) => p.review && p.review.status !== "ok";
  const overdue = rows.filter((p) => p.review?.status === "due");
  const unfilled = rows.filter((p) => p.review?.status === "missing");
  if (overdue.length || unfilled.length) {
    const names = (list) => `${list.slice(0, 5).map((p) => esc(p.name_zh)).join("、")}${list.length > 5 ? " 等" : ""}`;
    $("due").innerHTML = `<div class="msg warn">${overdue.length ? `<b>${overdue.length} 個手填的參數該更新了</b>（${names(overdue)}）。
      點開參數填新值；看過確實沒有變的，點「沒有變化，確認」，提醒從今天重新算。` : ""}
      ${unfilled.length ? `${overdue.length ? "另有" : "有"} ${unfilled.length} 個手填的參數還沒有填過值（${names(unfilled)}），用到它們的指標算不出來。沒填過的不發通知，只在這裡提示。` : ""}</div>`;
  }
  const reviewTag = (p) => !late(p) ? "" : ` <span class="tag warn" title="${esc(p.review.text)}">${p.review.status === "missing" ? "待填" : "該更新"}</span>`;
  const rule = (r) => r.ended ? `${r.until} 起不會再有新值，不用更新` : r.yearly ? `每年 ${r.yearly} 有新值` : `每 ${r.days} 天看一次`;

  const draw = () => {
    const q = $("q").value.toLowerCase(), todo = $("todo").checked;
    const list = rows.filter((p) => (!q || (p.key + p.name_zh + p.group).toLowerCase().includes(q)) && (!todo || (p.value == null && !p.optional) || !p.verified || late(p)));
    const groups = new Map();
    for (const p of list) { if (!groups.has(p.group)) groups.set(p.group, []); groups.get(p.group).push(p); }
    $("list").innerHTML = [...groups].map(([name, items]) => `<div class="panel"><h2>${esc(name)}</h2><div class="scroll"><table>
      <tr><th>參數</th><th class="n">當前值</th><th>單位</th><th>生效自</th><th>狀態</th><th>說明</th><th class="n">用到的指標</th></tr>
      ${items.map((p) => `<tr class="click" data-key="${p.key}"><td>${esc(p.name_zh)}<div class="mono muted">${p.key}</div></td>
        <td class="n">${p.value ?? "—"}</td><td class="nw">${p.unit === "1" ? "" : esc(p.unit)}</td><td class="nw">${since(p.valid_from)}${p.n_versions > 1 ? ` <span class="muted">（共 ${p.n_versions} 段）</span>` : ""}</td>
        <td>${p.value == null ? (p.optional ? '<span class="tag" title="只有選了對應的算法才用到，可以不填">可不填</span>' : '<span class="tag warn">缺值</span>') : p.verified ? '<span class="tag ok">已核對</span>' : '<span class="tag warn">待核對</span>'}${reviewTag(p)}</td>
        <td>${esc(p.description ?? "")}</td><td class="n">${p.used_by.length}</td></tr>`).join("")}</table></div></div>`).join("")
      || '<p class="muted">沒有符合條件的參數。</p>';
    main.querySelectorAll("tr[data-key]").forEach((tr) => tr.addEventListener("click", () => edit(tr.dataset.key)));
  };

  const edit = async (key) => {
    const p = rows.find((r) => r.key === key);
    const [versions, est] = await Promise.all([api(`/parameters/${key}/versions`), api("/projection/sensitivity")]);
    const isSensitivity = est.parameter === key;
    const box = $("editor");
    box.innerHTML = `<div class="panel inset"><h2>${esc(p.name_zh)} <span class="mono muted">${key}</span></h2>
      <p class="sub">${esc(p.description ?? "")}${p.used_by.length ? `<br>用到它的指標：<span class="mono">${p.used_by.join("、")}</span>` : ""}</p>
      <div class="row"><label>新數值 <input id="pv" class="num" value="${p.value ?? ""}" inputmode="decimal"></label>
        <span class="ink2">${p.unit === "1" ? "" : esc(p.unit)}</span>
        <label>生效日期 <input type="date" id="pd"></label><span class="muted">不填 = 更正目前的值</span>
        <label>原因 <input id="pn" size="18"></label><button class="btn primary" id="psave">保存</button>
        ${p.value != null && !p.verified ? '<button class="btn" id="pverify">數值無誤，標為已核對</button>' : ""}
        ${p.value != null && p.review && !p.review.ended ? '<button class="btn" id="pconfirm">沒有變化，確認</button>' : ""}</div><div id="pmsg"></div>
      ${p.review ? `<div class="msg ${late(p) ? "warn" : ""}">更新提醒：${rule(p.review)}。${late(p) ? `<b>${esc(p.review.text)}</b>。` : p.review.last ? `上次更新或確認：${p.review.last}。` : ""}${esc(p.review.why ?? "")}</div>` : ""}
      ${isSensitivity ? `<div class="msg ${est.status === "ok" ? "" : "warn"}">歷史估計：${est.value == null ? "沒有結果" : `<b>${num(est.value, 3)}</b>（95% 區間 ${num(est.low, 3)} – ${num(est.high, 3)}，t = ${num(est.t, 1)}，${est.n} 個月）`}。${esc(est.message)}。
        ${est.status === "ok" ? '<button class="btn" id="padopt" style="margin-left:8px">採用這個估計（今天起生效）</button>' : ""}</div>` : ""}
      <h3>版本記錄</h3><div class="scroll"><table><tr><th>生效自</th><th class="n">數值</th><th>原因</th><th>錄入者</th><th>錄入時間（${zoneLabel()}）</th><th></th></tr>
        ${versions.map((v) => `<tr><td>${since(v.valid_from)}</td><td class="n">${v.value}</td><td>${esc(v.note ?? "")}</td><td>${esc(v.created_by)}</td>
          <td>${time(v.created_at)}</td><td>${v.effective ? "" : '<span class="tag">已被更正</span>'}</td></tr>`).join("") || '<tr><td colspan="6" class="muted">還沒有數值。</td></tr>'}</table></div></div>`;
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    const fail = (e) => { box.querySelector("#pmsg").innerHTML = errorBox(e); };
    box.querySelector("#psave").addEventListener("click", async () => {
      const raw = box.querySelector("#pv").value.trim(), value = Number(raw);
      if (raw === "" || !Number.isFinite(value)) { fail(new Error("請輸入數字。")); return; }
      try {
        await api(`/parameters/${key}/versions`, { json: { value, valid_from: box.querySelector("#pd").value || null, note: box.querySelector("#pn").value || null } });
        await render(main);
      } catch (e) { fail(e); }
    });
    box.querySelector("#padopt")?.addEventListener("click", async () => {
      try { await api("/projection/sensitivity/adopt", { method: "POST" }); await render(main); } catch (e) { fail(e); }
    });
    box.querySelector("#pconfirm")?.addEventListener("click", async () => {
      try { await api(`/parameters/${key}/confirm`, { method: "POST" }); await render(main); } catch (e) { fail(e); }
    });
    box.querySelector("#pverify")?.addEventListener("click", async () => {
      try { await api(`/parameters/${key}/verify`, { json: { verified: true } }); await render(main); } catch (e) { fail(e); }
    });
  };

  $("q").addEventListener("input", draw);
  $("todo").addEventListener("change", draw);
  draw();
}

// 按最近一次回測校準信號和模組權重。逐步前推檢驗沒有變好時不能採用（後端也這樣限制）
async function calibration(box, reload) {
  let c;
  try { c = await api("/calibration/latest"); } catch (e) { box.innerHTML = errorBox(e); return; }
  if (!c.run_id) { box.innerHTML = ""; return; }
  const w = c.walk_forward;
  box.innerHTML = `<div class="panel inset"><h2>按回測校準權重 <span class="muted">回測 #${c.run_id}，${time(c.finished_at)}</span></h2>
    <p class="sub">${esc(c.why)}${w ? `（逐步前推 IC：現在 ${w.current.ic == null ? "—" : num(w.current.ic, 3)} → 校準 ${w.calibrated.ic == null ? "—" : num(w.calibrated.ic, 3)}）` : ""}。
      看 ${esc(c.horizon_name)} 的預測力；明細在前台「回測」頁。採用後今天起生效，舊版本保留，歷史回測不受影響。</p>
    ${c.changes.length ? `<div class="scroll"><table><tr><th>參數</th><th class="n">現在</th><th class="n">建議</th><th>理由</th></tr>
      ${c.changes.map((x) => `<tr><td>${esc(x.name_zh)}<div class="mono muted">${x.parameter}</div></td><td class="n">${x.current ?? "—"}</td>
        <td class="n"><b>${x.proposed}</b></td><td>${esc(x.reason)}</td></tr>`).join("")}</table></div>
      ${c.adoptable ? '<button class="btn primary" id="cadopt">採用這些權重（今天起生效）</button>' : ""}`
      : '<p class="muted">建議和現在的權重一樣，不需要改。</p>'}<div id="cmsg"></div></div>`;
  box.querySelector("#cadopt")?.addEventListener("click", async () => {
    try { await api(`/calibration/${c.run_id}/adopt`, { method: "POST" }); await reload(); }
    catch (e) { box.querySelector("#cmsg").innerHTML = errorBox(e); }
  });
}


// Kpler 自己用的換算：從庫裡的逐筆清單推出來的，只在這裡看（不能改，不另存）。還沒導入過逐筆清單就不顯示
async function kplerFactors(box) {
  let data;
  try { data = await api("/arrivals/kpler-factors"); } catch { return; }
  if (!data.grades.length) return;
  box.innerHTML = `<div class="panel"><h2>Kpler 的換算 <span class="muted">由逐筆清單推出 · 只存在本機</span></h2>
    <p class="sub">桶 = 立方米 × ${data.bbl_per_m3}；噸 = 立方米 × 密度。筆數少的油種密度還不準。</p>
    <div class="scroll"><table><tr><th>油種</th><th class="n">密度（公斤/立方米）</th><th class="n">桶/噸</th><th>品質分類</th><th class="n">依據的筆數</th></tr>
    ${data.grades.map((g) => `<tr><td>${esc(g.grade)}</td><td class="n">${num(g.kg_per_m3, 3)}${g.consistent ? "" : ' <span class="tag warn" title="各筆貨推出來的密度不一致：Kpler 中途改過">不一致</span>'}</td>
      <td class="n">${num(g.bbl_per_t, 3)}</td><td>${esc(g.quality ?? "未歸類")}</td><td class="n">${g.cargoes}</td></tr>`).join("")}</table></div></div>`;
}
