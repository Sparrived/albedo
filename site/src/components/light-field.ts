import { arcOf, skyAt, type RGB, type Sky } from '../core/day'
import { emitLightFrame, light, pointer } from '../lib/bus'
import { prefersReducedMotion } from '../lib/dom'

const CELL = 26
const RADIUS = 340
/** 临界阻尼弹簧：无回弹，约 0.4 秒跟上指针。 */
const STIFFNESS = 170
const DAMPING = 2 * Math.sqrt(STIFFNESS)
/** 漂移光晕用很小的画布放大到全屏：渐变不需要分辨率，每帧重绘几乎不花时间。 */
const GLOW_W = 96
const GLOW_H = 64
const STAR_AREA = 14000

interface Dot {
  x: number
  y: number
  size: number
  albedo: number
}

interface Star {
  x: number
  y: number
  size: number
  phase: number
  speed: number
  bright: number
}

interface Palette {
  base: RGB
  baseAlpha: [number, number]
  hi: RGB
  glow: RGB
  glowAlpha: number
  star: number
  accent: RGB
  aurora: number
}

const lerp = (a: number, b: number, t: number): number => a + (b - a) * t
const mix = (a: RGB, b: RGB, t: number): RGB => [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)]
const rgba = (c: RGB, a: number): string => 'rgba(' + Math.round(c[0]) + ',' + Math.round(c[1]) + ',' + Math.round(c[2]) + ',' + Math.max(0, Math.min(1, a)).toFixed(3) + ')'
const smooth = (x: number): number => {
  const t = Math.min(1, Math.max(0, x))
  return t * t * (3 - 2 * t)
}

function hash(x: number, y: number): number {
  let h = Math.imul(x | 0, 374761393) ^ Math.imul(y | 0, 668265263)
  h = Math.imul(h ^ (h >>> 13), 1274126177)
  h ^= h >>> 16
  return (h >>> 0) / 4294967296
}

/** 低频值噪声：让点阵疏密不均。 */
function density(x: number, y: number): number {
  const scale = 190
  const gx = x / scale
  const gy = y / scale
  const x0 = Math.floor(gx)
  const y0 = Math.floor(gy)
  const fx = gx - x0
  const fy = gy - y0
  const sx = fx * fx * (3 - 2 * fx)
  const sy = fy * fy * (3 - 2 * fy)
  const a = hash(x0, y0)
  const b = hash(x0 + 1, y0)
  const c = hash(x0, y0 + 1)
  const d = hash(x0 + 1, y0 + 1)
  return a + (b - a) * sx + (c - a) * sy + (a - b - c + d) * sx * sy
}

function skyColorAt(sky: Sky, f: number): RGB {
  return f < 0.58 ? mix(sky.top, sky.mid, f / 0.58) : mix(sky.mid, sky.bottom, (f - 0.58) / 0.42)
}

function paletteOf(sky: Sky): Palette {
  const d = sky.dayness
  return {
    base: mix(mix(sky.top, [170, 195, 235], 0.55), mix(sky.top, [84, 112, 150], 0.75), d),
    baseAlpha: [lerp(0.06, 0.08, d), lerp(0.17, 0.22, d)],
    hi: mix([205, 228, 255], [255, 255, 255], d),
    glow: mix([142, 193, 234], [255, 255, 255], d),
    glowAlpha: lerp(0.22, 0.8, d),
    star: 1 - smooth((sky.lum - 0.02) / 0.1),
    accent: mix(mix([40, 120, 150], [120, 170, 240], d), [232, 120, 150], sky.warmth * 0.7),
    aurora: lerp(0.34, 0.5, d),
  }
}

/** 天空与光：随时间变化的天色、点阵、日月、星星、漂移光晕，以及跟随指针的反照高亮。 */
export function initLightField(): void {
  const glowEl = document.getElementById('sky-glow') as HTMLCanvasElement | null
  const baseEl = document.getElementById('light-base') as HTMLCanvasElement | null
  const hiEl = document.getElementById('light-hi') as HTMLCanvasElement | null
  if (!glowEl || !baseEl || !hiEl) return
  const glowCtx = glowEl.getContext('2d')
  const baseCtx = baseEl.getContext('2d')
  const hiCtx = hiEl.getContext('2d')
  if (!glowCtx || !baseCtx || !hiCtx) return
  const root = document.documentElement
  const reduced = prefersReducedMotion()
  glowEl.width = GLOW_W
  glowEl.height = GLOW_H

  let width = 0
  let height = 0
  let dpr = 1
  let cols = 0
  let rows = 0
  let dots: Dot[] = []
  let stars: Star[] = []
  let grid = new Int32Array(0)
  let minutes = 330
  let sky: Sky = skyAt(minutes)
  let palette = paletteOf(sky)
  const target = { x: 0, y: 0 }
  const drawn = { x: -1, y: -1 }
  const vars = { x: -1, y: -1 }
  let vx = 0
  let vy = 0
  let lastT = 0
  let visible = !document.hidden

  function drawAurora(t: number): void {
    glowCtx!.clearRect(0, 0, GLOW_W, GLOW_H)
    const blobs: [RGB, number, number, number, number, number, number, number][] = [
      [sky.bottom, 0.6, 0.25, 0.82, 0.75, 0.00006, 0.000045, 0],
      [palette.accent, 0.42, 0.75, 0.28, 0.62, 0.00005, 0.00007, 2.1],
      [sky.mid, 0.4, 0.5, 0.55, 0.8, 0.00004, 0.00005, 4.2],
    ]
    for (const [color, alpha, bx, by, radius, fx, fy, phase] of blobs) {
      const x = (bx + Math.sin(t * fx + phase) * 0.22) * GLOW_W
      const y = (by + Math.cos(t * fy + phase) * 0.16) * GLOW_H
      const r = radius * GLOW_W
      const g = glowCtx!.createRadialGradient(x, y, 0, x, y, r)
      g.addColorStop(0, rgba(color, alpha * palette.aurora))
      g.addColorStop(1, rgba(color, 0))
      glowCtx!.fillStyle = g
      glowCtx!.fillRect(0, 0, GLOW_W, GLOW_H)
    }
  }

  function drawSunMoon(): void {
    const c = baseCtx!
    const { sun, moon } = arcOf(minutes)
    if (sun >= 0) {
      const arc = Math.sin(Math.PI * sun)
      const x = width * (0.1 + 0.8 * sun)
      const y = height * 0.97 - arc * height * 0.8
      const a = Math.min(1, arc * 2.4)
      const low = 1 - arc
      const halo = mix([255, 246, 220], [255, 160, 110], low)
      const r = 90 + 110 * low
      const g = c.createRadialGradient(x, y, 0, x, y, r)
      g.addColorStop(0, rgba(halo, 0.55 * a))
      g.addColorStop(0.25, rgba(halo, 0.22 * a))
      g.addColorStop(1, rgba(halo, 0))
      c.fillStyle = g
      c.fillRect(x - r, y - r, r * 2, r * 2)
      c.fillStyle = rgba(mix([255, 253, 244], [255, 200, 150], low * low), Math.min(1, arc * 5))
      c.beginPath()
      c.arc(x, y, 15, 0, Math.PI * 2)
      c.fill()
    }
    if (moon >= 0) {
      const arc = Math.sin(Math.PI * moon)
      const x = width * (0.14 + 0.72 * moon)
      const y = height * 0.95 - arc * height * 0.7
      const a = Math.min(1, arc * 2.4)
      const g = c.createRadialGradient(x, y, 0, x, y, 110)
      g.addColorStop(0, rgba([190, 215, 255], 0.3 * a))
      g.addColorStop(1, rgba([190, 215, 255], 0))
      c.fillStyle = g
      c.fillRect(x - 110, y - 110, 220, 220)
      c.fillStyle = rgba([238, 244, 255], Math.min(1, arc * 5))
      c.beginPath()
      c.arc(x, y, 12, 0, Math.PI * 2)
      c.fill()
      c.fillStyle = rgba(sky.top, 0.92 * a)
      c.beginPath()
      c.arc(x + 6, y - 4, 11, 0, Math.PI * 2)
      c.fill()
    }
  }

  function drawBase(): void {
    baseCtx!.setTransform(dpr, 0, 0, dpr, 0, 0)
    baseCtx!.clearRect(0, 0, width, height)
    const [a0, a1] = palette.baseAlpha
    const bands = [0.12, 0.38, 0.64, 0.9].map((f) => mix(palette.base, skyColorAt(sky, f), 0.4))
    for (const dot of dots) {
      const band = bands[Math.min(3, Math.floor((dot.y / height) * 4))]!
      baseCtx!.fillStyle = rgba(band, a0 + (a1 - a0) * dot.albedo)
      baseCtx!.fillRect(dot.x - dot.size / 2, dot.y - dot.size / 2, dot.size, dot.size)
    }
    drawSunMoon()
  }

  function drawHi(t: number): void {
    hiCtx!.setTransform(dpr, 0, 0, dpr, 0, 0)
    hiCtx!.clearRect(0, 0, width, height)
    if (palette.star > 0.02) {
      for (const s of stars) {
        const twinkle = reduced ? 0.8 : 0.55 + 0.45 * Math.sin(t * s.speed + s.phase)
        hiCtx!.fillStyle = rgba([214, 230, 255], palette.star * s.bright * twinkle)
        hiCtx!.fillRect(s.x, s.y, s.size, s.size)
      }
    }
    const { x, y } = light
    const g = hiCtx!.createRadialGradient(x, y, 0, x, y, RADIUS)
    g.addColorStop(0, rgba(palette.glow, palette.glowAlpha))
    g.addColorStop(0.45, rgba(palette.glow, palette.glowAlpha * 0.3))
    g.addColorStop(1, rgba(palette.glow, 0))
    hiCtx!.fillStyle = g
    hiCtx!.fillRect(x - RADIUS, y - RADIUS, RADIUS * 2, RADIUS * 2)
    const cx0 = Math.max(0, Math.floor((x - RADIUS) / CELL))
    const cx1 = Math.min(cols - 1, Math.floor((x + RADIUS) / CELL))
    const cy0 = Math.max(0, Math.floor((y - RADIUS) / CELL))
    const cy1 = Math.min(rows - 1, Math.floor((y + RADIUS) / CELL))
    for (let cy = cy0; cy <= cy1; cy++) {
      for (let cx = cx0; cx <= cx1; cx++) {
        const idx = grid[cy * cols + cx]
        if (idx === undefined || idx < 0) continue
        const dot = dots[idx]!
        const dist = Math.hypot(dot.x - x, dot.y - y)
        if (dist >= RADIUS) continue
        const f = 1 - dist / RADIUS
        const s = dot.size + f * 1.5
        hiCtx!.fillStyle = rgba(palette.hi, f * f * (0.35 + 0.65 * dot.albedo))
        hiCtx!.fillRect(dot.x - s / 2, dot.y - s / 2, s, s)
      }
    }
    drawn.x = x
    drawn.y = y
  }

  function publish(): void {
    if (Math.hypot(light.x - vars.x, light.y - vars.y) < 0.5) return
    vars.x = light.x
    vars.y = light.y
    root.style.setProperty('--mx', light.x.toFixed(1) + 'px')
    root.style.setProperty('--my', light.y.toFixed(1) + 'px')
  }

  function resize(): void {
    dpr = Math.min(window.devicePixelRatio || 1, 2)
    width = window.innerWidth
    height = window.innerHeight
    for (const canvas of [baseEl!, hiEl!]) {
      canvas.width = Math.round(width * dpr)
      canvas.height = Math.round(height * dpr)
    }
    cols = Math.ceil(width / CELL) + 1
    rows = Math.ceil(height / CELL) + 1
    dots = []
    grid = new Int32Array(cols * rows).fill(-1)
    for (let cy = 0; cy < rows; cy++) {
      for (let cx = 0; cx < cols; cx++) {
        if (hash(cx * 7 + 1, cy * 13 + 5) > 0.16 + 0.62 * density(cx * CELL, cy * CELL)) continue
        grid[cy * cols + cx] = dots.length
        dots.push({
          x: cx * CELL + CELL / 2 + (hash(cx + 31, cy + 17) - 0.5) * 12,
          y: cy * CELL + CELL / 2 + (hash(cx + 53, cy + 71) - 0.5) * 12,
          size: 2 + Math.floor(hash(cx + 101, cy + 211) * 3),
          albedo: 0.25 + 0.75 * hash(cx + 977, cy + 613),
        })
      }
    }
    stars = []
    const count = Math.round((width * height) / STAR_AREA)
    for (let i = 0; i < count; i++) {
      stars.push({
        x: Math.floor(hash(i + 11, 3) * width),
        y: Math.floor(hash(i + 29, 7) * height * 0.78),
        size: hash(i + 5, 19) > 0.82 ? 3 : 2,
        phase: hash(i + 3, 41) * Math.PI * 2,
        speed: 0.0006 + hash(i + 17, 59) * 0.0016,
        bright: 0.35 + 0.65 * hash(i + 23, 83),
      })
    }
    if (light.x === 0 && light.y === 0) {
      light.x = target.x = width * 0.32
      light.y = target.y = height * 0.62
    }
    drawBase()
    drawHi(performance.now())
    drawAurora(performance.now())
    publish()
  }

  function frame(t: number): void {
    requestAnimationFrame(frame)
    const dt = Math.min(0.033, Math.max(0, (t - lastT) / 1000))
    lastT = t
    if (!visible) return
    if (t - pointer.lastMove > 2500) {
      target.x = width * 0.5 + Math.cos(t * 0.00035) * width * 0.26
      target.y = height * 0.55 + Math.sin(t * 0.00027) * height * 0.2
    }
    const h = dt / 2
    for (let i = 0; i < 2; i++) {
      vx += (STIFFNESS * (target.x - light.x) - DAMPING * vx) * h
      vy += (STIFFNESS * (target.y - light.y) - DAMPING * vy) * h
      light.x += vx * h
      light.y += vy * h
    }
    if (Math.hypot(light.x - drawn.x, light.y - drawn.y) > 0.3 || palette.star > 0.02) drawHi(t)
    drawAurora(t)
    publish()
    emitLightFrame(t)
  }

  const track = (e: PointerEvent): void => {
    pointer.x = target.x = e.clientX
    pointer.y = target.y = e.clientY
    pointer.lastMove = performance.now()
    if (reduced) {
      light.x = pointer.x
      light.y = pointer.y
      drawHi(pointer.lastMove)
      publish()
      emitLightFrame(pointer.lastMove)
    }
  }

  resize()
  let resizeRaf = 0
  window.addEventListener('resize', () => {
    cancelAnimationFrame(resizeRaf)
    resizeRaf = requestAnimationFrame(resize)
  })
  window.addEventListener('albedo:time', (e) => {
    const detail = (e as CustomEvent<{ minutes: number; sky: Sky }>).detail
    minutes = detail.minutes
    sky = detail.sky
    palette = paletteOf(sky)
    drawBase()
    drawHi(performance.now())
    if (reduced) drawAurora(0)
    emitLightFrame(performance.now())
  })
  document.addEventListener('visibilitychange', () => {
    visible = !document.hidden
  })
  window.addEventListener('pointermove', track, { passive: true })
  window.addEventListener('pointerdown', track, { passive: true })

  if (reduced) {
    window.addEventListener('scroll', () => emitLightFrame(performance.now()), { passive: true })
  } else {
    requestAnimationFrame(frame)
  }
}
