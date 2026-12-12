"use strict";

const reviewEl = (id) => document.getElementById(id);
const exampleId = "case5-agent-semantic-eco";
let quoteTimer, quoteVersion = 0, replayVersion = 0;
const money = (fen) => "¥" + (fen / 100).toFixed(2);

function openReview() {
  showInspection(true);
  document.querySelector('[data-tab="pane-review"]').click();
}

function resetReview() {
  ++quoteVersion;
  ++replayVersion;
  clearTimeout(quoteTimer);
  for (const id of ["review-host", "cost-output", "find-status", "find-list"]) reviewEl(id).replaceChildren();
  reviewEl("find-part").value = "";
  reviewEl("rate").value = "20";
  reviewEl("free").value = "0";
  reviewEl("replay-open").disabled = true;
  reviewEl("quote-export").disabled = true;
  document.querySelector('[data-tab="pane-issues"]').click();
}

function rateParams() {
  const rate = reviewEl("rate"), free = reviewEl("free");
  if (!rate.checkValidity() || !free.checkValidity()) return null;
  return "&unit_fen=" + Math.round(rate.valueAsNumber * 100) + "&free=" + free.valueAsNumber;
}

function quoteChanged() {
  const token = ++quoteVersion;
  clearTimeout(quoteTimer);
  const extra = rateParams(), out = reviewEl("cost-output");
  reviewEl("quote-export").disabled = true;
  if (extra === null) {
    out.textContent = "请输入 0–10000 元单价（最多两位小数）及非负整数免收组数。";
    return;
  }
  out.textContent = "正在核对物料组…";
  const q = projectQueryParam(activeProjectDir());
  quoteTimer = setTimeout(async () => {
    try {
      const bill = await fetchJson("/api/project/quote?" + q + extra);
      if (token !== quoteVersion) return;
      out.innerHTML = `<span>${bill.groups} 组扩展料 · 可替换 ${bill.replacements} 组</span>
        <div>${money(bill.before_fen)} → ${money(bill.after_fen)}</div><b>预计节省 ${money(bill.savings_fen)}</b>`;
      reviewEl("quote-export").disabled = false;
    } catch (e) {
      if (token === quoteVersion) out.textContent = e.message;
    }
  }, 160);
}

function locate(des) {
  const epoch = S.projectEpoch;
  if (S.viewMode === "3d") refresh3D();
  else if (S.viewMode !== "pcb") switchView("pcb");
  requestAnimationFrame(() => {
    if (epoch === S.projectEpoch) focusOnDesignator(des);
  });
}

const refLink = (ref) => `<button class="ref" data-ref="${esc(ref)}">${esc(ref)}</button>`;
const netLink = (net) => `<button class="ref net" data-net="${esc(net)}">${esc(net)}</button>`;

async function showExample() {
  const token = ++replayVersion;
  const host = reviewEl("review-host");
  host.textContent = "正在用当前基线核对历史参数…";
  try {
    const rec = await fetchJson("/api/review/case5");
    if (token !== replayVersion) return;
    host.innerHTML = `<div class="eyebrow">历史样例 · 离线复核</div>
      <h3>降低充电电流，加快呼吸灯闪烁</h3>
      <p>当前显示原板。点击芯片、网络或元件定位，历史参数仅在内存副本上复核。</p>
      ${rec.rows.map(r => `<section class="trace">
        <div>${refLink(r.anchor)} → ${netLink(r.net)} → ${refLink(r.ref)}</div>
        <h4>${esc(r.before)} → ${esc(r.after)}</h4>
        <p>${esc(r.old_code)} → ${esc(r.code)} · ${esc(r.footprint)}</p>
        <p>连接焊盘　${esc(r.pads.join(" · "))}</p>
        <p>${r.net === "PROG" ? "按样例公式 I（mA）= 1,200,000 / R（Ω）复核，目标 230–270 mA。" : "比较改版前后 R8 × C5 的比值，目标为原周期的 40%–55%。"}</p>
      </section>`).join("")}
      <div class="summary-box ${rec.verified ? "ok" : "crit"}">${esc(rec.detail)}</div>
      <details class="pass-fold"><summary>历史工具记录 · ${rec.historical_tools.length} 次调用</summary>
        <p>${esc(rec.source)} · ${rec.historical_duration_ms / 1000} 秒 · 锁定 ${rec.historical_locked} 个器件</p>
        <ol>${rec.historical_tools.map(name => "<li>" + esc(name) + "</li>").join("")}</ol>
      </details>`;
  } catch (e) {
    if (token === replayVersion) host.textContent = e.message;
  }
}

function renderReview() {
  ++replayVersion;
  const host = reviewEl("review-host"), result = S.lastRun;
  const components = S.overview?.pcb_components || [];
  const keys = new Set(components.flatMap(c => [c.designator, c.lcsc_part, ...(c.nets || [])]).filter(Boolean));
  reviewEl("find-list").innerHTML = Array.from(keys, x => `<option value="${esc(x)}"></option>`).join("");
  reviewEl("replay-open").disabled = !!S.running || !S.cases.some(c => c.case_id === exampleId);
  quoteChanged();
  if (!result && S.activeCaseId === exampleId) return showExample();
  if (!result) {
    const actions = currentSignoff()?.recommended_actions || [];
    host.innerHTML = `<div class="eyebrow">执行前 · 规则建议</div><h3>${actions.length ? actions.length + " 条待复核建议" : "尚无规则修复建议"}</h3>
      <p>此处列出规则候选。运行后将显示实际差异。点击位号仅定位，不会改写任务。</p>
      ${actions.map(a => `<div class="change">${refLink(a.designator)}<div>${esc(a.rationale || a.action || "")}</div></div>`).join("")}`;
    return;
  }
  const ok = result.status === "PASSED";
  const mods = [...(result.eco_diff?.modified_components || [])];
  mods.sort((a,b) => Number(!!b.changes?.value) - Number(!!a.changes?.value));
  const specs = mods.filter(m => m.changes?.value).length;
  const diff = result.eco_diff || {};
  const widened = diff.widened_net_tracks || [];
  const moved = diff.moved_pcb_components || [];
  const violations = diff.lock_violations || [];
  const total = new Set([...mods, ...moved].map(item => item.designator)).size;
  const other = [
    ["新增器件", diff.added_components], ["移除器件", diff.removed_components],
    ["新增网络", diff.added_nets], ["移除网络", diff.removed_nets]
  ].filter(([, items]) => items?.length);
  const labels = {value:"规格",name:"名称",lcsc_part:"立创料号",manufacturer_part:"厂家型号",jlcpcb_part_class:"库别"};
  const audit = (result.electrical_audits || []).find(a => a.check.includes("语义") || a.check.includes("分压目标"));
  const unchanged = !total && !widened.length && !other.length && !diff.board_outline_changed;
  const passedTitle = audit?.check.includes("分压目标") ? "空载标称值达标" :
    unchanged ? "执行完成，工程未改动" : "复核通过";
  const view = S.showingBaseline ? "改版前基线" : S.loadedProjectDir ? "工作副本" : "原始工程";
  host.innerHTML = `<div class="eyebrow">本次执行 · 画布显示${view}</div>
    <h3>${ok ? passedTitle : result.rollback_verified ? "已回滚，摘要一致" : "未通过，请检查日志"}</h3>
    ${ok && unchanged && result.plan?.summary ? '<p>' + esc(result.plan.summary) + '</p>' : ""}
    ${(result.plan?.validation_errors || []).map(msg => '<div class="summary-box crit">' + esc(msg) + '</div>').join("")}
    <p>${ok ? "实际改动" : "尝试改动（未采纳）"} · ${total} 个器件 · ${widened.length} 条加宽网络${diff.board_outline_changed ? " · 板框变动" : ""}</p>
    ${violations.map(v => `<div class="summary-box crit"><b>${esc(v.target)}${v.delta_mil != null ? " · " + esc(v.delta_mil) + " mil" : ""}</b><br>${esc(v.detail)}</div>`).join("")}
    ${moved.map(m => `<div class="change">${refLink(m.designator)} <div>位移 ${m.delta_mil} mil · 角度 ${m.before_angle}° → ${m.after_angle}° · 层 ${m.before_layer} → ${m.after_layer}</div></div>`).join("")}
    ${other.map(([label,items]) => `<p>${label}　${esc(items.join(" · "))}</p>`).join("")}
    ${ok && mods.length && S.healedOverview ? `<div class="delta">
      <label><input id="diff-layer" type="checkbox" ${S.diffVisible ? "checked" : ""}> 标记改动</label>
      <span>规格 ${specs}</span><span>其他 ${mods.length - specs}</span></div>` : ""}
    ${audit ? '<div class="summary-box">' + esc(audit.detail) + '</div>' : ""}
    ${S.healedOverview ? '<button id="review-swap">' + (S.showingBaseline ? "查看改版后" : "对照原始基线") + '</button>' : ""}
    ${mods.map(m => `<div class="change">${refLink(m.designator)}<div>${Object.entries(m.changes || {}).filter(([key]) => key !== "name" || !m.changes.value).map(([k,v]) => `<div><small>${esc(labels[k] || k)}</small> ${esc(v[0] ?? "—")} → <b>${esc(v[1] ?? "—")}</b></div>`).join("")}</div></div>`).join("")}
    ${widened.map(w => `<div class="change">${netLink(w.net_name)} <div>${w.min_width_before_mil} → <b>${w.min_width_after_mil} mil</b> · ${w.segments_widened} 段</div></div>`).join("")}
    ${result.rollback_triggered ? '<details><summary>回滚文件摘要</summary>' + Object.entries(result.sha256_before || {}).map(([path,hash]) => `<p>${esc(path)} · ${hash === result.sha256_after?.[path] ? "一致" : "待核对"}<br>${esc(hash)}<br>${esc(result.sha256_after?.[path] ?? "缺失")}</p>`).join("") + '</details>' : ""}`;
}

reviewEl("review-host").addEventListener("change", e => {
  if (e.target.id !== "diff-layer") return;
  S.diffVisible = e.target.checked;
  if (S.viewMode === "3d") refresh3D();
  else if (S.viewMode !== "pcb") switchView("pcb");
  else drawPcb();
});
reviewEl("review-host").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.ref) locate(b.dataset.ref);
  if (b.dataset.net) { fitBoardToCanvas(); focusOnNets([b.dataset.net]); }
  if (b.id === "review-swap") {
    showInspection(false);
    switchRevisionView(!S.showingBaseline);
  }
});
reviewEl("replay-open").addEventListener("click", async () => {
  if (S.running) return;
  if (S.activeCaseId !== exampleId || S.lastRun) {
    if (S.lastRun && !confirm("切换到离线样例会清空当前面板。生成的工作副本仍保留。继续？")) return;
    await selectCase(exampleId, true);
  }
  if (S.activeCaseId === exampleId && S.baselineOverview) { switchView("pcb"); openReview(); }
});
reviewEl("quote-export").onclick = () => document.querySelector('[data-export="report"]').click();
for (const id of ["rate","free"]) reviewEl(id).addEventListener("input",quoteChanged);
document.querySelectorAll(".tab-btn").forEach(b => b.addEventListener("click", () => {
  document.querySelector(".ins-body").scrollTop = 0;
}));
reviewEl("find-form").addEventListener("submit", e => {
  e.preventDefault();
  const input = reviewEl("find-part");
  const status = reviewEl("find-status");
  const q = input.value.trim().toUpperCase();
  const parts = S.overview?.pcb_components || [];
  if (!q) { input.focus(); return; }
  const ref = parts.find(c => c.designator.toUpperCase() === q);
  const same = parts.filter(c => c.lcsc_part?.toUpperCase() === q);
  const net = parts.flatMap(c => c.nets || []).find(n => n.toUpperCase() === q);
  if (ref) { locate(ref.designator); status.textContent = ref.designator + " · " + ref.value; }
  else if (same.length) {
    const idx = (same.findIndex(c => c.designator === S.selectedDes) + 1) % same.length;
    locate(same[idx].designator);
    status.textContent = same[idx].designator + " · " + (idx+1) + "/" + same.length + "　回车切换";
  } else if (net) { fitBoardToCanvas(); focusOnNets([net]); status.textContent = "已高亮 " + net; }
  else status.textContent = "未找到匹配项";
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    mask.classList.remove("open");
    reviewEl("board-picker").classList.remove("open");
    reviewEl("export-pop").classList.remove("open");
    return;
  }
  if (e.key === "/" && !mask.classList.contains("open") && !e.target.closest("input,textarea,select,[contenteditable]")) {
    e.preventDefault(); showInspection(false); reviewEl("find-part").select();
  }
});

let dividerVersion = 0;
function clearDivider() {
  ++dividerVersion;
  reviewEl("tap-answer").textContent = "";
  reviewEl("tap-apply").hidden = true;
  reviewEl("tap-apply").onclick = null;
}
function resetDivider(ov) {
  clearDivider();
  const selector = reviewEl("tap-net"), lab = reviewEl("divider-lab");
  selector.replaceChildren();
  reviewEl("divider-form").reset();
  const counts = new Map();
  for (const c of ov?.pcb_components || []) {
    if (!/^R\d+$/i.test(c.designator)) continue;
    for (const n of c.nets || []) counts.set(n,(counts.get(n)||0)+1);
  }
  for (const [n,count] of counts) {
    if (count===2 && !/^(GND|VDD|VCC|VIN)$/i.test(n)) selector.add(new Option(n,n));
  }
  lab.hidden = !selector.options.length;
  lab.open = !!S.customProjectDir && selector.options.length===1;
}
reviewEl("divider-form").oninput = clearDivider;
reviewEl("divider-form").onsubmit = async event => {
  event.preventDefault();
  clearDivider();
  const version = dividerVersion, answer = reviewEl("tap-answer");
  const instruction = "输入 " + reviewEl("tap-vin").value + " V，输出 " + reviewEl("tap-net").value +
    " 空载需要 " + reviewEl("tap-target").value + " V ±" + reviewEl("tap-tol").value + "%，只允许修改一个电阻。";
  answer.textContent = "正在检查网络和阻值…";
  try {
    const report = await fetchJson("/api/project/divider", {
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({instruction,case_id:S.activeCaseId,project_dir:S.customProjectDir||null})
    });
    if (version!==dividerVersion) return;
    const next = report.candidate;
    answer.textContent = report.upper+" / "+report.lower+" · 当前 "+report.output_v.toFixed(4)+" V。"+
      (next ? "建议 "+next.designator+" 改为 "+next.value+"Ω，预计 "+next.output_v.toFixed(4)+" V。" : "已满足目标。") + report.assumption;
    const limits = (next || report).tolerance_example;
    answer.textContent += (next ? "改后" : "当前") + "若两阻各 ±1%，输出范围 " +
      limits.min_v.toFixed(4) + " 至 " + limits.max_v.toFixed(4) + " V，" +
      (limits.meets_target ? "在目标内。" : "存在超差风险。");
    if (!next) return;
    const apply=reviewEl("tap-apply");
    apply.hidden=false;
    apply.onclick=()=>{
      if (S.running || version!==dividerVersion || S.overview!==S.baselineOverview) return;
      reviewEl("inp-instruction").value=instruction;
      reviewEl("task-preview").textContent=instruction;
      reviewEl("inp-targets").value=[report.upper,report.lower].join(",");
      reviewEl("btn-run").textContent="运行分压改版";
      refreshImpact();
      locate(next.designator);
      apply.hidden=true;
    };
  } catch(e) {
    if (version===dividerVersion) answer.textContent=e.message;
  }
};
