import { CHAPTERS } from '../core/day'
import { qs } from '../lib/dom'

const POKES: readonly string[] = ['喵？', '别戳，我在思考。', '收到一个 poke 事件。', '再戳就要触发 glance 了。', '在的。']

/** 顶栏里的月白：每到一章说一句话，戳一下会回应。 */
export function initBeing(): void {
  const orb = qs<HTMLButtonElement>('#being')
  const bubble = qs('#being-say')
  const text = qs('#being-text')
  let hideTimer = 0
  let pokes = 0

  function speak(line: string, hold = 5200): void {
    text.textContent = line
    bubble.classList.add('is-on')
    clearTimeout(hideTimer)
    hideTimer = window.setTimeout(() => bubble.classList.remove('is-on'), hold)
  }

  /** 任何组件产生值得注意的事件时，月白闪一下：整页共用一条「事件脉冲」。 */
  window.addEventListener('albedo:pulse', () => {
    orb.classList.remove('is-alert')
    void orb.offsetWidth
    orb.classList.add('is-alert')
  })
  window.addEventListener('albedo:chapter', (e) => {
    const chapter = CHAPTERS.find((c) => c.id === (e as CustomEvent<string>).detail)
    if (chapter) speak(chapter.line)
  })
  orb.addEventListener('click', () => {
    speak(POKES[pokes++ % POKES.length]!, 2600)
    orb.classList.remove('is-poked')
    void orb.offsetWidth
    orb.classList.add('is-poked')
  })
  const currentHref = document.querySelector<HTMLAnchorElement>('.hud__nav a[aria-current="true"]')?.getAttribute('href')
  const current = CHAPTERS.find((c) => '#' + c.id === currentHref) ?? CHAPTERS[0]!
  window.setTimeout(() => speak(current.line), 900)
}
