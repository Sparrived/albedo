import { light, onLightFrame } from '../lib/bus'
import { prefersReducedMotion } from '../lib/dom'

const PITCH = 10
const DOT = 6
const RADIUS = 420
const GLINT_RADIUS = 300

/** 光照到才显形的系统名词：[文本, x%, y%]，位置相对 .mark 容器。 */
const GLINTS: readonly (readonly [string, number, number])[] = [
  ['core.Event', 5, 6],
  ['SOUL.md', 39, 2],
  ['schedule_wake', 70, 8],
  ['FTS5', 53, 18],
  ['AMKR', 28, 22],
  ['sensor', 84, 24],
  ['qq_action', 4, 46],
  ['state.db', 84, 50],
  ['browser_mcp', 4, 68],
  ['NapCat', 34, 80],
  ['guard.go', 18, 88],
  ['MEMORY.md', 52, 92],
  ['search_history', 70, 84],
]

/** 首屏的点阵字标：平时只有淡淡的轮廓，光经过时才反照出来。 */
export function initHeroWordmark(): void {
  const canvas = document.getElementById('wordmark') as HTMLCanvasElement | null
  const host = canvas?.parentElement
  if (!canvas || !host) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const reduced = prefersReducedMotion()

  const glints = GLINTS.map(([text, x, y]) => {
    const el = document.createElement('span')
    el.className = 'glint'
    el.textContent = text
    el.style.left = x + '%'
    el.style.top = y + '%'
    host.append(el)
    return { el, cx: 0, cy: 0 }
  })

  let dots: { x: number; y: number }[] = []
  let width = 1
  let height = 1
  let dpr = 1
  let inView = true
  let night = document.documentElement.dataset.phase !== 'day'
  const last = { lx: -1, ly: -1, sy: -1, night: !night }

  function build(): void {
    const rect = host!.getBoundingClientRect()
    width = Math.max(1, Math.round(rect.width))
    height = Math.max(1, Math.round(rect.height))
    dpr = Math.min(window.devicePixelRatio || 1, 2)
    canvas!.width = Math.round(width * dpr)
    canvas!.height = Math.round(height * dpr)
    for (const g of glints) {
      g.cx = (parseFloat(g.el.style.left) / 100) * width
      g.cy = (parseFloat(g.el.style.top) / 100) * height
    }
    const mask = document.createElement('canvas')
    mask.width = width
    mask.height = height
    const m = mask.getContext('2d')
    if (!m) return
    const fontPx = Math.min(width / 3.8, height * 0.9)
    m.font = '500 ' + fontPx + 'px "JetBrains Mono", ui-monospace, monospace'
    m.textAlign = 'center'
    m.textBaseline = 'middle'
    m.fillStyle = '#000'
    m.fillText('albedo', width / 2, height / 2 + fontPx * 0.04)
    const data = m.getImageData(0, 0, width, height).data
    dots = []
    for (let y = PITCH / 2; y < height; y += PITCH) {
      for (let x = PITCH / 2; x < width; x += PITCH) {
        const a = data[(Math.floor(y) * width + Math.floor(x)) * 4 + 3] ?? 0
        if (a > 110) dots.push({ x, y })
      }
    }
  }

  function draw(): void {
    const rect = canvas!.getBoundingClientRect()
    const lx = light.x - rect.left
    const ly = light.y - rect.top
    ctx!.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx!.clearRect(0, 0, width, height)
    const base = night ? 0.26 : 0.2
    const rgb = night ? '214,232,250' : '21,24,30'
    for (const d of dots) {
      const dist = Math.hypot(d.x - lx, d.y - ly)
      const f = dist >= RADIUS ? 0 : 1 - dist / RADIUS
      const a = base + (1 - base) * f * f
      const s = DOT * (0.7 + 0.3 * f)
      ctx!.fillStyle = 'rgba(' + rgb + ',' + a.toFixed(3) + ')'
      ctx!.fillRect(d.x - s / 2, d.y - s / 2, s, s)
    }
    for (const g of glints) {
      const dist = Math.hypot(g.cx - lx, g.cy - ly)
      const f = dist >= GLINT_RADIUS ? 0 : 1 - dist / GLINT_RADIUS
      g.el.style.opacity = (0.12 + 0.88 * f * f).toFixed(3)
    }
    last.lx = light.x
    last.ly = light.y
    last.sy = window.scrollY
    last.night = night
  }

  function refresh(): void {
    if (!inView) return
    if (Math.abs(light.x - last.lx) < 0.3 && Math.abs(light.y - last.ly) < 0.3 && window.scrollY === last.sy && night === last.night) return
    draw()
  }

  build()
  draw()
  onLightFrame(refresh)
  window.addEventListener('albedo:time', () => {
    night = document.documentElement.dataset.phase !== 'day'
    refresh()
  })
  let resizeRaf = 0
  window.addEventListener('resize', () => {
    cancelAnimationFrame(resizeRaf)
    resizeRaf = requestAnimationFrame(() => {
      build()
      draw()
    })
  })
  new IntersectionObserver((entries) => {
    for (const entry of entries) inView = entry.isIntersecting
  }).observe(host)
  if (document.fonts?.load) {
    void document.fonts.load('500 64px "JetBrains Mono"').then(() => {
      build()
      draw()
    })
  }
  if (reduced) {
    for (const g of glints) g.el.style.opacity = '0.6'
  }
}
