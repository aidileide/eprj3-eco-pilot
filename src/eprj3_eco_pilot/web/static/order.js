/* 目标改版。求解、执行和回读复用 Studio 的本地 API。 */
const ecoOrder = (() => {
  const el = id => document.getElementById(id);
  const root = el("order"), launch = el("order-open");
  const rounded = n => Number(n.toPrecision(5));
  const ohm = v => v >= 1000 ? rounded(v/1000)+" kΩ" : rounded(v)+" Ω";
  const volts = v => v.toFixed(3);
  let rows = [], seq = 0, example = false;
  const alive = n => n === seq && !root.hidden;
  const post = (url, body) => fetchJson(url, {method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const plan = body => post("/api/project/divider/adc",body);
  function close() {
    seq++;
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
    rows = (ov.divider_scan?.rows || []).filter(r=>r.status!=="review");
    launch.hidden = !rows.length;
    const query = new URLSearchParams(location.search);
    example = /(?:^|[\\/])eval[\\/]LoadTap-checked$/i.test(S.customProjectDir||"");
    if (example && query.get("flow")==="eco" && launch.dataset.opened!=="1") {
      launch.dataset.opened="1";
      open();
    }
  }
  function head(stage,title) {
    return `<div class="ord-head"><span><i></i> ECO 工作单</span><button type="button" id="ord-close">返回检查 ↗</button></div>
      <div class="ord-steps">${["设定目标","评估方案","写入复核"].map((s,i)=>`<span class="${i<=stage?"lit":""}">0${i+1}　${s}</span>`).join("")}</div>
      <h2>${title}</h2>`;
  }
  function paint(html) {
    root.innerHTML=html+'<div id="ord-error" role="alert"></div>';
    root.scrollTop=0;
    el('ord-close').onclick=()=>{if(!S.running)close()};
  }
  function fail(n,msg) {
    if(!alive(n)) return;
    if(el("ord-log"))root.querySelector("h2").textContent="仍需复核";
    el('ord-error').textContent=msg;
    el('ord-close').disabled=false;
    el('ord-error').scrollIntoView({block:'nearest'});
  }
  function locate(ref) {
    S.selectedDes=ref; S.selectedNets=[];
    el("comp-card").classList.remove("open");
    if(S.viewMode==='3d') refresh3D(true);
    else focusOnDesignator(ref);
  }
  function field(name,label,unit,v) {
    return `<label>${label}<span><input type="number" name="${name}" value="${v}" min="0.000001" step="any" required>${unit}</span></label>`;
  }
  function open(saved) {
    if (!rows.length || S.running || !S.overview) return;
    ++seq;
    if (S.loadedProjectDir && !S.showingBaseline) switchRevisionView(true);
    document.body.classList.add("ordering");
    root.hidden=false;
    showInspection(true);
    launch.textContent="退出工作单";
    paint(head(0,"调整采样电压")+
      `<p>${example?"LoadTap 验证板 · 参数可改，原工程保留。":"按当前工程的初始版本计算。请按设计要求填写。"} </p>
      <form id="ord-form">
      <div class="ord-fields">
        <label>采样网络<select name="tap" required></select></label>
        <label>固定负载<select name="load" required></select></label>
        ${field('vin','输入电压','V',example?5:'')}
        ${field('target','输出目标','V',example?2:'')}
        ${field('percent','允许偏差','%',example?2:'')}
        ${field('acquisition_ns','采集时间','ns',example?600:'')}
      </div>
      <details id="ord-params"><summary>ADC 参数与电阻公差</summary><div class="ord-fields">
        ${field('bits','分辨率','bit',12)}${field('reference_v','参考电压','V',3.3)}
        ${field('sample_pf','采样电容','pF',12)}${field('switch_ohm','开关电阻','Ω',1000)}
        ${field('resistor_pct','默认电阻公差','%',1)}
      </div></details>
      <div class="ord-rule">只换一颗 E24 电阻 · 输入电压固定<br>校验输出范围、ADC 量程和半 LSB 采集误差</div>
      <button class="ord-primary">计算可行方案 <span>→</span></button>
      </form>`);
    const form=el("ord-form"), controls=form.elements;
    for(const r of rows)controls.tap.add(new Option(r.tap,r.tap));
    if(saved)for(const [k,v] of Object.entries(saved))if(controls[k])controls[k].value=v;
    function populate(){
      const row=rows[controls.tap.selectedIndex];
      const choices=row.load_choices||[];
      controls.load.replaceChildren(new Option(choices.length?"请选择":"无板载负载",""));
      controls.load.disabled=!choices.length;
      for (const ref of choices)controls.load.add(new Option(ref,ref));
      if(saved?.load_ref && saved.tap===row.tap)controls.load.value=saved.load_ref;
      else if(example && row.tap==="MON_OUT" && choices.includes("R45"))controls.load.value="R45";
    }
    controls.tap.onchange=populate;
    populate();
    form.addEventListener("invalid",e=>{if(e.target.closest('details'))el('ord-params').open=true},true);
    form.onsubmit=async e=>{
      e.preventDefault();
      const n=++seq;
      const body=S.customProjectDir?{project_dir:S.customProjectDir}:{case_id:S.activeCaseId};
      for(const [key,val] of new FormData(form)){
        if(key==="load"){if(val)body.load_ref=val}
        else body[key]=key==="tap"?val:Number(val);
      }
      for(const item of form.elements)item.disabled=true;
      try {
        const data=await plan(body);
        if(alive(n))review(body,data);
      }catch(e){
        if(alive(n)){open(body);fail(seq,"请检查参数或网络。"+e.message)}
      }
    };
  }
  function graph(b,q,readback){
    const v=q.current,next=readback?.current||q.candidate;
    const lo=b.target*(1-b.percent/100),hi=b.target*(1+b.percent/100);
    const left=Math.min(lo,v.min_v,next?.min_v??lo),right=Math.max(hi,v.max_v,next?.max_v??hi);
    const x=n=>6+88*(n-left)/Math.max(right-left,1e-10);
    const bar=(state,y,color)=>`<line x1="${x(state.min_v)}%" y1="${y}" x2="${x(state.max_v)}%" y2="${y}" stroke="${color}" stroke-width="7" stroke-linecap="round"/>
        <circle cx="${x(state.output_v)}%" cy="${y}" r="6" stroke="white" stroke-width="2" fill="${color}"/>`;
    return `<div class="ord-graph">
      <div class="ord-pair"><span>原设计<b>${volts(v.output_v)}<small> V</small></b></span>
      ${next?`<span class="ord-next">${readback?"回读复算":"候选估算"}<b>${volts(next.output_v)}<small> V</small></b></span>`:""}</div>
      <svg width="100%" height="67" role="img" aria-label="电压公差范围与绿色目标区">
        <rect x="${x(lo)}%" y="1" width="${x(hi)-x(lo)}%" height="64" fill="#cdf4df" rx="3"/>
        <path d="M0,33 H900" stroke="#becdc8" stroke-dasharray="3 5"/>
        ${bar(v,18,"#bb5029")}${next?bar(next,49,"#04765c"):""}
      </svg>
      <div class="ord-small">绿色目标区　${volts(lo)} – ${volts(hi)} V</div>
    </div>`;
  }
  function review(b,q) {
    const c=q.candidate, can=q.decision==="propose" && c && q.feasible===1 && !q.unchecked_refs.length;
    const ref=c?.designator, old=q.upper===ref?q.upper_ohm:q.lower_ohm;
    const title=q.decision==="keep"?"现有设计满足目标":!c?"未找到单阻解":can?"只需调整一颗电阻":"请先人工复核";
    paint(head(1,title)+
      `<p>${esc(b.tap)}　/　${b.vin} V → ${b.target} V ±${b.percent}%</p>`+
      graph(b,q)+
      (c?`<button class="ord-diff" id="ord-locate"><b>${esc(ref)} ↗</b>${ohm(old)}　→　<strong>${ohm(c.ohm)}</strong></button>`:"")+
      `<div class="ord-rule">筛选 ${q.checked} 种替换　·　${q.feasible} 种可行<br>${b.load_ref?"固定 "+esc(b.load_ref)+"　·　":""}${b.acquisition_ns} ns 采集窗口${q.unchecked_refs.length?"　·　存在未核对位号":""}</div>
      ${can?`<label class="ord-live"><input type="checkbox" id="ord-live">联动嘉立创 EDA，同步 PCB 并执行 DRC</label>
      <button class="ord-primary" id="ord-apply">确认后写入副本 <span>→</span></button>`:""}
      <button id="ord-back" class="ord-back">调整目标</button>`);
    el("ord-back").onclick=()=>open(b);
    if(c){el("ord-locate").onclick=()=>locate(ref);if(!compactLayout.matches)locate(ref)}
    if(can)el("ord-apply").onclick=()=>apply(b,q,el("ord-live").checked);
  }
  async function apply(b,q,live){
    if(S.running)return;
    const n=++seq, c=q.candidate, ref=c.designator;
    paint(head(2,"正在复核变更")+`<p>本地规则 Agent · 仅修改独立副本</p><h3>${esc(ref)}　→　${ohm(c.ohm)}</h3><ol id="ord-log" aria-live="polite"></ol>`);
    el("ord-close").disabled=true;
    function log(s){
      if(!alive(n))return;
      const row=document.createElement('li');row.textContent=s;
      const list=el("ord-log");
      list.append(row);if(list.children.length>6)list.firstChild.remove();
    }
    log("重新核对原工程与约束");
    try{
      const fresh=await plan(b);
      if(!alive(n))return;
      if(JSON.stringify(q)!==JSON.stringify(fresh))throw Error("原始条件已变化，请重新计算。");
      if(live)log("将使用本机嘉立创 EDA 验证工作副本");
      const r=await runWorkflow({live,ref,instruction:"将 "+ref+" 的电阻改为 "+c.ohm+"R。",event:e=>log(e.message)});
      if(!alive(n))return;
      if(!r || r.status!=="PASSED" || r.rollback_triggered || S.loadedProjectDir!==r.work_project_dir || !r.work_project_dir)
        throw Error("未获得可复核的工作副本，请返回执行日志检查。");
      const cv=r.client_verify||{},pins=cv.netlist_check||{};
      if(!live || r.verification?.code!=="LIVE_VERIFIED" || !cv.executed_live || !cv.pcb_imported ||
         !cv.sch_drc_passed || !cv.pcb_drc_passed || !pins.pins_match || !pins.matched)
        throw Error("副本已生成，尚缺桌面同步或联网引脚验证。请勿直接下单。");
      const check=await plan({...b,case_id:null,project_dir:r.work_project_dir});
      if(!alive(n))return;
      const diff=r.eco_diff?.modified_components||[];
      if(check.decision!=="keep" || (check.upper===ref?check.upper_ohm:check.lower===ref?check.lower_ohm:null)!==c.ohm ||
        !diff.some(p=>p.designator===ref && p.changes?.value) || diff.some(p=>p.designator!==ref) || r.eco_diff?.widened_net_tracks?.length)
        throw Error("副本回读与单阻方案不符，请对照变更单。");
      const mr=S.overview.material_review;
      paint(head(2,"已从副本回读")+`<p>${esc(ref)}　·　${ohm(c.ohm)}　/　原工程保留</p>`+graph(b,q,check)+
        `<dl class="ord-facts"><div><dt>原理图 / PCB DRC</dt><dd>${cv.sch_drc_count} / ${cv.pcb_drc_count} 项</dd></div>
        <div><dt>联网引脚匹配</dt><dd>${pins.matched} 个</dd></div>
        <div><dt>采集误差估算</dt><dd>${check.current.sampling.error_lsb.toFixed(3)} LSB</dd></div></dl>
        ${mr?.missing_codes.length||mr?.unknown_packages.length?`<div class="material-note">下单前需人工核对 · ${mr.missing_codes.length} 个位号缺料号，${mr.unknown_packages.length} 个封装名待确认</div>`:""}
        <div class="ord-files">${[["bom.csv","BOM"],["cpl.csv","CPL"],["report.html","签核报告"]].map(([path,label])=>`<a download href="/api/project/export/${path}?${projectQueryParam(r.work_project_dir)}">${label} ↓</a>`).join("")}</div>
        <button id="ord-back" class="ord-back">重新评估原工程</button>`);
      el("ord-back").onclick=()=>open(b);
      if(!compactLayout.matches)locate(ref);
    }catch(e){fail(n,e.message)}
  }
  launch.onclick=()=>{if(root.hidden)open();else if(!S.running&&!el('ord-close')?.disabled)close()};
  return {ready,clear};
})();
