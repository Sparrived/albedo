// 月白 · 星穹礼服半身角色。只在调用 mountActor(parent) 时创建 DOM 并返回根节点；图层图片来自 CSS 的 .actor-<名>。
// parent 需带 .on 才显示并运行；离开视口、页面隐藏、body.still（暂停动效）或系统开启“减少动态效果”时暂停。
function mountActor(parent) {
  const add = (tag, cls, to) => {
    const node = document.createElement(tag);
    node.className = cls;
    to.append(node);
    return node;
  };
  const group = (name, to) => add('div', `actor-g-${name}`, to);
  const part = (name, to) => add('i', `actor-${name}`, to);
  const root = add('div', 'actor', parent);
  const inner = add('div', 'actor-in', root);
  const body = group('body', inner);
  const back = group('back', body);
  ['hair-back', 'wave-l', 'wave-r'].forEach(name => part(name, back));
  ['train', 'torso', 'gem'].forEach(name => part(name, body));
  for (const side of ['l', 'r']) {
    const arm = group(`arm-${side}`, body);
    part(`arm-upper-${side}`, arm);
    part(`arm-forearm-${side}`, group(`forearm-${side}`, arm));
  }
  ['bodice', 'brooch', 'bow'].forEach(name => part(name, body));
  const head = group('head', body);
  ['face', 'blush', 'mouth-smile', 'mouth-neutral', 'mouth-cat', 'mouth-happy'].forEach(name => part(name, head));
  const iris = [];
  for (const side of ['l', 'r']) {
    const ball = add('div', `actor-g-ball actor-g-ball-${side}`, head);
    part(`eye-sclera-${side}`, ball);
    iris.push(part(`eye-iris-${side}`, ball));
    ['lash', 'smile', 'star'].forEach(name => part(`eye-${name}-${side}`, head));
  }
  ['ear', 'curl', 'wisp'].forEach(name => ['l', 'r'].forEach(side => part(`${name}-${side}`, head)));
  ['bang-l', 'bang-r', 'bang-c', 'ahoge', 'brow-l', 'brow-r'].forEach(name => part(name, head));
  for (const side of ['l', 'r']) {
    const orn = group(`orn-${side}`, head);
    part(`tassel-${side}`, orn);
    part(`orn-${side}`, orn);
  }
  ['hairpin', 'crown'].forEach(name => part(name, head));
  // 宝石上的星光：[挂载位置, x%, y%, 大小, 延迟]
  for (const [to, x, y, size, delay] of [
    [head, 50.1, 10.4, '3.2%', '-1.3s'], [head, 28.8, 29.4, '2.6%', '-3.1s'], [head, 70.8, 28.8, '2.6%', '-.4s'], [head, 60.6, 26.4, '2.2%', '-2.2s'],
    [body, 50, 62.5, '3%', '-2.6s'], [body, 49.9, 55.9, '1.8%', '-.9s'],
  ]) {
    const glint = add('b', 'actor-glint', to);
    glint.style.cssText = `--x:${x}%;--y:${y}%;--s:${size};--d:${delay}`;
  }
  const hit = add('button', 'actor-hit', head);
  hit.type = 'button';
  hit.setAttribute('aria-label', '摸摸月白的头');

  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const still = () => document.body.classList.contains('still');
  let raf = 0, last = 0, clock = 0, off = false, wasOn = false, aim = false, px = 0, py = 0;
  let gx = 0, gy = 0, hx = 0, hv = 0, blinkAt = 3, blinkEnd = 0, petTimer = 0, wakeTimer = 0;
  let petCount = 0, petStreakAt = 0;
  const whispers = ['好啦，发型要被你揉乱了呀', '再摸下去，列车要开过头啦', '……那就只准再摸一下哦'];

  function tick(now) {
    raf = requestAnimationFrame(tick);
    const dt = Math.min(.05, (now - last) / 1000);
    last = now;
    clock += dt;
    // 视线跟随指针：离头部越远越偏向那边，超过约半个控制盒后封顶
    const box = head.getBoundingClientRect();
    let tx = 0, ty = 0;
    if (aim) {
      const dx = (px - box.left - box.width / 2) / (box.width * .6);
      const dy = (py - box.top - box.height * .36) / (box.width * .6);
      const len = Math.hypot(dx, dy);
      tx = len > 1 ? dx / len : dx;
      ty = len > 1 ? dy / len : dy;
    }
    const ease = 1 - Math.exp(-dt * 7);
    gx += (tx - gx) * ease;
    gy += (ty - gy) * ease;
    hv += ((gx - hx) * 38 - hv * 7) * dt; // 后发用弹簧滞后跟随头部
    hx += hv * dt;
    const breath = Math.sin(clock * 1.5), nod = Math.sin(clock * 1.5 - .7), drift = Math.sin(clock * .55);
    body.style.transform = `scale(${(1 + breath * .003).toFixed(4)},${(1 + breath * .006).toFixed(4)})`;
    head.style.transform = `translate(${(gx * .55 + drift * .1).toFixed(3)}%,${(gy * .3 - nod * .2).toFixed(3)}%) rotate(${(gx * 2.4 + drift * .6).toFixed(3)}deg)`;
    back.style.transform = `translate(${(hx * .3).toFixed(3)}%,${(-nod * .1).toFixed(3)}%) rotate(${(hx * 1.1 + drift * .3).toFixed(3)}deg)`;
    for (const node of iris) node.style.transform = `translate(${(gx * 7).toFixed(2)}%,${(gy * 5.5).toFixed(2)}%)`;
    if (blinkEnd && clock > blinkEnd) {
      root.classList.remove('blink');
      blinkEnd = 0;
    }
    if (clock > blinkAt) {
      root.classList.add('blink');
      blinkEnd = clock + .1;
      blinkAt = clock + (Math.random() < .18 ? .34 : 2.4 + Math.random() * 3.6);
    }
  }

  function sync() {
    const on = parent.classList.contains('on');
    root.classList.toggle('off', off || still());
    if (on && !wasOn && !reduced.matches && !still()) {
      inner.animate([{ opacity: 0, transform: 'translateY(4.5%) scale(.94)' }, { opacity: 1, transform: 'none' }], { duration: 1500, easing: 'cubic-bezier(.2,.7,.2,1)' });
      // 入场：先真正闭眼一秒，再睁开
      root.classList.add('blink');
      clearTimeout(wakeTimer);
      wakeTimer = setTimeout(() => root.classList.remove('blink'), 1000);
    }
    wasOn = on;
    const live = on && !off && !document.hidden && !reduced.matches && !still();
    if (live && !raf) {
      last = performance.now();
      raf = requestAnimationFrame(tick);
    } else if (!live && raf) {
      cancelAnimationFrame(raf);
      raf = 0;
    }
    if (!live) {
      root.querySelectorAll('.actor-puff,.actor-whisper').forEach(node => node.remove()); // 暂停时清掉飘字，避免定格在半空
    }
  }

  function pet() {
    const now = performance.now();
    petCount = now - petStreakAt < 8000 ? petCount + 1 : 1;
    petStreakAt = now;
    root.classList.add('happy');
    window.__nightlineSfx?.('sparkle');
    clearTimeout(petTimer);
    petTimer = setTimeout(() => root.classList.remove('happy'), 2300);
    if (reduced.matches || still()) return;
    for (let n = 0; n < 6; n++) {
      const puff = add('b', 'actor-puff', inner);
      puff.textContent = '♥✦✧'[n % 3];
      puff.style.cssText = `--x:${28 + Math.random() * 44}%;--y:${14 + Math.random() * 16}%;--dx:${(Math.random() - .5) * 16}%;--c:${n % 2 ? '#ffe0a5' : '#ffb6d5'};font-size:${(root.clientWidth * (2 + Math.random() * 1.6) / 100).toFixed(1)}px`;
      puff.addEventListener('animationend', () => puff.remove());
    }
    if (petCount >= 3) {
      root.querySelectorAll('.actor-whisper').forEach(node => node.remove());
      const note = add('b', 'actor-whisper', inner);
      note.textContent = whispers[(petCount - 3) % whispers.length];
      note.addEventListener('animationend', () => note.remove());
    }
  }

  hit.addEventListener('click', pet);
  addEventListener('pointermove', event => {
    px = event.clientX;
    py = event.clientY;
    aim = true;
  }, { passive: true });
  addEventListener('pointerup', event => {
    if (event.pointerType !== 'mouse') aim = false;
  }, { passive: true });
  document.documentElement.addEventListener('pointerleave', () => { aim = false; });
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', sync);
  new MutationObserver(sync).observe(parent, { attributes: true, attributeFilter: ['class'] });
  new MutationObserver(sync).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  new IntersectionObserver(entries => {
    off = !entries[entries.length - 1].isIntersecting;
    sync();
  }).observe(root);
  sync();
  return root;
}
