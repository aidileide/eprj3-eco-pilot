// 使用与二维布局同源的 mil 坐标。封装体为近似几何，不用于干涉检查。
import * as T from "./three.module.min.js";
const $ = id => document.getElementById(id);
const canvas = $("board-gl"), host = $("board-3d");
const scene = new T.Scene(), camera = new T.OrthographicCamera();
const rad = Math.PI / 180, half = .8 / .0254, target = new T.Vector3();
let renderer, current, epoch, model, state, pick, pending = false;
let yaw, tilt, zoom, span, drag, meshes = [], parts = new Map();
const clamp = (n,a,b) => Math.min(b, Math.max(a,n));
const note = $("orbit-note");

// 每项严重问题标一个位号。按相机投影，背面和相互遮挡的标签不显示。
const marks = $("board-marks"), toggle = $("toggle-marks");
let anchors = [];
toggle.onclick = () => {
  toggle.setAttribute("aria-pressed", String(toggle.getAttribute("aria-pressed") !== "true"));
  render();
};
function buildMarkers() {
  const report = state.showingBaseline ? state.signoffBefore : state.signoffAfter || state.signoffBefore;
  const used = new Set();
  for (const item of report?.findings || []) {
    if (item.severity !== "CRITICAL") continue;
    const des = item.designators?.find(id => parts.has(id) && !used.has(id));
    if (!des) continue;
    used.add(des);
    const el = document.createElement("button");
    el.type = "button";
    el.textContent = des;
    el.title = item.title;
    el.setAttribute("aria-label", "定位 " + des + " · " + item.title);
    el.onclick = () => pick(des);
    marks.append(el);
    anchors.push({el, part: parts.get(des)});
    if (anchors.length === 8) break;
  }
  toggle.hidden = !anchors.length;
}
function positionMarkers(w,h) {
  const taken = [];
  const enabled = toggle.getAttribute("aria-pressed") === "true";
  for (const {el,part} of anchors) {
    const side = part.bot ? -1 : 1;
    const v = new T.Vector3(part.x,part.y,side*(half+12)).project(camera);
    const x = Math.round((v.x+1)*w/2), y = Math.round((1-v.y)*h/2);
    const dy = y > h*.54 ? 1 : -1;
    const labelY = y + dy * 45;
    el.hidden = !enabled || side*Math.cos(tilt)<.18 || x<34 || x>w-34 || labelY<68 || labelY>h-74 ||
      taken.some(([px,py])=>Math.abs(px-x)<(w<540?48:70) && Math.abs(py-labelY)<33);
    if (el.hidden) continue;
    taken.push([x,labelY]);
    el.classList.toggle("below",dy>0);
    el.style.left = x+"px";
    el.style.top = labelY+"px";
  }
}

function render() {
  if (pending || host.hidden || !model) return;
  pending = true;
  requestAnimationFrame(() => {
    pending = false;
    const w = host.clientWidth, h = host.clientHeight;
    if (!model || !w || !h) return;
    renderer.setSize(w,h,false);
    const {width:W,height:H}=current.bounds;
    const a=Math.abs(Math.cos(yaw)),b=Math.abs(Math.sin(yaw));
    const y=Math.max((H*a+W*b)*1.07 + 70,(W*a+H*b)*h/w*1.15,160)/zoom;
    const x = y*w/h;
    Object.assign(camera, {left:-x/2,right:x/2,top:y/2,bottom:-y/2,near:.1,far:span*10});
    const direction = new T.Vector3(Math.sin(yaw)*Math.sin(tilt),-Math.cos(yaw)*Math.sin(tilt),Math.cos(tilt));
    camera.position.copy(target).addScaledVector(direction,span*4);
    camera.up.set(-Math.sin(yaw)*Math.cos(tilt),Math.cos(yaw)*Math.cos(tilt),Math.sin(tilt));
    camera.lookAt(target);
    camera.updateProjectionMatrix();
    renderer.render(scene,camera);
    positionMarkers(w,h);
  });
}
// 相机转场只改变观察位置。拖动、缩放、换板和键盘操作立即打断。
let motion = 0;
function interrupt() {
  cancelAnimationFrame(motion);
  motion = 0;
}
function moveCamera(x,y,nextTilt,nextYaw,nextZoom,animate=true) {
  interrupt();
  if (!animate || !Number.isFinite(zoom) || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    target.set(x,y,0); tilt=nextTilt; yaw=nextYaw; zoom=nextZoom; render();
    return;
  }
  const begin = performance.now(), from = target.clone(), to = new T.Vector3(x,y,0);
  const a = yaw, b = tilt, z = zoom;
  const turn = Math.atan2(Math.sin(nextYaw-a),Math.cos(nextYaw-a));
  function step(now) {
    const t = clamp((now-begin)/420,0,1), u = t*t*(3-2*t);
    target.lerpVectors(from,to,u);
    tilt = b + (nextTilt-b)*u;
    yaw = a + turn*u;
    zoom = z * Math.pow(nextZoom/z,u);
    render();
    motion = t < 1 ? requestAnimationFrame(step) : 0;
  }
  motion = requestAnimationFrame(step);
}
function reset(angle=36, rotation=-17, animate=true) {
  moveCamera(0,0,angle*rad,rotation*rad,1,animate);
}
function scale(k) { interrupt(); zoom=clamp(zoom*k,.3,18); render(); }
function hit(e) {
  const r=canvas.getBoundingClientRect(), ray=new T.Raycaster();
  ray.setFromCamera({x:2*(e.clientX-r.left)/r.width-1,y:1-2*(e.clientY-r.top)/r.height},camera);
  const item=ray.intersectObjects(meshes,false)[0];
  return item?.object.userData.ids?.[item.instanceId];
}
function init() {
  renderer = new T.WebGLRenderer({canvas,antialias:true,alpha:true});
  renderer.setPixelRatio(Math.min(2,window.devicePixelRatio||1));
  scene.add(new T.HemisphereLight(0xe4edfc,0x8f9fad,.72));
  for (const [x,y,z,power,color] of [[-.45,.6,1,2.4,0xfff3d3],[.5,-.8,.45,.76,0xd6edff],[.2,-.4,-1,2.5,0xfff6e5]]) {
    const light=new T.DirectionalLight(color,power);
    light.position.set(x,y,z); scene.add(light);
  }
  new ResizeObserver(render).observe(host);
  $("orbit-home").onclick=()=>reset();
  $("orbit-face").onclick=()=>reset(0,0);
  $("orbit-back").onclick=()=>reset(180,180);
  $("orbit-in").onclick=()=>scale(1.28);
  $("orbit-out").onclick=()=>scale(1/1.28);
  canvas.oncontextmenu=e=>e.preventDefault();
  canvas.onwheel=e=>{e.preventDefault();scale(Math.exp(-clamp(e.deltaY,-180,180)*.0017));};
  canvas.onpointerdown=e=>{
    if (!model) return;
    interrupt();
    canvas.setPointerCapture(e.pointerId);
    drag={x:e.clientX,y:e.clientY,yaw,tilt,position:target.clone(),pan:e.shiftKey||e.button===2};
  };
  canvas.onpointermove=e=>{
    if (!drag || !model) return;
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if (drag.pan) {
      const unit=camera.top*2/host.clientHeight;
      target.copy(drag.position).add(new T.Vector3(-dx*unit,dy*unit,0).applyQuaternion(camera.quaternion));
    } else {
      yaw=drag.yaw-dx*.006;
      tilt=clamp(drag.tilt+dy*.007,0,Math.PI);
    }
    render();
  };
  canvas.onpointercancel=canvas.onlostpointercapture=()=>{drag=null;};
  canvas.onpointerup=e=>{
    if (drag && !drag.pan && Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<5) {
      const des=hit(e);
      if (des) pick(des);
    }
    drag=null;
  };
  canvas.onkeydown=e=>{
    interrupt();
    switch(e.key){
      case "Home":reset();break;
      case "+":case "=":scale(1.2);break;
      case "-":scale(1/1.2);break;
      case "ArrowLeft":yaw+=.1;break;
      case "ArrowRight":yaw-=.1;break;
      case "ArrowUp":tilt=Math.max(0,tilt-.1);break;
      case "ArrowDown":tilt=Math.min(Math.PI,tilt+.1);break;
      default:return;
    }
    e.preventDefault();render();
  };
  canvas.addEventListener("webglcontextlost",e=>{
    e.preventDefault();note.textContent="WebGL 暂时不可用，可先切换至 PCB 布局";
  });
  canvas.addEventListener("webglcontextrestored",()=>show(state,pick,false));
}

function dispose() {
  interrupt();
  if (!model) return;
  scene.remove(model);
  model.traverse(o=>{
    o.geometry?.dispose();
    o.material?.map?.dispose();
    o.material?.dispose();
    if (o.isInstancedMesh) o.dispose();
  });
  parts.clear(); meshes=[];model=null;drag=null;
}

function contour(b) {
  const shapes=[];
  for (const poly of b.polygons||[]) {
    if (poly.length>=3) shapes.push(new T.Shape(poly.map(([x,y])=>new T.Vector2(x,y))));
  }
  const rects=b.rects?.length ? b.rects : shapes.length ? [] : [b];
  for(const rect of rects){
    const {x_min:x,y_min:y,width:w,height:h}=rect;
    const r=Math.min(rect.radius||0,w/2,h/2),s=new T.Shape();
    s.moveTo(x+r,y);s.lineTo(x+w-r,y);s.quadraticCurveTo(x+w,y,x+w,y+r);
    s.lineTo(x+w,y+h-r);s.quadraticCurveTo(x+w,y+h,x+w-r,y+h);
    s.lineTo(x+r,y+h);s.quadraticCurveTo(x,y+h,x,y+h-r);
    s.lineTo(x,y+r);s.quadraticCurveTo(x,y,x+r,y);
    shapes.push(s);
  }
  return shapes;
}

function mask(b,rd,side) {
  const c=document.createElement("canvas"), k=Math.min(4,3072/Math.max(b.width,b.height));
  c.width=Math.max(1,Math.ceil(b.width*k));c.height=Math.max(1,Math.ceil(b.height*k));
  const ctx=c.getContext("2d");
  ctx.fillStyle="#075344";ctx.fillRect(0,0,c.width,c.height);
  ctx.setTransform(k,0,0,-k,-b.x_min*k,c.height+b.y_min*k);
  ctx.lineCap="round";ctx.lineJoin="round";
  for (const [x,y,X,Y,w] of rd.tracks_detailed?.[side]||[]) {
    ctx.strokeStyle="#11705a";ctx.lineWidth=Math.max(w,1);
    ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(X,Y);ctx.stroke();
  }
  for (const [x,y,d,h] of rd.vias_detailed||[]) {
    for (const [diameter,color] of [[d,"#549782"],[h,"#03261e"]]){
      ctx.beginPath();ctx.arc(x,y,Math.max(0,diameter/2),0,Math.PI*2);ctx.fillStyle=color;ctx.fill();
    }
  }
  // 仅在预览中缩小会压住相邻封装的水平位号，不改工程丝印数据。
  const boxes = current.pcb_components.flatMap(p=>{
    const box = rd.footprints[rd.component_fp_uuids[p.designator]]?.bbox;
    if (!box || p.angle || (p.layer_id===2)!==(side===2)) return [];
    return [[p.x+box[0],p.y+box[1],p.x+box[2],p.y+box[3]]];
  });
  for (const part of current.pcb_components){
    const bot=part.layer_id===2;
    if ((side===2)!==bot) continue;
    const fp=rd.footprints[rd.component_fp_uuids[part.designator]];
    ctx.save();ctx.translate(part.x,part.y);ctx.rotate((part.angle||0)*rad);if(bot)ctx.scale(1,-1);
    if(fp?.bbox){
      const [x,y,X,Y]=fp.bbox;
      const shadow=ctx.createRadialGradient(0,0,0,0,0,Math.max(X-x,Y-y)*.62+1);
      shadow.addColorStop(0,"#00150fcc");shadow.addColorStop(1,"#00151000");
      const radius=Math.max(X-x,Y-y)*.62+2;
      ctx.fillStyle=shadow;ctx.fillRect(-radius,-radius,2*radius,2*radius);
    }
    ctx.strokeStyle="#c7dfcb";
    for (const l of fp?.silk_lines||[]) {
      ctx.lineWidth=l.w||3;ctx.beginPath();for(const p of l.pts)ctx.lineTo(...p);ctx.stroke();
    }
    ctx.restore();
    const text=rd.component_labels?.[part.designator];
    if (!text?.visible) continue;
    ctx.save();ctx.translate(text.x,text.y);ctx.rotate((text.angle||0)*rad);ctx.scale(bot?-1:1,-1);
    let size = text.size;
    if (!text.angle && !bot) {
      const right = text.x + size * .61 * part.designator.length;
      for (const [x,y,X] of boxes) {
        if (x < right && X > text.x && y > text.y) size = Math.min(size, y - text.y - 2);
      }
    }
    if (size < text.size * .5 && !text.angle && !bot && fp?.bbox && !part.angle) {
      // 原标注空间不足时在元件右侧寻找空白处，避免将位号压成不可读的小字。
      const height = Math.min(30, text.size), x = part.x + fp.bbox[2] + 9;
      const y = part.y - height * .35, edge = x + height * .61 * part.designator.length;
      if (edge < b.x_min+b.width && y > b.y_min && y+height < b.y_min+b.height &&
          !boxes.some(([l,d,r,u])=>l<edge && r>x && u>y && d<y+height)) {
        ctx.translate(x-text.x,text.y-y);
        size = height;
      }
    }
    ctx.font="600 "+Math.max(6,size)+"px monospace";
    ctx.fillStyle="#e2f1d5";ctx.fillText(part.designator,0,0);ctx.restore();
  }
  const tex=new T.CanvasTexture(c);
  tex.colorSpace=T.SRGBColorSpace;tex.anisotropy=Math.min(8,renderer.capabilities.getMaxAnisotropy());
  return tex;
}

function build() {
  const b=current.bounds,rd=current.render_data;
  span=Math.max(b.width,b.height,300);
  const ox=b.x_min+b.width/2,oy=b.y_min+b.height/2;
  model=new T.Group();model.position.set(-ox,-oy,0);scene.add(model);
  const shapes=contour(b);
  const core=new T.Mesh(new T.ExtrudeGeometry(shapes,{depth:2*half,bevelEnabled:false}),
      new T.MeshStandardMaterial({color:0x76562f,roughness:.7}));
  core.position.z=-half;model.add(core);meshes.push(core);
  for(const side of [1,2]){
    const geo=new T.ShapeGeometry(shapes),{position,uv}=geo.attributes;
    for(let i=0;i<position.count;i++)uv.setXY(i,(position.getX(i)-b.x_min)/b.width,(position.getY(i)-b.y_min)/b.height);
    const mat=new T.MeshStandardMaterial({map:mask(b,rd,side),roughness:.47,side:side===1?T.FrontSide:T.BackSide});
    const face=new T.Mesh(geo,mat);face.position.z=(side===1?1:-1)*(half+.15);model.add(face);
  }
  const blocks=[],pose=new T.Object3D(),local=new T.Object3D();
  for(const c of current.pcb_components){
    const des=c.designator,fp=rd.footprints[rd.component_fp_uuids[des]];
    const bot=c.layer_id===2;
    pose.position.set(c.x,c.y,bot?-half:half);
    pose.rotation.set(bot?Math.PI:0,0,(c.angle||0)*rad,"ZYX");pose.updateMatrix();
    const add=(x,y,z,w,h,t,color,angle=0)=>{
      local.position.set(x,y,z);local.rotation.z=angle;
      local.scale.set(Math.max(w,.2),Math.max(h,.2),Math.max(t,.2));local.updateMatrix();
      blocks.push({des,color,matrix:pose.matrix.clone().multiply(local.matrix)});
    };
    const pads=fp?.pads||[],bounds=fp?.bbox||[-25,-25,25,25];
    const [x1,y1,x2,y2]=bounds,w=x2-x1,h=y2-y1;
    parts.set(des,{c,bot,x:c.x-ox,y:c.y-oy,size:Math.max(w,h)});
    const connector=/^(?:J|P|CN|USB)\d/i.test(des);
    const usb=/TYPE[ -]?C|USB[ -]?C/i.test(c.value+" "+c.footprint);
    const header=connector && !usb && pads.length && pads.every(p=>p.hole);
    for(const p of pads){
      const a=(p.angle||0)*rad;
      add(p.cx,p.cy,1.5,p.w,p.h,2.8,0xe4ad4b,a);
      if(header && p.hole){
        add(p.cx,p.cy,48,94,94,90,0x222832);
        add(p.cx,p.cy,65,23,23,345,0xe2b557);
      }else if(p.hole){
        add(p.cx,p.cy,-half,p.hole.w,p.hole.h,half*2+10,0xbfc5c4);
      }else if(pads.length>2){
        add(p.cx*.91,p.cy*.91,6,p.w*.72,p.h*.72,8,0xc1c8cd,a);
      }
    }
    if(header)continue;
    if(usb){
      const W=Math.min(w*.86,360),D=Math.min(h*.91,320),y=(y1+y2)/2;
      add(0,y,57,W-14,D-12,96,0x1d2226);
      for(const side of [-1,1]){
        add(0,y,59+side*51,W,D,9,0xb4bec3);
        add(side*(W/2-6),y,59,12,D,99,0xa2afb8);
      }
      add(0,y-D*.27,63,W*.74,D*.45,12,0x33383b);
      for(let n=-5;n<=5;n++) add(n*18,y-D*.26,70,8,D*.34,2,0xd6ae48);
    }else if(connector && pads.length===2){
      for(const p of pads) add(p.cx,p.cy,6,p.w*.86,p.h*.86,7,0xdcb55c,p.angle*rad);
    }else if(pads.length===2 && !pads.some(p=>p.hole)){
      const [a,b]=pads,dx=b.cx-a.cx,dy=b.cy-a.cy,L=Math.hypot(dx,dy);
      const x=(a.cx+b.cx)/2,y=(a.cy+b.cy)/2,angle=Math.atan2(dy,dx);
      const width=Math.max(9,Math.min(L*.72,Math.max(a.w,a.h)*.85));
      const thick=width*(/^C/.test(des)?.82:.47);
      const color=/^C/.test(des)?0xc19566:/^D|^LED/.test(des)?0xf1db8b:0x161b22;
      add(x,y,4+thick/2,L,width,thick,color,angle);
      for(const p of pads)add(p.cx,p.cy,3.3+thick/2,L*.2,width+1,thick+2,0xc1cbd1,angle);
    }else{
      const body=(fp?.bodies||[]).flat();
      const xs=body.map(p=>p[0]),ys=body.map(p=>p[1]);
      const width=body.length?Math.max(...xs)-Math.min(...xs):w*.7;
      const height=body.length?Math.max(...ys)-Math.min(...ys):h*.7;
      const x=body.length?(Math.max(...xs)+Math.min(...xs))/2:(x1+x2)/2;
      const y=body.length?(Math.max(...ys)+Math.min(...ys))/2:(y1+y2)/2;
      const t=clamp(Math.min(width,height)*.34,22,90);
      add(x,y,t/2+5,width,height,t,/^(USB|Y|J|X)/.test(des)?0x93a2af:0x20252c);
      if(/^U/.test(des))add(x-width*.36,y+height*.36,t+6,10,10,2,0x6f7b84);
    }
  }
  const instances=new T.InstancedMesh(new T.BoxGeometry(),new T.MeshStandardMaterial({roughness:.39,metalness:.27}),blocks.length);
  instances.userData.ids=blocks.map(o=>o.des);
  instances.userData.base=blocks.map(o=>o.color);
  blocks.forEach((o,i)=>instances.setMatrixAt(i,o.matrix));
  meshes.push(instances);model.add(instances);
}

export function show(s,onPick,center){
  state=s;pick=onPick;
  if (current!==state.overview){
    dispose(); current=state.overview;
  }
  const title=$("orbit-title");
  marks.replaceChildren(); toggle.hidden=true; anchors=[];
  if (!current?.bounds?.width || !current.bounds.height || !current.render_data){
    title.textContent=current?"此工程缺少有效板框":"等待载入工程…";note.textContent="";
    canvas.style.visibility="hidden";return;
  }
  if(!renderer)init();
  if(!model){
    try { build(); } catch(e){dispose();throw e;}
    if (epoch!==state.projectEpoch){reset(36,-17,false);epoch=state.projectEpoch;}
  }
  canvas.style.visibility="visible";
  buildMarkers();
  const active=parts.get(state.selectedDes);
  if(center && active){
    moveCamera(active.x,active.y,(active.bot?153:27)*rad,yaw,clamp(span/(active.size*5),1.3,5));
  }
  const mods=new Map(state.diffVisible?(state.lastRun?.eco_diff?.modified_components||[])
    .map(m=>[m.designator,m.changes?.value?0x79dfff:0xffdb6d]):[]);
  const nets=new Set(state.selectedNets||[]);
  const inst=meshes[1],color=new T.Color();
  inst.userData.ids.forEach((des,i)=>{
    const match=des===state.selectedDes||parts.get(des).c.nets?.some(n=>nets.has(n));
    inst.setColorAt(i,color.set(match?0x29defc:(mods.get(des)??inst.userData.base[i])));
  });
  if(inst.instanceColor)inst.instanceColor.needsUpdate=true;
  title.textContent=active?state.selectedDes+"  ·  "+active.c.value:
    current.board_width_mm+" × "+current.board_height_mm+" mm  ·  "+"PCB "+current.pcb_parts_count+" 个封装";
  note.textContent="近似封装 · 假设板厚 1.6 mm　/　拖动旋转，滚轮缩放";
  render();
}
