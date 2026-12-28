'use strict';

// Store source times on clip objects. Reordering a shot then only changes its timeline offset.
function createReview() {
  const rows=new WeakMap();
  let meta=null;
  const kinds={turn:'转弯',dive:'俯冲',climb:'爬升',low_fast:'低空高速',cruise:'巡航',
    hover:'悬停',pass:'掠过',orbit:'环绕',generic:'常规',follow:'主体跟踪',fallback:'补充镜头'};
  const descriptions={
    action_priority:'优先动作',scenic_priority:'优先风光',source_variety:'丰富素材来源',
    motion_variety:'丰富动作类型',gps_avoided:'已避开定位跳变',peak_aligned:'峰值居中',
    peak_near_edge:'峰值靠近边界',fallback:'可用区间补足时长',replacement:'替补入选',
    quality_unknown:'画质待复核',black:'持续黑屏',overexposed:'大面积过曝',frozen:'画面冻结',
    severe_blur:'严重模糊',sample_unavailable:'无法读取画面',insufficient_samples:'采样不足',
    manual_keep:'手动加回'
  };
  const labels=codes=>codes.map(code=>Object.hasOwn(descriptions,code)?descriptions[code]:code).join(' · ');
  const kind=row=>Object.hasOwn(kinds,row?.type)?kinds[row.type]:'常规';
  const peakAt=(i,r)=>startAt(i)+r.peak-clips[i].in;
  const time=t=>+t.toFixed(3)+' 秒';
  const peakText=(i,r)=>'动作峰值 '+time(peakAt(i,r));
  const serialize=()=>meta?{...meta,shots:clips.map(c=>rows.get(c)??null)}:undefined;
  function restore(report){
    if(!report){meta=null;return}
    const {shots,...rest}=report;
    meta=rest;
    clips.forEach((c,i)=>shots[i]?rows.set(c,shots[i]):rows.delete(c));
  }
  function replace(report,previous){
    if(!previous||!meta||!report)return restore(report);
    const shots=report.shots.map((row,i)=>{
      const next=clips[i];
      // A camera-only revision may join two halves of a continuous take again.
      const source=previous.find(c=>c.file===next.file&&c.in<=next.in+.001&&
        (c.out>=next.out-.001||(c.auto_split&&c.in===next.in)));
      const old=rows.get(source);
      if(!old||!row)return row;
      const {peak,strength,reasons,...detail}=old;
      return {...detail,...row,reasons:reasons.filter(r=>!['peak_aligned','peak_near_edge'].includes(r))};
    });
    restore({...meta,shots});
  }
  function marker(i,c){
    const row=rows.get(c);
    if(row?.peak==null)return '';
    const x=Math.max(0,Math.min(100,(row.peak-c.in)/lengthOf(c)*100));
    return `<button class="peakMarker" data-peak="${i}" style="left:clamp(6px,${x}%,100% - 6px)" title="${peakText(i,row)}" aria-label="定位${peakText(i,row)}"></button>`;
  }
  function go(i){
    dialog.close();video.pause();
    const c=clips[i],peak=rows.get(c)?.peak;
    seek(startAt(i)+(peak==null?0:Math.max(0,Math.min(peak-c.in,lengthOf(c)-.001))));
    tab('single');
  }
  function update(){
    const n=meta?.filtered.length||0;
    $('review').hidden=!meta;
    $('review').querySelector('span').textContent=n?`选片报告 · 过滤 ${n}`:'选片报告';
  }
  function shot(){
    const row=rows.get(active());
    $('shotInfo').hidden=!row;
    if(!row)return;
    $('shotInfo').textContent=[kind(row),row.quality?.status==='pass'?'质检通过':'',
      row.quality?.status==='unknown'?'画质待复核':'',row.peak!=null?peakText(index,row)+' ↗':'选片报告 ↗'].filter(Boolean).join(' · ');
    $('shotInfo').onclick=()=>row.peak==null?show():go(index);
  }
  const present=r=>clips.some(c=>c.file===r.file&&c.in<=r.in+.001&&c.out>=r.out-.001);
  const available=r=>asset(r.file)&&!asset(r.file).error&&asset(r.file).duration>=r.out-.005;
  function card(c,title,details,button){
    const source=asset(c.file);
    const thumb=available(c)?`<img loading="lazy" alt="" src="/api/thumb/${esc(c.file)}?t=${((c.in+c.out)/2).toFixed(2)}">`:'<span></span>';
    return `<div class="reviewRow">${thumb}<div><strong>${esc(title)}</strong>
      <small>${source?esc(shortName(source.name)):'素材不可用'} · ${+c.in.toFixed(2)}–${+c.out.toFixed(2)} 秒</small>
      <small>${esc(details)}</small></div>${button}</div>`;
  }
  function show(empty){
    const report=empty||serialize();
    if(!report)return;
    video.pause();
    const picks=empty?'':clips.map((c,i)=>{
      const r=report.shots[i], q=r?.quality;
      const info=[labels(r?.reasons||[]),q?.status==='pass'?`质检通过 · ${q.samples} 帧`:labels(q?.reasons||[])];
      const name=r?kind(r):'手动调整';
      return card(c,`${pad(i+1)}　${name}${r?.peak!=null?' · '+peakText(i,r):''}`,info.filter(Boolean).join(' · '),
        `<button data-jump="${i}">${r?.peak!=null?'定位峰值':'查看片段'}</button>`);
    }).join('');
    const dropped=report.filtered.map((r,i)=>{
      const status=!available(r)?'不可用':present(r)?'已在时间线':clips.length>=512?'已达上限':'';
      return card(r,'已过滤',labels(r.reasons),`<button data-keep="${i}" ${status?'disabled':''}>${status||'手动加回'}</button>`);
    }).join('');
    const title=({balanced:'均衡',classic:'经典',action:'动作优先',scenic:'风光优先'})[report.selection]||'运镜分析';
    const missing=report.target_seconds-total();
    const scope=report.sources?.length?` · ${report.sources.length} 份素材`:'';
    modal('选片报告',`<div class="reviewBody">
      <div class="reviewSummary">${title}${scope} · 抽检 ${report.checked} 段 · 过滤 ${report.filtered.length} 段</div>
      ${empty?'<p>没有可用片段，原时间线已保留。可手动加回或调整过滤设置后重试。</p>':''}
      ${!empty&&missing>.05?`<p>当前时间线比目标短 ${time(missing)}。</p>`:''}
      ${report.skipped.length?`<p>未能分析的素材：${esc(report.skipped.join('、'))}</p>`:''}
      ${dropped?`<h3>过滤记录 · 原片未改动</h3>${dropped}`:''}
      ${picks?`<h3>当前时间线 · ${time(total())}</h3>${picks}`:''}
    </div>`);
    $$('[data-jump]').forEach(el=>el.onclick=()=>go(+el.dataset.jump));
    $$('[data-keep]').forEach(el=>el.onclick=()=>{
      const r=report.filtered[+el.dataset.keep];
      if(!available(r)||present(r)||clips.length>=512)return;
      change(()=>{
        if(empty){
          const {shots,...analysis}=report;
          meta=analysis;
        }
        const c={file:r.file,in:r.in,out:r.out,keyframes:[]};
        rows.set(c,{type:'generic',reasons:['manual_keep',...r.reasons]});
        index=clips.length;clips.push(c);
      });
      dialog.close();tab('single');toast('已加到时间线末尾，可撤销');
    });
  }
  $('review').onclick=()=>show();
  return {serialize,restore,replace,marker,update,shot,go,show,
    invalidate:c=>rows.delete(c),transfer:(a,b)=>{if(rows.has(a))rows.set(b,rows.get(a))}};
}
