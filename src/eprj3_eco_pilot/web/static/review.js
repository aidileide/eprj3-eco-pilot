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
      const revised = !!S.loadedProjectDir && !S.showingBaseline && !!S.healedOverview;
      const label = revised ? "改版后仍可省" : "预计节省";
      out.innerHTML = `<span>${revised ? "工作副本" : "原始基线"} · ${bill.groups} 组扩展料 · 可替换 ${bill.replacements} 组</span>
        <div>${money(bill.before_fen)} → ${money(bill.after_fen)}</div><b>${label} ${money(bill.savings_fen)}</b>`;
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
  const scope = result.verification || {};
  const passedTitle = scope.title || (unchanged ? "执行完成，工程未改动" : "工作副本已生成");
  const needsCheck = ["SYNC_REQUIRED", "LIVE_PARTIAL"].includes(scope.code);
  const view = S.showingBaseline ? "改版前基线" : S.loadedProjectDir ? "工作副本" : "原始工程";
  host.innerHTML = `<div class="eyebrow">本次执行 · 画布显示${view}</div>
    <h3>${ok ? esc(passedTitle) : result.rollback_verified ? "已回滚，摘要一致" : "未通过，请检查日志"}</h3>
    ${scope.detail ? `<div class="summary-box ${needsCheck ? "warn" : ""}" data-review-scope="${esc(scope.code || "")}">${esc(scope.detail)}</div>` : ""}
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
const samplingFields = {bits:"tap-bits", reference_v:"tap-vref", sample_pf:"tap-cap",
  switch_ohm:"tap-switch", acquisition_ns:"tap-window"};
const samplingExample = {bits:12, reference_v:3.3, sample_pf:12, switch_ohm:1000, acquisition_ns:500};
function clearDivider() {
  ++dividerVersion;
  reviewEl("tap-answer").textContent = "";
  reviewEl("tap-sampling-card").hidden = true;
  reviewEl("tap-sampling-card").replaceChildren();
  for (const id of ["tap-apply","tap-spice","tap-transient"]) {
    reviewEl(id).hidden = true;
    reviewEl(id).onclick = null;
  }
}
function showTapTrace(host, trace) {
  const panel = document.createElement("section");
  panel.className = "tap-trace";
  function group(entry, title) {
    const head = document.createElement("strong");
    head.textContent = title + " · " + entry.net + " · " + entry.total + " 个焊盘";
    panel.append(head);
    const pins = document.createElement("div");
    for (const pin of entry.pins) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ref" + (pin.leg ? " leg" : "");
      b.textContent = (pin.ref || "无位号") + "." + (pin.pad || "?");
      b.disabled = !pin.ref;
      if (pin.ref) {
        b.title = "在电路板上定位 " + pin.ref;
        b.onclick = () => locate(pin.ref);
      }
      pins.append(b);
    }
    if (entry.omitted) pins.append("另有 " + entry.omitted + " 个焊盘未展开");
    panel.append(pins);
  }
  group(trace.direct, "直接相连");
  for (const n of trace.adjacent) group(n, "经 " + n.via.join("、") + " 相邻");
  panel.append("点击位号定位器件。相邻网络不代表信号方向。");
  host.append(panel);
}

function resetDivider(ov) {
  clearDivider();
  const selector = reviewEl("tap-net"), lab = reviewEl("divider-lab");
  selector.replaceChildren();
  reviewEl("divider-form").reset();
  reviewEl("tap-adc").classList.remove("example");
  const scan = ov?.divider_scan;
  const rows = scan?.rows || [];
  const evidence = reviewEl("tap-evidence");
  evidence.replaceChildren();
  for (const row of rows) {
    selector.add(new Option(row.tap,row.tap));
  }
  function selectTap() {
    clearDivider();
    const row = rows[selector.selectedIndex];
    const blocked = row?.status === "review";
    const three = row?.load_choices.length === 2;
    const mode = reviewEl("tap-mode"), load = reviewEl("tap-load");
    mode.value = three || blocked ? "dc" : "nominal";
    mode.options[0].disabled = three;
    load.replaceChildren();
    if (three) {
      load.add(new Option("请选择位号", ""));
      for (const ref of row.load_choices) load.add(new Option(ref, ref));
    } else {
      load.add(new Option("空载", "none"));
      load.add(new Option("外接电阻", "external"));
    }
    const form = reviewEl("divider-form");
    form.classList.toggle("tap-blocked", blocked);
    form.querySelector('button[type="submit"]').disabled = blocked;
    for (const id of ["tap-vin","tap-target","tap-tol","tap-mode"]) reviewEl(id).disabled = blocked;
    evidence.replaceChildren();
    if (row) {
      const note = document.createElement("div");
      note.textContent = "扫描 " + scan.scanned_nets + " 个焊盘网络 · " + rows.length +
        " 个候选 · " + (scan.counts.review || 0) + " 个待复核";
      evidence.append(note);
      const refs = document.createElement("div");
      for (const [ref, far] of Object.entries(row.branches)) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "ref";
        b.textContent = ref + " → " + (far.join(" / ") || "未知");
        b.onclick = () => locate(ref);
        refs.append(b);
      }
      evidence.append(refs);
      const reason = document.createElement("div");
      reason.className = blocked ? "tap-warning" : "";
      reason.textContent = blocked ? "暂停试算。" + row.reasons.join("。") :
        three ? "两臂并联接地，请指定固定负载。" : "仅发现分压结构，请确认外接负载。";
      if (three && !blocked) reason.id = "tap-load-note";
      evidence.append(reason);
      if (blocked && row.trace) showTapTrace(evidence, row.trace);
    }
    syncDCFields();
  }
  selector.onchange = selectTap;
  selectTap();
  lab.hidden = !selector.options.length;
  lab.open = !!S.customProjectDir && selector.options.length===1;
}
function syncDCFields() {
  const adc = reviewEl("tap-mode").value === "adc";
  const dc = adc || reviewEl("tap-mode").value === "dc";
  const external = dc && reviewEl("tap-load").value === "external";
  reviewEl("tap-dc").hidden = !dc;
  reviewEl("tap-adc").hidden = reviewEl("tap-adc").disabled = !adc;
  reviewEl("tap-ext-wrap").hidden = !external;
  for (const id of ["tap-rpct","tap-vpct","tap-load"]) reviewEl(id).disabled = !dc;
  reviewEl("tap-ext").disabled = !external;
  const note = reviewEl("tap-load-note"), ref = reviewEl("tap-load").value;
  if (note) note.textContent = ref ? "固定负载 " + ref + "，试算时不修改此电阻。" : "两臂并联接地，请指定固定负载。";
}

function fillSamplingExample() {
  clearDivider();
  for (const [k,id] of Object.entries(samplingFields)) reviewEl(id).value = samplingExample[k];
  reviewEl("tap-adc").classList.add("example");
}
function openSamplingExample() {
  const net = reviewEl("tap-net");
  if (![...net.options].some(opt => opt.value === "MON_OUT") || S.overview !== S.baselineOverview) return;
  net.value = "MON_OUT";
  net.onchange();
  reviewEl("tap-load").value = "R45";
  if (!reviewEl("tap-load").value) return;
  reviewEl("tap-mode").value = "adc";
  syncDCFields();
  reviewEl("tap-vin").value = 5;
  reviewEl("tap-target").value = 2;
  reviewEl("tap-tol").value = 2;
  fillSamplingExample();
  showInspection(true);
  document.querySelector('.tab-btn[data-tab="pane-issues"]').click();
  reviewEl("divider-lab").open = true;
  reviewEl("divider-form").requestSubmit();
}
function bindNetlist(id, name, text) {
  const download = reviewEl(id);
  download.hidden = false;
  download.onclick = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], {type:"text/plain"}));
    link.download = name;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href), 1000);
  };
}
function showSamplingCard(report) {
  const card = reviewEl("tap-sampling-card"), state = report.current;
  const s = state.sampling, a = report.assumptions;
  const demo = reviewEl("tap-adc").classList.contains("example");
  const fmt = x => Number(x.toPrecision(6)).toString();
  const add = (tag, text, parent=card) => {
    const el = document.createElement(tag);
    el.textContent = text;
    parent.append(el);
    return el;
  };
  const risks = [];
  if (!state.worst_ok) risks.push("直流超差");
  if (!s.range_ok) risks.push("超出量程");
  if (!s.settling_ok) risks.push("采集时间不足");
  card.hidden = false;
  card.classList.toggle("risk", !!risks.length);
  const head = add("header", "");
  add("span", demo ? "ADC 示例 · 当前电路" : "ADC 估算 · 当前电路", head);
  add("b", risks.length ? risks.join(" / ") : "三项通过", head);
  const metric = add("div", "");
  add("strong", fmt(s.error_lsb) + " LSB", metric);
  add("span", "残差上限 0.5 LSB", metric);
  const track = add("div", "");
  track.className = "adc-track";
  track.setAttribute("aria-hidden", "true");
  const scale = 92 / Math.max(a.acquisition_ns, s.min_acquisition_ns);
  add("i","",track).style.width = (scale * a.acquisition_ns) + "%";
  add("b","",track).style.left = (scale * s.min_acquisition_ns) + "%";
  add("div","采集 " + fmt(a.acquisition_ns) + " ns · 至少 " + fmt(s.min_acquisition_ns) + " ns");
  add("div","直流 " + fmt(state.min_v) + " – " + fmt(state.max_v) + " V · 量程 0 – " + fmt(a.reference_v) + " V");
  if (report.candidate) add("div","下方有同时达标的单阻方案");
  const trial = (ns, label) => {
    const button = add("button",label);
    button.type = "button";
    button.onclick = () => {
      reviewEl("tap-window").value = ns;
      reviewEl("divider-form").requestSubmit();
    };
  };
  if (demo) {
    const ns = a.acquisition_ns === 500 ? 600 : 500;
    trial(ns, "对比 " + ns + " ns");
  }
  const retry = report.timing_trial;
  if (retry) {
    const change = retry.designator ? retry.designator + " 换成 " + retry.ohm + " Ω" : "保持原电阻";
    add("div", "原条件无解。若允许 " + retry.acquisition_ns + " ns，" + change +
      " 可达 " + fmt(retry.error_lsb) + " LSB。需确认芯片时序。");
    trial(retry.acquisition_ns, "试算 " + retry.acquisition_ns + " ns");
  }
  const detail = add("details","");
  add("summary","计算依据与局限",detail);
  add("div","最大源阻抗 " + fmt(s.source_max_ohm) + " Ω，时间常数 " + fmt(s.tau_ns) + " ns。",detail);
  add("div",report.scope,detail);
  reviewEl("divider-lab").scrollIntoView({block:"start",inline:"nearest"});
}

function showDCReport(report, answer) {
  const volts = v => Number(v.toPrecision(6)) + " V";
  const limits = s => volts(s.min_v) + " – " + volts(s.max_v);
  const title = document.createElement("strong");
  title.textContent = {keep:"全范围达标，无需改动", propose:"找到可行的单阻方案",
    no_solution:"当前约束下无单阻 E24 解"}[report.decision];
  title.className = report.decision === "no_solution" ? "tap-risk" : "";
  answer.replaceChildren(title);
  const line = text => {
    const row = document.createElement("div");
    row.textContent = text;
    answer.append(row);
  };
  const current = report.current, next = report.candidate;
  const {target,percent} = report.assumptions;
  const min = target * (1 - percent/100), max = target * (1 + percent/100);
  const left = Math.min(min,current.min_v,next?.min_v ?? min);
  const right = Math.max(max,current.max_v,next?.max_v ?? max);
  const span = Math.max(right-left, Number.EPSILON);
  const pos = v => (3 + 94 * (v-left)/span) + "%";
  const chart = document.createElement("div");
  chart.className = "tap-chart";
  const range = (label, state) => {
    const row = document.createElement("div");
    row.textContent = label;
    const axis = document.createElement("span");
    for (const [lo,hi,cls] of [[min,max,"band"],[state.min_v,state.max_v,state.worst_ok?"pass":"fail"]]) {
      const bar = document.createElement("i");
      bar.className = cls;
      bar.style.left = pos(lo);
      bar.style.width = (94 * (hi-lo)/span) + "%";
      axis.append(bar);
    }
    row.append(axis);
    chart.append(row);
  };
  range("当前",current);
  if (next) range("改后",next);
  answer.append(chart);
  line("目标区间（浅绿） " + volts(min) + " – " + volts(max));
  line("当前 " + volts(current.output_v) + " · " + (current.nominal_ok ? "标称达标" : "标称超差"));
  line("范围 " + limits(current) + (current.worst_ok ? " · 达标" : " · 超差"));
  if (next) {
    line("建议 " + next.designator + " → " + next.ohm + " Ω，预计 " + volts(next.output_v));
    line("改后 " + limits(next));
    const jump = document.createElement("button");
    jump.type = "button";
    jump.className = "ref";
    jump.textContent = "定位 " + next.designator;
    jump.onclick = () => locate(next.designator);
    answer.append(jump);
  }
  if (report.checked) line("已筛选 " + report.checked + " 种替换，" + (current.sampling ?
    "直流达标 " + report.dc_feasible + " 种，三项达标 " : "满足要求 ") + report.feasible + " 种。");
  if (report.locked.length) line("采购料号锁定 " + report.locked.join("、"));
  line(Object.entries(report.tolerance_pct).map(([d,t])=>d+" ±"+t+"%").join(" · "));
  if (report.unchecked_refs.length)
    line("仅据焊盘网络推算，尚未逐脚核对 " + report.unchecked_refs.join("、"));
  if (current.sampling) {
    showSamplingCard(report);
    if (next) line("改后至少 " + Number(next.sampling.min_acquisition_ns.toPrecision(6)) +
      " ns，残差 " + Number(next.sampling.error_lsb.toPrecision(6)) + " LSB。");
    line("只读 RC 估算，未运行仿真，未写入工程。");
    bindNetlist("tap-transient","adc-transient.cir",report.transient_spice);
  } else line("仅作直流估算，未运行仿真，未写入工程。");
  reviewEl("tap-spice").textContent = current.sampling ? "下载直流网表" : "下载 ngspice 网表";
  bindNetlist("tap-spice","divider-dc.cir",report.spice);
}
reviewEl("tap-example").onclick = fillSamplingExample;
reviewEl("tap-mode").onchange = syncDCFields;
reviewEl("tap-load").onchange = syncDCFields;
reviewEl("divider-form").oninput = event => {
  const input = event.target, before = input.getBoundingClientRect().top;
  clearDivider();
  if (input.closest("#tap-adc") && input.id !== "tap-window")
    reviewEl("tap-adc").classList.remove("example");
  // 收起旧结果时尽量让正在编辑的输入保持原位。
  const panel = input.closest(".ins-body");
  if (panel) panel.scrollTop += input.getBoundingClientRect().top - before;
};
reviewEl("divider-form").onsubmit = async event => {
  event.preventDefault();
  clearDivider();
  if (reviewEl("divider-form").classList.contains("tap-blocked")) return;
  const version = dividerVersion, answer = reviewEl("tap-answer");
  const instruction = "输入 " + reviewEl("tap-vin").value + " V，输出 " + reviewEl("tap-net").value +
    " 空载需要 " + reviewEl("tap-target").value + " V ±" + reviewEl("tap-tol").value + "%，只允许修改一个电阻。";
  answer.textContent = "正在检查网络和阻值…";
  try {
    const mode = reviewEl("tap-mode").value;
    if (mode === "dc" || mode === "adc") {
      const load = reviewEl("tap-load").value;
      const data = {case_id:S.customProjectDir ? null : S.activeCaseId, project_dir:S.customProjectDir||null,
        tap:reviewEl("tap-net").value, vin:+reviewEl("tap-vin").value, target:+reviewEl("tap-target").value,
        percent:+reviewEl("tap-tol").value, resistor_pct:+reviewEl("tap-rpct").value, vin_pct:+reviewEl("tap-vpct").value};
      if (load === "external") data.load_ohm = +reviewEl("tap-ext").value;
      else if (load !== "none") data.load_ref = load;
      if (mode === "adc")
        for (const [key,id] of Object.entries(samplingFields)) data[key] = +reviewEl(id).value;
      const report = await fetchJson("/api/project/divider/" + mode, {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
      });
      if (version === dividerVersion) showDCReport(report, answer);
      return;
    }
    const report = await fetchJson("/api/project/divider", {
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({instruction,case_id:S.activeCaseId,project_dir:S.customProjectDir||null})
    });
    if (version!==dividerVersion) return;
    const next = report.candidate;
    answer.textContent = report.upper+" / "+report.lower+" · 当前 "+report.output_v.toFixed(4)+" V。"+
      (next ? "建议 "+next.designator+" 改为 "+next.value+"，预计 "+next.output_v.toFixed(4)+" V。" : "已满足目标。") + report.assumption;
    const limits = (next || report).tolerance_example;
    answer.textContent += (next ? "改后" : "当前") + "上臂 ±"+limits.upper_pct+"%，下臂 ±"+limits.lower_pct+"%，输出范围 " +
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
