'use strict';

// Sample the editable pitch track with the same monotone Hermite tangents as
// projection.glide(flat_ends=True). The non-linear display scale is applied last.
function pitchTrack(keys, duration, smooth) {
  const point=(t,p)=>[3+94*t/duration,50-36*Math.tanh((p+12)/9)];
  const pts=keys.map(k=>point(k.t,k.pitch??0));
  if (!pts.length) return {pts,line:[[0,50],[100,50]]};
  const line=[[0,pts[0][1]]];
  if (smooth && keys.length>=3) {
    const h=keys.slice(1).map((k,i)=>k.t-keys[i].t);
    const p=keys.map(k=>k.pitch??0);
    const slope=h.map((dt,i)=>dt>0?(p[i+1]-p[i])/dt:0);
    const m=keys.map((k,i)=>{
      if (!i || i===keys.length-1 || slope[i-1]*slope[i]<=0) return 0;
      const a=2*h[i]+h[i-1], b=h[i]+2*h[i-1];
      return (a+b)/(a/slope[i-1]+b/slope[i]);
    });
    for (let i=0;i<h.length;i++) {
      line.push(pts[i]);
      const steps=Math.min(24,Math.ceil(120*h[i]/duration));
      for(let j=1;j<steps;j++) {
        const u=j/steps,v=1-u;
        const pitch=(1+2*u)*v*v*p[i]+(1+2*v)*u*u*p[i+1]+h[i]*u*v*(v*m[i]-u*m[i+1]);
        line.push(point(keys[i].t+u*h[i],pitch));
      }
    }
    line.push(pts.at(-1));
  } else line.push(...pts);
  line.push([100,pts.at(-1)[1]]);
  return {pts,line};
}

function createCurveEditor() {
  const presets = [
    {id:'Smooth', name:'流畅', curve:{x1:.38,y1:.06,x2:.62,y2:.94}},
    {id:'Rush', name:'渐快', curve:{x1:.54,y1:.02,x2:.88,y2:.42}},
    {id:'Brake', name:'渐慢', curve:{x1:.12,y1:.58,x2:.46,y2:.98}},
    {id:'Punch', name:'冲刺', curve:{x1:.5,y1:0,x2:.5,y2:1}},
    {id:'Classic', name:'经典', curve:null}
  ];
  const keys = ['x1','y1','x2','y2'];
  const copy = c => c === null ? null : Object.fromEntries(keys.map(k => [k,c[k]]));
  const match = c => presets.find(p => c === null ? p.curve === null :
    p.curve && keys.every(k => c[k] === p.curve[k]));
  const name = c => match(c)?.name ?? '自定义';
  const button = $('curveEdit');
  let saved;

  // Use the same cubic for the graph, the preset icons and the motion demo.
  function path(c, w, h) {
    if (!c) return `M0 ${h} L${w} 0`;
    return `M0 ${h} C${w*c.x1} ${h*(1-c.y1)} ${w*c.x2} ${h*(1-c.y2)} ${w} 0`;
  }
  function mini(c) {
    return `<svg class="curveMini" viewBox="-1 -1 30 16" aria-hidden="true"><path d="${path(c,28,14)}"/></svg>`;
  }
  function progressAt(c, time) {
    if (!c || time <= 0 || time >= 1) return time;
    const cubic = (u, a, b) => 3*(1-u)*u*((1-u)*a+u*b) + u*u*u;
    // The cubic parameter is not elapsed time. Invert its monotone x component.
    let lo=0, hi=1;
    for (let i=0; i<20; i++) {
      const u=(lo+hi)/2;
      if (cubic(u,c.x1,c.x2)<time) lo=u;
      else hi=u;
    }
    return cubic((lo+hi)/2,c.y1,c.y2);
  }
  function set(c) {
    if (c && typeof c==='object') c={...presets[0].curve,...c};
    const valid = c && keys.every(k => Number.isFinite(c[k]) && c[k]>=0 && c[k]<=1)
      && c.x1<=c.x2 && c.y1<=c.y2;
    saved=copy(c===null || valid ? c : presets[0].curve);
    button.setAttribute('aria-haspopup','dialog');
    button.innerHTML=`<span>花飞曲线</span><span class="fill"></span>${mini(saved)}<b>${name(saved)}</b>${icon('right')}`;
  }

  function open() {
    if (dialog.open && $('curveEditor')) return;
    autoplay=false;
    video.pause();
    const update=clips.some(c=>!c.follow) && +$('intensity').value>0;
    let draft=copy(saved);
    modal('花飞曲线',`<div id="curveEditor">
      <div class="curvePresets" role="group" aria-label="曲线预设">
        ${presets.map(p=>`<button type="button" id="curve${p.id}">${mini(p.curve)}${p.name}</button>`).join('')}
      </div>
      <div class="curvePlot">
        <div class="curveCaption"><span>运镜进度 ↑</span><strong id="curveName"></strong></div>
        <div id="curveGraph">
          <svg class="curveDrawing" viewBox="0 0 400 200" preserveAspectRatio="none" aria-hidden="true">
            <defs><linearGradient id="curveTint" x1="0" y1="0" x2="0" y2="1">
              <stop stop-color="currentColor" stop-opacity=".18"/><stop offset="1" stop-color="currentColor" stop-opacity=".015"/>
            </linearGradient></defs>
            <path class="curveGrid" d="M0 50H400 M0 100H400 M0 150H400 M100 0V200 M200 0V200 M300 0V200"/>
            <path class="curveDiagonal" d="M0 200L400 0"/>
            <path id="curveFill" fill="url(#curveTint)"/>
            <path id="curveTangent1"/><path id="curveTangent2"/>
            <path id="curveLine"/><path id="curveProbe"/>
          </svg>
          <span class="curveCorner"></span><span class="curveCorner end"></span>
          <span id="curveDot"></span>
          ${[1,2].map(i=>`<button type="button" class="curveHandle" id="curveHandle${i}"
            aria-describedby="curveKeys" aria-keyshortcuts="ArrowUp ArrowDown ArrowLeft ArrowRight"></button>`).join('')}
        </div>
        <div class="curveAxis"><span>0%</span><span>时间 →</span><span>100%</span></div>
      </div>
      <div id="curveCoords"></div>
      <div class="curveDemo">
        <button type="button" class="small" id="curvePlay"></button>
        <div class="curveRail" aria-hidden="true"><div id="curveTicks"></div><span id="curveBall"></span></div>
        <span id="curvePercent"></span>
      </div>
      <div id="curveKeys"></div>
      ${update?'<div class="curveNote">保留选段和锁定点，重新计算未跟踪片段的运镜。</div>':''}
      <div class="curveActions">
        <button type="button" id="curveCancel">取消</button>
        <button type="button" class="primary" id="curveApply">${update?'应用并更新运镜':'选择曲线'}</button>
      </div>
    </div>`);
    const editor=$('curveEditor'), graph=$('curveGraph'), play=$('curvePlay');
    const dot=$('curveDot'), ball=$('curveBall'), probe=$('curveProbe'), percent=$('curvePercent');
    const handles=[$('curveHandle1'),$('curveHandle2')];
    const reduced=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let raf=0, time=0, drag=null;

    function preview(x) {
      time=x;
      const y=progressAt(draft,x);
      dot.style.left=x*100+'%';
      dot.style.top=(1-y)*100+'%';
      probe.setAttribute('d',`M0 ${200*(1-y)}H${400*x}V200`);
      ball.style.left=y*100+'%';
      percent.textContent=Math.round(y*100)+'%';
    }
    function stop() {
      cancelAnimationFrame(raf);
      raf=0;
      play.innerHTML=icon('play')+(time>=1?'重播':'演示');
    }
    function start() {
      stop();
      const origin=performance.now();
      function tick(now) {
        if (!dialog.open || !editor.isConnected) return stop();
        preview(Math.min(1,Math.max(0,(now-origin)/1800)));
        if (time>=1) stop();
        else raf=requestAnimationFrame(tick);
      }
      play.innerHTML=icon('pause')+'暂停';
      raf=requestAnimationFrame(tick);
    }
    play.onclick=()=>raf ? stop() : start();
    dialog.addEventListener('close',stop,{once:true});

    function draw() {
      const preset=match(draft);
      for (const p of presets) $('curve'+p.id).setAttribute('aria-pressed',String(p===preset));
      $('curveName').textContent=name(draft);
      editor.classList.toggle('classic',!draft);
      const d=path(draft,400,200);
      $('curveLine').setAttribute('d',d);
      $('curveFill').setAttribute('d',d+' V200 Z');
      const coords=[];
      handles.forEach((handle,j)=>{
        const i=j+1;
        handle.hidden=!draft;
        if (!draft) return;
        const x=draft['x'+i], y=draft['y'+i], label=j?'收尾':'起步';
        handle.style.left=x*100+'%';
        handle.style.top=(1-y)*100+'%';
        handle.setAttribute('aria-label',`${label}控制点，时间 ${x.toFixed(2)}，进度 ${y.toFixed(2)}`);
        $('curveTangent'+i).setAttribute('d',`M${400*j} ${200*(1-j)}L${400*x} ${200*(1-y)}`);
        coords.push(`<span>${label} <b>${x.toFixed(2)}, ${y.toFixed(2)}</b></span>`);
      });
      graph.classList.toggle('coincident',!!draft && draft.x1===draft.x2 && draft.y1===draft.y2);
      $('curveCoords').innerHTML=draft ? coords.join('') : '沿用原有运镜节奏，直线表示不额外变速。';
      $('curveKeys').textContent=draft ? '拖动控制点，或用方向键微调。曲线越陡，运镜越快。'
        : '选择其他预设后，可以拖动控制点自定义曲线。';
      $('curveTicks').innerHTML=Array.from({length:9},(_,i)=>
        `<i style="left:${progressAt(draft,(i+1)/10)*100}%"></i>`).join('');
      preview(time);
    }
    function select(c) {
      stop();
      draft=copy(c);
      time=reduced ? .4 : 0;
      draw();
      if (!reduced) start();
    }
    for (const p of presets) $('curve'+p.id).onclick=()=>select(p.curve);
    function move(i,x,y) {
      const clamp=(v,a,b)=>Math.min(b,Math.max(a,Math.round(v*100)/100));
      const first=i===1;
      draft['x'+i]=clamp(x,first?0:draft.x1,first?draft.x2:1);
      draft['y'+i]=clamp(y,first?0:draft.y1,first?draft.y2:1);
      time=draft['x'+i];
      draw();
    }
    handles.forEach((handle,j)=>{
      const i=j+1;
      handle.onpointerdown=e=>{
        if (!draft || drag || e.button!==0) return;
        e.preventDefault();
        stop();
        handle.focus({preventScroll:true});
        handle.setPointerCapture(e.pointerId);
        drag={id:e.pointerId,left:e.clientX,top:e.clientY,x:draft['x'+i],y:draft['y'+i]};
      };
      handle.onpointermove=e=>{
        if (!draft || drag?.id!==e.pointerId) return;
        const box=graph.getBoundingClientRect();
        move(i,drag.x+(e.clientX-drag.left)/box.width,drag.y-(e.clientY-drag.top)/box.height);
      };
      handle.onlostpointercapture=e=>{
        if (drag?.id!==e.pointerId) return;
        drag=null;
        if (!reduced && dialog.open) start();
      };
      handle.onkeydown=e=>{
        const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,1],ArrowDown:[0,-1]}[e.key];
        if (!delta || !draft) return;
        e.preventDefault();
        stop();
        const step=e.shiftKey ? .05 : .01;
        move(i,draft['x'+i]+delta[0]*step,draft['y'+i]+delta[1]*step);
      };
    });
    $('curveCancel').onclick=()=>dialog.close();
    $('curveApply').onclick=()=>{
      dialog.close();
      // The job commits its curve and keyframes together, in a single undo step.
      if (update) return execute('camera',{...motion(),clips,curve:copy(draft)});
      if (JSON.stringify(draft)===JSON.stringify(saved)) return;
      remember();
      set(draft);
      if (clips.length) dirty=true;
      updateControls();
      persist();
      toast('已选择曲线，生成花飞运镜时生效。');
    };
    select(saved);
  }
  button.onclick=open;
  set();
  return {value:()=>copy(saved),set,open};
}
