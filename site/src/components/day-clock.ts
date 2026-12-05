import { CHAPTERS, clock, skyAt, timeAt, type Anchor, type Chapter, type Sky } from '../core/day'
import { qs } from '../lib/dom'

interface Section {
  chapter: Chapter
  el: HTMLElement
}

type Placed = Anchor & { chapter: Chapter }

const css = (c: readonly number[]): string => 'rgb(' + c.map((v) => Math.round(v)).join(',') + ')'

/** 滚动即时间：把滚动位置映射到一天里的时刻，驱动顶栏时钟、天空与月白。 */
export function initDayClock(): void {
  const root = document.documentElement
  const hud = document.getElementById('hud')
  const timeEl = qs('#hud-time')
  const nameEl = qs('#hud-name')
  const links = Array.from(document.querySelectorAll<HTMLAnchorElement>('.hud__nav a'))
  const sections: Section[] = CHAPTERS.flatMap((chapter) => {
    const el = document.getElementById(chapter.id)
    return el ? [{ chapter, el }] : []
  })
  if (sections.length === 0) return

  /** 页面滚到底时回到 05:30：一天结束，下一天开始。 */
  const endMinutes = CHAPTERS[CHAPTERS.length - 1]!.minutes + 30
  let anchors: Placed[] = []
  let lastClock = ''
  let lastId = ''
  let lastPhase = root.dataset.phase ?? ''
  let ticking = false
  const rolled = new Set<string>()
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches

  function measure(): void {
    const hudH = hud?.offsetHeight ?? 0
    const maxScroll = Math.max(0, document.documentElement.scrollHeight - window.innerHeight)
    const placed: Placed[] = []
    for (const s of sections) {
      const pos = Math.max(0, s.el.offsetTop - hudH)
      placed.push({ pos, minutes: s.chapter.minutes, chapter: s.chapter })
      if (s.chapter.span !== undefined) placed.push({ pos: pos + s.el.offsetHeight - hudH - 1, minutes: s.chapter.minutes + s.chapter.span, chapter: s.chapter })
    }
    const last = placed[placed.length - 1]!
    if (maxScroll > last.pos) placed.push({ pos: maxScroll, minutes: endMinutes, chapter: last.chapter })
    anchors = placed
  }

  /** 章节第一次成为当前章节时，大号时刻从上一章的时间滚到自己的时间。 */
  function roll(section: Section | undefined): void {
    if (!section || reduced || rolled.has(section.chapter.id)) return
    rolled.add(section.chapter.id)
    const el = section.el.querySelector<HTMLElement>('.ch-time')
    const index = CHAPTERS.indexOf(section.chapter)
    if (!el || index <= 0) return
    const from = CHAPTERS[index - 1]!.minutes
    const to = section.chapter.minutes
    const start = performance.now()
    const step = (t: number): void => {
      const p = Math.min(1, (t - start) / 700)
      el.textContent = clock(from + (to - from) * (1 - Math.pow(1 - p, 3)))
      if (p < 1) requestAnimationFrame(step)
    }
    el.textContent = clock(from)
    requestAnimationFrame(step)
  }

  function update(): void {
    const pos = window.scrollY
    const minutes = timeAt(anchors, pos)
    const shown = clock(minutes)
    if (shown !== lastClock) {
      timeEl.textContent = shown
      lastClock = shown
    }

    let current = anchors[0]!.chapter
    for (const anchor of anchors) if (pos >= anchor.pos - 1) current = anchor.chapter
    if (current.id !== lastId) {
      lastId = current.id
      nameEl.textContent = current.name
      for (const link of links) link.setAttribute('aria-current', link.getAttribute('href') === '#' + current.id ? 'true' : 'false')
      window.dispatchEvent(new CustomEvent('albedo:chapter', { detail: current.id }))
      roll(sections.find((s) => s.chapter.id === current.id))
    }

    const sky: Sky = skyAt(minutes)
    root.style.setProperty('--sky-top', css(sky.top))
    root.style.setProperty('--sky-mid', css(sky.mid))
    root.style.setProperty('--sky-bottom', css(sky.bottom))
    if (sky.phase !== lastPhase) {
      root.dataset.phase = sky.phase
      lastPhase = sky.phase
      document.querySelector('meta[name="theme-color"]')?.setAttribute('content', css(sky.top))
    }
    window.dispatchEvent(new CustomEvent('albedo:time', { detail: { minutes, sky } }))
  }

  const refresh = (): void => {
    measure()
    update()
  }

  window.addEventListener(
    'scroll',
    () => {
      if (ticking) return
      ticking = true
      requestAnimationFrame(() => {
        ticking = false
        update()
      })
    },
    { passive: true },
  )
  window.addEventListener('resize', refresh)
  if ('ResizeObserver' in window) new ResizeObserver(refresh).observe(document.body)
  void document.fonts?.ready.then(refresh)

  refresh()
}
