export type RGB = [number, number, number]

export interface Chapter {
  id: string
  /** 从第一天 00:00 起的分钟数；跨过午夜的章节大于 1440 */
  minutes: number
  name: string
  /** 月白在这一章说的话 */
  line: string
  /** 这一章结束时的时间跨度（分钟）；缺省则直接过渡到下一章 */
  span?: number
}

/** 页面就是一天：滚动即时间。 */
export const CHAPTERS: readonly Chapter[] = [
  { id: 'dawn', minutes: 330, name: '天亮', line: '早。天刚亮，我还没醒。' },
  { id: 'map', minutes: 420, name: '一天', line: '今天的时间表，大概是这样。' },
  { id: 'wake', minutes: 510, name: '醒来', line: '有动静了。让我看看是什么事件。' },
  { id: 'chat', minutes: 720, name: '群聊', line: '群里有点吵，我先把话咽回去。' },
  { id: 'tools', minutes: 900, name: '闲逛', line: '闲着也是闲着，找点事做。' },
  { id: 'dusk', minutes: 1140, span: 90, name: '黄昏', line: '世界在变，我订了几个源。' },
  { id: 'night', minutes: 1620, name: '深夜', line: '夜深了，我把今天的事整理一下。' },
  { id: 'start', minutes: 1740, name: '破晓', line: '天又要亮了。你想试试吗？' },
]

export interface Anchor {
  /** 页面上的位置（像素） */
  pos: number
  minutes: number
}

/** 位置 → 时刻：在相邻章节之间线性插值。 */
export function timeAt(anchors: readonly Anchor[], pos: number): number {
  if (anchors.length === 0) return 0
  const first = anchors[0]!
  if (pos <= first.pos) return first.minutes
  for (let i = 1; i < anchors.length; i++) {
    const a = anchors[i - 1]!
    const b = anchors[i]!
    if (pos <= b.pos) {
      const span = b.pos - a.pos
      return span <= 0 ? b.minutes : a.minutes + ((b.minutes - a.minutes) * (pos - a.pos)) / span
    }
  }
  return anchors[anchors.length - 1]!.minutes
}

export function clock(minutes: number): string {
  const m = ((Math.round(minutes) % 1440) + 1440) % 1440
  return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0')
}

const wrap = (minutes: number): number => ((minutes % 1440) + 1440) % 1440
const lerp = (a: number, b: number, t: number): number => a + (b - a) * t
const mix = (a: RGB, b: RGB, t: number): RGB => [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)]
const hex = (value: string): RGB => [parseInt(value.slice(1, 3), 16), parseInt(value.slice(3, 5), 16), parseInt(value.slice(5, 7), 16)]

/** 相对亮度（WCAG）。 */
export function luminance(c: RGB): number {
  const f = (v: number): number => {
    const s = v / 255
    return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)
  }
  return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2])
}

/** 文字颜色切换的天空亮度：深色与浅色文字在这一亮度上对比度相等。 */
export const FLIP_LUMINANCE = 0.175

interface SkyKey {
  t: number
  top: RGB
  horizon: RGB
  glow: number
}

/**
 * 一天的天空关键帧：[时刻, 天顶色, 地平线色, 地平线强度]。
 * 日出（06:22）与日落（19:53）两个切换点上，天顶与地平线亮度接近，
 * 这样文字换色的瞬间，页面上下两部分的对比度都不会塌掉。
 */
const KEYS: readonly SkyKey[] = (
  [
    [0, '#0a0f1e', '#13203a', 0.9],
    [270, '#0c1224', '#1b2444', 0.9],
    [330, '#121a36', '#4a3358', 1],
    [360, '#1f2a55', '#8a5a78', 1],
    [382, '#757a8c', '#a26c7c', 1],
    [400, '#b4c6e8', '#f7cfa6', 1],
    [420, '#d3e2f6', '#fbe3c4', 0.9],
    [540, '#e6f0fb', '#fdf3e3', 0.7],
    [720, '#ebf3fc', '#fff6e6', 0.6],
    [900, '#eef3fb', '#fdebd6', 0.7],
    [1050, '#e8edf8', '#fbd9b8', 0.9],
    [1140, '#d3dcf3', '#f9c49a', 1],
    [1180, '#9aa5d6', '#e58f7c', 1],
    [1193, '#747a8c', '#a55a78', 1],
    [1205, '#4a4f8c', '#8a4a72', 1],
    [1225, '#1d2248', '#4a2c5e', 1],
    [1290, '#0c1124', '#16203c', 0.9],
    [1440, '#0a0f1e', '#13203a', 0.9],
  ] as const
).map(([t, top, horizon, glow]) => ({ t, top: hex(top), horizon: hex(horizon), glow }))

export interface Sky {
  top: RGB
  mid: RGB
  bottom: RGB
  /** 天顶的相对亮度 */
  lum: number
  phase: 'day' | 'night'
  /** 0 夜 … 1 昼：点阵、光晕与星星的明暗 */
  dayness: number
  /** 地平线的暖色程度 0…1 */
  warmth: number
}

export function skyAt(minutes: number): Sky {
  const m = wrap(minutes)
  let i = 1
  while (i < KEYS.length - 1 && m > KEYS[i]!.t) i++
  const a = KEYS[i - 1]!
  const b = KEYS[i]!
  const t = Math.min(1, Math.max(0, (m - a.t) / (b.t - a.t)))
  const top = mix(a.top, b.top, t)
  const horizon = mix(a.horizon, b.horizon, t)
  const glow = lerp(a.glow, b.glow, t)
  const lum = luminance(top)
  const s = Math.min(1, Math.max(0, (lum - 0.03) / 0.57))
  return {
    top,
    mid: mix(top, horizon, glow * 0.55),
    bottom: mix(top, horizon, glow),
    lum,
    phase: lum >= FLIP_LUMINANCE ? 'day' : 'night',
    dayness: s * s * (3 - 2 * s),
    warmth: Math.min(1, Math.max(0, (horizon[0] - horizon[2]) / 110)),
  }
}

/** 太阳从 05:30 升起到 20:20 落下；月亮从 20:00 升起到 05:30 落下。 */
export const SUNRISE = 330
export const SUNSET = 1220
export const MOONRISE = 1200
export const MOONSET = 570

/** 0…1 的天体行程：太阳或月亮此刻走了多少弧线；不在天上时返回 -1。 */
export function arcOf(minutes: number): { sun: number; moon: number } {
  const m = wrap(minutes)
  const sun = m > SUNRISE && m < SUNSET ? (m - SUNRISE) / (SUNSET - SUNRISE) : -1
  const since = m >= MOONRISE ? m - MOONRISE : m + 1440 - MOONRISE
  const moon = since < MOONSET ? since / MOONSET : -1
  return { sun, moon }
}
