import { qs } from '../lib/dom'

interface Feed {
  name: string
  kind: string
  on: boolean
  items: readonly string[]
  next: number
}

const FEEDS: Feed[] = [
  { name: 'GitHub Releases', kind: 'Atom', on: true, items: ['albedo v0.3.0 发布', 'albedo v0.3.1 发布', 'sirius-pulse v1.9.2 发布'], next: 0 },
  { name: 'RSS 博客', kind: 'RSS', on: true, items: ['《事件循环与注意力》', '《为什么不用图数据库》', '《FTS5 的中文回退》'], next: 0 },
  { name: '漫画更新', kind: 'RSS', on: false, items: ['第 42 话更新', '第 43 话更新'], next: 0 },
  { name: 'HTTP Diff 轮询', kind: 'Poll', on: true, items: ['状态页无变化', '状态页有变化：API 延迟升高'], next: 0 },
]

const TICK_MS = 3200

/** 世界感知演示：订阅源随机产出 world_change 事件，可随时增删订阅（演示数据）。 */
export function initWorldFeed(): void {
  const root = document.getElementById('feeds')
  if (!root) return
  const list = qs('#feeds-list')
  const log = qs('#feeds-log')
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  let inView = false
  let quietNoted = false

  function note(text: string): void {
    const li = document.createElement('li')
    li.textContent = text
    log.prepend(li)
    while (log.children.length > 6) log.lastElementChild?.remove()
  }

  function render(): void {
    list.innerHTML = FEEDS.map(
      (feed, i) =>
        '<li class="feed" data-i="' + i + '"><div><span class="feed__name">' +
        feed.name +
        '</span><span class="feed__kind">' +
        feed.kind +
        '</span></div><button type="button" class="switch" role="switch" aria-checked="' +
        feed.on +
        '" aria-label="' +
        (feed.on ? '取消订阅 ' : '订阅 ') +
        feed.name +
        '"><span></span></button></li>',
    ).join('')
  }

  function tick(): void {
    const active = FEEDS.filter((f) => f.on)
    if (active.length === 0) {
      if (!quietNoted) {
        note('（没有订阅，世界安静了）')
        quietNoted = true
      }
      return
    }
    quietNoted = false
    const feed = active[Math.floor(Math.random() * active.length)]!
    const item = feed.items[feed.next % feed.items.length]!
    feed.next++
    note('world_change · ' + feed.name + ' · ' + item)
    window.dispatchEvent(new CustomEvent('albedo:pulse'))
    if (!reduced) {
      const row = list.children[FEEDS.indexOf(feed)]
      row?.classList.add('is-hit')
      window.setTimeout(() => row?.classList.remove('is-hit'), 700)
    }
  }

  list.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('.switch')
    if (!btn) return
    const feed = FEEDS[Number(btn.parentElement?.dataset.i)]
    if (!feed) return
    feed.on = !feed.on
    btn.setAttribute('aria-checked', String(feed.on))
    btn.setAttribute('aria-label', (feed.on ? '取消订阅 ' : '订阅 ') + feed.name)
    note('manage_subscriptions · ' + (feed.on ? '订阅' : '取消订阅') + ' · ' + feed.name)
  })

  render()
  note('sensor 已启动：RSS / Atom 抓取器、HTTP Diff 轮询、Webhook 接收器')
  new IntersectionObserver((entries) => {
    for (const entry of entries) inView = entry.isIntersecting
  }).observe(root)
  window.setInterval(() => {
    if (inView && !document.hidden) tick()
  }, TICK_MS)
}
