import { CHAPTERS, clock } from '../core/day'
import { ACTIVE_END_MIN, DEFAULT_RHYTHM, describe, formatTime, type Phase } from '../core/rhythm'
import { escapeHtml, qs, svgEl } from '../lib/dom'

const SIZE = 420
const C = SIZE / 2
const R = 168
const WAKE_PINS = [570, 900, 1300]
const PHASE_LABEL: Record<Phase, string> = {
  'deep-night': 'DEEP NIGHT',
  consolidate: 'CONSOLIDATE',
  active: 'ACTIVE',
  quiet: 'QUIET',
}

function polar(minutes: number, radius: number): { x: number; y: number } {
  const a = (minutes / 1440) * Math.PI * 2 - Math.PI / 2
  return { x: C + Math.cos(a) * radius, y: C + Math.sin(a) * radius }
}

function arcBetween(from: number, to: number, radius: number): string {
  const p0 = polar(from, radius)
  const p1 = polar(to % 1440, radius)
  return (
    'M ' + p0.x.toFixed(2) + ' ' + p0.y.toFixed(2) +
    ' A ' + radius + ' ' + radius + ' 0 ' + (to - from > 720 ? 1 : 0) + ' 1 ' +
    p1.x.toFixed(2) + ' ' + p1.y.toFixed(2)
  )
}

/** 一天的时间表：拖动指针查看任意时刻，点击环上的章节标记跳到对应章节。 */
export function initRhythmRing(): void {
  const dial = document.getElementById('rhythm-dial')
  if (!dial) return
  const timeEl = qs('#rhythm-time')
  const phaseEl = qs('#rhythm-phase')
  const eventsEl = qs('#rhythm-events')
  const range = qs<HTMLInputElement>('#rhythm-range')
  const cfg = DEFAULT_RHYTHM

  const svg = svgEl('svg', { viewBox: '0 0 ' + SIZE + ' ' + SIZE, role: 'group', 'aria-label': '24 小时节律环' })
  svg.append(svgEl('circle', { class: 'rd-face', cx: C, cy: C, r: R + 36 }))

  const arcs: [number, number, string][] = [
    [cfg.deepNightStartMin, cfg.deepNightEndMin, 'rd-arc rd-arc--night'],
    [cfg.deepNightEndMin, ACTIVE_END_MIN, 'rd-arc rd-arc--active'],
    [ACTIVE_END_MIN, 1440 + cfg.deepNightStartMin, 'rd-arc rd-arc--quiet'],
  ]
  for (const [from, to, cls] of arcs) svg.append(svgEl('path', { class: cls, d: arcBetween(from, to, R) }))

  for (let i = 0; i < 48; i++) {
    const hour = i % 4 === 0
    const p0 = polar(i * 30, R + 9)
    const p1 = polar(i * 30, R + (hour ? 18 : 13))
    svg.append(svgEl('line', { class: hour ? 'rd-tick rd-tick--hour' : 'rd-tick', x1: p0.x.toFixed(2), y1: p0.y.toFixed(2), x2: p1.x.toFixed(2), y2: p1.y.toFixed(2) }))
  }
  for (const h of [0, 6, 12, 18]) {
    const p = polar(h * 60, R + 28)
    svg.append(svgEl('text', { class: 'rd-num', x: p.x.toFixed(2), y: p.y.toFixed(2) }, String(h)))
  }

  for (const pin of [cfg.consolidateHour * 60, ...WAKE_PINS]) {
    const p = polar(pin, R)
    svg.append(svgEl('circle', { class: 'rd-pin', cx: p.x.toFixed(2), cy: p.y.toFixed(2), r: 3.5 }))
  }

  for (const chapter of CHAPTERS) {
    const minutes = chapter.minutes % 1440
    const p = polar(minutes, R - 24)
    const below = chapter.id === 'start'
    const link = svgEl('a', { class: 'rd-mark', href: '#' + chapter.id, 'aria-label': '跳到 ' + clock(minutes) + ' ' + chapter.name })
    link.append(
      svgEl('circle', { cx: p.x.toFixed(2), cy: p.y.toFixed(2), r: 4.5 }),
      svgEl('text', { x: p.x.toFixed(2), y: (p.y + (below ? 18 : -10)).toFixed(2) }, clock(minutes)),
    )
    svg.append(link)
  }

  const now = svgEl('circle', { class: 'rd-now', cx: C, cy: C - R, r: 14 })
  const hand = svgEl('line', { class: 'rd-hand', x1: C, y1: C, x2: C, y2: C - R })
  const knob = svgEl('g', {
    class: 'rd-knob',
    role: 'slider',
    tabindex: 0,
    'aria-label': '时刻',
    'aria-valuemin': 0,
    'aria-valuemax': 1439,
  })
  knob.append(svgEl('circle', { cx: C, cy: C - R, r: 9 }))
  const centerTime = svgEl('text', { class: 'rd-center-time', x: C, y: C + 4 }, '14:30')
  const centerSub = svgEl('text', { class: 'rd-center-sub', x: C, y: C + 28 }, 'ACTIVE')
  svg.append(now, hand, knob, centerTime, centerSub)
  dial.append(svg)
  window.addEventListener('albedo:time', (e) => {
    const p = polar((((e as CustomEvent<{ minutes: number }>).detail.minutes % 1440) + 1440) % 1440, R)
    now.setAttribute('cx', p.x.toFixed(2))
    now.setAttribute('cy', p.y.toFixed(2))
  })

  let current = 870

  function set(minutes: number): void {
    current = ((Math.round(minutes) % 1440) + 1440) % 1440
    const p = polar(current, R)
    hand.setAttribute('x2', p.x.toFixed(2))
    hand.setAttribute('y2', p.y.toFixed(2))
    knob.firstElementChild?.setAttribute('cx', p.x.toFixed(2))
    knob.firstElementChild?.setAttribute('cy', p.y.toFixed(2))
    const moment = describe(current)
    const time = formatTime(current)
    centerTime.textContent = time
    centerSub.textContent = PHASE_LABEL[moment.phase]
    timeEl.textContent = time
    phaseEl.textContent = moment.title
    eventsEl.innerHTML = moment.events
      .map((ev) => '<li><b>' + escapeHtml(ev.at) + '</b><span>' + escapeHtml(ev.text) + '</span></li>')
      .join('')
    range.value = String(current)
    knob.setAttribute('aria-valuenow', String(current))
    knob.setAttribute('aria-valuetext', time + ' ' + moment.title)
  }

  function fromPointer(e: PointerEvent): void {
    const rect = svg.getBoundingClientRect()
    const x = ((e.clientX - rect.left) / rect.width) * SIZE - C
    const y = ((e.clientY - rect.top) / rect.height) * SIZE - C
    let deg = (Math.atan2(y, x) * 180) / Math.PI + 90
    if (deg < 0) deg += 360
    set(Math.round(((deg / 360) * 1440) / 5) * 5)
  }

  let dragging = false
  svg.addEventListener('pointerdown', (e) => {
    if ((e.target as Element).closest('.rd-mark')) return
    dragging = true
    svg.setPointerCapture(e.pointerId)
    fromPointer(e)
  })
  svg.addEventListener('pointermove', (e) => {
    if (dragging) fromPointer(e)
  })
  svg.addEventListener('pointerup', () => {
    dragging = false
  })
  svg.addEventListener('pointercancel', () => {
    dragging = false
  })
  knob.addEventListener('keydown', (e) => {
    const step =
      e.key === 'ArrowRight' || e.key === 'ArrowUp' ? 5 : e.key === 'ArrowLeft' || e.key === 'ArrowDown' ? -5 : e.key === 'PageUp' ? 60 : e.key === 'PageDown' ? -60 : 0
    if (step === 0) return
    e.preventDefault()
    set(current + step)
  })
  range.addEventListener('input', () => set(Number(range.value)))

  set(current)
}
