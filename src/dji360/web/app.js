'use strict';
const $ = id => document.getElementById(id);
const $$ = selector => [...document.querySelectorAll(selector)];
const paths = {
  globe:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3c-5 4-5 14 0 18 5-4 5-14 0-18',
  target:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  segment:'M4 4v16M20 4v16M9 6l8 6-8 6z',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v3',
  folder:'M3 7V5a1 1 0 0 1 1-1h6l2 3h8a1 1 0 0 1 1 1v2M3 7v12a1 1 0 0 0 1 1h15l3-10H6l-3 9',
  down:'M6 9l6 6 6-6', save:'M4 3h13l4 4v13H3V4zM7 3v6h9V3M7 20v-7h10v7',
  export:'M12 15V3m-5 5 5-5 5 5M4 14v6h16v-6', plus:'M5 12h14M12 5v14', minus:'M5 12h14',
  refresh:'M20 11a8 8 0 1 0-1 5M20 4v7h-6', search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM15 15l6 6',
  list:'M4 5h1M4 12h1M4 19h1M9 5h11M9 12h11M9 19h11', grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  settings:'M3 7h6M13 7h8M3 17h10M17 17h4M13 7a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',
  film:'M3 4h18v16H3zM7 4v16M17 4v16M3 9h4m-4 6h4M17 9h4m-4 6h4',
  render:'M20 8A9 9 0 1 0 21 15M20 3v5h-5M10 9v6l5-3Z', image:'M3 4h18v16H3zM3 16l6-6 4 4 2-2 6 6M16 8h.1',
  prev:'M5 5v14M18 5v14L8 12Z',next:'M19 5v14M6 5v14l10-7Z', play:'M7 4.5v15L19 12Z', pause:'M6 5h4v14H6zM14 5h4v14h-4z',
  expand:'M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5',loop:'M20 8H6q-3 0-3 4v2m13-10 4 4-4 4M4 16h14q3 0 3-4v-2M8 20l-4-4 4-4',
  camera:'M3 6h12v12H3zM15 10l6-3v10l-6-3', spark:'m10 4 2.1 6L18 12l-5.9 2L10 20l-2.1-6L2 12l5.9-2ZM19 2v6M16 5h6M19 16v4m-2-2h4',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4 0v-7', close:'M5 5l14 14M19 5 5 19',
  left:'M20 12H4l6-6M4 12l6 6',right:'M4 12h16l-6-6M20 12l-6 6',
  undo:'M4 10h10a6 6 0 0 1 0 12M10 4l-6 6 6 6',redo:'M20 10H10a6 6 0 0 0 0 12M14 4l6 6-6 6',
  fit:'M3 4v16M21 4v16M6 12h12m-9-3-3 3 3 3m6-6 3 3-3 3',
  path:'M6 6h11a4 4 0 0 1 0 8H8a3 3 0 0 0 0 6h10M6 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M22 20a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  steady:'M3 15c8 0 11-6 19-6h15m-5-4 5 4-5 4M4 19h9',
  fpv:'M2 18C12 18 12 4 19 9S27 18 38 4m-7 0h7v7M5 21h6',
  freestyle:'M2 19C14 17 14 2 24 4s2 15-4 11S23 6 29 11l8 5m-2-7 2 7-7 2',
  warn:'M12 3 2 20h20zM12 9v4m0 3v.2', download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5'
};
function icon(name) {
  const wide = ['steady','fpv','freestyle'].includes(name);
  const filled = ['play','pause'].includes(name);
  return `<svg aria-hidden="true" class="iconic" viewBox="0 0 ${wide ? 40 : 24} 24"><path fill="${filled ? 'currentColor' : 'none'}" d="${paths[name]}"/></svg>`;
}
$$('[data-i]').forEach(el => el.outerHTML = icon(el.dataset.i));
$$('button[title]').forEach(b => { if (!b.textContent.trim()) b.setAttribute('aria-label', b.title) });
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pad = value => String(value).padStart(2,'0');
const seconds = value => `${pad(Math.floor(value/60))}:${pad(Math.floor(value)%60)}`;
const timecode = value => {
  // Fractional source trims can sum to 15.999999999999998 seconds.
  const frames=Math.floor(value*30+1e-6);
  return seconds(Math.floor(frames/30))+':'+pad(frames%30);
};
const shortName = name => name.replace(/^DJI_(\d{8})\d{6}_(\d+)_D\.OSV$/i, '$1_$2').replace(/\.OSV$/i,'');
const displayName = name => ({
  'all-flights-cut-070':'山海航拍 · 精选粗剪','coast-one-take-roll':'海上鸟居 · 一镜翻滚',
  'coast-rough-cut-070':'海岸线 · 竖版粗剪','coast-freestyle-070':'海岸线 · 花飞运镜'
})[name] || name;
const video = $('video');
const dialog = $('dialog');
const ready = flag => !busy && flag;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const lengthOf = c => c.out - c.in;
const startAt = i => clips.slice(0,i).reduce((sum,c) => sum + lengthOf(c),0);
const total = () => startAt(clips.length);
const active = () => clips[index];
const asset = id => files.find(f=>f.id===id);
const cut = () => ({aspect,clips});
let files = [], projects = [], clips = [], chosen = new Set(), token, folder, studio = {};
let projectId, name = '未命名剪辑', aspect = '16:9', style = 'steady', movie = null;
let index = 0, pos = 0, busy = false, dirty = false, undo = [], redo = [], loaded = false;
let pictureSeq = 0, frameTimer, toastTimer, pictureUrl, dragFrom = -1, scrubbing = false;
let longSide = 1280, proxy = true, autoplay = false;
let lastExport;
let onlySelected=false, keyIndex=0;
let segment=null;
const trackReports=new WeakMap();
function reportRows() {
  const rows=clips.map(c=>c.follow?trackReports.get(c)??null:null);
  return rows.some(Boolean)?rows:undefined;
}
function restoreReports(rows) {
  rows?.forEach((report,i)=>{if(report&&clips[i]?.follow)trackReports.set(clips[i],report)});
}
function replaceShots(result,keepTracking) {
  // Automatic motion may change the number of shots. Match tracked shots by content.
  const fingerprint=c=>JSON.stringify([c.file,c.in,c.out,c.follow]);
  const existing=new Map();
  if(keepTracking)for(const c of clips){
    if(c.follow&&trackReports.has(c))existing.set(fingerprint(c),trackReports.get(c));
  }
  const previous=clips;
  clips=result.clips;
  review.replace(result.review,keepTracking?previous:null);
  if(existing.size)restoreReports(clips.map(c=>c.follow&&existing.get(fingerprint(c))));
}
const previewToken=()=>segment?.video||movie;
const clipStart=()=>segment ? startAt(segment.index) : 0;
const clipEnd=()=>segment ? startAt(segment.index+1)-.001 : total();
const videoOffset=clipStart;
const storageKey = 'avata360.editor';
function toast(message, ms=3300) {
  clearTimeout(toastTimer);
  $('toast').textContent = message; $('toast').hidden = false;
  toastTimer = setTimeout(() => $('toast').hidden=true, ms);
}
function modal(title, html) {
  $('title').textContent=title;
  $('body').innerHTML=html;
  if (!dialog.open) dialog.showModal();
}
$('close').onclick=()=>dialog.close();
dialog.onclick=e=>{
  const box=dialog.getBoundingClientRect();
  if(e.target===dialog && (e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom)) dialog.close();
};
function problem(err) {
  modal('操作未完成',`<p>${esc(err.message || err)}</p><button class="primary" id="ok">知道了</button>`);
  $('ok').onclick=()=>dialog.close();
}
async function request(url, data, binary=false) {
  const response = await fetch('/api/'+url, data ? {
    method:'POST',headers:{'Content-Type':'application/json','X-Workbench':token},body:JSON.stringify(data)
  } : {});
  if (!response.ok) throw Error((await response.json().catch(()=>({}))).error || `工作台请求失败 (${response.status})`);
  return binary ? response.blob() : response.json();
}
function setBusy(value, text='') {
  busy=value;
  $('task').hidden=!value; $('task').querySelector('span').textContent=text;
  for (const el of $$('main,#timeline,header')) el.inert=value;
  updateControls();
}
const preferences=()=>({selection:$('selection').value,quality_filter:$('qualityFilter').value,
  preset:$('preset').value,match_peaks:$('matchPeaks').checked,curve:curveEditor.value()});
function setPreferences(settings={}){
  curveEditor.set(settings.curve);
  $('selection').value=settings.selection??'balanced';
  $('qualityFilter').value=settings.quality_filter??'balanced';
  $('preset').value=settings.preset??'auto';
  $('matchPeaks').checked=settings.match_peaks??true;
}
function snapshot() {
  return structuredClone({clips, reports:reportRows(), review:review.serialize(), preferences:preferences(),
    aspect, movie, pos, index, style, dirty, name, projectId,
    target:$('target').value, shot:$('shot').value, power:$('intensity').value,
    roll:$('autoRoll').checked, transition:$('transition').value, chosen:[...chosen]});
}
function persist(extra={}) {
  if (!loaded) return;
  try { sessionStorage.setItem(storageKey,JSON.stringify({...snapshot(), ...extra})); } catch {}
}
function restore(s) {
  segment=null;
  ({clips, aspect, movie, pos, index, style, dirty, name, projectId} = s);
  restoreReports(s.reports);
  review.restore(s.review);setPreferences(s.preferences);
  chosen=new Set(s.chosen.filter(id=>asset(id) && !asset(id).error));
  $('target').value=s.target; $('shot').value=s.shot; $('intensity').value=s.power;
  $('autoRoll').checked=s.roll; $('transition').value=s.transition;
  onlySelected=false; drawLibrary(); draw();
}
function remember() {
  undo.push(snapshot()); if (undo.length>35) undo.shift(); redo=[];
}
function change(fn, seekTo) {
  if(busy) return;
  remember(); video.pause(); segment=null; fn(); dirty=true; movie=null;
  index=Math.max(0,Math.min(index,clips.length-1));
  pos=seekTo===undefined ? startAt(index) : Math.min(seekTo,total());
  draw();
}
function step(from,to) {
  if (!from.length || busy) return;
  to.push(snapshot()); restore(from.pop());
}
function updateControls() {
  review.update();
  const has=!!active(), sel=chosen.size;
  for(const key of ['save','export','camera','preview','next','prev','play','edit','remove','trim','track','playClip']) $(key).disabled=!ready(has);
  $('reframe').disabled=!ready(has&&!active().follow);
  $('reframe').title=active()?.follow?'请先在片段调整中解除跟踪':'拖动取景，滚轮缩放';
  $('playClip').setAttribute('aria-pressed',!!segment);
  $('playClip').querySelector('span').textContent=segment?'退出单段':'单段预览';
  $('undo').disabled=!ready(undo.length); $('redo').disabled=!ready(redo.length);
  $('left').disabled=!ready(index>0); $('right').disabled=!ready(index<clips.length-1);
  $('suggest').disabled=$('addSelected').disabled=!ready(sel);
  for (const b of $$('nav button:not([data-tab=automatic])')) b.disabled=!has;
  $('selected').textContent=onlySelected?`仅看已选 (${sel}) ×`:`已选 ${sel} 项`;
  $('projectName').textContent=name+(dirty?' *':'');
  $('summary').textContent=`${clips.length} 个片段  ·  ${+total().toFixed(2)} 秒`;
  $('format').textContent=aspect;
  $('preview').querySelector('span').textContent='整片预览';
}
function progress(text) { $('task').querySelector('span').textContent=text }
function trackSummary(report){
  const lost=report.lost.map(([a,b])=>`${+a.toFixed(2)}–${+b.toFixed(2)} 秒`).join('、');
  return [`覆盖 ${Math.round(100*report.found_share)}%`,`${report.samples} 个采样点`,
    lost?'丢失区间 '+lost:'',...report.notes].filter(Boolean).join(' · ');
}
function reviewTracking(result) {
  const {clip,found_share,lost,notes,samples,verified}=result;
  const report={found_share,lost,notes,samples,verified};
  const apply=()=>{
    remember();segment=null;movie=null;dirty=true;
    review.transfer(clips[index],clip);
    clips[index]=clip;trackReports.set(clip,report);
    draw();tab('single');
    toast(`已跟踪片段 ${pad(index+1)} · 有效覆盖 ${Math.round(found_share*100)}%${lost.length?'，请复核丢失区间':''}`,4500);
  };
  if(result.status==='locked')return apply();
  modal('跟踪结果需要复核',`<p>${esc(trackSummary(report))}</p>
    <p class="muted">可先应用并查看单段预览。解除跟踪可以恢复原关键帧。</p>
    <button id="keepOriginal">保留原镜头</button><button class="primary" id="useTrack">应用跟踪</button>`);
  $('keepOriginal').onclick=()=>dialog.close();
  $('useTrack').onclick=()=>{dialog.close();apply()};
}
async function execute(action,data, play=false, resumeId=null) {
  if (busy) return;
  video.pause(); dialog.close(); setBusy(true,'准备中…');
  try {
    const id=resumeId || (await request(action,data)).id;
    persist({pending:{id,action,curve:data?.curve}});
    let job;
    do {
      await delay(350); job=await request('jobs/'+id); progress(job.message);
    } while(job.status==='running');
    if(job.status !== 'done') throw Error(job.message);
    const result=job.result;
    if(action==='suggest'||action==='camera') {
      if(!result.clips.length)return review.show(result.review);
      remember();
      if(data?.curve!==undefined)curveEditor.set(data.curve);
      replaceShots(result,action==='camera'); movie=null; dirty=true;segment=null;
      if(action==='suggest'){index=0;pos=0}
      draw();
      const rolls=clips.filter(c=>c.transition==='roll').length;
      const {shots,checked,filtered,target_seconds}=result.review;
      const peaks=shots.filter(r=>r?.peak!=null).length;
      toast([`已更新 ${clips.length} 段 · ${+total().toFixed(2)} 秒`,peaks&&`${peaks} 个峰值`,
        rolls&&`${rolls} 次翻滚`,checked&&`抽检 ${checked} 段，过滤 ${filtered.length} 段`,
        total()+.05<target_seconds&&'未满目标时长'].filter(Boolean).join(' · '),4200);
    } else if(action==='track') {
      reviewTracking(result);
    } else if(action==='preview_clip'){
      segment={index:result.index,video:result.video}; pos=clipStart();autoplay=true;draw();
      toast(`片段 ${pad(index+1)} · ${result.cache_hits?'已复用预览':'已渲染'} · ${result.size}`);
    } else if(action==='render') {
      segment=null;movie=result.video; autoplay=play; draw();
      toast(`整片预览 · 渲染 ${result.rendered_clips} 段，复用 ${result.cache_hits} 段 · ${result.size}`);
    } else if(action==='save') {
      projectId=result.id; name=result.name; dirty=false;
      projects.unshift({...result,count:result.clips.length,preview:!!result.video});
      toast('已在工作区保存独立方案');
    } else if(action==='studio') {
      lastExport=result; showExportResult();
    }
  } catch(err) { problem(err); }
  finally { setBusy(false); persist(); }
}
function render(play=false) {
  if (active()) execute('render',{...cut(),long_side:longSide,use_proxy:proxy},play);
}
$('playClip').onclick=()=>{
  video.pause();
  if(segment){segment=null;draw();return}
  // Each encoded shot rounds its duration to a frame. Seeking into the
  // full MP4 by source time can show a few frames of a neighbouring shot.
  execute('preview_clip',{...cut(),index,long_side:longSide,use_proxy:proxy});
};
function rangePaint(input) {
  input.style.setProperty('--value', (input.value-input.min)/(input.max-input.min)*100+'%');
}
function paintChoices() {
  $$('#ratios button').forEach(b=>b.classList.toggle('on',b.dataset.value===aspect));
  $$('#styles button').forEach(b=>b.classList.toggle('on',b.dataset.value===style));
  $('power').textContent=$('intensity').value+'%'; rangePaint($('intensity'));
  $('rollLine').hidden=style!=='freestyle';
  $('presetLine').hidden=style!=='freestyle';
  $('curveEdit').hidden=style!=='freestyle';
  $('autoRoll').disabled=+$('intensity').value<50;
  $('intensity').disabled=style==='steady';
  $('powerLabel').style.opacity=style==='steady'?.48:1;
  $('powerLabel').title=style==='steady'?'平稳模式按机头方向跟随，选择 FPV 或花飞可调节强度':'';
}
function tab(id) {
  if (!active()) id='automatic';
  $$('nav button').forEach(b=>b.classList.toggle('on',b.dataset.tab===id));
  for(const pane of $$('.pane'))pane.hidden=pane.id!==id;
  if(id==='single') populateClip();
  if(id==='keys') {video.pause(); populateKeys()}
  else $$('.point.marked').forEach(el=>el.classList.remove('marked'));
}
const angles=[
  ['yaw','水平旋转',-180,180],['pitch','俯仰',-90,90],
  ['roll','横滚',-180,180],['fov','视场角',5,170],['distortion','镜头畸变',0,1]
];
function populateKeys() {
  const c=active(); if(!c) return tab('automatic');
  const keys=c.keyframes||[], t=pos-startAt(index);
  keyIndex=keys.reduce((best,k,i)=>Math.abs(k.t-t)<Math.abs(keys[best].t-t)?i:best,0);
  const selected=keys[keyIndex];
  $('keyTitle').textContent='片段 '+pad(index+1);
  $('keySelect').innerHTML=keys.map((k,i)=>`<option value="${i}">${pad(i+1)} · ${+k.t.toFixed(3)} 秒</option>`).join('')||'<option>无关键帧</option>';
  $('keySelect').disabled=!selected; $('deleteKey').disabled=!selected;
  $('keyLockLine').hidden=!selected; $('keyLock').checked=!!selected?.locked;
  $('addKey').disabled=!!c.follow;
  $('keyHelp').textContent=c.follow?'当前片段正在跟踪主体，手动运镜不可用。':
    selected?'金色菱形表示受保护的关键帧。「仅更新运镜」会保留这些帧，重新生成粗剪会替换时间线。':'在时间尺上定位，然后在播放头添加关键帧。';
  $('angles').hidden=!selected;
  $$('.point.marked').forEach(el=>el.classList.remove('marked'));
  if(!selected)return;
  $('keySelect').value=keyIndex;
  document.querySelector(`.curve[data-index="${index}"] [data-key="${keyIndex}"]`)?.classList.add('marked');
  $('angles').innerHTML=angles.map(([field,title,min,max])=>{
    let value=selected[field]??({fov:60,distortion:1}[field]??0);
    if(field==='yaw')value=((value+180)%360+360)%360-180;
    return `<label>${title}<output></output><input data-angle="${field}" type="range" min="${min}" max="${max}" step="${field==='distortion'?.01:.1}" value="${value}"></label>`;
  }).join('');
  for (const el of $$('#angles input')){
    el.oninput=()=>{rangePaint(el);el.previousElementSibling.textContent=el.value+(el.dataset.angle==='distortion'?'':'°')};
    el.oninput();
    el.onchange=()=>{
      const at=startAt(index)+Math.max(0,Math.min(selected.t,lengthOf(c)-.001));
      change(()=>{selected[el.dataset.angle]=+el.value;selected.locked=true},at);
    };
  }
}
function goKey(i,j) {
  video.pause();
  const c=clips[i];
  if(!c?.keyframes?.[j])return;
  seek(startAt(i)+Math.max(0,Math.min(c.keyframes[j].t,lengthOf(c)-.001)));
  tab('keys');
}
$('keySelect').onchange=()=>goKey(index,+$('keySelect').value);
$('keyLock').onchange=()=>{
  const key=active().keyframes[keyIndex],value=$('keyLock').checked;
  remember();key.locked=value;dirty=true;drawTimeline();persist();
};
$('deleteKey').onclick=()=>change(()=>active().keyframes.splice(keyIndex,1),pos);
$('addKey').onclick=async()=>{
  video.pause();
  const c=active(), time=pos-startAt(index);
  if(c.keyframes?.some(k=>Math.abs(k.t-time)<.01))return toast('此处已有关键帧，请先移动播放头');
  setBusy(true,'正在计算当前镜头角度');
  try {
    const key=await request('key',{clip:c,time,aspect});
    setBusy(false);
    change(()=>{c.keyframes=[...(c.keyframes||[]),key].sort((a,b)=>a.t-b.t)},pos);
  } catch(err){problem(err)} finally{setBusy(false)}
};
function populateClip() {
  const c=active();
  if(!c) return tab('automatic');
  const source=asset(c.file);
  review.shot();
  $('clipName').textContent=source.name;
  $('clipMeta').textContent=`片段 ${pad(index+1)} · 原片 ${seconds(source.duration)} · ${c.keyframes?.length||0} 个关键帧`;
  $('in').value=+c.in.toFixed(5); $('out').value=+c.out.toFixed(5);
  $('join').value=c.transition||'cut'; $('join').disabled=index===clips.length-1;
  $('stabilize').checked=c.stabilize!==false; $('horizon').checked=c.horizon_correct!==false;
  $('lut').value=c.dlogm_lut==null?'auto':c.dlogm_lut?'yes':'no';
  $('trackingState').hidden=!c.follow;
  if(c.follow){
    const report=trackReports.get(c), method={center:'居中跟随',flyby:'掠过回望',reveal:'逐渐揭示',orbit:'环绕构图'}[c.follow.style];
    $('trackInfo').textContent=[method,report&&trackSummary(report),'解除跟踪后可修改时长或手动取景。'].filter(Boolean).join(' · ');
  }
  $('in').disabled=$('out').disabled=!!c.follow;
}
$('releaseTrack').onclick=()=>{
  const c=active();
  if(!c.follow)return;
  change(()=>{c.follow=null;c.keyframes=c.tracking_backup||[];c.tracking_backup=null},pos);
  toast('已解除跟踪，恢复原关键帧');
};
$('trim').onclick=()=>{
  const c=active(), end=asset(c.file).duration;
  const read=field=>{
    const value=$(field).valueAsNumber;
    return c.follow||value===+c[field].toFixed(5)?c[field]:value;
  };
  const a=read('in'), b=read('out');
  if(!Number.isFinite(a+b)||a<0 || b>end+.005 || b-a<.1) return toast(`入点和出点应在 0 到 ${end.toFixed(2)} 秒内，至少保留 0.1 秒`);
  change(()=>{
    if(a!==c.in || b!==c.out){
      review.invalidate(c);
      const scale=(b-a)/lengthOf(c);
      for(const keys of [c.keyframes,c.tracking_backup])keys?.forEach(k=>k.t*=scale);
      c.auto_split=null;
    }
    if(c.transition!==$('join').value){c.auto_roll=null;c.transition_seconds=null}
    c.in=a; c.out=b;
    c.transition=$('join').value; c.horizon_correct=$('horizon').checked; c.stabilize=$('stabilize').checked;
    c.dlogm_lut=$('lut').value==='auto'?null:$('lut').value==='yes';
  });
};
$$('nav button').forEach(b=>b.onclick=()=>tab(b.dataset.tab));
$$('#ratios button').forEach(b=>b.onclick=()=>{if(b.dataset.value!==aspect) change(()=>aspect=b.dataset.value,pos)});
$$('#styles button').forEach(b=>b.onclick=()=>{style=b.dataset.value;paintChoices();persist()});
$('automatic').addEventListener('change',()=>persist());
$('intensity').oninput=paintChoices;
const motion=()=>({aspect,camera_style:style,intensity:+$('intensity').value/100,auto_roll:$('autoRoll').checked,
  preset:$('preset').value,match_peaks:$('matchPeaks').checked,curve:curveEditor.value()});
$('suggest').onclick=()=>{
  if(!$('target').reportValidity() || !$('shot').reportValidity() || !$('shot').value || !$('target').value) return toast('请设置目标时长和单段时长');
  if(chosen.size>32) return toast('每次粗剪最多选取 32 个素材');
  execute('suggest',{...motion(),...preferences(),files:files.filter(f=>chosen.has(f.id)).map(f=>f.id),target_seconds:+$('target').value,
    shot_seconds:+$('shot').value,transition:$('transition').value});
};
$('camera').onclick=()=>execute('camera',{...motion(),clips});
$('preview').onclick=()=>render();
$('undo').onclick=()=>step(undo,redo); $('redo').onclick=()=>step(redo,undo);
$('edit').onclick=()=>tab('single');
$('remove').onclick=()=>change(()=>clips.splice(index,1));
function move(from,to) {
  if(to>=0 && to<clips.length && from!==to) change(()=>{clips.splice(to,0,clips.splice(from,1)[0]);index=to});
}
$('left').onclick=()=>move(index,index-1); $('right').onclick=()=>move(index,index+1);


function visibleFiles() {
  const term=$('search').value.toLowerCase().trim();
  return files.filter(f=>(!onlySelected||chosen.has(f.id)) && (f.name.toLowerCase().includes(term) || shortName(f.name).includes(term)));
}
function checks() {
  const shown=visibleFiles().filter(f=>!f.error), n=shown.filter(f=>chosen.has(f.id)).length;
  $('all').checked=shown.length>0&&shown.length===n;
  $('all').indeterminate=n>0&&n<shown.length;
  for (const item of $$('.asset:not(.bad)')) {
    const on=chosen.has(item.dataset.id);
    item.classList.toggle('chosen',on); item.querySelector('input').checked=on;
  }
  updateControls();
}
function add(ids) {
  const input=files.filter(f=>ids.has(f.id)&&!f.error); if (!input.length) return;
  const len=Math.max(2,Math.min(20,+$('shot').value||5));
  if(clips.length+input.length>512)return toast('最多支持 512 个片段');
  change(()=>{
    index=clips.length;
    for(const f of input) {
      const a=Math.max(0,Math.round((f.duration-len)*.46*1000)/1000);
      clips.push({file:f.id,in:a,out:Math.min(a+len,f.duration),keyframes:[]});
    }
  });
  tab('single');
}
function drawLibrary() {
  if(!chosen.size)onlySelected=false;
  $('selected').setAttribute('aria-pressed',String(onlySelected));
  $('selected').title=onlySelected?'显示全部素材':'仅显示已勾选素材';
  $('count').textContent=files.length;
  const list=visibleFiles().sort((a,b)=>Number(!!a.error)-Number(!!b.error));
  $('bin').innerHTML=list.map(f=>{
    const detail=`${f.name}\n${f.recorded_at||''}  ·  ${f.fps} fps  ·  ${f.size_mb} MB\n${f.error||[f.proxy?'LRF 代理':'OSV 原片',f.color_mode||''].join(' · ')}`;
    return `<div class="asset ${f.error?'bad':''}" data-id="${esc(f.id)}" title="${esc(detail)}">
      <div class="thumb">${f.error?icon('warn'):`<img loading="lazy" src="/api/thumb/${f.id}" alt=""><input type="checkbox" aria-label="选择 ${esc(f.name)}"><button class="icon insert" title="加入时间线">${icon('plus')}</button>`}
      <time>${f.error?'无法读取':seconds(f.duration)}</time></div>
      <div>${esc(shortName(f.name))}<span class="sub">${f.error?'文件损坏':`${f.fps} fps · ${f.proxy?'代理':'原片'}`}</span></div>
    </div>`;
  }).join('') || `<div class="empty">${icon('folder')}${files.length?'没有匹配的素材':'导入 OSV 全景视频开始剪辑'}</div>`;
  checks();
}
$('bin').onclick=e=>{
  const el=e.target.closest('.asset:not(.bad)'); if(!el)return;
  const id=el.dataset.id;
  if(e.target.closest('.insert')) return add(new Set([id]));
  if(chosen.has(id)) chosen.delete(id); else chosen.add(id);
  if(onlySelected)drawLibrary();else checks();
};
$('selected').onclick=()=>{onlySelected=!onlySelected;$('search').value='';drawLibrary();$('bin').scrollTop=0};
$('search').oninput=drawLibrary;
$('all').onchange=()=>{ for(const f of visibleFiles()) if(!f.error) $('all').checked?chosen.add(f.id):chosen.delete(f.id); drawLibrary() };
$('addSelected').onclick=()=>add(chosen);
$('layout').onclick=()=>{
  const list=$('bin').classList.toggle('list');
  $('layout').innerHTML=icon(list?'grid':'list'); $('layout').title=list?'切换网格视图':'切换列表视图';
};
$('import').onclick=()=>$('file').click();
$('file').onchange=async()=>{
  const batch=[...$('file').files]; $('file').value=''; if(!batch.length)return;
  const errors=[]; let count=0;
  setBusy(true,'复制到工作区');
  try {
    for (const [i,file] of batch.entries()) {
      const label=`复制 ${i+1}/${batch.length} · ${file.name}`;
      progress(label);
      await new Promise(resolve=>{
        const xhr=new XMLHttpRequest();
        xhr.open('POST','/api/import?name='+encodeURIComponent(file.name));
        xhr.setRequestHeader('X-Workbench',token);
        xhr.upload.onprogress=e=>{if(e.lengthComputable)progress(label+' · '+Math.round(100*e.loaded/e.total)+'%')};
        xhr.onload=()=>{
          if(xhr.status===200)count++;
          else { try{ errors.push(JSON.parse(xhr.responseText).error) } catch {errors.push(file.name+' 复制失败')} }
          resolve();
        };
        xhr.onerror=xhr.onabort=()=>{errors.push(file.name+' 复制中断');resolve()};
        xhr.send(file);
      });
    }
    progress('正在分析工作区素材'); await scan();
    if(errors.length) modal(`已复制 ${count} 个文件`,`<p>${errors.map(esc).join('<br>')}</p>`);
    else toast(`已将 ${count} 个文件复制到工作区 footage/imports`);
  } catch(err){problem(err)} finally{setBusy(false)}
};
function drawTimeline() {
  const duration=total();
  $('lane').style.width=$('zoom').value+'%';
  const width=$('lane').clientWidth;
  const step=[.25,.5,1,2,5,10,15,30,60,120,300,600,1200].find(s=>width*s/Math.max(duration,.01)>70)||1800;
  const ticks=[];
  for(let j=0;j*step/5<duration && j<3000;j++) {
    const t=j*step/5, left=t/duration;
    const big=j%5===0 && (1-left)*width>38;
    ticks.push(`<div class="tick ${big?'big':''}" style="left:${left*100}%">${big?'<b>'+seconds(t)+(step<1?'.'+pad(Math.round(100*(t%1))):'')+'</b>':''}</div>`);
  }
  $('ruler').innerHTML=ticks.join('');
  const strip=movie?`/api/strip/${movie}?duration=${duration.toFixed(3)}`:'';
  const frames=[], curves=[];
  clips.forEach((c,i)=>{
    const d=lengthOf(c), share=d/duration, start=startAt(i), f=asset(c.file);
    const count=Math.max(1,Math.round(width*share/96)), title=esc(f.name);
    let cells='';
    if(strip) for(let j=0;j<count;j++) {
      const col=Math.min(71,Math.floor((start+d*(j+.5)/count)/duration*72));
      cells+=`<div style="background-image:url('${strip}');background-size:7200% 100%;background-position:${col/71*100}% center"></div>`;
    }
    const fallback=`/api/thumb/${f.id}${movie?'':'?t='+((c.in+c.out)/2).toFixed(2)}`;
    const effect=i<clips.length-1 && ({roll:'翻滚',planet:'小行星',whip:'甩镜'})[c.transition];
    frames.push(`<div class="clip" draggable="true" data-index="${i}" style="width:${share*100}%" title="${title} · 双击调整，拖动排序">
      <div class="caption"><span>${pad(i+1)}  &nbsp;${esc(shortName(f.name))}</span>${effect?'<em>'+effect+'</em>':''}<small>${+d.toFixed(1)}s</small></div>
      <div class="frames" style="background-image:url('${fallback}')">${cells}</div>${review.marker(i,c)}</div>`);
    // Plot the actual pitch track, in degrees. Diamonds correspond to authored keys.
    const keys=(c.keyframes||[]).filter(k=>k.t>=0 && k.t<=d+.001).sort((a,b)=>a.t-b.t);
    if(c.follow) {
      curves.push(`<div class="curve follow" data-index="${i}" style="width:${share*100}%" title="主体跟踪 · 双击查看">${icon('target')}主体跟踪</div>`);
      return;
    }
    const {pts,line}=pitchTrack(keys,d,c.smooth);
    curves.push(`<div class="curve" data-index="${i}" style="width:${share*100}%" title="俯仰角 · ${keys.length} 个关键帧${effect?' · '+effect:''}">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none"><polyline points="${line.map(p=>p.join(',')).join(' ')}" stroke="currentColor" vector-effect="non-scaling-stroke" stroke-width="1.3" fill="none"/></svg>
      ${pts.map(([x,y],j)=>`<span class="point${keys[j].locked?' locked':''}" data-key="${c.keyframes.indexOf(keys[j])}" style="left:${x}%;top:${y}%" title="${keys[j].locked?'已保护 · ':''}${+keys[j].t.toFixed(2)}s · 俯仰 ${+(keys[j].pitch||0).toFixed(1)}°"></span>`).join('')}</div>`);
  });
  $('clips').innerHTML=frames.join(''); $('motion').innerHTML=curves.join('');
  $('needle').hidden=!duration; rangePaint($('zoom')); sync(true);
}
function sync(force=false) {
  const duration=total(); pos=Math.max(0,Math.min(pos,duration));
  $('position').textContent=timecode(pos);
  $('duration').textContent=timecode(duration);
  $('needle').style.left=(duration?pos/duration*100:0)+'%';
  let k=0, target=pos+.00001;
  while(k<clips.length-1 && target>=lengthOf(clips[k])) target-=lengthOf(clips[k++]);
  if(force||index!==k) {
    index=k;
    $$('[data-index]').forEach(el=>el.classList.toggle('active',Number(el.dataset.index)===k));
    if(!$('single').hidden)populateClip();
    if(!$('keys').hidden)populateKeys();
    updateControls();
  }
  if(!scrubbing){
    const node=$('scroll'), x=$('needle').offsetLeft;
    if(x<node.scrollLeft || x>node.scrollLeft+node.clientWidth-26) node.scrollLeft=Math.max(0,x-node.clientWidth*.25);
  }
}
function showStill() {
  clearTimeout(frameTimer);
  const seq=++pictureSeq;
  if(previewToken() || !active()) return;
  $('loader').hidden=false;
  frameTimer=setTimeout(async()=>{
    try {
      const a=Math.max(0,index-1);
      const blob=await request('frame',{clips:clips.slice(a,index+2),aspect,index:index-a,time:pos-startAt(index)},true);
      if(seq!==pictureSeq)return;
      if(pictureUrl)URL.revokeObjectURL(pictureUrl);
      pictureUrl=URL.createObjectURL(blob); $('still').src=pictureUrl; $('still').hidden=false;
    } catch(err) { if(seq===pictureSeq)toast(err.message,5000) }
    finally { if(seq===pictureSeq)$('loader').hidden=true }
  },110);
}
function seek(t) {
  if(segment && (t<clipStart()||t>clipEnd()+.0001)){
    segment=null;pos=t;sync();draw();return;
  }
  pos=Math.max(0,Math.min(t,total())); sync();
  if(!scrubbing&&!$('keys').hidden)populateKeys();
  if(previewToken() && video.readyState)video.currentTime=pos-videoOffset();
  else showStill();
}
function draw() {
  video.pause(); clearTimeout(frameTimer); pictureSeq++;
  sync(true);
  const srcToken=previewToken();
  video.loop=!segment && $('loop').getAttribute('aria-pressed')==='true';
  $('still').hidden=$('loader').hidden=true;
  $('blank').hidden=!!clips.length; $('stale').hidden=!!srcToken || !clips.length;
  video.hidden=!srcToken;
  if(srcToken) {
    const src='/api/video/'+srcToken;
    if(video.getAttribute('src')!==src) { $('loader').hidden=false; video.src=src; video.load() }
    else if(video.readyState) {video.currentTime=pos-videoOffset();if(autoplay){autoplay=false;video.play().catch(()=>{})}}
  } else {
    if(video.hasAttribute('src')) {video.removeAttribute('src');video.load()}
    if(clips.length)showStill();
  }
  checks();paintChoices();drawTimeline();persist();
}
video.onloadedmetadata=()=>{if(previewToken())video.currentTime=Math.max(0,Math.min(pos-videoOffset(),video.duration-.01))};
video.onloadeddata=()=>{if(previewToken()&&!viewEditor.open){$('loader').hidden=true;if(autoplay){autoplay=false;video.play().catch(()=>{})}}};
video.onerror=()=>{
  if(previewToken() && video.hasAttribute('src')){movie=null;segment=null;autoplay=false;draw();toast('此预览不可播放，请重新渲染')}
};
function finishPlayback() {
  if(segment && $('loop').getAttribute('aria-pressed')==='true'){
    seek(clipStart());video.play().catch(()=>{});return;
  }
  video.pause();pos=clipEnd();
  sync();
}
function tick() {
  if(video.paused||!previewToken())return;
  pos=video.currentTime+videoOffset();
  if(segment && pos>=clipEnd())return finishPlayback();
  sync();requestAnimationFrame(tick);
}
video.onplay=()=>{video.classList.add('playing');$('play').innerHTML=icon('pause');tick()};
video.onpause=()=>{video.classList.remove('playing');$('play').innerHTML=icon('play');if(!$('keys').hidden)populateKeys()};
video.onended=finishPlayback;
function togglePlay() {
  if(!active()||busy||viewEditor.open)return;
  if(!previewToken())return render(true);
  if(!video.paused)return video.pause();
  if(pos>=clipEnd()-.025)seek(clipStart());
  video.play().catch(err=>toast(err.message));
}
$('play').onclick=togglePlay;
$('prev').onclick=()=>seek(startAt(Math.max(0,index-1)));
$('next').onclick=()=>seek(index+1<clips.length?startAt(index+1):total());
$('loop').onclick=()=>{
  const enabled=$('loop').getAttribute('aria-pressed')!=='true';
  $('loop').setAttribute('aria-pressed',enabled);video.loop=enabled&&!segment;
};
$('fullscreen').onclick=()=>document.fullscreenElement?document.exitFullscreen():$('monitor').requestFullscreen();
function scrub(e) {
  const rect=$('lane').getBoundingClientRect();
  seek((e.clientX-rect.left)/rect.width*total());
}
$('ruler').onpointerdown=e=>{video.pause();scrubbing=true;$('ruler').setPointerCapture(e.pointerId);scrub(e)};
$('ruler').onpointermove=e=>{if(scrubbing)scrub(e)};
$('ruler').onlostpointercapture=()=>{scrubbing=false;if(!$('keys').hidden)populateKeys()};
for (const el of [$('clips'),$('motion')]) {
  el.onclick=e=>{
    const peak=e.target.closest('[data-peak]');
    if(peak)return review.go(+peak.dataset.peak);
    const diamond=e.target.closest('[data-key]');
    if(diamond)return goKey(+diamond.closest('.curve').dataset.index,+diamond.dataset.key);
    if(active()){video.pause();scrub(e)}
  };
  el.ondblclick=()=>tab('single');
}
$('clips').ondragstart=e=>{
  dragFrom=Number(e.target.closest('.clip').dataset.index);
  e.dataTransfer.setData('text/plain',String(dragFrom)); e.dataTransfer.effectAllowed='move';
};
$('clips').ondragover=e=>{
  if(dragFrom<0)return;
  e.preventDefault(); const over=e.target.closest('.clip');
  $$('.clip').forEach(c=>c.classList.toggle('drag',c===over));
};
$('clips').ondrop=e=>{
  e.preventDefault();
  const over=e.target.closest('.clip');
  if(dragFrom>=0&&over)move(dragFrom,+over.dataset.index);
};
document.addEventListener('dragend',()=>{dragFrom=-1;$$('.drag').forEach(c=>c.classList.remove('drag'))});
$('zoom').oninput=drawTimeline;
$('zoomIn').onclick=()=>{$('zoom').stepUp(2);drawTimeline()};
$('zoomOut').onclick=()=>{$('zoom').stepDown(2);drawTimeline()};
$('fit').onclick=()=>{$('zoom').value=100;drawTimeline()};
new ResizeObserver(()=>drawTimeline()).observe($('scroll'));


function showSave() {
  modal('保存剪辑方案',`<label>方案名称<input class="entry" id="saveName" maxlength="100" value="${esc(name)}"></label>
    <p class="muted">保存在本地工作区 .workbench/projects，每次保存都会创建独立副本。</p>
    <button class="primary" id="confirmSave">保存方案</button>`);
  $('saveName').select();
  $('confirmSave').onclick=()=>{
    const title=$('saveName').value.trim();
    const settings={...preferences(),camera_style:style,intensity:+$('intensity').value/100,auto_roll:$('autoRoll').checked,
      target_seconds:Math.max(1,Math.min(180,+$('target').value||30)),shot_seconds:Math.max(2,Math.min(20,+$('shot').value||5)),transition:$('transition').value};
    if(title)execute('save',{...cut(),name:title,video:movie,settings,reports:reportRows(),review:review.serialize()});
    else $('saveName').focus();
  };
  $('saveName').onkeydown=e=>{if(e.key==='Enter') $('confirmSave').click()};
}
$('save').onclick=showSave;
$('quality').onclick=()=>{
  modal('预览设置',`<label class="row">长边分辨率<select id="size">${[960,1280,1920].map(n=>`<option value="${n}" ${n===longSide?'selected':''}>${n} px</option>`).join('')}</select></label>
    <label class="row">优先使用 LRF 代理<input id="proxy" type="checkbox" role="switch" ${proxy?'checked':''}></label>
    <p class="muted">仅用于本地预览，缺少代理时自动使用 OSV 原片。正式导出由 DJI Studio 读取原片。</p>
    <button id="qualityOK" class="primary">确定</button>`);
  $('qualityOK').onclick=()=>{longSide=+$('size').value;proxy=$('proxy').checked;dialog.close()};
};
function showExportResult() {
  const r=lastExport;
  modal('DJI Studio 导出完成',`<p>工程 ${r.project_id}${r.project_name?' · '+esc(r.project_name):''}</p>
    <p>${esc(r.size)} · ${esc(r.fps)} fps · ${r.duration} 秒</p><p>${esc(r.path)}</p>
    ${r.video?`<a class="btn primary" href="/api/video/${r.video}?download">${icon('download')}下载成片</a>`:''}`);
}
$('export').onclick=async()=>{
  video.pause();
  await readStatus();
  const unavailable=!studio.version||!studio.output;
  modal('导出视频',`<p>${esc(name)} &nbsp;·&nbsp; ${aspect} &nbsp;·&nbsp; ${+total().toFixed(2)} 秒</p>
    <label class="row">分辨率<select id="res"><option>4K</option><option>2.7K</option><option>1080P</option><option>720P</option></select></label>
    <label class="row">帧率<select id="fps">${[60,50,48,30,25,24].map(n=>`<option value="${n}">${n} fps</option>`).join('')}</select></label>
    <p class="muted">${unavailable?esc(studio.blocked||'请先运行 DJI Studio 并设置本机导出文件夹。'):`${studio.untested?'当前 DJI Studio 版本尚未验证。<br>':''}将在 DJI Studio 中新建独立工程，完成后自动检查成片。导出过程中请勿操作编辑器。<br>保存到 ${esc(studio.output)}`}</p>
    <button id="confirmExport" class="primary" ${unavailable?'disabled':''}>${icon('export')}用 DJI Studio 导出</button>
    ${movie?`<a class="btn" href="/api/video/${movie}?download">${icon('download')}下载当前预览 MP4</a>`:'<button id="makeDraft">先渲染本地预览</button>'}`);
  $('confirmExport').onclick=()=>execute('studio',{...cut(),resolution:$('res').value,fps:+$('fps').value});
  if($('makeDraft'))$('makeDraft').onclick=()=>render();
};
$('studioStatus').onclick=async()=>{
  await readStatus();
  modal('本机状态',`<p>DJI Studio &nbsp; ${esc(studio.version||'未检测到')} · ${studio.running?'运行中':'未运行'}</p>
    <p class="muted">素材目录<br>${esc(folder)}<br><br>DJI Studio 导出目录<br>${esc(studio.output||'未设置')}</p>
    <p class="muted">导入会复制 OSV、LRF 和 SRT 到工作区。原素材盘不会写入剪辑文件。</p>
    ${lastExport?'<button id="lastExport">查看最近导出</button>':''}`);
  if(lastExport)$('lastExport').onclick=showExportResult;
};
async function readStatus() {
  try {
    studio=await request('status');
    $('studioStatus').title=`DJI Studio ${studio.version||'未安装'} · ${studio.running?'运行中':'未运行'}`;
    $('studioStatus').querySelector('.dot').className='dot '+(studio.running?'on':studio.version?'ready':'');
  } catch {studio={}}
}
async function scan() {
  const data=await request('library');
  ({files,projects,token,folder}=data);
  chosen=new Set([...chosen].filter(id=>asset(id)&&!asset(id).error));
  $('import').title='将 OSV / LRF / SRT 复制到 '+folder+'\\imports';
  drawLibrary();return data;
}
$('refresh').onclick=async()=>{
  setBusy(true,'正在重新扫描工作区');
  try {await scan();const n=files.filter(f=>f.error).length;toast(`发现 ${files.length} 个素材${n?'，其中 '+n+' 个无法读取':''}`)}
  catch(err){problem(err)}finally{setBusy(false)}
};
async function openProject(key) {
  dialog.close();video.pause();setBusy(true,'正在读取剪辑方案');
  try {
    const data=key?await request('projects/'+key):{clips:[],aspect:'16:9',duration:30,name:'未命名剪辑',video:null};
    if(loaded) remember();
    clips=data.clips;aspect=data.aspect;movie=data.video;segment=null;
    restoreReports(data.reports);
    review.restore(data.review);
    projectId=key;name=displayName(data.name);dirty=false;index=0;
    pos=data.name==='all-flights-cut-070'&&total()>=18 ? 17.5 : 0;
    const settings=data.settings||{};
    style=settings.camera_style||(/freestyle|one-take-roll|花飞/.test(data.name)?'freestyle':'steady');
    // Older freestyle cuts used classic timing. Keep their label true to the saved edit.
    const firstMove=clips.find(c=>!c.follow && c.keyframes?.length);
    setPreferences(style==='freestyle' && firstMove && settings.curve===undefined
      ? {...settings,curve:firstMove.motion_curve??null} : settings);
    $('target').value=settings.target_seconds??Math.min(180,Math.max(1,Math.round(data.duration)));
    $('shot').value=settings.shot_seconds??(clips.length?Math.min(20,Math.max(2,Math.round(data.duration/clips.length*2)/2)):5);
    $('intensity').value=Math.round(100*(settings.intensity??(style==='freestyle'?.85:.80)));
    $('transition').value=settings.transition||'auto'; $('autoRoll').checked=settings.auto_roll??true;
    const sources=data.review?.sources?.filter(id=>asset(id)&&!asset(id).error);
    chosen=new Set(sources?.length?sources:clips.map(c=>c.file)); $('search').value='';$('zoom').value=100;
    onlySelected=!!(loaded && chosen.size); $('bin').scrollTop=0;
    tab('automatic'); drawLibrary(); draw();
  } catch(err) {problem(err)} finally {setBusy(false)}
}
$('project').onclick=()=>{
  modal('剪辑方案',`<button id="new">${icon('plus')}新建空白方案</button>
    <div class="projects">${projects.map(p=>`<button data-project="${p.id}" class="projectRow ${projectId===p.id?'current':''}">${icon('film')}<span>${esc(displayName(p.name))}<small>${p.aspect} · ${p.count} 个片段 · ${+p.duration.toFixed(2)} 秒 · ${p.preview?'有预览':'待渲染'}</small></span></button>`).join('')}</div>
    ${dirty?'<p class="muted">当前改动尚未保存，切换后可用撤销找回。</p>':''}`);
  $('new').onclick=()=>openProject(null);
  $$('[data-project]').forEach(el=>el.onclick=()=>openProject(el.dataset.project));
};
document.addEventListener('keydown',e=>{
  if(viewEditor.open && !dialog.open){
    if(e.key==='Escape')viewEditor.cancel();
    if(e.key==='Enter'&&e.target.tagName!=='BUTTON')$('applyView').click();
    return;
  }
  if(dialog.open||busy||e.target.matches('input,select,textarea'))return;
  const ctrl=e.ctrlKey||e.metaKey;
  if(ctrl&&e.code==='KeyZ') (e.shiftKey?$('redo'):$('undo')).click();
  else if(ctrl&&e.code==='KeyS') $('save').click();
  else if(e.code==='Space') togglePlay();
  else if(e.code==='Delete')$('remove').click();
  else if(e.code==='ArrowRight'||e.code==='ArrowLeft') {video.pause();seek(pos+(e.code==='ArrowRight'?1:-1)*(e.shiftKey?1:1/30))}
  else return;
  e.preventDefault();
});
window.addEventListener('pagehide',()=>{if(!busy)persist()});
window.addEventListener('beforeunload',e=>{if(dirty&&!busy){e.preventDefault();e.returnValue=''}});
async function start() {
  readStatus();setBusy(true,'正在读取本地素材');
  try {
    const data=await scan();
    setBusy(false);
    let previous;
    try {previous=JSON.parse(sessionStorage.getItem(storageKey))} catch {}
    // A local project link must never displace an unsaved cut or detach a running job.
    const url=new URL(location.href), requested=url.searchParams.get('project');
    const linked=requested&&projects.find(p=>p.id===requested);
    const canRestore=previous&&previous.clips.every(c=>asset(c.file)&&!asset(c.file).error);
    if(requested){
      url.searchParams.delete('project');
      history.replaceState(null,'',url);
    }
    if(linked&&!(canRestore&&(previous.dirty||previous.pending))){
      await openProject(linked.id);
      if(active()?.follow)tab('single');
    } else if(canRestore){
      restore(previous);
      if(linked&&linked.id!==previous.projectId)toast('已保留当前编辑，可从顶栏切换到链接中的方案');
    } else {
      const initial=projects.find(p=>p.name==='all-flights-cut-070')||projects.find(p=>p.preview)||projects[0];
      await openProject(initial?.id);
    }
    loaded=true;
    if(requested&&!linked)toast('找不到链接中的方案，请从顶栏选择本地方案');
    if(canRestore&&previous.pending&&data.last.id===previous.pending.id) await execute(previous.pending.action,previous.pending,false,previous.pending.id);
    else if(data.last.status==='running') toast('另一个窗口正在执行任务，请在原窗口查看进度');
    if(data.last.action==='studio'&&data.last.status==='done') lastExport=data.last.result;
  } catch(err) {setBusy(false);problem(err);$('bin').textContent='读取失败，请刷新'}
}
const review=createReview();
const curveEditor=createCurveEditor();
const viewEditor=createViewEditor();
start();
