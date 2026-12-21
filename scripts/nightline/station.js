const form=document.querySelector('form');
const field=document.querySelector('#ticket');
const button=form.querySelector('button');
const notice=document.querySelector('#notice');
const initial=notice.textContent, label=button.textContent;

function parseTicket(value){
  const raw=value.trim();
  if(/^[\w-]{43}$/.test(raw))return raw;
  if(/^#?ticket=[\w-]{43}$/.test(raw))return raw.split('=')[1];
  try{
    const link=new URL(raw);
    if(link.origin===location.origin && link.pathname===location.pathname && !link.username && !link.password){
      return /^#ticket=([\w-]{43})$/.exec(link.hash)?.[1];
    }
  }catch{}
}

function message(text,error=false){
  notice.classList.toggle('error',error);
  notice.textContent=text;
  field.setAttribute('aria-invalid',String(error));
}
function receive(){
  const raw=location.hash;
  history.replaceState(null,'',location.pathname);
  if(!raw||field.readOnly)return;
  field.value=raw.startsWith('#ticket=') ? parseTicket(raw)||'' : '';
  if(field.value)message('已收到你的车票，可凭原票反复乘坐。');
  else message('链接里的票码不完整，请重新粘贴。',true);
}
receive();
window.addEventListener('hashchange',receive);
button.disabled=false;
field.addEventListener('input',()=>{
  const ticket=parseTicket(field.value);
  if(ticket)field.value=ticket;
  message(ticket?'车票已填好，准备出发吧。':initial);
});
form.addEventListener('submit',async event=>{
  event.preventDefault();
  if(button.disabled)return;
  const ticket=parseTicket(field.value);
  if(!ticket){
    message(field.value.trim()?'请粘贴完整的车票链接或 43 位票码。':'请先填入月白发给你的车票。',true);
    field.focus();field.select();return;
  }
  field.readOnly=true;button.disabled=true;button.textContent='正在验票…';
  message('请稍候，月白正在核对车票。');
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),12000);
  try{
    const res=await fetch('exchange',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({ticket}),redirect:'error',signal:controller.signal});
    if(res.status===204){
      field.value='';button.textContent='验票成功';message('下一站，你的这一年。');
      document.body.classList.add('depart');
      const train=document.querySelector('.express');
      const next=()=>location.replace('report');
      if(matchMedia('(prefers-reduced-motion: reduce)').matches||!train.getClientRects().length)next();
      else setTimeout(next,650);
      return;
    }
    if(res.status===403||res.status===400){
      field.value='';message('没有找到这张车票，请核对票码或私聊月白。',true);
    }else throw Error();
  }catch{
    message('暂时无法验票，请检查网络后重试。',true);
  }finally{
    clearTimeout(timeout);
    if(!document.body.classList.contains('depart')){
      button.disabled=false;button.textContent=label;field.readOnly=false;field.focus();
    }
  }
});
