/* 目标改版工作单：支持真大模型多轮工具规划 + 项目独立确定性复算双检 + 人工确认写入副本。 */
const ecoOrder = (() => {
  const el = id => document.getElementById(id);
  const root = el("order"), launch = el("order-open");
  const rounded = n => Number(n.toPrecision(5));
  const ohm = v => v >= 1000 ? rounded(v / 1000) + " kΩ" : rounded(v) + " Ω";
  const volts = v => v.toFixed(3);
  let rows = [], seq = 0, example = false, activeAbort = null;
  const alive = n => n === seq && !root.hidden;
  const post = (url, body) => fetchJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const planRule = body => post("/api/project/divider/adc", body);

  function engineInfo() {
    const isLlm = el("sel-engine")?.value === "custom";
    const provider = el("llm-provider")?.value || "deepseek";
    const spec = typeof getSelectedProviderSpec === "function" ? getSelectedProviderSpec() : null;
    const model = el("llm-model")?.value.trim() || spec?.effective_model || "未指定模型";
    const apiKey = el("llm-key")?.value.trim() || null;
    const baseUrl = el("llm-url")?.value.trim() || null;
    return {
      isLlm,
      provider,
      model,
      apiKey,
      baseUrl,
      label: isLlm ? `AI Agent · ${model}` : "离线确定性规则",
    };
  }

  function engineBannerHtml() {
    const info = engineInfo();
    return `<div class="ord-engine ${info.isLlm ? "is-llm" : "is-rule"}" id="ord-engine-bar">
      <div class="ord-engine-l">
        <i class="ord-dot"></i>
        <b title="${esc(info.label)}">${esc(info.label)}</b>
      </div>
      <button type="button" id="ord-switch-engine">${info.isLlm ? "切换模型 ⚙" : "启用大模型 ⚙"}</button>
    </div>`;
  }

  function wireEngineButton() {
    const btn = el("ord-switch-engine");
    if (!btn) return;
    btn.onclick = () => {
      if (S.running) return;
      el("btn-open-settings")?.click();
    };
  }

  function refreshEngine() {
    if (root.hidden) return;
    const bar = el("ord-engine-bar");
    if (bar) {
      bar.outerHTML = engineBannerHtml();
      wireEngineButton();
    }
    const submitBtn = el("ord-submit-btn");
    if (submitBtn && !submitBtn.disabled) {
      submitBtn.innerHTML = engineInfo().isLlm ? "AI Agent 规划并复核 <span>→</span>" : "计算可行方案 <span>→</span>";
    }
  }

  function close() {
    seq++;
    if (activeAbort) { try { activeAbort.abort(); } catch {} activeAbort = null; }
    document.body.classList.remove("ordering");
    root.hidden = true;
    root.replaceChildren();
    launch.textContent = "目标改版";
  }

  function clear() {
    close();
    launch.hidden = true;
    rows = [];
  }

  function ready(ov) {
    rows = (ov.divider_scan?.rows || []).filter(r => r.status !== "review");
    launch.hidden = !rows.length;
    const query = new URLSearchParams(location.search);
    example = /(?:^|[\\/])eval[\\/]LoadTap-checked$/i.test(S.customProjectDir || "");
    if (example && query.get("flow") === "eco" && launch.dataset.opened !== "1") {
      launch.dataset.opened = "1";
      open();
    }
  }

  function head(stage, title) {
    return `<div class="ord-head"><span><i></i> ECO 工作单</span><button type="button" id="ord-close">返回检查 ↗</button></div>
      ${engineBannerHtml()}
      <div class="ord-steps">${["设定目标", "决策与复算", "确认写入"].map((s, i) => `<span class="${i <= stage ? "lit" : ""}">0${i + 1}　${s}</span>`).join("")}</div>
      <h2>${title}</h2>`;
  }

  function paint(html) {
    root.innerHTML = html + '<div id="ord-error" role="alert"></div>';
    root.scrollTop = 0;
    el("ord-close").onclick = () => { if (!S.running) close(); };
    wireEngineButton();
  }

  function fail(n, msg, offerSettings = false) {
    if (!alive(n)) return;
    if (el("ord-log") || el("ord-trace-list")) {
      const h2 = root.querySelector("h2");
      if (h2) h2.textContent = "已中止 · 请核查";
    }
    const errEl = el("ord-error");
    errEl.textContent = msg;
    if (offerSettings) {
      const row = document.createElement("div");
      row.className = "ord-btn-row";
      row.innerHTML = `<button type="button" class="ord-secondary" id="ord-err-settings">打开模型设置 ⚙</button>`;
      errEl.append(row);
      el("ord-err-settings").onclick = () => el("btn-open-settings")?.click();
    }
    el("ord-close").disabled = false;
    errEl.scrollIntoView({ block: "nearest" });
  }

  function locate(ref) {
    S.selectedDes = ref;
    S.selectedNets = [];
    el("comp-card").classList.remove("open");
    if (S.viewMode === "3d") refresh3D(true);
    else focusOnDesignator(ref);
  }

  function field(name, label, unit, v) {
    return `<label>${label}<span><input type="number" name="${name}" value="${v}" min="0.000001" step="any" required>${unit}</span></label>`;
  }

  function open(saved) {
    if (!rows.length || S.running || !S.overview) return;
    ++seq;
    if (activeAbort) { try { activeAbort.abort(); } catch {} activeAbort = null; }
    if (S.loadedProjectDir && !S.showingBaseline) switchRevisionView(true);
    document.body.classList.add("ordering");
    root.hidden = false;
    showInspection(true);
    launch.textContent = "退出工作单";
    const info = engineInfo();
    paint(head(0, "设定改版目标") +
      `<p>${example ? "LoadTap 验证板 · 调整约束即可实测 AI 选工具、独立复算与嘉立创联动。" : "按当前工程基线计算，绝不覆盖原工程文件。"}</p>
      <form id="ord-form">
      <div class="ord-fields">
        <label>采样网络<select name="tap" required></select></label>
        <label>固定负载<select name="load" required></select></label>
        ${field("vin", "输入电压", "V", example ? 5 : "")}
        ${field("target", "输出目标", "V", example ? 2 : "")}
        ${field("percent", "允许偏差", "%", example ? 2 : "")}
        ${field("acquisition_ns", "采集时间", "ns", example ? 600 : "")}
      </div>
      <div class="ord-note-field">
        <label for="ord-goal-note">补充工程意图（可选 · 传递给 AI Agent 参考）</label>
        <input id="ord-goal-note" name="goal_note" type="text" placeholder="例：保持负载 R45 不动，只替换一颗 E24 电阻，不满足 0.5 LSB 则拒绝改版" value="${esc(saved?.goal_note || "")}" />
      </div>
      <details id="ord-params"><summary>ADC 参数与电阻公差</summary><div class="ord-fields">
        ${field("bits", "分辨率", "bit", 12)}${field("reference_v", "参考电压", "V", 3.3)}
        ${field("sample_pf", "采样电容", "pF", 12)}${field("switch_ohm", "开关电阻", "Ω", 1000)}
        ${field("resistor_pct", "默认电阻公差", "%", 1)}
      </div></details>
      <div class="ord-rule">只换一颗 E24 电阻 · 三步透明门禁：<b>模型选工具 → 独立物理复算 → 人工确认写入</b><br>模型调用失败时立即停机报错，绝不静默降级冒充大模型</div>
      <button class="ord-primary" id="ord-submit-btn">${info.isLlm ? "AI Agent 规划并复核" : "计算可行方案"} <span>→</span></button>
      </form>`);
    const form = el("ord-form"), controls = form.elements;
    for (const r of rows) controls.tap.add(new Option(r.tap, r.tap));
    if (saved) for (const [k, v] of Object.entries(saved)) if (controls[k] && k !== "load") controls[k].value = v;
    function populate() {
      const row = rows[controls.tap.selectedIndex];
      const choices = row.load_choices || [];
      controls.load.replaceChildren(new Option(choices.length ? "请选择" : "无板载负载", ""));
      controls.load.disabled = !choices.length;
      for (const ref of choices) controls.load.add(new Option(ref, ref));
      if (saved?.load_ref && saved.tap === row.tap) controls.load.value = saved.load_ref;
      else if (example && row.tap === "MON_OUT" && choices.includes("R45")) controls.load.value = "R45";
    }
    controls.tap.onchange = populate;
    populate();
    form.addEventListener("invalid", e => { if (e.target.closest("details")) el("ord-params").open = true; }, true);
    form.onsubmit = async e => {
      e.preventDefault();
      const n = ++seq;
      const body = S.customProjectDir ? { project_dir: S.customProjectDir } : { case_id: S.activeCaseId };
      for (const [key, val] of new FormData(form)) {
        if (key === "load") { if (val) body.load_ref = val; }
        else if (key === "goal_note") { if (val.trim()) body.goal_note = val.trim(); }
        else body[key] = key === "tap" ? val : Number(val);
      }
      const infoNow = engineInfo();
      if (infoNow.isLlm) {
        if (typeof validateApiKeyNotUrl === "function" && !validateApiKeyNotUrl()) {
          fail(n, "API Key 格式异常（误填了 URL 或套餐密钥），请在模型设置中修正。", true);
          return;
        }
        await runLlmPlanStream(n, body, infoNow);
      } else {
        for (const item of form.elements) item.disabled = true;
        try {
          const adcBody = { ...body };
          delete adcBody.goal_note;
          const data = await planRule(adcBody);
          if (alive(n)) review(body, data, null);
        } catch (err) {
          if (alive(n)) { open(body); fail(seq, "请检查参数或网络。" + err.message); }
        }
      }
    };
  }

  async function runLlmPlanStream(n, body, info) {
    if (activeAbort) { try { activeAbort.abort(); } catch {} }
    const ctrl = new AbortController();
    activeAbort = ctrl;
    paint(head(1, "AI Agent 自主调研中") +
      `<p>正在由 <b>${esc(info.model)}</b> 自主调用工程工具并接受独立物理引擎复算…</p>
      <div class="ord-trace">
        <div class="ord-trace-hd"><span>大模型工具调用与实测轨迹</span><span id="ord-trace-cnt">0 步</span></div>
        <ol class="ord-trace-list" id="ord-trace-list"></ol>
      </div>
      <button type="button" id="ord-cancel" class="ord-back">取消并返回修改目标</button>`);
    el("ord-cancel").onclick = () => { try { ctrl.abort(); } catch {} open(body); };

    let stepCount = 0;
    const appendTrace = (title, detail) => {
      if (!alive(n)) return;
      const ul = el("ord-trace-list");
      if (!ul) return;
      const li = document.createElement("li");
      li.className = "ord-trace-item";
      li.innerHTML = `<code>${esc(title)}</code><span>${esc(detail)}</span>`;
      ul.append(li);
      const cnt = el("ord-trace-cnt");
      if (cnt && stepCount > 0) cnt.textContent = `${stepCount} 步`;
    };

    const reqPayload = {
      ...body,
      provider: info.provider,
      model: info.model || null,
      custom_api_key: info.apiKey,
      custom_base_url: info.baseUrl,
    };

    try {
      const resp = await fetch("/api/eco/order-plan/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(reqPayload),
        signal: ctrl.signal,
      });
      if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try { const j = await resp.json(); detail = j.detail || detail; } catch {}
        throw new Error(detail);
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder("utf-8");
      let buf = "";
      let gotTerminal = false;

      const handleBlock = blk => {
        if (!blk.trim() || !alive(n)) return;
        let evName = "message", lines = [];
        for (const ln of blk.split(/\r?\n/)) {
          if (ln.startsWith(":")) continue;
          if (ln.startsWith("event:")) evName = ln.slice(6).trim();
          else if (ln.startsWith("data:")) lines.push(ln.slice(5).trim());
        }
        const raw = lines.join("\n");
        if (!raw) return;
        const data = JSON.parse(raw);
        if (evName === "tool_event") {
          if (data.phase === "started" || data.phase === "verifying") {
            appendTrace(data.phase === "started" ? "INIT · 连接模型通道" : "GATE · 独立物理交叉复算", data.message || "");
          } else if (data.phase === "tool_call") {
            stepCount += 1;
            const argsTxt = JSON.stringify(data.arguments || {});
            appendTrace(`#${data.step} ${data.tool}(${argsTxt.length > 72 ? argsTxt.slice(0, 72) + "…" : argsTxt})`, data.result_summary || "");
          }
        } else if (evName === "result") {
          gotTerminal = true;
          review(body, data.solver, data);
        } else if (evName === "error") {
          gotTerminal = true;
          throw new Error(data.message || "大模型规划失败");
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const parts = buf.split(/\r?\n\r?\n/);
        buf = parts.pop() || "";
        for (const p of parts) handleBlock(p);
      }
      if (buf.trim()) handleBlock(buf);
      if (!gotTerminal && alive(n)) {
        throw new Error("大模型规划流提前中断，未收到完整结果（不会静默回退为本地规则）。");
      }
    } catch (err) {
      if (err?.name === "AbortError") return;
      if (alive(n)) {
        fail(n, "AI Agent 规划中止（绝不静默降级为本地规则）：" + (err?.message || String(err)), true);
      }
    } finally {
      if (activeAbort === ctrl) activeAbort = null;
    }
  }

  function graph(b, q, readback) {
    const v = q.current, next = readback?.current || q.candidate;
    const lo = b.target * (1 - b.percent / 100), hi = b.target * (1 + b.percent / 100);
    const left = Math.min(lo, v.min_v, next?.min_v ?? lo), right = Math.max(hi, v.max_v, next?.max_v ?? hi);
    const x = n => 6 + 88 * (n - left) / Math.max(right - left, 1e-10);
    const bar = (state, y, color) => `<line x1="${x(state.min_v)}%" y1="${y}" x2="${x(state.max_v)}%" y2="${y}" stroke="${color}" stroke-width="7" stroke-linecap="round"/>
        <circle cx="${x(state.output_v)}%" cy="${y}" r="6" stroke="white" stroke-width="2" fill="${color}"/>`;
    return `<div class="ord-graph">
      <div class="ord-pair"><span>原设计<b>${volts(v.output_v)}<small> V</small></b></span>
      ${next ? `<span class="ord-next">${readback ? "回读复算" : "候选估算"}<b>${volts(next.output_v)}<small> V</small></b></span>` : ""}</div>
      <svg width="100%" height="67" role="img" aria-label="电压公差范围与绿色目标区">
        <rect x="${x(lo)}%" y="1" width="${x(hi) - x(lo)}%" height="64" fill="#cdf4df" rx="3"/>
        <path d="M0,33 H900" stroke="#becdc8" stroke-dasharray="3 5"/>
        ${bar(v, 18, "#bb5029")}${next ? bar(next, 49, "#04765c") : ""}
      </svg>
      <div class="ord-small">绿色目标区　${volts(lo)} – ${volts(hi)} V</div>
    </div>`;
  }

  function llmEvidenceHtml(llmRes) {
    if (!llmRes) {
      return `<div class="ord-verify ok"><div class="ord-verify-title"><span>离线确定性物理引擎复算</span><span class="ord-verify-meta">未调用大模型</span></div>枚举全部 E24 候选电阻并校核直流公差与 RC 采样残差。</div>`;
    }
    const ok = Boolean(llmRes.verified_match);
    const traceItems = (llmRes.tool_trace || []).map(t => {
      const a = JSON.stringify(t.arguments || {});
      return `<li class="ord-trace-item"><code>#${t.step} ${esc(t.tool)}(${esc(a.length > 68 ? a.slice(0, 68) + "…" : a)})</code><span>${esc(t.result_summary || "")}</span></li>`;
    }).join("");
    const reasoning = llmRes.llm_proposal?.reasoning || llmRes.llm_proposal?.summary || "";
    return `<div class="ord-verify ${ok ? "ok" : "fail"}">
        <div class="ord-verify-title">
          <span>${ok ? "✓ 大模型提案与独立复算一致" : "✕ 独立物理复核拦截"}</span>
          <span class="ord-verify-meta">${esc(llmRes.model)} · ${(llmRes.duration_ms / 1000).toFixed(1)}s · ${(llmRes.tool_trace || []).length} 次工具</span>
        </div>
        <div>${esc(llmRes.verification_message || "")}</div>
      </div>
      ${traceItems ? `<details class="ord-trace" open><summary class="ord-trace-hd" style="cursor:pointer;"><span>大模型自主工具调用轨迹</span><span>${(llmRes.tool_trace || []).length} 步</span></summary><ol class="ord-trace-list">${traceItems}</ol></details>` : ""}
      ${reasoning ? `<div class="ord-reason"><strong>大模型工程推导依据</strong>${esc(reasoning)}</div>` : ""}`;
  }

  function review(b, q, llmRes) {
    const c = q.candidate;
    const solverCan = q.decision === "propose" && c && q.feasible === 1 && !q.unchecked_refs.length;
    const can = llmRes ? Boolean(llmRes.can_apply && llmRes.verified_match && solverCan) : solverCan;
    const ref = c?.designator, old = q.upper === ref ? q.upper_ohm : q.lower_ohm;
    const title = llmRes && !llmRes.verified_match
      ? "复核拦截 · 拒绝写入"
      : q.decision === "keep"
        ? "现有设计满足目标"
        : !c
          ? "无解 · 拒绝盲改"
          : can
            ? "只需调整一颗电阻"
            : "请先人工复核";
    paint(head(1, title) +
      `<p>${esc(b.tap)}　/　${b.vin} V → ${b.target} V ±${b.percent}% · ${b.acquisition_ns} ns</p>` +
      llmEvidenceHtml(llmRes) +
      graph(b, q) +
      (c ? `<button class="ord-diff" id="ord-locate"><b>${esc(ref)} ↗</b>${ohm(old)}　→　<strong>${ohm(c.ohm)}</strong></button>` : "") +
      `<div class="ord-rule">筛选 ${q.checked} 种替换　·　${q.feasible} 种可行　·　当前残差 ${q.current.sampling.error_lsb.toFixed(3)} LSB${c ? ` → ${c.sampling.error_lsb.toFixed(3)} LSB` : ""}<br>${b.load_ref ? "固定 " + esc(b.load_ref) + "　·　" : ""}${b.acquisition_ns} ns 采集窗口${q.unchecked_refs.length ? "　·　存在未核对位号" : ""}</div>
      ${can ? `<label class="ord-live"><input type="checkbox" id="ord-live">联动本机嘉立创 EDA，同步 PCB 并执行双端 DRC</label>
      <button class="ord-primary" id="ord-apply">人工确认并写入工作副本 <span>→</span></button>` : ""}
      <button id="ord-back" class="ord-back">调整目标</button>`);
    el("ord-back").onclick = () => open(b);
    if (c) { el("ord-locate").onclick = () => locate(ref); if (!compactLayout.matches) locate(ref); }
    if (can) el("ord-apply").onclick = () => apply(b, q, el("ord-live").checked, llmRes);
  }

  async function apply(b, q, live, llmRes) {
    if (S.running) return;
    const n = ++seq, c = q.candidate, ref = c.designator;
    const useLlm = Boolean(llmRes && engineInfo().isLlm);
    paint(head(2, "正在执行与复核") +
      `<p>${useLlm ? `AI Agent (${esc(llmRes.model)}) 经确认写入 · 仅修改独立副本` : "离线确定性规则执行 · 仅修改独立副本"}</p>
      <h3>${esc(ref)}　→　${ohm(c.ohm)}</h3>
      <ol id="ord-log" aria-live="polite"></ol>`);
    el("ord-close").disabled = true;
    function log(s) {
      if (!alive(n)) return;
      const row = document.createElement("li");
      row.textContent = s;
      const list = el("ord-log");
      list.append(row);
      if (list.children.length > 7) list.firstChild.remove();
    }
    log("重新核对原工程与物理约束");
    try {
      const adcBody = { ...b };
      delete adcBody.goal_note;
      const fresh = await planRule(adcBody);
      if (!alive(n)) return;
      if (JSON.stringify(q) !== JSON.stringify(fresh)) throw Error("原始条件已变化，请重新计算。");
      if (live) log("将使用本机嘉立创 EDA 同步 PCB 并验证双端 DRC");
      const r = await runWorkflow({
        live,
        ref,
        useLlm,
        instruction: `请仅将电阻 ${ref} 的阻值修改为 ${c.ohm}R（保持其余器件与封装位姿绝对锁定，不改动其他器件）。`,
        event: e => log(e.message),
      });
      if (!alive(n)) return;
      if (!r || r.status !== "PASSED" || r.rollback_triggered || S.loadedProjectDir !== r.work_project_dir || !r.work_project_dir)
        throw Error("未获得可复核的工作副本，请返回执行日志检查。");
      const cv = r.client_verify || {}, pins = cv.netlist_check || {};
      const liveOk = Boolean(
        live && r.verification?.code === "LIVE_VERIFIED" && cv.executed_live && cv.pcb_imported &&
        cv.sch_drc_passed && cv.pcb_drc_passed && pins.pins_match && pins.matched
      );
      if (live && !liveOk) {
        throw Error("副本已生成，但嘉立创桌面同步、双端 DRC 或联网引脚验证未全部通过，请返回执行日志核查。");
      }
      if (!live) {
        throw Error("副本已生成（仅静态模式），尚缺嘉立创桌面同步与逐脚网表验证，请勿直接下单。");
      }
      const check = await planRule({ ...adcBody, case_id: null, project_dir: r.work_project_dir });
      if (!alive(n)) return;
      const diff = r.eco_diff?.modified_components || [];
      if (check.decision !== "keep" || (check.upper === ref ? check.upper_ohm : check.lower === ref ? check.lower_ohm : null) !== c.ohm ||
        !diff.some(p => p.designator === ref && p.changes?.value) || diff.some(p => p.designator !== ref) || r.eco_diff?.widened_net_tracks?.length)
        throw Error("副本回读与单阻方案不符，请对照变更单。");
      const mr = S.overview.material_review;
      const execModel = r.plan?.model || (useLlm ? llmRes.model : "rule-engine-v1");
      paint(head(2, "已同步嘉立创并回读 ✓") +
        `<p>${esc(ref)}　·　${ohm(c.ohm)}　/　执行引擎：${esc(execModel)}　/　原工程保留</p>` +
        graph(b, q, check) +
        `<dl class="ord-facts">
          <div><dt>原理图 / PCB DRC</dt><dd>${cv.sch_drc_count} / ${cv.pcb_drc_count} 项</dd></div>
          <div><dt>联网引脚逐脚匹配</dt><dd>${pins.matched} / ${pins.matched} 个</dd></div>
          <div><dt>采集误差实算</dt><dd>${check.current.sampling.error_lsb.toFixed(3)} LSB</dd></div>
        </dl>
        ${mr?.missing_codes.length || mr?.unknown_packages.length ? `<div class="material-note">下单前需人工核对 · ${mr.missing_codes.length} 个位号缺料号，${mr.unknown_packages.length} 个封装名待确认</div>` : ""}
        <div class="ord-files">${[["bom.csv", "BOM"], ["cpl.csv", "CPL"], ["report.html", "签核报告"]].map(([path, label]) => `<a download href="/api/project/export/${path}?${projectQueryParam(r.work_project_dir)}">${label} ↓</a>`).join("")}</div>
        <button id="ord-back" class="ord-back">重新评估原工程</button>`);
      el("ord-back").onclick = () => open(b);
      if (!compactLayout.matches) locate(ref);
    } catch (e) {
      fail(n, e.message);
    }
  }

  launch.onclick = () => {
    if (root.hidden) open();
    else if (!S.running && !el("ord-close")?.disabled) close();
  };
  return { ready, clear, refreshEngine };
})();
