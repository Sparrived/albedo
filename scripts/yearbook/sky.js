const book = document.querySelector('main');
const days = JSON.parse(book.dataset.days), hours = JSON.parse(book.dataset.hours);
const peakHour = hours.indexOf(Math.max(...hours));
const theme = !days.length ? '星海' : peakHour < 5 ? '深蓝' : peakHour < 11 ? '晨露' : peakHour < 17 ? '晴空' : peakHour < 21 ? '暮霞' : '月华';
book.dataset.theme=theme;
const first = book.firstElementChild, title = first.querySelector('h1');
const year = first.querySelector('small').textContent.match(/\d{4}/)?.[0] || '';
const sky = document.querySelector('#sky');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const make = (parent, tag, name, text = '') => {
  const node = document.createElement(tag);
  node.className = name;
  node.textContent = text;
  parent.append(node);
  return node;
};
const button = (parent, text, label, action) => {
  const b = make(parent, 'button', '', text);
  b.title = label;
  b.setAttribute('aria-label', label);
  b.onclick = action;
  return b;
};
let current = -1;
const chapters=[...book.querySelectorAll('section')];
const lastStory=chapters.findLast(p=>p.querySelector('blockquote'));
let chart;
if(days.length){
  chart=make(book,'section','star-chart');
  make(chart,'small','',`✧　${theme}　/　${year}`);
  make(chart,'h2','','你的星轨');
  chapters[1].after(chart);
  mountAtlas(chart,days,year);
  const card=chart.querySelector('.atlas-card');
  const finale=book.querySelector('footer');
  finale.append(card);
}
if(days.length>1){
  const lights=make(book,'article','timetable');
  lights.setAttribute('aria-label','沿线灯火');
  chapters[1].after(lights);
}
const pages = [...book.children];
first.querySelector('.moon')?.remove();
first.querySelector('small').textContent = `夜行特快　 /　${year}　 ·　${theme}篇`;
const logo=make(first,'div','logotype');
logo.setAttribute('role','img');logo.setAttribute('aria-label','月白夜行线');
title.before(logo);
// Keep the flattened illustration for the exported card. On screen the empty
// carriage and its passenger share one cover-fit coordinate system.
const windowArt=make(sky.firstElementChild,'div','chief-window');
make(windowArt,'div','chief-berth');
const passenger=make(windowArt,'div','passenger');
const conductor=make(passenger,'div','chief');
make(conductor,'div','chief-locks');
make(conductor,'div','chief-coat');
const offer=make(conductor,'div','offer');
make(offer,'div','chief-offer');
make(conductor,'div','chief-left');
make(conductor,'div','chief-right');
function pausePortrait(){windowArt.classList.toggle('idle',document.hidden)}
document.addEventListener('visibilitychange',pausePortrait);
pausePortrait();
const ticketHit=button(document.body,'','接过月白手中的车票，检票上车',()=>{
  if(current!==0||ticketHit.classList.contains('punched'))return;
  window.nightlineArt?.('village','express','yuebai-face');
  ticketHit.classList.add('punched');
  if(timer)sfx('punch');
  if(quietMotion())go(1);
  else boarding=setTimeout(()=>go(1),470);
});
ticketHit.className='hand-ticket';
make(ticketHit,'span','','轻点车票上车');
function placeTicket(){
  const rect=passenger.getBoundingClientRect();
  const tall=matchMedia('(max-aspect-ratio:1/1)').matches;
  ticketHit.style.left=`${rect.left-sky.firstElementChild.getBoundingClientRect().left+rect.width*(tall?.387:.389)}px`;
  ticketHit.style.top=`${rect.top+rect.height*(tall?.732:.727)}px`;
  ticketHit.style.width=`${Math.max(52,rect.width*.114)}px`;
  ticketHit.style.height=`${Math.max(44,rect.height*.088)}px`;
}
placeTicket();
addEventListener('resize',placeTicket);
const brand = make(document.body,'div','brand');
make(brand,'i','','☾');
make(brand,'span','','月白的记忆');
const nav = make(document.body,'nav','');
const pager = make(document.body,'div','pager');
const progress = make(document.body,'div','progress');
const number = make(pager,'span','');
const menu = make(document.body,'dialog','');
menu.setAttribute('aria-label','记忆目录');
button(menu,'关闭目录　×','关闭目录',()=>menu.close());
const pad = n => String(n).padStart(2,'0');
const art = new Map([['roof',sky.firstElementChild]]);
const theater=make(document.body,'aside','theater');
const actorStage=make(theater,'div','portrait');
mountActor(actorStage);
const charm=make(theater,'div','charm');
const dialText=make(charm,'span','');
const award=make(theater,'div','prize');
make(award,'div','medallion');
const prizeName=make(award,'span','');
const awards=new Map();
let pendingAward;
const dateStr=([m,d])=>`${pad(m)}.${pad(d)}`;
if(days.length){
  const ticket=make(chapters[1],'div','ticket');
  make(ticket,'span','','月白号　·　记忆专列');
  make(ticket,'strong','',days.length===1?dateStr(days[0]):`${dateStr(days[0])}　→　${dateStr(days.at(-1))}`);
  make(ticket,'small','','首末发言日　/　仅此一程');
}
const scenes = pages.map((page,i)=>{
  const name = page.querySelector('h1,h2')?.textContent || page.getAttribute('aria-label') || (page.matches('footer')?'尾声':'这一年');
  page.dataset.label=name;
  const words = page.querySelector('small')?.textContent || '';
  button(menu,`${pad(i+1)}　${name}`,name,()=>{menu.close();go(i,false,true)});
  let scene = ['tower','desk','sand','orbit'][i%4];
  let face;
  if (!i) scene='roof';
  else if(page===chart) scene='cosmos';
  else if(page.matches('.timetable'))scene='lights';
  else if (page.matches('footer')) {
    scene='dawn';
    const replayActions=make(page,'div','replay-actions');
    button(replayActions,'选站回看　☰','选站回看',openMenu);
    button(replayActions,'从头再读　↺','从头再读',()=>go(0));
  } else if (words.includes('回信')) {
    scene='post';page.classList.add('letter');
  } else if (words.includes('钟点')) {
    scene='tower';
    const dial=make(page,'div','dial');
    dial.setAttribute('aria-hidden','true');
    dial.style.setProperty('--hour',parseInt(name)*15+'deg');
    make(dial,'i','',name.slice(0,5));
    hours.forEach((n,h)=>{
      const bar=make(dial,'span','');
      bar.style.setProperty('--angle',`${15*h}deg`);
      bar.style.setProperty('--len',`${2+n/Math.max(...hours)*16}%`);
      if(h===peakHour)bar.className='peak';
    });
    page.prepend(dial);
  } else if (words.includes('你的时间')) {
    scene='train';
    const heading=page.querySelector('h2');
    const days=heading.textContent.match(/^\d+/)?.[0];
    if(days){heading.textContent=heading.textContent.slice(days.length);heading.prepend(make(heading,'span','big',days))}
  } else if (words.includes('短语')) {
    scene='desk';face='confused';page.classList.add('quiz');
    const details=page.querySelector('details');
    const options=make(page,'div','');details.before(options);
    const choices=[...details.querySelectorAll('p')];
    const count=p=>Number(p.textContent.split('　').pop().replace(/\D/g,''));
    const max=Math.max(...choices.map(count));
    for(const p of choices.sort((a,b)=>a.textContent.localeCompare(b.textContent,'zh'))){
      const word=p.textContent.split('　')[0];
      p.style.setProperty('--bar',`${100*count(p)/max}%`);
      button(options,word,word,()=>{
        details.open=true;
        details.querySelector('summary').textContent=count(p)===max?'猜对啦！':'再看看第一名是谁？';
        for(const b of options.children)b.setAttribute('aria-pressed',String(b.textContent===word));
      });
    }
  } else if (page===(lastStory||chapters.at(-1))) {
    scene='lagoon';page.classList.add('awaken');
  } else if (/雪|衣服/.test(name)) scene='snow';
  else if (/鱼/.test(name)) scene='fish';
  else if (/晚安|睡觉/.test(name)) {scene='desk';face='sleepy'}
  else if (/工伤|戳/.test(name)) {scene='fish';face='angry'}
  else if (/奖章|喜欢/.test(name)) {scene='orbit';face='love'}
  else if (/八月的最后|复读/.test(name)) {scene='desk';face='surprised'}
  else if (/咨询|吐槽/.test(name)) {scene='tower';face='smug'}
  else if (/明天|分钟|秒|时间|小时/.test(name)) scene='sand';
  else if (/过去|曾经|以前|忙|代码|更新/.test(name)) scene='train';
  if(page.querySelector('blockquote')&&!page.classList.contains('awaken')){
    const line=page.querySelector('p[style]')?.textContent||'';
    const candidate=line.match(/(?:刻一枚|颁给你)「([^」]{2,12})」/u)?.[1];
    const change=pendingAward&&line.match(/(?:改成|改为)[—：\s]+([^。\n]{2,12})。/u)?.[1];
    if(candidate||change){
      awards.set(page,{old:change?pendingAward:null,text:change||candidate});
      if(change&&pendingAward){
        const punch=page.querySelector('p[style]');
        const reveal=button(page,'请刻字师傅回来　✧','重新刻字',()=>{
          awards.get(page).revealed=true;
          reveal.hidden=true;
          const mark=make(page,'div','award-stamp',change);
          punch.after(mark);showAward(page);
          refreshSteps();
          if(timer)chime(86,.042);
        });
        punch.before(reveal);punch.hidden=true;
      }
      pendingAward=candidate;scene='podium';
    }
    if(page.hasAttribute('data-crossing')){
      scene='train';page.classList.add('crossing');
      const train=make(page,'div','journey','SiriusPulse　 · ─── ✦ ─── ·　 Albedo');
      page.querySelector('blockquote').after(train);
    }
  }
  if(face) page.prepend(make(page,'div',`sticker ${face}`));
  page.dataset.stop=scene;
  if(scene==='lagoon')art.set(scene,make(sky,'div',scene));
  [...page.children].forEach((el,j)=>el.style.setProperty('--delay',Math.min(j*.14,1.15)+'s'));
  return scene;
});
function showAward(page){
  const {old,text,revealed}=awards.get(page);
  prizeName.replaceChildren();
  if(old&&revealed)make(prizeName,'del','',old);
  make(prizeName,'strong','',old&&!revealed?old:text);
}
function update(i){
  pages[current]?.classList.remove('in-view');
  current=i;
  for(const [key,layer] of art) layer.classList.toggle('on',key===scenes[i]);
  const page=pages[i];
  page.classList.add('in-view');
  document.body.dataset.scene=scenes[i];
  actorStage.classList.remove('on');
  actorStage.inert=true;
  const instrument={snow:'crystal',fish:'koi',tower:'astrolabe'}[scenes[i]];
  charm.className='charm '+(instrument||'');
  dialText.textContent=instrument==='astrolabe'&&page.querySelector('.dial')?`${pad(peakHour)}:00`:'';
  if(awards.has(page))showAward(page);
  menu.querySelectorAll('button').forEach((b,k)=>b.toggleAttribute('data-here',k===i+1));
  if(!page.classList.contains('active')){
    page.classList.add('active');
    if(page!==chart&&!reduced.matches&&!document.body.classList.contains('still'))for(const el of page.querySelectorAll('b,.big')){
      const original=el.textContent, n=Number(original.replaceAll(',',''));
      if(!Number.isFinite(n))continue;
      const start=performance.now();
      requestAnimationFrame(function roll(now){
        const t=reduced.matches||document.body.classList.contains('still')?1:Math.min(1,Math.max(0,(now-start)/1300));
        el.textContent=t===1?original:Math.round(n*(1-(1-t)**4)).toLocaleString('en-US');
        if(t<1)requestAnimationFrame(roll);
      });
    }
  }
  number.textContent=i===0?'':i===pages.length-1?'终点':`${pad(i)} / ${pad(pages.length-2)}`;
}
function openMenu(){
  menu.showModal();menu.querySelector('[data-here]')?.focus();
}
const menuButton=button(nav,'☰','记忆目录',openMenu);
menuButton.hidden=true;
const still=button(nav,'Ⅱ','暂停动效',()=>{
  const paused=document.body.classList.toggle('still');
  still.textContent=paused?'▷':'Ⅱ';
  still.title=paused?'恢复动效':'暂停动效';still.setAttribute('aria-label',still.title);
  motion();
});

// Upgraded procedural celesta music box & night-train foley. Zero external audio or autoplay.
let audio, beat=0, timer, master, lp, reverbIn, windGain, noiseBuf;
const tune=[74,81,78,76,74,69,71,0,73,76,81,83,81,78,76,0,71,78,76,74,73,69,66,0,67,74,78,76,74,0,69,0];
function ensureAudio(){
  if(audio)return;
  audio=new AudioContext();
  master=audio.createGain();master.gain.value=.92;master.connect(audio.destination);
  lp=audio.createBiquadFilter();lp.type='lowpass';lp.frequency.value=4400;lp.Q.value=.7;lp.connect(master);
  // Dual-tap dreamy space echo for starry night celesta depth
  reverbIn=audio.createGain();reverbIn.gain.value=.28;
  const d1=audio.createDelay(1),d2=audio.createDelay(1),fb1=audio.createGain(),fb2=audio.createGain(),rf=audio.createBiquadFilter();
  d1.delayTime.value=.29;d2.delayTime.value=.43;fb1.gain.value=.32;fb2.gain.value=.26;
  rf.type='lowpass';rf.frequency.value=2100;
  reverbIn.connect(d1);reverbIn.connect(d2);
  d1.connect(rf);d2.connect(rf);
  rf.connect(fb1).connect(d2);rf.connect(fb2).connect(d1);
  rf.connect(master);
  // Reusable 2s pink-tinted noise buffer for soft carriage wind & foley
  const len=audio.sampleRate*2;
  noiseBuf=audio.createBuffer(1,len,audio.sampleRate);
  const ch=noiseBuf.getChannelData(0);
  let b0=0,b1=0,b2=0;
  for(let i=0;i<len;i++){
    const w=Math.random()*2-1;
    b0=.99765*b0+w*.099046;b1=.963*b1+w*.2965164;b2=.57*b2+w*1.0526913;
    ch[i]=(b0+b1+b2+w*.1848)*.09;
  }
  const wind=audio.createBufferSource();wind.buffer=noiseBuf;wind.loop=true;
  const wf=audio.createBiquadFilter();wf.type='bandpass';wf.frequency.value=340;wf.Q.value=.85;
  windGain=audio.createGain();windGain.gain.value=0;
  wind.connect(wf).connect(windGain).connect(master);wind.start();
}
function chime(note,volume){
  if(!note||!audio)return;
  const f=440*2**((note-69)/12),t=audio.currentTime;
  // Warm fundamental
  const o1=audio.createOscillator(),g1=audio.createGain();
  o1.type='sine';o1.frequency.value=f;
  g1.gain.setValueAtTime(.0001,t);g1.gain.linearRampToValueAtTime(volume,t+.014);
  g1.gain.exponentialRampToValueAtTime(.0001,t+3.1);
  o1.connect(g1);g1.connect(lp);g1.connect(reverbIn);
  o1.start(t);o1.stop(t+3.15);
  // Shimmering metallic tine overtone (2x triangle)
  const o2=audio.createOscillator(),g2=audio.createGain();
  o2.type='triangle';o2.frequency.value=f*2;
  g2.gain.setValueAtTime(.0001,t);g2.gain.linearRampToValueAtTime(volume*.18,t+.008);
  g2.gain.exponentialRampToValueAtTime(.0001,t+.52);
  o2.connect(g2);g2.connect(lp);g2.connect(reverbIn);
  o2.start(t);o2.stop(t+.56);
  // Delicate tine strike transient (4.02x sine)
  if(f<1400){
    const o3=audio.createOscillator(),g3=audio.createGain();
    o3.type='sine';o3.frequency.value=f*4.02;
    g3.gain.setValueAtTime(.0001,t);g3.gain.linearRampToValueAtTime(volume*.055,t+.004);
    g3.gain.exponentialRampToValueAtTime(.0001,t+.075);
    o3.connect(g3).connect(lp);
    o3.start(t);o3.stop(t+.09);
  }
}
function noiseBurst(freq,q,dur,vol,delay=0,type='bandpass',endFreq=freq){
  if(!audio||!noiseBuf)return;
  const t=audio.currentTime+delay;
  const src=audio.createBufferSource();src.buffer=noiseBuf;
  const flt=audio.createBiquadFilter();flt.type=type;flt.frequency.setValueAtTime(freq,t);
  if(endFreq!==freq)flt.frequency.exponentialRampToValueAtTime(endFreq,t+dur);
  flt.Q.value=q;
  const g=audio.createGain();
  g.gain.setValueAtTime(.0001,t);g.gain.linearRampToValueAtTime(vol,t+Math.min(.018,dur*.25));
  g.gain.exponentialRampToValueAtTime(.0001,t+dur);
  src.connect(flt).connect(g).connect(master);
  src.start(t,Math.random()*1.2,dur+.04);
}
function sfx(kind){
  if(!timer||!audio||document.hidden)return;
  const t=audio.currentTime;
  if(kind==='punch'){
    noiseBurst(1900,2.2,.055,.16);
    chime(78,.042);setTimeout(()=>timer&&chime(85,.046),70);
  }else if(kind==='depart'){
    noiseBurst(180,1.4,.09,.12,0);noiseBurst(220,1.6,.09,.1,.18);
    // Warm distant two-tone night-train whistle
    for(const [n,v] of [[62,.028],[69,.02]]){
      const o=audio.createOscillator(),g=audio.createGain(),f=440*2**((n-69)/12);
      o.type='triangle';o.frequency.setValueAtTime(f*.985,t+.04);o.frequency.exponentialRampToValueAtTime(f,t+.28);
      g.gain.setValueAtTime(.0001,t+.04);g.gain.linearRampToValueAtTime(v,t+.22);
      g.gain.exponentialRampToValueAtTime(.0001,t+1.15);
      o.connect(g).connect(reverbIn);g.connect(lp);o.start(t+.04);o.stop(t+1.2);
    }
  }else if(kind==='paper'){
    noiseBurst(1200,.9,.16,.07,0,'highpass',2600);
    chime(81,.034);
  }else if(kind==='sparkle'){
    chime(86,.024);setTimeout(()=>timer&&chime(93,.02),85);
  }else if(kind==='cross'){
    noiseBurst(260,.7,.95,.085,0,'bandpass',130);
    chime(69,.028);setTimeout(()=>timer&&chime(74,.032),420);setTimeout(()=>timer&&chime(81,.028),640);
  }else if(kind==='awaken'){
    [69,76,81,88].forEach((n,k)=>setTimeout(()=>timer&&chime(n,.026-k*.003),k*75));
  }
}
window.__nightlineSfx=sfx;
const refrain=[78,81,85,83,81,0,76,78,74,78,81,83,81,78,0,0,71,74,76,78,81,76,74,0,71,73,74,0,0,0,0,0];
function play(){
  if(!document.hidden){
    const scene=scenes[current], quiet=['lagoon','post','dawn'].includes(scene);
    const shift=theme==='暮霞'?3:theme==='晨露'?5:theme==='深蓝'?-2:0;
    const note=(quiet?refrain:tune)[beat];
    if(note)chime(note+shift,quiet?.024:.038);
    const root=[50,55,57,54,47,50,55,57][beat>>2]+shift;
    if(!(beat%4))chime(root,.028);
    if(!quiet&&beat%2)chime(root+(beat%4===1?7:12),.013);
    beat=(beat+1)%tune.length;
  }
}
let soundHint;
if(window.AudioContext){
  soundHint=button(nav,'开启夜行八音盒 ♫','开启背景八音盒音乐',()=>music.click());
  soundHint.className='sound-hint';
  const music=button(nav,'♫','背景音乐',()=>{
    if(timer){
      clearInterval(timer);timer=null;
      if(windGain&&audio)windGain.gain.setTargetAtTime(0,audio.currentTime,.18);
      setTimeout(()=>{if(!timer&&audio)audio.suspend()},260);
    }else{
      ensureAudio();audio.resume();
      if(windGain)windGain.gain.setTargetAtTime(.014,audio.currentTime,.6);
      play();timer=setInterval(play,460);
      if(soundHint)soundHint.hidden=true;
    }
    music.setAttribute('aria-pressed',String(!!timer));
  });music.setAttribute('aria-pressed','false');
  nav.prepend(soundHint);
}
const canvas=sky.querySelector('canvas'),ctx=canvas.getContext('2d');
const stars=Array.from({length:110},()=>[Math.random(),Math.random(),Math.random()]);
const motes=Array.from({length:22},()=>[Math.random(),Math.random(),Math.random(),Math.random()]);
const themeStar={深蓝:'#d8ceff',晨露:'#c0fff1',晴空:'#c6ecff',暮霞:'#ffd3c7',月华:'#ffe4ab',星海:'#ffe4ab'}[theme]||'#ffe4ab';
let frame,last=0,warp=0,moonPulse=0;
function setWarp(v){warp=v}
function pulseMoon(){moonPulse=performance.now()}
function draw(ms){
  frame=requestAnimationFrame(draw);
  if(ms-last<30)return;
  last=ms;
  const w=innerWidth,h=innerHeight,t=ms/1000,ratio=Math.min(2,devicePixelRatio);
  if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){
    canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);ctx.setTransform(ratio,0,0,ratio,0,0);
  }
  ctx.clearRect(0,0,w,h);
  const scene=scenes[current];
  const snow=scene==='snow',fish=scene==='fish',roof=scene==='roof',lagoon=scene==='lagoon',dawn=scene==='dawn';
  ctx.fillStyle=snow?'#ffffff':dawn?'#ffe0b8':themeStar;
  ctx.strokeStyle=fish?'#a9e9ff':themeStar;
  for(const [a,b,c] of stars){
    const x=(a*w+12*Math.sin(t*.35+b*8)+(warp?-t*140*(.4+c):0)%w+w)%w;
    const y=(b*h+t*(snow?48:fish?-18:dawn?-8:-4)*(c+.5)%h+h)%h;
    const alpha=(.46+.38*Math.sin(t*2.1+a*50))*(x<w*.46?.48:1);
    ctx.globalAlpha=alpha;
    if(warp>.06&&!snow&&!fish){
      const streak=warp*30*(.35+c);
      ctx.lineWidth=.7+c*.9;
      ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x+streak,y);ctx.stroke();
    }else{
      ctx.beginPath();ctx.arc(x,y,.55+c*(snow?3:fish?3.8:1.35),0,7);fish?ctx.stroke():ctx.fill();
    }
  }
  // Cover: warm embers drifting along Yuebai's wind-swept hair + 28° painted-angle meteor
  if(roof){
    ctx.fillStyle='#ffe29a';
    for(const [a,b,c,d] of motes){
      const mx=((a*w-t*(16+c*24))%w+w)%w;
      const my=h*(.16+b*.66)+Math.sin(t*1.1+d*6.28)*14;
      ctx.globalAlpha=(.18+.42*Math.sin(t*1.9+d*9))*(mx>w*.22&&mx<w*.82?1:.35);
      ctx.beginPath();ctx.arc(mx,my,.8+c*1.8,0,7);ctx.fill();
    }
    const mk=(t%5.8)/1.25;
    if(mk<1){
      const sx=w*(.44-.24*mk),sy=h*(.06+.19*mk);
      ctx.globalAlpha=Math.sin(mk*Math.PI)*.85;
      const tail=ctx.createLinearGradient(sx,sy,sx+120,sy-64);
      tail.addColorStop(0,'#fff9e2');tail.addColorStop(.35,'#ffdca088');tail.addColorStop(1,'transparent');
      ctx.strokeStyle=tail;ctx.lineWidth=1.5;
      ctx.beginPath();ctx.moveTo(sx,sy);ctx.lineTo(sx+120,sy-64);ctx.stroke();
    }
  }else if(lagoon){
    // Moon Lagoon: golden orbital glints around the moon ring, water shimmer column, rising blue petals
    const tall=h>w,mx=w*(tall?.5:.65),my=h*(tall?.24:.31);
    const rx=Math.min(w,h)*(tall?.24:.25),ry=rx*.34,tilt=-.31;
    ctx.fillStyle='#fff2c2';
    for(let i=0;i<10;i++){
      const ang=t*.28+i*(Math.PI*2/10);
      const ex=Math.cos(ang)*rx,ey=Math.sin(ang)*ry;
      const px=mx+ex*Math.cos(tilt)-ey*Math.sin(tilt);
      const py=my+ex*Math.sin(tilt)+ey*Math.cos(tilt);
      ctx.globalAlpha=.28+.55*(Math.sin(ang+t)*0.5+0.5);
      ctx.beginPath();ctx.arc(px,py,1.1+(i%3)*.6,0,7);ctx.fill();
    }
    if(!tall){
      // Gentle moonlight reflection ripples along lower-right water column
      ctx.strokeStyle='#e8f3ff';ctx.lineWidth=1.1;
      for(let i=0;i<9;i++){
        const ryPos=h*(.68+i*.031),spread=w*(.045+.042*Math.sin(i*1.3+t*.9));
        const cx=w*.63+Math.sin(t*1.2+i*1.7)*10;
        ctx.globalAlpha=.12+.14*Math.sin(t*1.8+i*2.1);
        ctx.beginPath();ctx.moveTo(cx-spread,ryPos);ctx.lineTo(cx+spread,ryPos);ctx.stroke();
      }
    }
    // Rising pale forget-me-not stardust from bottom stone ledges
    ctx.fillStyle='#a8d8ff';
    for(const [a,b,c,d] of motes){
      const px=a*w+Math.sin(t*.7+d*6)*18;
      const py=h-((t*(11+c*14)+b*h)%(h*.62));
      ctx.globalAlpha=(.15+.36*Math.sin(t*1.6+d*8))*(py>h*.42?1:.4);
      ctx.beginPath();ctx.arc(px,py,1+c*1.9,0,7);ctx.fill();
    }
    // Luminous awakening ripple when user wakes Yuebai
    if(moonPulse){
      const age=(ms-moonPulse)/1600;
      if(age<1){
        const r=Math.min(w,h)*(.08+.46*age);
        ctx.globalAlpha=(1-age)*(1-age)*.72;
        ctx.strokeStyle='#fff0c4';ctx.lineWidth=2.2*(1-age)+.6;
        ctx.beginPath();ctx.arc(mx,my,r,0,7);ctx.stroke();
      }else moonPulse=0;
    }
  }else if(!snow&&!fish){
    const k=(t%7)/1.4;
    if(k<1){
      const x=w*(.77-.5*k),y=h*(.02+.33*k);
      ctx.globalAlpha=Math.sin(k*Math.PI)*.85;
      const tail=ctx.createLinearGradient(x,y,x+125,y-56);
      tail.addColorStop(0,'white');tail.addColorStop(1,'transparent');ctx.strokeStyle=tail;ctx.lineWidth=1.2;
      ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x+125,y-56);ctx.stroke();
    }
  }
  ctx.globalAlpha=1;
}
function motion(){
  cancelAnimationFrame(frame);ctx.clearRect(0,0,canvas.width,canvas.height);
  if(document.hidden&&windGain&&audio)windGain.gain.setTargetAtTime(0,audio.currentTime,.1);
  else if(!document.hidden&&timer&&windGain&&audio)windGain.gain.setTargetAtTime(.014,audio.currentTime,.4);
  if(!document.hidden&&!reduced.matches&&!document.body.classList.contains('still'))frame=requestAnimationFrame(draw);
}
addEventListener('pointermove',e=>{
  if(reduced.matches||e.pointerType!=='mouse'||document.body.classList.contains('still'))return;
  const nx=e.clientX/innerWidth-.5,ny=e.clientY/innerHeight-.5;
  theater.style.setProperty('--dx',`${nx*22}px`);
  theater.style.setProperty('--dy',`${ny*16}px`);
  document.documentElement.style.setProperty('--px',nx.toFixed(4));
  document.documentElement.style.setProperty('--py',ny.toFixed(4));
},{passive:true});
document.documentElement.addEventListener('pointerleave',()=>{
  document.documentElement.style.setProperty('--px','0');
  document.documentElement.style.setProperty('--py','0');
});
reduced.addEventListener('change',motion);document.addEventListener('visibilitychange',motion);motion();
