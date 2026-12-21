// 年度数据星图：每个有消息的日子是一颗星，按月把最亮的几颗连成星座；另绘一张可下载的 PNG 纪念卡。
// 由 sky.js 在同一 module 内调用，只依赖全局的 make / button。
function mountAtlas(page, days, year) {
  const NS = 'http://www.w3.org/2000/svg';
  const el = (parent, tag, attrs = {}, text = '') => {
    const node = document.createElementNS(NS, tag);
    for (const key in attrs) node.setAttribute(key, attrs[key]);
    node.textContent = text;
    parent.append(node);
    return node;
  };
  const names = ['一月', '二月', '三月', '四月', '五月', '六月', '七月', '八月', '九月', '十月', '十一月', '十二月'];
  const y = parseInt(year, 10);
  const spans = [31, (y % 4 === 0 && y % 100) || y % 400 === 0 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  const starts = spans.map((_, m) => spans.slice(0, m).reduce((a, b) => a + b, 0));
  const total = starts[11] + 31;
  const RIM = 468, BAND = 452, EDGE = 428, CORE = 152;
  const turn = i => i / total * 2 * Math.PI - Math.PI / 2;
  const at = (r, a) => [r * Math.cos(a), r * Math.sin(a)];
  const f1 = v => v.toFixed(1);
  const pt = (r, a) => at(r, a).map(f1).join(' ');
  let seed = ((y || 1) * 48271) % 2147483647;
  const rand = () => (seed = seed * 48271 % 2147483647) / 2147483647;

  // 数据：一天一颗星，话越多越亮、越靠近中心。
  const stars = days.filter(([m, d, n]) => spans[m - 1] >= d && d > 0 && n > 0)
    .map(([m, d, n]) => ({ m: m - 1, d, n, i: starts[m - 1] + d - 1 }))
    .sort((a, b) => a.i - b.i);
  const peak = Math.max(1, ...stars.map(s => s.n));
  const depth = n => peak > 1 ? Math.log(n) / Math.log(peak) : .5;
  for (const s of stars) {
    s.k = depth(s.n);
    [s.x, s.y] = at(EDGE - (EDGE - CORE) * s.k, turn(s.i + .5));
    s.cool = rand() < .3;
  }
  const sum = stars.reduce((a, s) => a + s.n, 0);
  let run = 0, best = 0, last = -2;
  for (const s of stars) {
    run = s.i === last + 1 ? run + 1 : 1;
    last = s.i;
    if (run > best) best = run;
  }

  // 星座：每月取最亮的七颗，用最小生成树连成只属于这一年的图形。
  const months = spans.map((_, m) => {
    const own = stars.filter(s => s.m === m);
    const top = [...own].sort((a, b) => b.n - a.n || a.i - b.i).slice(0, 7);
    const tree = top.slice(0, 1), rest = top.slice(1), edges = [];
    while (rest.length) {
      let bi = 0, bj = 0, near = Infinity;
      rest.forEach((p, i) => tree.forEach((q, j) => {
        const gap = (p.x - q.x) ** 2 + (p.y - q.y) ** 2;
        if (gap < near) { near = gap; bi = i; bj = j; }
      }));
      const [p, q] = [rest[bi], tree[bj]];
      edges.push([p, q, f1((p.x + q.x) / 2 + (rand() - .5) * 16), f1((p.y + q.y) / 2 + (rand() - .5) * 16)]);
      tree.push(rest.splice(bi, 1)[0]);
    }
    return { own, top, edges, sum: own.reduce((a, s) => a + s.n, 0) };
  });
  const spike = s => {
    const L = 7 + 13 * s.k, { x, y: yy } = s;
    return `M${f1(x)} ${f1(yy - L)}Q${f1(x)} ${f1(yy)} ${f1(x + L)} ${f1(yy)}Q${f1(x)} ${f1(yy)} ${f1(x)} ${f1(yy + L)}Q${f1(x)} ${f1(yy)} ${f1(x - L)} ${f1(yy)}Q${f1(x)} ${f1(yy)} ${f1(x)} ${f1(yy - L)}Z`;
  };
  for (const mo of months) for (const s of mo.top.slice(0, 3)) s.spark = spike(s);

  // 银河：一条与数据无关的装饰带，位置由年份决定。
  const haze = [];
  while (haze.length < 240) {
    const u = rand() * 2 - 1, w = (rand() + rand() + rand() - 1.5) * 78;
    const x = 452 * u + w * .56, yy = -268 * u + w * .83 + 46 * Math.sin(u * 2.4);
    const r = Math.hypot(x, yy);
    if (r > 136 && r < 444) haze.push([f1(x), f1(yy), f1(.7 + rand() * 1.2), f1(.1 + rand() * .28)]);
  }

  // 星图
  page.classList.add('has-atlas');
  const root = make(page, 'div', 'atlas');
  const svg = el(make(root, 'div', 'atlas-map'), 'svg', { viewBox: '-490 -490 980 980', role: 'img', 'aria-label': `${year} 年度星图，${stars.length} 颗星，按月连成星座` });
  const defs = el(svg, 'defs');
  const stops = (id, list) => {
    const g = el(defs, 'radialGradient', { id });
    for (const [offset, color, opacity = 1] of list) el(g, 'stop', { offset, 'stop-color': color, 'stop-opacity': opacity });
  };
  stops('atlas-disc', [[0, '#17275f'], [.72, '#0c1739'], [1, '#070e27']]);
  stops('atlas-halo', [[0, '#fff3cf', .85], [.35, '#ffe2a0', .32], [1, '#ffe2a0', 0]]);
  const ink = el(defs, 'filter', { id: 'atlas-ink', x: '-5%', y: '-5%', width: '110%', height: '110%' });
  el(ink, 'feTurbulence', { type: 'fractalNoise', baseFrequency: '.013', numOctaves: 2, seed: 5 });
  el(ink, 'feDisplacementMap', { in: 'SourceGraphic', xChannelSelector: 'R', yChannelSelector: 'G', scale: 8 });

  el(svg, 'circle', { r: RIM, fill: 'url(#atlas-disc)' });
  const grid = el(svg, 'g', { class: 'atlas-grid', filter: 'url(#atlas-ink)' });
  for (const r of [RIM, BAND]) el(grid, 'circle', { r });
  for (const r of [EDGE, (EDGE + CORE) / 2, CORE]) el(grid, 'circle', { r, class: 'atlas-guide' });
  let ticks = '';
  for (let i = 0; i < total; i++) ticks += `M${pt(BAND, turn(i))}L${pt(BAND - (starts.includes(i) ? 14 : 5), turn(i))}`;
  el(grid, 'path', { d: ticks });
  const hazeG = el(svg, 'g', { class: 'atlas-haze' });
  for (const [cx, cy, r, o] of haze) el(hazeG, 'circle', { cx, cy, r }).style.opacity = o;

  const sectorPath = m => {
    const a0 = turn(starts[m]), a1 = turn(starts[m] + spans[m]);
    return `M${pt(BAND, a0)}A${BAND} ${BAND} 0 0 1 ${pt(BAND, a1)}L${pt(CORE, a1)}A${CORE} ${CORE} 0 0 0 ${pt(CORE, a0)}Z`;
  };
  const sectorsG = el(svg, 'g', { class: 'atlas-sectors' });
  const wedge = el(svg, 'path', { class: 'atlas-wedge' });
  const ray = el(svg, 'line', { class: 'atlas-ray', x1: 0, y1: 0, x2: 0, y2: 0, opacity: 0 });
  const reticle = el(svg, 'circle', { class: 'atlas-reticle', cx: 0, cy: 0, r: 9, opacity: 0 });
  const figs = months.map((mo, m) => {
    if (!mo.edges.length) return null;
    const d = mo.edges.map(([p, q, cx, cy]) => `M${f1(p.x)} ${f1(p.y)}Q${cx} ${cy} ${f1(q.x)} ${f1(q.y)}`).join('');
    const node = el(svg, 'path', { class: 'atlas-fig show', d, pathLength: 1 });
    node.style.setProperty('--m', m);
    return node;
  });
  let selectedMonth = -1, focusedStar = null;
  const groups = months.map((mo, m) => {
    const sec = el(sectorsG, 'path', { class: 'atlas-sector', d: sectorPath(m) });
    sec.addEventListener('click', () => { select(selectedMonth === m ? -1 : m); window.__nightlineSfx?.('sparkle'); });
    const g = el(svg, 'g', { class: 'atlas-m' });
    for (const s of mo.own) {
      const size = 1.5 + 4 * s.k, pos = { cx: f1(s.x), cy: f1(s.y) };
      const halo = el(g, 'circle', { ...pos, r: f1(size * 3.4), class: 'atlas-glow' });
      halo.style.opacity = .3 + .6 * s.k;
      halo.style.setProperty('--i', s.i);
      const dot = el(g, 'circle', { ...pos, r: f1(size), class: 'atlas-star' });
      dot.style.setProperty('--i', s.i);
      dot.style.setProperty('--tint', s.cool ? '#dbe9ff' : '#fff4d6');
      const hit = el(g, 'circle', { ...pos, r: f1(Math.max(11, size * 2.5)), class: 'atlas-star-hit' });
      el(hit, 'title', {}, `${s.m + 1} 月 ${s.d} 日 · ${s.n} 条`);
      hit.addEventListener('pointerenter', () => inspectStar(s, false));
      hit.addEventListener('pointerleave', () => { if (focusedStar === s) clearStar(); });
      hit.addEventListener('click', e => {
        e.stopPropagation();
        if (selectedMonth !== m) select(m);
        inspectStar(s, true);
        window.__nightlineSfx?.('sparkle');
      });
    }
    for (const s of mo.top.slice(0, 3)) el(g, 'path', { class: 'atlas-spike', d: s.spark }).style.setProperty('--i', s.i);
    return g;
  });
  const core = el(svg, 'g', { class: 'atlas-core' });
  el(core, 'circle', { r: CORE - 22 });
  el(core, 'text', { class: 'atlas-year', y: 12 }, year);
  const cap = el(core, 'text', { class: 'atlas-cap', y: 50 });

  // 侧栏：读数、月份、纪念卡
  const side = make(root, 'div', 'atlas-side');
  const read = make(side, 'p', 'atlas-read');
  read.setAttribute('aria-live', 'polite');
  const picks = make(side, 'div', 'atlas-picks');
  picks.setAttribute('role', 'group');
  picks.setAttribute('aria-label', '选择月份');
  const buttons = [button(picks, '全年', '查看全年星图', () => select(-1)),
    ...names.map((name, m) => button(picks, name, `查看${name}的星座`, () => select(m)))];
  make(side, 'p', 'atlas-hint', '星图反映这一年的活跃分布 · 越亮越靠中心');
  const card = make(side, 'figure', 'atlas-card');
  const shot = make(card, 'canvas');
  shot.width = 1080;
  shot.height = 1620;
  shot.setAttribute('role', 'img');
  shot.setAttribute('aria-label', `${year} 年度星图纪念卡`);
  const save = button(card, '下载纪念卡 PNG', '下载 PNG 纪念卡', () => {
    // toBlob 的回调在部分 Chromium 环境不触发，改用同步的 toDataURL 再转成 Blob。
    const png = atob(shot.toDataURL('image/png').split(',')[1]);
    const link = make(document.body, 'a');
    link.href = URL.createObjectURL(new Blob([Uint8Array.from(png, ch => ch.charCodeAt(0))], { type: 'image/png' }));
    link.download = `年度星图-${year}.png`;
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 5000);
    save.textContent = '已开始下载 ✓';
    setTimeout(() => (save.textContent = '下载纪念卡 PNG'), 2400);
  });
  save.className = 'start';
  save.disabled = true;
  make(card, 'figcaption', '', '纪念卡不含原话、日期明细与身份信息。');

  const hintText = '点选星盘扇区或单颗星辰 · 越亮越靠中心';
  const hintNode = side.querySelector('.atlas-hint');
  if (hintNode) hintNode.textContent = hintText;
  const num = n => n.toLocaleString('en-US');
  const say = (...parts) => read.replaceChildren(...parts.map(p => {
    const node = typeof p === 'number' ? document.createElement('b') : document.createTextNode(p);
    node.textContent = typeof p === 'number' ? num(p) : p;
    return node;
  }));
  let pinnedStar = null;
  function showMonthRead(m) {
    const mo = months[m], all = !mo;
    if (!stars.length) say('这一年的星空还很安静。');
    else if (all) say('全年　', stars.length, ' 颗星　·　', sum, ' 条消息', ...(best > 1 ? ['\n最长连亮 ', best, ' 天'] : []));
    else say(names[m], '　', mo.own.length, ' 颗星　·　', mo.sum, ' 条消息', ...(mo.top.length ? [`\n最亮的一天：${mo.top[0].m + 1} 月 ${mo.top[0].d} 日，`, mo.top[0].n, ' 条'] : []));
  }
  function inspectStar(s, pin) {
    if (pin) pinnedStar = s;
    focusedStar = s;
    const len = Math.hypot(s.x, s.y) || 1, r0 = CORE - 22;
    ray.setAttribute('x1', f1(s.x / len * r0));
    ray.setAttribute('y1', f1(s.y / len * r0));
    ray.setAttribute('x2', f1(s.x));
    ray.setAttribute('y2', f1(s.y));
    ray.setAttribute('opacity', '1');
    reticle.setAttribute('cx', f1(s.x));
    reticle.setAttribute('cy', f1(s.y));
    reticle.setAttribute('r', f1(5 + 4.5 * s.k));
    reticle.setAttribute('opacity', '1');
    say(`${s.m + 1} 月 ${s.d} 日　·　`, s.n, ' 条消息', `\n${names[s.m]}星轨中的一颗星`);
  }
  function clearStar() {
    focusedStar = null;
    if (pinnedStar) { inspectStar(pinnedStar, false); return; }
    ray.setAttribute('opacity', '0');
    reticle.setAttribute('opacity', '0');
    showMonthRead(selectedMonth);
  }
  function select(m) {
    selectedMonth = m;
    pinnedStar = null;
    focusedStar = null;
    ray.setAttribute('opacity', '0');
    reticle.setAttribute('opacity', '0');
    const mo = months[m], all = !mo;
    root.classList.toggle('picked', !all);
    wedge.setAttribute('d', all ? '' : sectorPath(m));
    groups.forEach((g, i) => g.classList.toggle('dim', !all && i !== m));
    figs.forEach((f, i) => f?.classList.toggle('show', all || i === m));
    buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(i === m + 1)));
    cap.textContent = `${all ? '全年' : names[m]} · ${num(all ? stars.length : mo.own.length)} 颗星`;
    showMonthRead(m);
  }
  select(-1);

  // 纪念卡：同一套星图数据画到 canvas，直接导出 PNG。
  const SERIF = "'Noto Serif SC','Songti SC',STSong,SimSun,serif";
  const paint = art => {
    const c = shot.getContext('2d'), W = shot.width, H = shot.height;
    const gold = getComputedStyle(document.body).getPropertyValue('--gold').trim() || '#ffe0a5';
    const guides = [EDGE, (EDGE + CORE) / 2, CORE];
    c.fillStyle = '#081030';
    c.fillRect(0, 0, W, H);
    if (art) {
      const [dx, dy, dw, dh] = [44, 44, W - 88, 516], sw = art.width * .63;
      c.drawImage(art, art.width - sw, 0, sw, sw * dh / dw, dx, dy, dw, dh);
      const veil = c.createLinearGradient(0, dy, 0, dy + dh);
      veil.addColorStop(0, 'rgba(8,16,48,.3)');
      veil.addColorStop(.45, 'rgba(8,16,48,.12)');
      veil.addColorStop(1, '#081030');
      c.fillStyle = veil;
      c.fillRect(dx, dy, dw, dh);
    }
    const shade = c.createLinearGradient(44, 0, W * .56, 0);
    shade.addColorStop(0, 'rgba(8,16,48,.82)');
    shade.addColorStop(1, 'rgba(8,16,48,0)');
    c.fillStyle = shade;
    c.fillRect(44, 44, W - 88, 516);
    const track = (text, x, yy, gap, left) => {
      const chars = [...text], widths = chars.map(ch => c.measureText(ch).width);
      let pen = left ? x : x - (widths.reduce((a, b) => a + b, 0) + gap * (chars.length - 1)) / 2;
      c.textAlign = 'left';
      chars.forEach((ch, i) => { c.fillText(ch, pen, yy); pen += widths[i] + gap; });
    };
    c.font = `500 62px ${SERIF}`;
    c.fillStyle = gold;
    track('年度星图', 98, 152, 18, true);
    c.fillStyle = gold;
    c.fillRect(100, 180, 132, 2);
    c.font = `27px ${SERIF}`;
    c.fillStyle = 'rgba(235,242,255,.9)';
    track('每一颗星，都是你说过的话', 98, 230, 4, true);

    c.save();
    c.translate(W / 2, 1010);
    c.scale(.9, .9);
    const disc = c.createRadialGradient(0, 0, 0, 0, 0, RIM);
    disc.addColorStop(0, '#17275f');
    disc.addColorStop(.72, '#0c1739');
    disc.addColorStop(1, '#070e27');
    c.fillStyle = disc;
    c.beginPath(); c.arc(0, 0, RIM, 0, 7); c.fill();
    c.fillStyle = '#cfe0ff';
    for (const [x, yy, r, o] of haze) { c.globalAlpha = o; c.beginPath(); c.arc(x, yy, r, 0, 7); c.fill(); }
    c.globalAlpha = 1;
    c.lineWidth = 1.1;
    c.strokeStyle = gold;
    c.globalAlpha = .5;
    for (const r of [RIM, BAND]) { c.beginPath(); c.arc(0, 0, r, 0, 7); c.stroke(); }
    c.stroke(new Path2D(ticks));
    c.globalAlpha = 1;
    c.setLineDash([2, 9]);
    c.lineCap = 'round';
    c.strokeStyle = '#a9c8ff';
    c.globalAlpha = .32;
    for (const r of guides) { c.beginPath(); c.arc(0, 0, r, 0, 7); c.stroke(); }
    c.setLineDash([]);
    c.lineWidth = 1.5;
    c.strokeStyle = gold;
    c.globalAlpha = .82;
    for (const mo of months) for (const [p, q, cx, cy] of mo.edges) {
      c.beginPath(); c.moveTo(p.x, p.y); c.quadraticCurveTo(cx, cy, q.x, q.y); c.stroke();
    }
    c.globalAlpha = 1;
    c.shadowBlur = 16;
    for (const s of stars) {
      c.shadowColor = s.cool ? '#9cc4ff' : '#ffd98a';
      c.fillStyle = s.cool ? '#e3efff' : '#fff4d6';
      if (s.spark) c.fill(new Path2D(s.spark));
      c.beginPath(); c.arc(s.x, s.y, 1.5 + 4 * s.k, 0, 7); c.fill();
    }
    c.shadowBlur = 0;
    c.lineWidth = 1.1;
    c.fillStyle = '#0a1436';
    c.strokeStyle = gold;
    c.beginPath(); c.arc(0, 0, CORE - 22, 0, 7); c.fill();
    c.globalAlpha = .5;
    c.stroke();
    c.globalAlpha = 1;
    c.textAlign = 'center';
    c.fillStyle = gold;
    c.font = 'italic 64px Georgia,serif';
    c.fillText(year, 0, 12);
    c.fillStyle = '#c9d8f5';
    c.font = `20px ${SERIF}`;
    c.fillText('年度星图', 0, 50);
    c.restore();

    const stats = [[num(stars.length), 1], [' 颗星'], ['　·　'], [num(sum), 1], [' 条消息'],
      ...(best > 1 ? [['　·　'], ['最长连亮 '], [num(best), 1], [' 天']] : [])];
    const width = stats.map(([text, big]) => (c.font = big ? 'italic 40px Georgia,serif' : `28px ${SERIF}`, c.measureText(text).width));
    let pen = (W - width.reduce((a, b) => a + b, 0)) / 2;
    c.textAlign = 'left';
    stats.forEach(([text, big], i) => {
      c.font = big ? 'italic 40px Georgia,serif' : `28px ${SERIF}`;
      c.fillStyle = big ? gold : '#e3ecff';
      c.fillText(text, pen, 1514);
      pen += width[i];
    });
    c.font = `22px ${SERIF}`;
    c.fillStyle = 'rgba(201,216,245,.62)';
    track(`月白的记忆 · ${year}`, W / 2, 1558, 9, false);

    const vignette = c.createRadialGradient(W / 2, H * .56, H * .3, W / 2, H * .56, H * .78);
    vignette.addColorStop(0, 'rgba(3,6,20,0)');
    vignette.addColorStop(1, 'rgba(3,6,20,.5)');
    c.fillStyle = vignette;
    c.fillRect(0, 0, W, H);
    c.strokeStyle = gold;
    c.lineWidth = 3;
    c.globalAlpha = .85;
    c.strokeRect(28, 28, W - 56, H - 56);
    c.lineWidth = 1;
    c.globalAlpha = .45;
    c.strokeRect(44, 44, W - 88, H - 88);
    c.globalAlpha = 1;
    c.fillStyle = gold;
    for (const [x, yy] of [[44, 44], [W - 44, 44], [44, H - 44], [W - 44, H - 44]]) {
      c.fill(new Path2D(spike({ x, y: yy, k: .8 })));
    }
  };
  const roof = document.querySelector('.roof') || make(card, 'i', 'roof');
  // The cover art is an embedded data: image offline and a same-origin file online; either keeps the canvas untainted.
  const source = getComputedStyle(roof).backgroundImage.match(/url\("?([^")]+)"?\)/)?.[1];
  const art = new Image();
  art.onload = () => { paint(art); save.disabled = false; };
  art.onerror = () => { paint(null); save.disabled = false; };
  if (window.nightlineCover) window.nightlineCover.then(url => {art.src = url;});
  else if (source) art.src = source;
  else { paint(null); save.disabled = false; }
}
