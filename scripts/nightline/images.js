// Only fetch public artwork. Never send report URLs, cookies or ticket fragments.
(() => {
  const {root,origin,images,warmFont}=document.currentScript.dataset;
  const names=images.split(' '), station=!names.includes('conductor');
  const phone=matchMedia('(max-width: 600px) and (max-aspect-ratio:1/1)');
  const portrait=matchMedia('(max-aspect-ratio:1/1)');
  const small=new Set(['village','express','logotype','chief-berth','chief-coat','chief-locks','chief-offer']);
  const sheet=document.createElement('style');
  document.head.append(sheet);
  const rules=new Map(), pending=new Map();
  for(const name of names){
    const i=sheet.sheet.insertRule(`html .${name}{background-image:none}`,0);
    rules.set(name,sheet.sheet.cssRules[i].style);
  }
  const routeKey='nightline-fallback:'+origin;
  let direct=!!origin;
  try{if(Number(sessionStorage.getItem(routeKey))>Date.now())direct=false}catch{}
  async function fetchArt(path,timeout){
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),timeout);
    try{
      const res=await fetch(origin+path,{credentials:'omit',referrerPolicy:'no-referrer',redirect:'error',signal:controller.signal});
      if(!res.ok||res.headers.get('Content-Type')!=='image/webp')throw Error();
      const url=URL.createObjectURL(await res.blob());
      const image=new Image();image.src=url;
      try{await image.decode()}catch(err){URL.revokeObjectURL(url);throw err}
      return url;
    }finally{clearTimeout(timer)}
  }
  let failures=0;
  function tripFallback(){
    failures++;
    if(failures>=2){
      direct=false;
      try{sessionStorage.setItem(routeKey,String(Date.now()+60000))}catch{}
    }
  }
  const file=name=>root+(phone.matches&&small.has(name)?'compact-':'')+name+'.webp';
  function request(name){
    if(!rules.has(name))return;
    const path=file(name);
    if(!pending.has(path))pending.set(path,(async()=>{
      if(direct){
        try{
          const url=await fetchArt(path,12000);
          failures=0;
          return url;
        }catch{
          tripFallback();
        }
      }
      return path;
    })());
    return pending.get(path).then(async url=>{
      if(url.startsWith('/')){
        const image=new Image();image.src=url;
        try{await image.decode()}catch{}
      }
      if(path===file(name)){
        rules.get(name).backgroundImage=`url("${url}")`;
        document.documentElement.classList.add('art-'+name);
      }
      return url;
    });
  }
  const requested=new Set();
  function prepare(...keys){
    for(const key of keys){
      if(key==='actor'&&!requested.has(key)){
        requested.add(key);
        const reveal=()=>document.documentElement.classList.remove('waiting-actor');
        const deadline=setTimeout(reveal,8000);
        Promise.all(names.filter(n=>n.startsWith('actor-')).map(name=>request(name)))
          .then(()=>{clearTimeout(deadline);reveal()},reveal);
      }
      else if(rules.has(key)&&!requested.has(key)){requested.add(key);request(key)}
    }
  }
  let warmed=false;
  function warmFullFont(){
    if(warmed||!warmFont||!direct||typeof FontFace!=='function')return;
    warmed=true;
    const go=()=>{
      if(!direct)return;
      try{new FontFace('Noto Serif SC Warm',`url(${warmFont}) format('woff2')`).load().catch(()=>{})}catch{}
    };
    if(typeof requestIdleCallback==='function')requestIdleCallback(()=>setTimeout(go,600),{timeout:2500});
    else setTimeout(go,900);
  }
  function start(){
    if(station){
      const jobs=[];
      for(const name of names){
        if(rules.has(name)&&!requested.has(name)){requested.add(name);jobs.push(request(name))}
      }
      if(jobs.length)Promise.all(jobs).then(warmFullFont,warmFullFont);
    }
    else prepare('logotype',portrait.matches?'chief-berth':'chief-window','chief-coat','chief-offer','chief-locks','chief-left','chief-right');
  }
  if(!station){
    document.documentElement.classList.add('waiting-actor');
    window.nightlineArt=prepare;
    window.nightlineCover=new Promise(resolve=>{
      document.addEventListener('nightline:card',()=>resolve(request('conductor')),{once:true});
    });
  }
  start();
  portrait.addEventListener('change',start);
  phone.addEventListener('change',()=>{for(const key of requested)if(small.has(key))request(key)});
})();
