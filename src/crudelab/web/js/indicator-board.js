// 指標看板：分組的表格 + 點選後的詳情（走勢、追溯）。地域價差、供需、煉廠、資金持倉幾個前台頁面共用。
// 前台按 config/menu.yaml 的子菜單排（常顯的在外面，其餘收起，主位置在別處的也可以再放一次）；
// 沒有子菜單時（後台的指標頁、沒寫 menu.yaml 的配置）按指標自己的 group 分組。
import { api } from "./api.js";
import { loadMenu } from "./menu.js";
import { timeChart } from "./timechart.js";
import { adminLink } from "./site.js";
import { deltaCell, esc, help, num, paragraphs, pendingLine, statusTag } from "./ui.js";

const FREQ = { daily: "日", weekly: "周", monthly: "月", quarterly: "季" };
const unitName = (u) => (u === "1" ? "比例" : u);      // 無量綱在配置裡寫作 "1"

// 變化量按「期」算：日度指標是 1 / 5 / 20 個交易日，周度是 1 / 5 / 20 周，依此類推。
// 依賴期貨曲線的指標，變化量按「同一組合約」對比，換月不算進去；做不到的（遠月數據不夠）標 †。
const UNADJUSTED = "這段時間換過月，但遠月合約數據不夠，沒能按同一組合約對比：這個變化含換月跳動。";
const ROLL_NOTE = "依賴期貨曲線的指標按同一組合約對比，換月當天兩個合約之間的價差不算作變化。";
export function indicatorTable(list, { formula = false } = {}) {
  const freqs = new Set(list.map((i) => i.frequency));
  const u = freqs.size === 1 ? FREQ[[...freqs][0]] : "期";
  return `<table><tr><th>指標</th>${formula ? "<th>公式</th>" : ""}<th>日期</th><th class="n">最新值</th>
      <th class="n" title="${ROLL_NOTE}">${u === "日" ? "日變化" : "上" + u + "變化"}</th><th class="n" title="${ROLL_NOTE}">5 ${u}</th><th class="n" title="${ROLL_NOTE}">20 ${u}</th><th class="n" title="最新值在過去一年裡的百分位">一年分位</th>
      <th>單位</th><th>狀態</th></tr>
    ${list.map((i) => `<tr class="click" data-ind="${i.code}">
      <td>${esc(i.name_zh)}${freqs.size > 1 ? ` <span class="tag">${FREQ[i.frequency]}度</span>` : ""}${i.home ? ` <span class="tag" title="主位置：${esc(i.home)}">${esc(i.home.split(" › ")[0])}</span>` : ""}<div class="mono muted">${i.code}</div></td>
      ${formula ? `<td class="mono">${esc(i.formula)}</td>` : ""}
      <td class="nw">${i.last_date ?? ""}${i.forecast_until ? `<div class="muted" title="之後的期間是預測值">預測至 ${i.forecast_until.slice(0, 7)}</div>` : ""}${pendingLine(i)}</td><td class="n">${i.status === "ok" ? num(i.last_value) : "—"}</td>
      ${["chg_1d", "chg_5d", "chg_20d"].map((k) => deltaCell(i[k], 2, (i.chg_unadjusted ?? []).includes(k) ? UNADJUSTED : "")).join("")}
      <td class="n">${i.percentile_1y == null ? "" : num(i.percentile_1y, 0) + "%"}</td>
      <td class="nw">${esc(unitName(i.unit))}</td><td>${statusTag(i)}</td></tr>`).join("")}</table>`;
}

function traceNode(n) {
  const value = n.value == null ? '<span class="tag warn">無值</span>' : `<b>${num(n.value, 4)}</b> ${esc(n.unit ?? "")}`;
  let line;
  if (n.kind === "indicator") {
    line = `<span class="tag">指標</span> ${esc(n.name_zh)} = ${value}<div class="mono muted">${n.code} = ${esc(n.formula)}</div>`;
  } else if (n.kind === "parameter") {
    line = `<span class="tag">參數</span> ${esc(n.name_zh)} <span class="mono muted">${n.code}</span> = ${value}
      ${n.verified ? "" : '<span class="tag warn">待核對</span>'}
      ${n.valid_from ? `<div class="muted">${n.valid_from === "1900-01-01" ? "自始生效" : n.valid_from + " 起生效"}</div>` : ""}`;
  } else if (n.kind === "view") {
    line = `<span class="tag">計價</span> ${esc(n.name_zh)} <span class="mono muted">${n.code}</span> = ${value}
      <div class="muted">計價合約 ${esc(n.contract ?? "—")}</div>`;
  } else {
    line = `<span class="tag">數據</span> ${esc(n.name_zh)} <span class="mono muted">${n.code}</span> = ${value}` +
      (n.source_code ? `<div class="muted">來源 ${esc(n.source_code)}${n.filename ? "，文件 " + esc(n.filename) : ""}${n.source_ref ? "，位置 " + esc(n.source_ref) : ""}</div>` : "");
  }
  return `<li>${line}${n.note ? `<div class="muted">※ ${esc(n.note)}</div>` : ""}
    ${n.children ? `<ul class="tree">${n.children.map(traceNode).join("")}</ul>` : ""}</li>`;
}

// 最新一期還不能完整計算：缺什麼、各自什麼情況、暫估多少、怎麼補的。上面的最新值和走勢圖只用完整的月份。
function pendingBox(summary) {
  const p = summary.pending;
  return `<div class="msg${p.late ? " warn" : ""}"><b>${esc(p.label)}${p.final ? "沒有正式值" : "還不能完整計算"}。</b>最新值和走勢圖用的是最新的完整月份（${(summary.last_date ?? "").slice(0, 7)}）。
    <ul style="margin:6px 0 6px 18px">${p.missing.map((m) => `<li>缺 ${esc(m.name_zh)}：${esc(m.release?.text ?? "還沒有這一期的數")}${m.last_period ? `（手上最新是 ${m.last_period}）` : ""}</li>`).join("")}</ul>
    ${p.estimate == null ? "缺的數沒法用舊數頂上（上一期也沒有），所以沒有暫估。"
      : `如果把缺的用舊數頂上，${esc(p.label)}的結果是 <b>${num(p.estimate)}</b> ${esc(unitName(summary.unit))}（暫估：${esc(p.how)}）。${p.final ? "這一期的數不單獨發佈，不會有正式值；" : "真數出來後自動換成正式值；"}暫估不進信號和回測。`}</div>`;
}

export async function showIndicator(box, summary) {
  box.innerHTML = '<div class="panel"><p class="muted">載入中…</p></div>';
  const panel = box.firstElementChild;
  const [data, rolls] = await Promise.all([api(`/indicators/${summary.code}/data`),
    summary.roll_adjusted ? api(`/indicators/${summary.code}/rolls`) : Promise.resolve([])]);
  // 指標的說明（配置裡的 notes）：成段的收進名字後面的問號，一句話的照舊留在公式下面
  const notes = summary.notes ?? "", long = notes.length >= 40;
  panel.innerHTML = `<h2>${esc(summary.name_zh)} <span class="mono muted">${summary.code}</span>${long ? help(paragraphs(notes), "口徑和注意事項") : ""}</h2>
    <p class="sub mono">${esc(summary.formula)}${notes && !long ? `<br><span style="font-family:inherit">${esc(notes)}</span>` : ""}</p>`;
  if (summary.pending) panel.insertAdjacentHTML("beforeend", pendingBox(summary));
  if (!data.length) {
    const why = summary.status === "missing_parameter"
      ? `缺參數：${esc(summary.missing_parameters.join("、"))}。到${adminLink("params", "參數")}錄入後即可計算。`
      : summary.status === "missing_data" ? `缺數據：${esc(summary.missing_series.join("、"))}。`
      : "各輸入序列的日期沒有重疊。";
    panel.insertAdjacentHTML("beforeend", `<p class="muted">目前算不出結果。${why}</p>`);
  } else {
    panel.append(timeChart(data, { unit: unitName(summary.unit), markers: rolls.map((r) => ({ date: r.date, label: `${r.curve_name}換月` })) }));
    if (rolls.length) {
      const latest = rolls.at(-1);                    // 接口按日期排好了
      panel.insertAdjacentHTML("beforeend", `<p class="muted">最近一次換月：${esc(latest.date)}（${esc(latest.curve_name)}）。換月的跳動在圖上保留，表格裡的變化量已剔除。</p>`);
    }
    const trace = await api(`/indicators/${summary.code}/trace`);
    panel.insertAdjacentHTML("beforeend",
      `<h3>計算追溯 <span class="muted" style="font-weight:400">${trace.date}</span></h3><ul class="tree root">${traceNode(trace.tree)}</ul>`);
  }
}

// 一個前台頁面的看板要用的東西：這個 module 的指標、這一頁的子菜單（menu.yaml）、「也放在這裡」的別處指標。
export async function loadBoard(pageKey, module) {
  const [list, menu] = await Promise.all([api(`/indicators?module=${module}`), loadMenu()]);
  const sections = (menu.find((p) => p.key === pageKey)?.sections ?? []).filter((s) => !s.block);
  const have = new Set(list.map((i) => i.code));
  const extra = [...new Set(sections.flatMap((s) => s.also.map((a) => a.code)).filter((c) => !have.has(c)))];
  const also = extra.length ? await api(`/indicators?codes=${extra.join(",")}`) : [];
  return { list, sections, also };
}

// 在 root 裡渲染分組看板。list 是 /indicators 的結果；sections、also 是 loadBoard 給的（沒有就按 group 分組）。
export function mountBoard(root, list, { sections = [], also = [], ...options } = {}) {
  const byCode = new Map([...also, ...list].map((i) => [i.code, i]));
  const pick = (codes) => codes.map((c) => byCode.get(c)).filter((i) => i && !i.model);
  let panels;
  if (sections.length) {
    panels = sections.map((s) => {
      const shown = [...pick(s.core), ...s.also.map((a) => byCode.get(a.code) && { ...byCode.get(a.code), home: a.home }).filter(Boolean)];
      const rest = pick(s.more);
      return `<div class="panel" data-section="${esc(s.key)}"><h2>${esc(s.title)}</h2>
        ${shown.length ? `<div class="scroll">${indicatorTable(shown, options)}</div>` : ""}
        ${rest.length ? `<details${shown.length ? "" : " open"}><summary class="muted">其餘 ${rest.length} 個</summary>
          <div class="scroll">${indicatorTable(rest, options)}</div></details>` : ""}</div>`;
    });
    // menu.yaml 裡還沒給位置的指標（剛加的）：排在最後，不讓它消失
    const placed = new Set(sections.flatMap((s) => [...s.core, ...s.more]));
    const unplaced = list.filter((i) => !i.model && !placed.has(i.code));
    if (unplaced.length) {
      panels.push(`<div class="panel" data-section="unplaced"><h2>未歸類</h2>
        <div class="scroll">${indicatorTable(unplaced, options)}</div></div>`);
    }
  } else {
    const groups = new Map();
    for (const i of list) {
      if (!groups.has(i.group)) groups.set(i.group, []);
      groups.get(i.group).push(i);
    }
    panels = [...groups].map(([name, items]) =>
      `<div class="panel"><h2>${esc(name)}</h2><div class="scroll">${indicatorTable(items, options)}</div></div>`);
  }
  root.innerHTML = `<div class="split"><div>${panels.join("")}</div><div class="detail"></div></div>`;
  const detail = root.querySelector(".detail");
  root.querySelectorAll("tr[data-ind]").forEach((tr) => tr.addEventListener("click", () => {
    root.querySelectorAll("tr.sel").forEach((r) => r.classList.remove("sel"));
    tr.classList.add("sel");
    showIndicator(detail, byCode.get(tr.dataset.ind)).catch((e) => { detail.textContent = e.message; });
  }));
}
