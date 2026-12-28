'use strict';
// An edit stays private to this view until the user applies it.
function createViewEditor() {
  const screen=$('screen'), sphere=$('sphere'), V=PanoramaView;
  let state=null, renderer, drag=null, scheduled=false;
  function viewport() {
    const box=screen.getBoundingClientRect();
    const [x,y]=aspect.split(':').map(Number), ratio=x/y;
    const width=Math.min(box.width,box.height*ratio),height=width/ratio;
    return {ratio,width,height,left:box.left+(box.width-width)/2,top:box.top+(box.height-height)/2};
  }
  function coords(event,inside=false) {
    const box=viewport();
    const u=(event.clientX-box.left)/box.width, v=(event.clientY-box.top)/box.height;
    if(inside&&(u<0||u>1||v<0||v>1))return null;
    return {u,v};
  }
  function size() {
    const box=viewport();
    sphere.style.width=box.width+'px';sphere.style.height=box.height+'px';
  }
  new ResizeObserver(size).observe(screen);
  function disabled(value) {
    for(const el of $$('header,#timeline,#library'))el.inert=value;
    $('playbar').hidden=value;$('viewbar').hidden=!value;
    $('viewInspector').hidden=!value;
    document.body.classList.toggle('framing',value);
    if(!value){
      document.body.classList.remove('tracking','dragging');
      $('track').setAttribute('aria-pressed','false');$('reframe').setAttribute('aria-pressed','false');
    }
  }
  function leave(refresh=true) {
    state=null;drag=null;
    sphere.hidden=true;$('loader').hidden=true;
    disabled(false);
    if(refresh && !previewToken())showStill();
  }
  function mode(next) {
    state.mode=next;
    const tracking=next==='track';
    document.body.classList.toggle('tracking',tracking);
    $('reframe').setAttribute('aria-pressed',!tracking);
    $('track').setAttribute('aria-pressed',tracking);
    $('viewTitle').textContent=tracking?'主体跟踪':'全景取景';
    $('applyView').textContent=tracking?'开始跟踪':'写入关键帧';
    $('trackFields').hidden=!tracking;
    $('viewHelp').textContent=tracking?
      '拖动改变视角，点击楼房或礁石等固定物体的清晰边角。缩放只用于选点，原关键帧会保留到解除跟踪。':
      '拖动画面改变朝向，滚轮缩放。写入后，此处的关键帧会受到保护，自动运镜会保留它。';
    $('centre').hidden=tracking;
    for(const el of $$('#viewSliders label'))el.hidden=tracking&&el.querySelector('input').dataset.field!=='fov';
    update();
  }
  function update() {
    const tracking=state.mode==='track';
    $('applyView').disabled=!state.view || tracking&&!state.pick;
    if(!state.view)return;
    const {view,ratio,pick}=state;
    const f=n=>Number(n.toFixed(1))+'°';
    $('viewReadout').textContent=`${f(view.yaw)}  /  ${f(view.pitch)}  ·  FOV ${f(view.fov)}`;
    $('picked').textContent=pick?`已选位置  ${f(pick.yaw)}  /  ${f(pick.pitch)}`:'请在画面中点选一个固定主体';
    const mark=tracking&&pick&&V.locate(view,ratio,pick);
    $('targetMark').hidden=!mark;
    if(mark){
      $('targetMark').style.left=mark.u*100+'%';$('targetMark').style.top=mark.v*100+'%';
    }
    for(const el of $$('#viewSliders input')){
      const field=el.dataset.field;
      el.value=view[field];
      el.previousElementSibling.textContent=field==='distortion'?Number(view[field]).toFixed(2):f(view[field]);
      rangePaint(el);
    }
    if(scheduled)return;
    scheduled=true;
    requestAnimationFrame(()=>{
      scheduled=false;
      if(!state?.view)return;
      try {renderer.paint(state.view,state.ratio)}
      catch(err){leave();problem(err)}
    });
  }
  function pan(start,now) {
    if(!state.view){state.pan={start,now};return}
    const {view,ratio}=state;
    const picked=V.point(view,ratio,start.u,start.v);
    state.view=V.anchor(view,ratio,now,picked);
    update();
  }
  function zoom(uv,delta) {
    if(!state.view){
      state.wheel={uv,delta:(state.wheel?.delta||0)+delta};return;
    }
    const {view,ratio}=state;
    const picked=V.point(view,ratio,uv.u,uv.v);
    const fov=V.clamp(view.fov*Math.exp(delta*.0012),5,170);
    state.view=V.anchor({...view,fov},ratio,uv,picked);
    update();
  }
  async function enter(next) {
    if(busy||!active()||dialog.open)return;
    if(active().follow&&next==='reframe'){
      if(!state){tab('single');toast('当前镜头正在跟踪，请先解除跟踪或重新点选主体')}
      return;
    }
    if(state){mode(next);return}
    video.pause();autoplay=false;
    clearTimeout(frameTimer);pictureSeq++;
    const clip=active(),time=V.clamp(pos-startAt(index),0,Math.max(0,lengthOf(clip)-.001));
    const session=state={clip,time,ratio:viewport().ratio};
    disabled(true);
    $('viewSource').textContent=`片段 ${pad(index+1)} · ${shortName(asset(clip.file).name)}`;
    $('viewTime').textContent=timecode(pos);
    $('viewReadout').textContent='读取全景…';
    $('trackStyle').value=clip.follow?.style||'center';
    $('picked').textContent='正在获取当前帧';
    $('loader').hidden=false;
    $('resetView').disabled=true;
    $('viewSliders').innerHTML=angles.map(([field,title,min,max])=>
      `<label>${title}<output></output><input type="range" data-field="${field}" min="${min}" max="${max}" step="${field==='distortion'?.01:.1}" disabled></label>`).join('');
    mode(next);
    try {
      const [sample,blob]=await Promise.all([request('view',{clip,time,aspect}),request('panorama',{clip,time},true)]);
      if(session!==state)return;
      const bitmap=await createImageBitmap(blob);
      try {
        if(session!==state)return;
        renderer??=V.create(sphere);
        renderer.load(bitmap,state.ratio);
      } finally {bitmap.close()}
      const near=clip.keyframes?.find(k=>Math.abs(k.t-time)<.01);
      const fields=Object.fromEntries(angles.map(([field])=>[field,near?.[field]??sample[field]]));
      fields.yaw=V.wrap(fields.yaw);
      state.view=fields;state.original={...fields};state.near=near;
      $('resetView').disabled=false;
      for(const el of $$('#viewSliders input')){
        el.disabled=false;
        el.oninput=()=>{state.view[el.dataset.field]=+el.value;update()};
      }
      size();sphere.hidden=false;$('loader').hidden=true;
      if(state.pan)pan(state.pan.start,state.pan.now);
      if(state.wheel)zoom(state.wheel.uv,state.wheel.delta);
      update();
    } catch(err) {
      if(session===state){leave();problem(err)}
    }
  }
  $('resetView').onclick=()=>{state.view={...state.original};state.pick=null;update()};
  $('guides').onchange=()=>$('gridLines').hidden=!$('guides').checked;
  $('track').onclick=()=>enter('track');
  $('reframe').onclick=()=>enter('reframe');
  $('cancelView').onclick=()=>leave();
  $('applyView').onclick=()=>{
    if(!state?.view)return;
    const {clip,time,view,near,pick,mode}=state;
    if(mode==='track'){
      if(!pick)return;
      const data={clip,time,aspect,...pick,style:$('trackStyle').value};
      leave();execute('track',data);return;
    }
    const replacement={t:near?.t??+time.toFixed(6),ease:near?.ease??3,locked:true};
    for(const [field] of angles)replacement[field]=+view[field].toFixed(4);
    leave(false);
    change(()=>{
      clip.keyframes=[...(clip.keyframes||[]).filter(k=>k!==near),replacement].sort((a,b)=>a.t-b.t);
    },startAt(index)+Math.min(lengthOf(clip)-.001,replacement.t));
    tab('keys');toast(near?'已更新并保护此关键帧':'已在播放头添加受保护的关键帧');
  };
  screen.addEventListener('pointerdown',e=>{
    if(busy||!active()||!e.isPrimary||e.button!==0)return;
    const start=coords(e,true);if(!start)return;
    screen.setPointerCapture(e.pointerId);
    drag={id:e.pointerId,start,prev:start,x:e.clientX,y:e.clientY,moved:false};
  });
  screen.addEventListener('pointermove',e=>{
    if(!drag||drag.id!==e.pointerId)return;
    if(!drag.moved && Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<4)return;
    drag.moved=true;
    if(!state)enter('reframe');
    if(!state){drag=null;return}
    document.body.classList.add('dragging');
    const now=coords(e);
    pan(state.view?drag.prev:drag.start,now);drag.prev=now;
  });
  screen.addEventListener('pointerup',e=>{
    if(!drag||drag.id!==e.pointerId)return;
    const moved=drag.moved;drag=null;
    document.body.classList.remove('dragging');
    if(moved)return;
    if(!state)return togglePlay();
    const uv=coords(e,true);
    if(uv&&state.view&&state.mode==='track'){
      state.pick=V.point(state.view,state.ratio,uv.u,uv.v);update();
    }
  });
  screen.addEventListener('lostpointercapture',()=>{drag=null;document.body.classList.remove('dragging')});
  screen.addEventListener('wheel',e=>{
    if(!active()||busy||e.ctrlKey||e.metaKey)return;
    const uv=coords(e,true);if(!uv)return;
    if(!state)enter('reframe');
    if(!state)return;
    e.preventDefault();
    zoom(uv,V.clamp(e.deltaY*(e.deltaMode?16:1),-300,300));
  },{passive:false});
  return {get open(){return !!state},cancel:()=>leave()};
}
