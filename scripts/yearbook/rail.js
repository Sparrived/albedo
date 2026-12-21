// Only a departure moves the camera. Reading a memory never moves the train.
const world=make(sky,'aside','world');
const vistas=['village','winter','sunrise'].map(name=>make(world,'div','land '+name));
const bridge=make(world,'canvas','viaduct');
const engine=make(world,'div','express');
const plume=make(engine,'div','steam');
for(let i=0;i<12;i++)make(plume,'i','').style.setProperty('--i',i);
make(engine,'i','beam');
const ink=bridge.getContext('2d');
const limit=(x,a=0,b=1)=>Math.min(b,Math.max(a,x));
const ease=x=>x*x*(3-2*x);
const mobile=matchMedia('(max-aspect-ratio:1/1)');
const route=make(document.body,'div','route');
route.setAttribute('aria-label','列车线路');
const pin=make(route,'div','loc');
function voice(node,label){
  const speaker=make(node,'span','speaker');
  make(speaker,'i','yuebai-face');
  make(speaker,'span','','月白');
  make(speaker,'small','',label);
  node.prepend(speaker);
}
const milestones=pages.map((p,i)=>{
  const stop=make(route,'span','');
  stop.style.left=`${100*i/(pages.length-1)}%`;
  const quotes=[...p.querySelectorAll('blockquote')];
  const stamp=p.querySelector('small');
  if(p.querySelector('.dial')){
    p.classList.add('clock-stop');
    const dialEl=p.querySelector('.dial');
    const copy=make(p,'div','clock-copy');
    for(const el of [...p.children])if(el!==dialEl&&el!==copy)copy.append(el);
    const hands=make(copy,'div','hands');
    hands.setAttribute('aria-live','polite');
    // Interactive 24-hour circadian mini skyline so readers see the whole day at a glance
    const wave=make(copy,'div','hour-wave');
    wave.setAttribute('aria-hidden','true');
    const maxH=Math.max(1,...hours);
    const waveBars=hours.map((n,h)=>{
      const bar=make(wave,'i','');
      bar.style.setProperty('--h',`${Math.max(10,Math.round(10+90*Math.pow(n/maxH,.75)))}%`);
      bar.title=`${pad(h)}:00 · ${n.toLocaleString()} 条`;
      bar.addEventListener('click',()=>setHour(h-hour));
      return bar;
    });
    const ticks=make(copy,'div','hour-ticks');
    ticks.setAttribute('aria-hidden','true');
    for(const lbl of ['00:00','06:00','12:00','18:00','23:00'])make(ticks,'span','',lbl);
    const controls=make(copy,'div','time-keys');
    let hour=peakHour;
    const bandOf=h=>h<5?'deep':h<8?'dawn':h<17?'day':h<20?'dusk':'night';
    function setHour(delta,silent=false){
      hour=(hour+delta+24)%24;
      const mark=`${pad(hour)}:00`;
      dialText.textContent=mark;
      dialEl.querySelector('i').textContent=mark;
      dialEl.style.setProperty('--hour',`${hour*15}deg`);
      dialEl.querySelectorAll('span').forEach((bar,j)=>bar.classList.toggle('peak',j===hour));
      waveBars.forEach((bar,j)=>bar.classList.toggle('active',j===hour));
      hands.textContent=`${mark} — ${pad((hour+1)%24)}:00　${hours[hour].toLocaleString()} 条消息`;
      p.dataset.hourBand=bandOf(hour);
      if(pages[current]===p)document.body.dataset.hourBand=p.dataset.hourBand;
      if(timer&&!silent)chime(60+Math.round(12*hours[hour]/maxH),.029);
    }
    const dialTo=e=>{
      const r=dialEl.getBoundingClientRect();
      const deg=(Math.atan2(e.clientY-r.top-r.height/2,e.clientX-r.left-r.width/2)*180/Math.PI+450)%360;
      const next=Math.round(deg/15)%24;
      if(next!==hour)setHour(next-hour);
    };
    let dialing=false;
    dialEl.addEventListener('pointerdown',e=>{dialing=true;dialEl.setPointerCapture(e.pointerId);dialTo(e)});
    dialEl.addEventListener('pointermove',e=>{if(dialing)dialTo(e)});
    dialEl.addEventListener('pointerup',()=>{dialing=false});
    dialEl.addEventListener('pointercancel',()=>{dialing=false});
    button(controls,'− 1h','倒拨一小时',()=>setHour(-1));
    button(controls,'回到峰值','回到峰值',()=>setHour(peakHour-hour));
    button(controls,'+ 1h','拨快一小时',()=>setHour(1));
    copy.querySelector('h2').textContent='最热闹的那一小时';
    copy.querySelector('p').textContent=`把这一年叠成一天，${pad(peakHour)} 点的你，话最多。`;
    setHour(0,true);
  }
  if(!quotes.length){
    if(p.dataset.stop==='train'&&days.length){
      p.classList.add('ledger');
      if(days.length>1){
        const monthly=Array(12).fill(0);
        days.forEach(([m,,n])=>{if(m>=1&&m<=12)monthly[m-1]+=n});
        const peakM=Math.max(1,...monthly);
        const pulse=make(p,'div','year-pulse');
        pulse.setAttribute('aria-hidden','true');
        monthly.forEach((n,idx)=>{
          const col=make(pulse,'span',n===peakM?'peak':'');
          const bar=make(col,'i','');
          bar.style.height=`${n?Math.max(16,Math.round(14+86*Math.pow(n/peakM,.7))):6}%`;
          if(!n)bar.className='empty';
          make(col,'em','',`${idx+1}`);
        });
        const ticketEl=p.querySelector('.ticket');
        if(ticketEl)ticketEl.before(pulse);
      }
    }
    if(p.matches('footer')){
      const sign=make(p,'div','colophon');
      const cardEl=p.querySelector('.atlas-card');
      if(!p.querySelector('.farewell')){
        for(const node of [...p.childNodes])if(node.nodeType===Node.TEXT_NODE&&node.data.includes('晚安'))node.remove();
        make(sign,'span','farewell','晚安，新的一年开心喵！');
        make(sign,'span','sig','—— 月白');
      }
      for(const node of [...p.childNodes])if(node!==sign&&node!==cardEl)sign.append(node);
      p.prepend(sign);
    }
    if(p.querySelector('.dial')||p.dataset.stop==='train'||p.matches('.quiz')){
      voice(stamp,'列车广播');
      stamp.classList.add('broadcast');
    }
    return stop;
  }
  const chapter=make(p,'header','station');
  p.prepend(chapter);
  const time=quotes[0].querySelector('time').textContent.slice(5,10);
  make(chapter,'em','',time);
  for(const e of [stamp,p.querySelector('h2'),p.querySelector(':scope > p')])if(e)chapter.append(e);
  const strip=make(p,'div','letters');
  chapter.after(strip);
  for(const el of [...p.children])if(el!==chapter&&el!==strip&&!el.matches('.sticker'))strip.append(el);
  const last=strip.querySelector(':scope > p');
  if(last)last.classList.add('answer');
  for(const speech of [chapter.querySelector('p'),last]){
    if(!speech)continue;
    speech.classList.add('speech');
    voice(speech,speech===last?'此刻的回音':'列车长');
  }
  p.classList.add('story-stop');
  if(!p.matches('.awaken')){
    const texts=quotes.map(q=>q.lastChild.textContent);
    if(texts.some(t=>/晚安/.test(t))&&texts.some(t=>/早安|早上好/.test(t)))p.classList.add('midnight');
    else if(texts.every(t=>t.includes('晚安')))p.classList.add('lullaby');
    else if(texts.some(t=>/代码|参数|更新/.test(t)))p.classList.add('console-strip');
    if(quotes.length>=3&&quotes.every(q=>q.querySelector('time').textContent===quotes[0].querySelector('time').textContent)){
      p.classList.add('burst');
      make(chapter,'strong','frozen-time',quotes[0].querySelector('time').textContent.slice(-8));
    }else{
      if(i%3===0&&!awards.has(p))p.classList.add('reverse');
      if(quotes.length===1)p.classList.add('solo');
    }
  }
  if(stamp)stamp.textContent=`沿途拾遗　/　${stamp.textContent.replace('✦','').trim()}`;
  quotes.forEach((q,j)=>q.style.setProperty('--tilt',`${j%2?1.2:-1.4}deg`));
  return stop;
});
const letterPage=book.querySelector('.letter');
let fold;
if(letterPage){
  letterPage.querySelector('small').textContent='月白的回信　·　今夜写给你';
  const ribbon=button(letterPage,'✧\n拆开月白的信','拆开月白的信',()=>{
    letterPage.classList.add('opened');ribbon.hidden=true;
    refreshSteps();
    if(timer)sfx('paper');
  });
  ribbon.className='unseal';letterPage.prepend(ribbon);
  fold=button(letterPage,'','翻到下一页',()=>step(1));
  fold.className='fold';
  letterPage.addEventListener('click',e=>{
    if(!e.target.closest('button')&&e.detail===1&&getSelection().isCollapsed)step(1);
  });
}
// The constellation is the map. Each signal is one day, not one station.
const lamps=days.map(([m,d,n])=>({m,d,n,intensity:Math.log1p(n)}));
const brightest=Math.max(1,...lamps.map(l=>l.intensity));
const timetable=book.querySelector('.timetable');
if(timetable){
  const sticky=make(timetable,'div','horizon');
  make(sticky,'small','','沿线灯火　/　一盏灯，一天');
  const stamp=make(sticky,'output','');
  const reading=make(sticky,'p','');
  const waveform=make(sticky,'div','waveform');
  waveform.setAttribute('aria-hidden','true');
  const bars=lamps.map(l=>{
    const bar=make(waveform,'i','');
    bar.style.height=`${10+89*Math.pow(l.intensity/brightest,3)}%`;
    return bar;
  });
  const track=make(sticky,'input','');track.type='range';track.min=0;track.max=days.length-1;
  track.setAttribute('aria-label','选择发言日');
  const hint=make(sticky,'small','','沿灯柱滑动或点亮一盏灯，听听这一天');
  const join=button(sticky,'✧　连成星座','连成星座',()=>step(1));
  join.className='join-stars';
  let picked=-1,scrubbing=false;
  function selectDay(i){
    if(picked===i)return;
    bars[picked]?.classList.remove('lit');bars[i].classList.add('lit');picked=i;
    const [m,d,n]=days[i];
    stamp.textContent=`${pad(m)} / ${pad(d)}`;
    reading.textContent=`这一天，你留下了 ${n.toLocaleString()} 条消息。`;
    track.value=i;track.setAttribute('aria-valuetext',`${m}月${d}日，${n}条消息`);
    if(pages[current]===timetable)drawTrack(innerWidth,Math.ceil(innerHeight*.18),camera*innerWidth*.38,i/Math.max(1,days.length-1));
  }
  const scrubTo=clientX=>{
    const rect=waveform.getBoundingClientRect();
    const idx=Math.round(limit((clientX-rect.left)/rect.width)*(days.length-1));
    if(idx!==picked){track.value=idx;track.oninput()}
  };
  waveform.addEventListener('pointerdown',e=>{scrubbing=true;waveform.setPointerCapture(e.pointerId);scrubTo(e.clientX)});
  waveform.addEventListener('pointermove',e=>{if(scrubbing)scrubTo(e.clientX)});
  waveform.addEventListener('pointerup',()=>{scrubbing=false});
  waveform.addEventListener('pointercancel',()=>{scrubbing=false});
  track.oninput=()=>{
    selectDay(+track.value);
    if(timer)chime([62,66,69,71,74,78,81][Math.round(6*lamps[picked].intensity/brightest)],.022);
    hint.textContent=timer?'音越高，那一天的话越多。':'打开右上角八音盒，再滑过灯火试试。';
  };
  const peak=Math.max(...days.map(x=>x[2]));
  selectDay(days.findIndex(d=>d[2]===peak));
}
const tunnel=make(document.body,'div','tunnel');
tunnel.setAttribute('aria-hidden','true');
const tunnelVeil=make(tunnel,'div','tunnel-veil');
const lampsWrap=make(tunnel,'div','tunnel-lamps');
const tunnelLamps=[0,1,2].map(()=>make(lampsWrap,'i',''));
const tunnelPlate=make(tunnel,'div','tunnel-plate');
make(tunnelPlate,'small','','午夜换乘');
const tunnelRoute=make(tunnelPlate,'div','tunnel-route');
const tunnelOld=make(tunnelRoute,'em','old','SiriusPulse');
const tunnelRail=make(tunnelRoute,'span','tunnel-rail');
make(tunnelRail,'b','','✦');
const tunnelNew=make(tunnelRoute,'em','new','Albedo');
const revealLight=make(sky,'aside','sunlight');
function drawTrack(w,h,travel,progress){
  const r=Math.min(devicePixelRatio,2.5);
  if(bridge.width!==Math.round(w*r)||bridge.height!==Math.round(h*r)){
    bridge.width=Math.round(w*r);bridge.height=Math.round(h*r);ink.setTransform(r,0,0,r,0,0);
  }
  ink.clearRect(0,0,w,h);
  const cell=limit(w*.12,86,245),offset=travel%cell;
  const stone=ink.createLinearGradient(0,0,0,h);
  stone.addColorStop(0,'#172347');stone.addColorStop(.55,'#0a112b');stone.addColorStop(1,'#050a1b');
  ink.fillStyle=stone;ink.strokeStyle='#bea57988';ink.lineWidth=1;
  for(let x=-offset-cell;x<w;x+=cell){
    ink.beginPath();ink.moveTo(x,0);ink.lineTo(x+cell,0);ink.lineTo(x+cell,h);ink.lineTo(x+cell*.94,h);
    ink.bezierCurveTo(x+cell*.94,0,x+cell*.06,0,x+cell*.06,h);ink.lineTo(x,h);ink.closePath();ink.fill();ink.stroke();
  }
  // Subtle rail bed, brass specular highlight, and wheel-track contact glow
  ink.fillStyle='#45385c';ink.fillRect(0,3,w,6);
  const railGlow=ink.createLinearGradient(0,0,w,0);
  railGlow.addColorStop(0,'#ffe0a566');railGlow.addColorStop(.55,'#fff4ce');railGlow.addColorStop(1,'#ffe0a577');
  ink.fillStyle=railGlow;ink.fillRect(0,0,w,2);
  ink.fillStyle='#ffbc68';
  for(let x=-(travel%13);x<w;x+=13)ink.fillRect(x,4,3,2);
  // The signal lights have the same order and relative intensities as the active days.
  if(lamps.length){
    const step=Math.max(13,w/27),index=progress*(lamps.length-1);
    for(let j=Math.max(0,Math.floor(index-w/step));j<Math.min(lamps.length,index+w/step);j++){
      const x=w*.58+(j-index)*step;
      const glow=lamps[j].intensity/brightest;
      ink.globalAlpha=.28+.72*glow;
      ink.beginPath();ink.arc(x,12,1.1+2.4*glow,0,7);ink.fill();
    }
    ink.globalAlpha=1;
  }
}
let camera=0,flight=0,boarding=0,extraTravel=0;
const quietMotion=()=>reduced.matches||document.body.classList.contains('still');
function renderTunnel(t){
  if(t<=0||t>=1){tunnel.classList.remove('active');return}
  tunnel.classList.add('active');
  const u=ease(t);
  const veilFade=Math.min(limit(t/.08),limit((1-t)/.08));
  tunnelVeil.style.opacity=veilFade.toFixed(3);
  tunnelVeil.style.transform=`translate3d(${(100-360*u).toFixed(2)}vw,0,0)`;
  // Warm ceiling-lamp streaks rushing horizontally right-to-left across the midnight tunnel
  tunnelLamps.forEach((lamp,idx)=>{
    const phase=(t*1.95+idx*.31)%1;
    const vis=Math.sin(phase*Math.PI)*Math.sin(t*Math.PI);
    lamp.style.opacity=(vis*.78).toFixed(3);
    lamp.style.transform=`translate3d(${(115-165*phase).toFixed(1)}vw,0,0)`;
  });
  // Centered station-transfer nameplate fades cleanly inside the 100% opaque midnight core
  const plateAlpha=Math.min(limit((t-.24)/.12),limit((.78-t)/.12));
  const spark=ease(limit((t-.26)/.46));
  tunnelPlate.style.opacity=plateAlpha.toFixed(3);
  tunnelPlate.style.transform=`translate3d(${(14-28*u).toFixed(1)}px,0,0)`;
  tunnelRail.style.setProperty('--p',spark.toFixed(4));
  tunnelOld.style.opacity=(1-.52*spark).toFixed(3);
  tunnelNew.style.opacity=(.42+.58*spark).toFixed(3);
}
function journey(position,crossT=0){
  camera=position;
  const w=innerWidth,h=innerHeight,idle=quietMotion();
  const fraction=position/(pages.length-1);
  renderTunnel(crossT);
  progress.style.transform=`scaleX(${fraction})`;
  pin.style.transform=`translateX(${route.clientWidth*fraction}px)`;
  const depart=ease(limit(position));
  const travel=position*w*.38+extraTravel;
  const winter=ease(limit((fraction-.29)*8));
  const morning=ease(limit((fraction-.74)*6));
  const intro=sky.firstElementChild;
  intro.style.opacity=1-depart;
  intro.style.translate=`${-depart*14}% 0`;
  vistas[1].style.opacity=winter;vistas[2].style.opacity=morning;
  for(let j=0;j<3;j++){
    const amount=limit(fraction*1.65-j*.36);
    vistas[j].style.transform=`translate3d(${(w-vistas[j].offsetWidth)*amount}px,0,0)`;
  }
  const railPos=mobile.matches?.275:.805;
  const speed=Math.sin(fraction*19+1);
  const height=h*(railPos+speed*.033);
  world.style.setProperty('--track',`${height}px`);
  const exit=ease(limit(position-(pages.length-3)));
  const head=w*(.79+.1*speed+exit*1.27)-(1-depart)*w;
  engine.style.setProperty('--warm',limit((fraction-.24)*1.35).toFixed(3));
  engine.style.transform=`translate3d(${head}px,${idle?0:1.25*Math.sin(travel*.05)}px,0)`;
  drawTrack(w,Math.ceil(h*.18),travel,fraction);
}
function runTrain(i,instant,cross=false){
  cancelAnimationFrame(flight);
  const from=camera, begin=performance.now(), baseExtra=extraTravel, span=cross?innerWidth*1.05:0;
  if(instant||quietMotion()||from===i&&!cross){setWarp(0);journey(i,0);return}
  function move(now){
    const t=limit((now-begin)/(cross?1450:850));
    setWarp(Math.sin(t*Math.PI)*(cross?1.1:.85));
    if(cross)extraTravel=baseExtra+span*ease(t);
    journey(from+(i-from)*ease(t),cross?t:0);
    if(t<1)flight=requestAnimationFrame(move);
    else{setWarp(0);if(cross)renderTunnel(0)}
  }
  flight=requestAnimationFrame(move);
}

// A beat is a deliberate reveal, not an elapsed time. Keep the original nodes
// so that going back preserves quiz selections, disclosures and the letter.
const beats=new Map();
for(const page of pages){
  const parts=[];
  if(page.matches('.story-stop')){
    const strip=page.querySelector('.letters');
    const quotes=[...strip.querySelectorAll('blockquote')];
    const chapter=page.querySelector('.station');
    const setup=chapter.querySelector('p');
    const end=strip.querySelector('.answer');
    const clues=[...strip.children].filter(el=>el.matches('blockquote,.journey'));
    const prompt=page.matches('.midnight')?'推开清晨的窗':page.matches('.crossing')?'穿过午夜':
      page.matches('.burst')?'再往上翻一条':page.matches('.console-strip')?'运行下一行':
      page.matches('.lullaby')?'再听一声晚安':'翻看下一张';
    const groups=page.matches('.burst')?quotes.slice().reverse().map(q=>[q]):
      page.matches('.midnight,.crossing')?[[quotes[0]],[...clues.slice(1)]]:
      Array.from({length:Math.ceil(quotes.length/2)},(_,i)=>quotes.slice(i*2,i*2+2));
    const parseDate=q=>{
      const m=q.querySelector('time')?.textContent.match(/(\d{4})\.(\d{2})\.(\d{2})/);
      return m?Date.UTC(+m[1],+m[2]-1,+m[3]):NaN;
    };
    for(const [j,group] of groups.entries()){
      const nodes=[];
      group.forEach((q,k)=>{
        if(k===1&&group.length===2&&q.matches('blockquote')&&group[0].matches('blockquote')&&!page.matches('.burst,.crossing')){
          const d1=parseDate(group[0]),d2=parseDate(q);
          if(Number.isFinite(d1)&&Number.isFinite(d2)){
            const span=Math.abs(Math.round((d2-d1)/86400000));
            const bridge=document.createElement('div');
            bridge.className='time-bridge';
            bridge.setAttribute('aria-hidden','true');
            bridge.textContent=span===0?'同一天':span===1?'次日':`相隔 ${span} 天`;
            q.before(bridge);
            nodes.push(bridge);
          }
        }
        nodes.push(q);
        if(q.nextElementSibling?.matches('details'))nodes.push(q.nextElementSibling);
      });
      if(!j&&setup)nodes.push(setup);
      parts.push({nodes,label:prompt});
    }
    if(end){
      const label=page.matches('.awaken')?'轻轻叫醒月白':page.matches('.burst')?'请刻字师傅回来':
        page.dataset.stop==='snow'?'接住雪花':page.dataset.stop==='fish'?'听月白辩解':
        page.matches('.crossing')?'等月白应一声':page.matches('.midnight')?'看看月白怎么算':'听月白接话';
      parts.at(-1).label=label;
      const reveal=strip.querySelector('[aria-label="重新刻字"]');
      if(reveal)reveal.hidden=true;
      parts.push({nodes:[end],reveal});
    }
    if(parts.length)beats.set(page,parts);
  }else if(page===letterPage){
    const lines=[...page.querySelectorAll('p')];
    if(lines.length)parts.push({nodes:lines,label:'翻到下一页'});
    if(parts.length)beats.set(page,parts);
  }
}
const originalBeats=new Map(beats);
const dock=make(document.body,'div','controls');
const back=button(dock,'↶','回到上一步',()=>step(-1));
const cue=button(dock,'','继续旅程',()=>step(1));
const signal=make(cue,'i','signal');
const cueText=make(cue,'span','');
const live=make(document.body,'div','announcer');
live.setAttribute('role','status');
const beacon=button(document.body,'','',()=>step(1));
beacon.className='beacon';
const beaconLabel=make(beacon,'span','');
const keepsake=make(document.body,'span','keepsake crystal');keepsake.hidden=true;
const daylight=make(world,'div','land sunrise daylight');
vistas[2].after(daylight);
const actions=new Map([['train','点亮沿线灯火'],['lights','连成星座'],['cosmos','驶入回忆'],['tower','穿过钟楼'],['post','抵达黎明']]);
const stampButton=book.querySelector('.ticket');
if(chart){
  const core=button(chart.querySelector('.atlas-map'),'驶入回忆','驶入回忆',()=>step(1));
  core.className='star-gate';
}
if(stampButton){
  const ticket=button(stampButton.parentElement,'',timetable?'点亮沿线灯火':'翻开星图',()=>step(1));
  ticket.className='ticket';ticket.append(...stampButton.childNodes);stampButton.remove();
}
const cueFor=page=>{
  if(page===letterPage&&!page.matches('.opened'))return '拆开月白的信';
  if(page.matches('.quiz')&&!page.querySelector('details').open)return '揭晓答案';
  const parts=beats.get(page),index=Number(page.dataset.beat||0);
  if(parts&&index<parts.length-1)return parts[index].label;
  if(pages[current+1]===letterPage&&letterPage)return '去收信';
  if(pages[current+1]?.matches('footer'))return '抵达黎明';
  if(page.matches('.story-stop'))return '鸣笛出发';
  return page.dataset.stop==='train'&&!timetable?'翻开星图':actions.get(scenes[current])||'鸣笛出发';
};
// Keep the action on the memo itself, with a native keyboard target at its edge.
const tab=button(document.body,'','',()=>step(1));
tab.className='note-tab';tab.hidden=true;
book.addEventListener('click',e=>{
  if(!e.target.closest('.letters blockquote,.speech')||e.detail>1||!getSelection().isCollapsed)return;
  step(1);
});
function showPart(parts,part){
  for(const p of parts)for(const node of p.nodes)node.hidden=p!==part;
}

// Measure only the current station. Split at object boundaries first, then
// split a single overlong speech or paragraph at the last fitting sentence.
function paginate(page){
  const source=originalBeats.get(page);
  if(!source||page===letterPage&&!page.matches('.opened'))return;
  const size=`${book.clientWidth}:${book.clientHeight}`;
  if(page.dataset.layout===size)return;
  const old=beats.get(page)[+page.dataset.beat||0];
  const anchor=old?.original||old;
  const offset=old?.offset||0;
  page.querySelectorAll('.continuation').forEach(n=>n.remove());
  page.classList.remove('tight');
  page.dataset.layout=size;
  tab.hidden=true;
  if(page===letterPage){fold.hidden=false;fold.textContent='翻到下一页　›';page.dataset.folio='1　/　1'}
  const output=[];
  const overflow=()=>book.scrollHeight>book.clientHeight+1;
  if(page!==letterPage){
    for(const part of source){
      showPart(source,part);
      if(overflow()){page.classList.add('tight');break}
    }
  }
  for(const part of source){
    showPart(source,null);
    const ordered=part.nodes.slice().sort((a,b)=>a.compareDocumentPosition(b)&Node.DOCUMENT_POSITION_FOLLOWING?-1:1);
    const start=output.length;
    let group=[];
    function flush(){
      if(!group.length)return;
      output.push({nodes:group,original:part,offset:output.length-start,label:page===letterPage?'翻到下一页':'继续读'});
      for(const n of group)n.hidden=true;
      group=[];
    }
    for(const node of ordered){
      node.hidden=false;
      if(group.length&&overflow())flush();
      if(overflow()&&node.matches('p,blockquote')){
        const text=node.lastChild;
        if(text?.nodeType===Node.TEXT_NODE){
          node.hidden=true;
          const chars=Array.from(text.data);
          let at=0;
          while(at<chars.length){
            const fragment=node.cloneNode(true);
            fragment.classList.add('continuation');fragment.hidden=false;node.before(fragment);
            let lo=1,hi=chars.length-at;
            fragment.lastChild.data=chars[at];
            if(overflow())lo=hi; // Huge system fonts: allow native reading rather than one character per page.
            while(lo<hi){
              const mid=Math.ceil((lo+hi)/2);
              fragment.lastChild.data=chars.slice(at,at+mid).join('');
              if(overflow())hi=mid-1;else lo=mid;
            }
            if(lo<chars.length-at){
              for(let k=lo;k>lo*.55;k--)if(/[。！？；，、\n]/.test(chars[at+k-1])){lo=k;break}
            }
            fragment.lastChild.data=chars.slice(at,at+lo).join('');at+=lo;
            group.push(fragment);
            if(at<chars.length)flush();
          }
          continue;
        }
      }
      group.push(node);
    }
    flush();
    if(output.length===start)output.push({...part,original:part,offset:0});
    output.at(-1).label=part.label;
    if(part.reveal)for(const p of output.slice(start))p.reveal=part.reveal;
  }
  beats.set(page,output);
  const first=output.findIndex(p=>p.original===anchor);
  const startNode=old?.original&&old.nodes[0];
  const matching=output.findIndex(p=>p.nodes.includes(startNode));
  page.dataset.beat=matching>=0?matching:Math.max(0,first+Math.min(offset,output.filter(p=>p.original===anchor).length-1));
}
function refreshSteps(){
  paginate(pages[current]);
  const page=pages[current],parts=beats.get(page);
  const idx=Number(page.dataset.beat||0),part=parts?.[idx];
  if(part){
    showPart(parts,part);
    const mark=page.querySelector('.award-stamp');if(mark)mark.hidden=!part.reveal;
    const strip=page.querySelector('.letters');
    if(strip)strip.dataset.counter=parts.length>1?`${pad(idx+1)}　/　${pad(parts.length)}`:'';
    else page.dataset.folio=`${idx+1}　/　${parts.length}`;
  }
  const wasAwake=actorStage.classList.contains('on');
  const awake=page.matches('.awaken')&&(!parts||part?.nodes.some(n=>n.matches('.answer'))||idx===parts.length-1);
  actorStage.classList.toggle('on',awake);actorStage.inert=!awake;
  if(awake&&!wasAwake){
    pulseMoon();
    if(timer)sfx('awaken');
  }
  const sunrise=page.matches('.midnight')&&(part?.original||part)===originalBeats.get(page)?.[1];
  revealLight.style.opacity=sunrise?.45:0;
  daylight.classList.toggle('daybreak',sunrise);
  keepsake.hidden=!book.dataset.crystal||!current||page.dataset.stop==='snow'||page.matches('footer');
  const label=cueFor(page);
  const focus=label==='轻轻叫醒月白'?'moon':label==='接住雪花'?'flake':
    label==='请刻字师傅回来'?'medal':label==='穿过钟楼'?'clock':
    label==='推开清晨的窗'?'sun':label==='穿过午夜'?'midnight':
    current&&label==='鸣笛出发'&&!page.matches('.awaken')&&!awards.has(page)&&current<pages.length-3?'engine':'';
  beacon.hidden=!focus;beacon.dataset.focus=focus;beaconLabel.textContent=label;
  beacon.setAttribute('aria-label',`画面互动：${label}`);
  beacon.classList.remove('nudge');
  clearTimeout(nudgeTimer);
  if(focus&&!quietMotion())nudgeTimer=setTimeout(()=>beacon.classList.add('nudge'),4500);
  live.textContent=page.dataset.label+(parts?`，第 ${idx+1} 段，共 ${parts.length} 段`:'');
  const distance=current/(pages.length-1);
  const speed=Math.sin(distance*19+1);
  beacon.style.setProperty('--engine-x',`${(0.735+speed*.1)*100}%`);
  beacon.style.setProperty('--engine-y',`calc(${80.5+speed*3.3}vh - min(4.5vw,84px))`);
  measure();
}
function measure(){
  const page=pages[current];
  book.classList.toggle('can-pan',book.scrollHeight>book.clientHeight+3);
  const remaining=book.scrollHeight-book.clientHeight-book.scrollTop;
  const more=remaining>3;
  const label=more?'继续读这一段':cueFor(page);
  cueText.textContent=label;cue.setAttribute('aria-label',label);
  const focus=beacon.dataset.focus;
  const note=!focus&&page.querySelector('.letters blockquote:not([hidden])');
  const onPaper=page===letterPage;
  if(fold){
    fold.hidden=!onPaper||!page.matches('.opened');
    fold.textContent=label+'　›';fold.setAttribute('aria-label',label);
  }
  if(note&&tab.parentNode!==note.parentNode)note.parentNode.append(tab);
  tab.hidden=!note;
  if(note){tab.textContent=label+'　›';tab.setAttribute('aria-label',label)}
  const direct=focus||note||page.querySelector('.ticket,.join-stars,.star-gate')||page.matches('.quiz:not(:has(details[open]))');
  cue.hidden=!current||!more&&(current===pages.length-1||direct||onPaper);
  back.hidden=!finished||!current;
  dock.hidden=back.hidden&&cue.hidden;
  beacon.hidden=more||!focus;
}
book.addEventListener('toggle',e=>{if(e.target.closest('.quiz.in-view'))measure()},true);
let lastAction=-Infinity,finished=false,nudgeTimer=0;
function step(direction,instant=false,fromKey=false){
  if(menu.open||boarding||(!finished&&direction<0))return;
  const now=performance.now();
  const rapidKey=fromKey&&(quietMotion()||now-lastAction<260);
  if(!instant&&!rapidKey&&now-lastAction<260)return;
  if(rapidKey)instant=true;
  lastAction=now;
  const page=pages[current];
  if(!current&&direction===1){ticketHit.click();return}
  if(direction>0&&book.scrollTop+book.clientHeight<book.scrollHeight-3||direction<0&&book.scrollTop>3){
    book.scrollTop+=direction*Math.max(60,book.clientHeight-65);measure();return;
  }
  if(!current)return;
  if(direction>0&&page===letterPage&&!page.matches('.opened')){page.querySelector('.unseal').click();return}
  if(direction<0&&page===letterPage&&page.matches('.opened')&&!Number(page.dataset.beat||0)){
    page.classList.remove('opened');page.querySelector('.unseal').hidden=false;refreshSteps();return;
  }
  if(direction>0&&page.matches('.quiz')&&!page.querySelector('details').open){page.querySelector('details').open=true;return}
  const parts=beats.get(page),idx=Number(page.dataset.beat||0)+direction;
  if(parts?.[idx]&&(page!==letterPage||page.matches('.opened'))){
    const effect=direction===1?beacon.dataset.focus:'';
    if(effect==='midnight'){
      runTrain(current,instant,true);
      if(timer&&!instant)sfx('cross');
    }
    if(effect==='flake'){
      book.dataset.crystal='saved';
      if(timer)sfx('sparkle');
      if(!instant&&!quietMotion()){
        const origin=charm.getBoundingClientRect();
        keepsake.hidden=false;
        const to=keepsake.getBoundingClientRect();
        keepsake.animate([{transform:`translate(${origin.x-to.x}px,${origin.y-to.y}px) scale(1.6) rotate(120deg)`},{transform:'none'}],{duration:850,easing:'cubic-bezier(.77,0,.175,1)'});
      }
    }
    page.dataset.beat=idx;
    if(parts[idx].reveal&&!page.querySelector('.award-stamp'))parts[idx].reveal.click();
    if(awards.get(page)?.old){awards.get(page).revealed=!!parts[idx].reveal;showAward(page)}
    book.scrollTop=0;refreshSteps();
    if(!instant&&!quietMotion()){
      const baseDelay=effect==='midnight'?720:0;
      for(const [j,node] of parts[idx].nodes.entries())node.animate([
        {opacity:0,transform:`translateY(${direction*14}px) rotate(${direction*1.2}deg)`},
        {opacity:1,transform:'none'}],{duration:effect==='midnight'?420:280,delay:baseDelay+65*j,fill:'backwards',easing:'cubic-bezier(.23,1,.32,1)'});
    }
    if(timer){
      if(page===letterPage)sfx('paper');
      else if(effect!=='flake'&&effect!=='midnight')chime(74+idx%5,.024);
    }
    return;
  }
  if(timer&&direction>0&&!instant){
    if(beacon.dataset.focus==='engine'||current>0&&current<pages.length-1)sfx('depart');
  }
  go(current+direction,instant);
}
function prepareScenery(i){
  const art=window.nightlineArt;
  if(!art||!i)return;
  art('village','express','yuebai-face');
  const until=Math.min(i+2,pages.length-1);
  if(until/(pages.length-1)>.29)art('winter');
  if(until/(pages.length-1)>.74)art('sunrise');
  for(const page of pages.slice(i,until+1)){
    if(page.matches('.midnight'))art('sunrise');
    const sticker=page.querySelector('.sticker');
    if(sticker)art(...sticker.classList);
    const key={podium:'medallion',tower:'astrolabe',snow:'crystal',fish:'koi',lagoon:'lagoon'}[page.dataset.stop];
    if(key)art(key);
    if(page.matches('.awaken'))art('actor');
  }
  if(until===pages.length-1)document.dispatchEvent(new Event('nightline:card'));
}
function go(i,instant=false,replay=false){
  if(!pages[i]||(!finished&&i!==current+1))return;
  if(i===pages.length-1)finished=true;
  menuButton.hidden=!finished||i===pages.length-1;
  if(replay){
    const page=pages[i];
    delete page.dataset.beat;
  if(awards.has(page))awards.get(page).revealed=false;
  }
  clearTimeout(boarding);boarding=0;
  const from=current;
  if(i===0){
    delete book.dataset.crystal;
    ticketHit.classList.remove('punched');
    placeTicket();
    for(const page of pages)delete page.dataset.beat;
    for(const prize of awards.values())prize.revealed=false;
    if(letterPage){letterPage.classList.remove('opened');letterPage.querySelector('.unseal').hidden=false}
    for(const d of book.querySelectorAll('details'))d.open=false;
    for(const option of book.querySelectorAll('.quiz button'))option.removeAttribute('aria-pressed');
    const question=book.querySelector('.quiz summary');if(question)question.textContent='我猜好了，揭晓吧';
  }
  milestones[from]?.removeAttribute('aria-current');milestones[i].setAttribute('aria-current','step');
  for(const p of pages)p.hidden=p!==pages[i];
  update(i);
  prepareScenery(i);
  const dial=pages[i].querySelector('.dial i');if(dial)dialText.textContent=dial.textContent;
  if(pages[i].dataset.hourBand)document.body.dataset.hourBand=pages[i].dataset.hourBand;
  else delete document.body.dataset.hourBand;
  if(soundHint)soundHint.hidden=!!timer||i>1;
  document.body.classList.toggle('passing',pages[i]===timetable);
  book.scrollTop=0;
  refreshSteps();runTrain(i,instant);
  if(from>=0){
    if(!instant&&!quietMotion()){
      const dir=i>from?1:-1;
      book.animate([{opacity:0,transform:`translateX(${dir*2.4}%)`},{opacity:1,transform:'none'}],
        {duration:360,delay:90,fill:'backwards',easing:'cubic-bezier(.22,1,.36,1)'});
      const kids=[...pages[i].querySelectorAll(':scope > :not([hidden]):not(.station):not(.letters), .station > :not([hidden]), .letters > :not([hidden])')].slice(0,7);
      kids.forEach((el,k)=>el.animate([{opacity:0,transform:'translateY(14px)'},{opacity:1,transform:'none'}],
        {duration:380,delay:140+k*52,fill:'backwards',easing:'cubic-bezier(.22,1,.36,1)'}));
    }
    if(timer&&!instant&&i<from)chime(69,.028);
    if(!dock.contains(document.activeElement)||document.activeElement.hidden)book.focus({preventScroll:true});
  }
}
book.tabIndex=-1;
book.setAttribute('aria-label','夜行线车厢');
document.documentElement.classList.add('aboard');
go(0,true);
book.addEventListener('scroll',measure,{passive:true});
const resize=new ResizeObserver(measure);pages.forEach(p=>resize.observe(p));
function settle(){runTrain(current,true);refreshSteps()}
addEventListener('resize',settle);reduced.addEventListener('change',settle);still.addEventListener('click',settle);
addEventListener('keydown',e=>{
  if(e.repeat||e.altKey||e.ctrlKey||e.metaKey||menu.open||e.defaultPrevented||e.target.closest('input,select,textarea'))return;
  if(e.key==='ArrowRight'||e.key==='ArrowLeft'){
    e.preventDefault();step(e.key==='ArrowRight'?1:-1,false,true);
  }else if((e.key===' '||e.key==='Enter')&&!e.target.closest('button,summary,a')){
    e.preventDefault();step(1,false,true);
  }
});
