import { api } from "../../api.js";
import { errorBox, esc, num, time, zoneLabel } from "../../ui.js";

const LAYOUT = { wide: "直排（一列日期）", wide_transposed: "橫排（日期在一行）", long: "長表", unrecognized: "無法識別，已跳過" };

export async function render(main) {
  const [sources, series] = await Promise.all([api("/sources"), api("/series")]);
  const options = '<option value="">（不導入）</option>' +
    series.map((s) => `<option value="${s.code}">${s.code}　${esc(s.name_zh)}</option>`).join("");
  main.innerHTML = `
    <div class="panel"><h2>上傳 Excel / CSV</h2>
      <p class="sub">不要求固定模板。系統會自己找日期和表頭，認得出的列自動對應；認不出的由你指定一次，之後同樣的表頭會自動識別。原文件會原樣保存。</p>
      <p class="sub">數據源一般不用選：鋼聯終端導出的表、Kpler 下載的表、OPEC 月報 PDF、路透導出腳本寫的文件，平台按內容認得出來；選錯了會直接拒絕。只有自己整理的表要手動選。</p>
      <p class="sub">OPEC 月報產量：直接上傳月報 PDF（數據源選「OPEC 月報（二手來源）」）；PDF 讀不出時用 <a href="/api/imports/templates/opec_production.xlsx" download>導入模板</a> 貼上</p>
      <p class="sub">Kpler（出口、進口、庫存）：在 Kpler 網頁終端把圖下載成 Excel，原樣上傳（數據源選「Kpler（終端下載）」），出口月度、周度各下一份；下載時怎麼選見下面的「Kpler 下載清單」</p>
      <p class="sub">Kpler 赴華到港（按日、Predictive，文件名像 China daily imports Crude_Co, by trade status - 日期）：同樣原樣上傳，另存一份快照，在前台「赴華到港」頁看；配套的中國庫存、伊朗水上原油（周度）也原樣上傳，怎麼下見 docs/kpler數據獲取流程.txt 第八節</p>
      <div class="row"><input type="file" id="file" accept=".xlsx,.xlsm,.xls,.csv,.txt,.pdf,.html,.htm">
        <label title="鋼聯、Kpler、OPEC 月報、路透導出腳本的文件能按內容認出來；自己整理的表要手動選">數據源 <select id="src"><option value="auto">自動識別（按文件內容）</option>${sources.filter((s) => s.kind === "excel").map((s) => `<option value="${s.code}">${esc(s.name)}</option>`).join("")}</select></label>
        <label title="補錄 EIA 短期能源展望、IEA、OPEC 的歷史報告時，填那一期的發佈日期；回測會按當時發佈的數字算。導入當期報告不用填">報告發佈日期 <input type="date" id="vintage"></label>
        <button class="btn primary" id="go">預覽</button></div>
      <div id="out"></div></div>
    <div class="panel"><h2>Kpler 下載清單 <span class="muted">每周一全部下一遍，周四只補赴華到港五份</span></h2>
      <p class="sub">上次導入是按導入記錄裡的文件名認的（文件名不要改，撤銷了的不算）。逐步操作見 docs/kpler數據獲取流程.txt。</p>
      <div class="scroll" id="kpler-list"></div></div>
    <div class="panel"><h2>導入記錄</h2><div class="scroll" id="hist"></div></div>`;
  const out = main.querySelector("#out");

  const kplerList = async () => {
    const box = main.querySelector("#kpler-list");
    try {
      const rows = await api("/imports/kpler-checklist");
      const due = rows.filter((r) => r.due).length;
      box.innerHTML = `<table><tr><th>文件</th><th>節奏</th><th>上次導入（${zoneLabel()}）</th><th></th><th>在哪下</th><th>怎麼選</th></tr>
        ${rows.map((r) => `<tr><td class="nw">${esc(r.name)}</td><td class="nw">${esc(r.rhythm)}</td>
          <td class="nw">${r.last_imported ? `${time(r.last_imported)}<span class="muted">（${num(r.age_days, 0)} 天前）</span>` : '<span class="muted">還沒導入過</span>'}</td>
          <td class="nw">${r.due ? '<span class="tag warn">該下了</span>' : '<span class="tag ok">不用下</span>'}</td>
          <td class="nw">${esc(r.where)}</td><td class="sub">${esc(r.how)}</td></tr>`).join("")}</table>
        <p class="muted">${due ? `現在有 ${due} 份該下了。` : "現在都不用下。"}</p>`;
    } catch (err) {
      box.innerHTML = errorBox(err);
    }
  };
  kplerList();

  const history = async () => {
    const rows = await api("/imports");
    const hist = main.querySelector("#hist");
    hist.innerHTML = rows.length
      ? `<table><tr><th>批次</th><th>文件</th><th>數據源</th><th>時間（${zoneLabel()}）</th><th class="n">新增</th><th class="n">更新</th><th class="n">未對應的列</th><th></th></tr>
        ${rows.map((b) => `<tr${b.status === "reverted" ? ' class="muted"' : ""}><td>${b.id}</td><td>${esc(b.filename)}</td><td>${esc(b.source_code)}</td><td class="nw">${time(b.created_at)}</td>
          <td class="n">${b.stats.inserted}</td><td class="n">${b.stats.updated}</td><td class="n">${b.stats.unmapped_columns}</td>
          <td class="nw">${b.status === "reverted" ? `已撤銷（${time(b.reverted_at)}，${esc(b.reverted_by || "")}）` : `<button class="btn" data-revert="${b.id}">撤銷</button>`}</td></tr>`).join("")}</table>
        <div id="revert-msg"></div>`
      : '<p class="muted">還沒有導入過文件。</p>';
    hist.querySelectorAll("[data-revert]").forEach((btn) => btn.addEventListener("click", async () => {
      const id = btn.dataset.revert;
      const msg = hist.querySelector("#revert-msg");
      try {
        const plan = await api(`/imports/${id}/revert?dry_run=true`, { method: "POST" });
        const ok = window.confirm(plan.arrival_snapshots != null
          ? `撤銷批次 ${id}（${plan.filename}）：\n這是 Kpler 到港表，整份快照刪掉（${plan.arrival_cells} 格）。`
            + "到港快照不留修訂記錄，刪了要再看就重新上傳。確定撤銷？"
          : `撤銷批次 ${id}（${plan.filename}）：\n`
          + `刪掉這一批新加的 ${plan.removed} 個數據點，恢復被它覆蓋的 ${plan.restored} 個舊值`
          + (plan.vintage_removed || plan.vintage_restored ? `，按期保存的記錄刪 ${plan.vintage_removed} 行、還原 ${plan.vintage_restored} 行` : "")
          + (plan.manual_restored ? `，入庫時改用文件而移除的 ${plan.manual_restored} 個手動錄入會放回去` : "")
          + `。\n涉及 ${plan.series.length} 條序列。撤銷後留有記錄，按時點查詢仍能看到撤銷前的數。確定撤銷？`);
        if (!ok) return;
        const done = await api(`/imports/${id}/revert`, { method: "POST" });
        const note = `<div class="msg ok">已撤銷批次 ${done.batch_id}：刪掉 ${done.removed} 個點，恢復 ${done.restored} 個舊值${done.manual_restored ? `，放回 ${done.manual_restored} 個手動錄入` : ""}。</div>`;
        msg.innerHTML = note;
        await history();                                    // 重畫記錄會把提示那一格也換掉：畫完再寫一次
        const fresh = hist.querySelector("#revert-msg");
        if (fresh) fresh.innerHTML = note;
      } catch (err) {
        msg.innerHTML = errorBox(err);
      }
    }));
  };
  history();

  main.querySelector("#go").addEventListener("click", async () => {
    const file = main.querySelector("#file").files[0];
    if (!file) { out.innerHTML = '<div class="msg warn">請先選擇文件。</div>'; return; }
    const form = new FormData();
    form.append("file", file);
    form.append("source_code", main.querySelector("#src").value);
    if (main.querySelector("#vintage").value) form.append("vintage", main.querySelector("#vintage").value);
    out.innerHTML = '<p class="muted">解析中…</p>';
    let preview;
    try { preview = await api("/imports/preview", { method: "POST", body: form }); }
    catch (e) { out.innerHTML = errorBox(e); return; }

    // 文件裡的數和後台手動錄入的不一樣：手填的優先，逐條序列選保留還是改用文件裡的
    const conflicts = preview.manual_conflicts ?? [];
    const conflictPanel = conflicts.length ? `<div class="panel inset" id="conflicts"><h3>和手動錄入不一樣的數據</h3>
      <p class="sub">這些日子後台有人手動錄入過，數值和文件裡的不同。手動錄入的優先：選「保留手填的」，平台繼續用手填的數，文件裡的入庫但不被採用；
        選「改用文件裡的」，手填的那幾個點會被移除（舊值留在修訂記錄裡，撤銷這次導入會放回去）。
        手填的是有意更正文件裡的錯數就保留；是當時臨時填的、現在數據商給了正式的數就改用文件裡的。</p>
      <div class="row" style="margin-bottom:8px"><button class="btn" data-all="keep">全部保留手填的</button><button class="btn" data-all="file">全部改用文件裡的</button></div>
      <div class="scroll"><table><tr><th>序列</th><th class="n">不一樣的點</th><th>日期範圍</th><th>最近幾個（日期：手填 → 文件）</th><th>怎麼處理</th></tr>
      ${conflicts.map((c) => `<tr><td>${esc(c.name_zh)}<div class="mono muted">${c.series_code}</div></td><td class="n">${c.count}</td>
        <td class="nw">${c.first_date} → ${c.last_date}</td>
        <td>${c.points.slice(0, 3).map((p) => `${p.date}：${num(p.manual, 4)} → ${num(p.file, 4)}`).join("<br>")}
          ${c.count > 3 ? `<details><summary class="muted">看更多（最近 ${c.points.length} 個）</summary>${c.points.slice(3).map((p) => `${p.date}：${num(p.manual, 4)} → ${num(p.file, 4)}`).join("<br>")}</details>` : ""}</td>
        <td><select data-conflict="${c.series_code}"><option value="keep">保留手填的</option><option value="file">改用文件裡的</option></select></td></tr>`).join("")}
      </table></div></div>` : "";

    // hold：疑似數據源、單位或篩選條件錯了。要勾選確認才能入庫，不混在一般提醒裡。
    // 手動指定了對應的列，預覽時還沒有數據可查：入庫時服務端查出新的問題會拒絕、把問題帶回來，加進這個清單再確認一次
    const hold = [...(preview.hold ?? [])];
    const holdPanel = () => (hold.length ? `<div class="panel inset" id="hold"><h3>入庫前要先核對的問題</h3>
      ${hold.map((w) => `<div class="msg bad">${esc(w)}</div>`).join("")}
      <label><input type="checkbox" id="holdok"> 我核對過了，確認要導入</label></div>` : "");
    const newHold = (e) => {      // 入庫被拒絕、錯誤裡帶着新查出的問題（detail 是 {message, hold}）時回傳那些問題
      try {
        const detail = e.detail ?? JSON.parse(e.message);
        return Array.isArray(detail?.hold) && detail.hold.length ? detail.hold : null;
      } catch { return null; }
    };
    out.innerHTML = `<div class="msg">數據源：<b>${esc(preview.source_name)}</b>${preview.source_detected ? "（按文件內容認出來的）" : ""}，能入庫的數據點 ${preview.importable} 個</div>` +
      `<div id="holdbox">${holdPanel()}</div>` + preview.warnings.filter((w) => !hold.includes(w)).map((w) => `<div class="msg warn">${esc(w)}</div>`).join("") + conflictPanel +
      preview.sheets.map((s) => `<h3>${esc(s.name)} <span class="tag ${s.layout === "unrecognized" ? "warn" : ""}">${LAYOUT[s.layout]}</span></h3>
        ${s.note ? `<p class="sub">${esc(s.note)}</p>` : ""}
        ${s.columns.length ? `<div class="scroll"><table><tr><th>位置</th><th>表頭</th><th>對應序列</th><th class="n">有效值</th><th class="n">跳過</th><th>日期範圍</th><th class="n">最新值</th></tr>
          ${s.columns.map((c) => `<tr><td class="nw">${esc(c.ref)}</td><td>${esc(c.label)}${c.note ? `<div class="muted">${esc(c.note)}</div>` : ""}</td>
            <td><select data-key="${esc(c.key)}" data-auto="${c.series_code ?? ""}">${options}</select>${c.series_code ? "" : ' <span class="tag warn">未識別</span>'}</td>
            <td class="n">${c.n_values}</td><td class="n">${c.n_skipped || ""}</td><td class="nw">${c.first_date ?? ""} → ${c.last_date ?? ""}</td>
            <td class="n">${num(c.last_value, 4)}</td></tr>`).join("")}</table></div>` : ""}`).join("") +
      `<div class="row" style="margin-top:14px"><button class="btn primary" id="commit">確認入庫</button>
        <label><input type="checkbox" id="learn" checked> 記住我指定的對應</label></div>`;
    out.querySelectorAll("select[data-key]").forEach((s) => { s.value = s.dataset.auto; });
    out.querySelectorAll("[data-all]").forEach((btn) => btn.addEventListener("click", () => {
      out.querySelectorAll("select[data-conflict]").forEach((s) => { s.value = btn.dataset.all; });
    }));

    out.querySelector("#commit").addEventListener("click", async (ev) => {
      if (hold.length && !out.querySelector("#holdok").checked) {
        out.querySelector("#hold").scrollIntoView({ block: "center" });
        out.querySelector("#hold").insertAdjacentHTML("beforeend", '<div class="msg bad" id="holdmsg">先核對上面的問題，勾選「我核對過了」再入庫。</div>');
        out.querySelectorAll("#holdmsg").forEach((el, i, all) => { if (i < all.length - 1) el.remove(); });
        return;
      }
      ev.target.disabled = true;
      const mapping = {};
      out.querySelectorAll("select[data-key]").forEach((s) => { if (s.value !== s.dataset.auto) mapping[s.dataset.key] = s.value || null; });
      const replaceManual = [...out.querySelectorAll("select[data-conflict]")].filter((s) => s.value === "file").map((s) => s.dataset.conflict);
      try {
        const r = await api(`/imports/${preview.batch_id}/commit`, { json: { mapping, learn: out.querySelector("#learn").checked, replace_manual: replaceManual, accept_hold: hold.length > 0 && out.querySelector("#holdok").checked, hold_shown: hold } });
        out.innerHTML = `<div class="msg ok">入庫完成：新增 ${r.inserted}，更新 ${r.updated}，未變 ${r.unchanged}。${r.learned_aliases ? `記住了 ${r.learned_aliases} 個新對應。` : ""}${r.manual_replaced ? `手動錄入的 ${r.manual_replaced} 個點改用了文件裡的。` : ""}</div>` +
          r.warnings.map((w) => `<div class="msg warn">${esc(w)}</div>`).join("") +
          (r.unmapped.length ? `<div class="msg">沒有導入的列：${r.unmapped.map(esc).join("；")}</div>` : "");
        history();
        kplerList();
      } catch (e) {
        ev.target.disabled = false;
        const found = newHold(e);
        if (found) {                // 新查出的問題：列進清單，勾選要重新打（之前的勾是對着之前的清單打的）
          hold.push(...found.filter((w) => !hold.includes(w)));
          out.querySelector("#holdbox").innerHTML = holdPanel();
          out.querySelector("#hold").insertAdjacentHTML("beforeend", '<div class="msg bad" id="holdmsg">按你指定的對應又查出了上面的問題，沒有入庫。核對過確實要導入，勾選「我核對過了」再點「確認入庫」。</div>');
          out.querySelector("#hold").scrollIntoView({ block: "center" });
          return;
        }
        out.insertAdjacentHTML("afterbegin", errorBox(e));
      }
    });
  });
}
