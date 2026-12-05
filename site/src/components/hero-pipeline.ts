import { DEFAULT_TIMINGS, Pipeline, SOURCES, type PipelineEvent, type SourceId } from '../core/pipeline'
import { prefersReducedMotion, qs, svgEl } from '../lib/dom'

const W = 640
const H = 400
const SRC_Y = [50, 125, 200, 275, 350]

const META: Record<SourceId, { label: string; key: string }> = {
  qq: { label: 'QQ 消息', key: '1' },
  cli: { label: 'CLI 终端', key: '2' },
  wake: { label: '定时唤醒', key: '3' },
  background: { label: '后台回调', key: '4' },
  world: { label: '世界感知', key: '5' },
}

interface Travel {
  el: SVGCircleElement
  path: SVGPathElement
  len: number
  start: number
  dur: number
  done: () => void
}

export function initHeroPipeline(): void {
  const host = document.getElementById('pipeline')
  if (!host) return
  const reduced = prefersReducedMotion()
  const timings = reduced
    ? { ...DEFAULT_TIMINGS, toDebounceMs: 1, toGuardMs: 1, toLoopMs: 1, toBeingMs: 1, thinkMs: 350, toolMs: 250 }
    : DEFAULT_TIMINGS
  const model = new Pipeline(timings)

  const roBatch = qs('#ro-batch')
  const roDecision = qs('#ro-decision')
  const roQueue = qs('#ro-queue')
  const roTool = qs('#ro-tool')

  // ----- 静态结构 -----
  const svg = svgEl('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'pl-svg', 'aria-hidden': 'true' })
  const defs = svgEl('defs')
  const moon = svgEl('radialGradient', { id: 'pl-moon', cx: '35%', cy: '30%', r: '80%' })
  moon.append(svgEl('stop', { offset: '0', 'stop-color': '#ffffff' }), svgEl('stop', { offset: '1', 'stop-color': '#cfe4f6' }))
  defs.append(moon)
  svg.append(defs)

  const srcPaths = SRC_Y.map((y) => svgEl('path', { class: 'pl-wire', d: 'M150 ' + y + ' C 178 ' + y + ', 172 200, 196 200' }))
  const wireGuard = svgEl('path', { class: 'pl-wire', d: 'M276 200 L 316 200' })
  const wireLoop = svgEl('path', { class: 'pl-wire', d: 'M376 200 L 400 200' })
  const wireBeing = svgEl('path', { class: 'pl-wire', d: 'M500 200 L 544 200' })
  svg.append(...srcPaths, wireGuard, wireLoop, wireBeing)

  const srcGroups = SOURCES.map((id, i) => {
    const y = SRC_Y[i]!
    const meta = META[id]
    const g = svgEl('g', { class: 'pl-src', role: 'button', tabindex: 0, 'aria-label': '发射' + meta.label })
    g.append(
      svgEl('rect', { class: 'pl-node', x: 14, y: y - 18, width: 136, height: 36, rx: 10 }),
      svgEl('rect', { class: 'pl-keybox', x: 24, y: y - 9, width: 18, height: 18, rx: 5 }),
      svgEl('text', { class: 'pl-key', x: 33, y: y + 3.5, 'text-anchor': 'middle' }, meta.key),
      svgEl('text', { class: 'pl-label', x: 52, y: y + 4.5 }, meta.label),
    )
    g.addEventListener('click', () => fire(id))
    g.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        fire(id)
      }
    })
    return g
  })
  svg.append(...srcGroups)

  const debounceCount = svgEl('text', { class: 'pl-sub', x: 236, y: 214, 'text-anchor': 'middle' }, '×0')
  svg.append(
    svgEl('rect', { class: 'pl-node', x: 196, y: 172, width: 80, height: 56, rx: 12 }),
    svgEl('text', { class: 'pl-label', x: 236, y: 196, 'text-anchor': 'middle' }, '防抖聚合'),
    debounceCount,
  )

  const guardTag = svgEl('text', { class: 'pl-tag', x: 346, y: 158, 'text-anchor': 'middle' }, 'JOIN')
  const guardG = svgEl('g', { class: 'pl-guard' })
  guardG.append(
    svgEl('circle', { class: 'pl-node', cx: 346, cy: 200, r: 30 }),
    svgEl('text', { class: 'pl-label', x: 346, y: 197, 'text-anchor': 'middle' }, 'Guard'),
    svgEl('text', { class: 'pl-sub', x: 346, y: 212, 'text-anchor': 'middle' }, '门控'),
  )
  svg.append(guardG, guardTag)

  const slots = [418, 441, 464].map((x) => svgEl('rect', { class: 'pl-slot', x, y: 188, width: 18, height: 18, rx: 5 }))
  svg.append(
    svgEl('rect', { class: 'pl-node', x: 400, y: 152, width: 100, height: 96, rx: 12 }),
    svgEl('text', { class: 'pl-label', x: 450, y: 176, 'text-anchor': 'middle' }, '单写者循环'),
    ...slots,
    svgEl('text', { class: 'pl-sub', x: 450, y: 230, 'text-anchor': 'middle' }, '队列'),
  )

  const orbit = svgEl('circle', { class: 'pl-orbit', cx: 580, cy: 200, r: 46 })
  const replyTag = svgEl('text', { class: 'pl-tag', x: 580, y: 266, 'text-anchor': 'middle' }, 'send_message ✓')
  svg.append(
    orbit,
    svgEl('circle', { class: 'pl-moon', cx: 580, cy: 200, r: 36 }),
    svgEl('text', { class: 'pl-label', x: 580, y: 197, 'text-anchor': 'middle' }, 'Being'),
    svgEl('text', { class: 'pl-sub', x: 580, y: 212, 'text-anchor': 'middle' }, '月白'),
    replyTag,
  )

  const pulses = svgEl('g')
  svg.append(pulses)
  host.append(svg)

  // ----- 动画 -----
  const travels: Travel[] = []
  let pendingCount = 0
  let toolChain: string[] = []
  let raf = 0
  let running = false
  let inView = true
  const tagTimers = new Map<Element, number>()

  const pulse = (): void => {
    window.dispatchEvent(new CustomEvent('albedo:pulse'))
  }

  function flash(tag: Element, text: string, ms: number): void {
    tag.textContent = text
    tag.classList.add('is-on')
    const old = tagTimers.get(tag)
    if (old !== undefined) clearTimeout(old)
    tagTimers.set(
      tag,
      window.setTimeout(() => {
        tag.classList.remove('is-on')
      }, ms),
    )
  }

  function travel(path: SVGPathElement, dur: number, cls: string, r: number, done: () => void): void {
    const el = svgEl('circle', { class: cls, r })
    const pt = path.getPointAtLength(0)
    el.setAttribute('cx', pt.x.toFixed(1))
    el.setAttribute('cy', pt.y.toFixed(1))
    pulses.append(el)
    travels.push({ el, path, len: path.getTotalLength(), start: performance.now(), dur: Math.max(dur, 1), done })
  }

  function handle(ev: PipelineEvent): void {
    switch (ev.type) {
      case 'toGuard':
        pendingCount = 0
        debounceCount.textContent = '×0'
        roBatch.textContent = '×' + ev.size + ' · ' + ev.sources.map((s) => META[s].label).join(' + ')
        roDecision.textContent = '… 送入 Guard'
        travel(wireGuard, ev.durMs, 'pl-pulse pl-pulse--batch', 5, () => {})
        break
      case 'guard':
        guardG.classList.toggle('is-open', ev.decision === 'join')
        guardG.classList.toggle('is-skip', ev.decision === 'skip')
        flash(guardTag, ev.decision === 'join' ? 'JOIN' : 'SKIP', 1500)
        if (ev.decision === 'join') pulse()
        roDecision.textContent = (ev.decision === 'join' ? 'JOIN' : 'SKIP') + ' · ' + ev.reason
        break
      case 'toLoop':
        travel(wireLoop, ev.durMs, 'pl-pulse pl-pulse--batch', 5, () => {})
        break
      case 'enqueued':
        roQueue.textContent = String(ev.depth)
        paintSlots()
        break
      case 'toBeing':
        paintSlots()
        travel(wireBeing, ev.durMs, 'pl-pulse pl-pulse--batch', 5, () => {})
        break
      case 'thinking':
        orbit.classList.add('is-on')
        toolChain = []
        roTool.textContent = '思考中…'
        break
      case 'tool':
        toolChain.push(ev.tool)
        roTool.textContent = toolChain.join(' → ')
        break
      case 'done':
        orbit.classList.remove('is-on')
        roTool.textContent = toolChain.join(' → ') + ' ✓'
        flash(replyTag, 'send_message ✓', 1600)
        pulse()
        roQueue.textContent = String(model.depth)
        paintSlots()
        break
    }
  }

  function paintSlots(): void {
    slots.forEach((slot, i) => slot.classList.toggle('is-full', i < model.depth))
  }

  function frame(now: number): void {
    if (!running) return
    raf = requestAnimationFrame(frame)
    for (const ev of model.step(now)) handle(ev)
    for (let i = travels.length - 1; i >= 0; i--) {
      const t = travels[i]!
      const p = Math.min(1, Math.max(0, (now - t.start) / t.dur))
      if (p >= 1) {
        t.el.remove()
        travels.splice(i, 1)
        t.done()
        continue
      }
      const e = p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2
      const pt = t.path.getPointAtLength(t.len * e)
      t.el.setAttribute('cx', pt.x.toFixed(1))
      t.el.setAttribute('cy', pt.y.toFixed(1))
    }
  }

  function kick(): void {
    if (running || !inView) return
    running = true
    raf = requestAnimationFrame(frame)
  }

  function fire(source: SourceId, addressed = false): void {
    model.emit(source, performance.now(), { addressed })
    const index = SOURCES.indexOf(source)
    const g = srcGroups[index]!
    g.classList.add('is-hot')
    window.setTimeout(() => g.classList.remove('is-hot'), 450)
    travel(srcPaths[index]!, timings.toDebounceMs, 'pl-pulse', 3.5, () => {
      pendingCount++
      debounceCount.textContent = '×' + pendingCount
    })
    kick()
  }

  const scenes: Record<string, () => void> = {
    burst: () => {
      fire('qq')
      window.setTimeout(() => fire('qq'), 140)
      window.setTimeout(() => fire('qq'), 280)
    },
    mention: () => fire('qq', true),
    wake: () => fire('wake'),
    background: () => fire('background'),
    world: () => fire('world'),
  }

  host.parentElement?.querySelectorAll<HTMLButtonElement>('[data-scene]').forEach((btn) => {
    btn.addEventListener('click', () => scenes[btn.dataset.scene ?? '']?.())
  })

  document.addEventListener('keydown', (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey || !inView) return
    const t = e.target as HTMLElement | null
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
    const index = Number(e.key) - 1
    if (Number.isInteger(index) && index >= 0 && index < SOURCES.length) fire(SOURCES[index]!)
  })

  new IntersectionObserver((entries) => {
    for (const entry of entries) {
      inView = entry.isIntersecting
      if (inView) kick()
      else {
        running = false
        cancelAnimationFrame(raf)
      }
    }
  }).observe(host)

  if (!reduced) {
    window.setTimeout(() => scenes.burst?.(), 1200)
    window.setTimeout(() => scenes.mention?.(), 5200)
  }
}
