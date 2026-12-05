import { Guard, MAX_PARTNER_FOLLOW_UPS, type IncomingEvent } from '../core/guard'
import { AVATAR, HUMAN_STICKERS, STICKERS, type Sticker } from '../data/stickers'
import { qs } from '../lib/dom'

interface Actor {
  id: string
  name: string
  avatar: string
  isBot?: boolean
  self?: boolean
}

const ACTORS = {
  che: { id: 'che', name: '阿澈', avatar: '澈' },
  man: { id: 'man', name: '小满', avatar: '满' },
  kiro: { id: 'kiro', name: 'Kiro', avatar: 'K', isBot: true },
  self: { id: 'self', name: '月白', avatar: '月', self: true },
} satisfies Record<string, Actor>

const NAMES: Record<string, string> = { che: '阿澈', man: '小满', kiro: 'Kiro' }

/** 画面上的防抖窗口（真实配置 group_debounce_ms 为 3500，这里缩短以便观察）。 */
const DEBOUNCE_MS = 700
const REPLY_MS = 650
/** 真实 glance 由轻量模型判断；这里用关键词模拟 JOIN。 */
const JOIN_HINT = /月白|临雀|猫|鱼|画|抽卡|？|\?/

interface SayOptions {
  self?: boolean
  other?: boolean
  /** 表情包编号；带表情包的消息没有文字 */
  sticker?: string
  reply?: boolean
}

export function initSandbox(): void {
  const root = document.getElementById('sandbox')
  if (!root) return

  const list = qs('#chat-list')
  const log = qs('#decisions')
  const form = qs<HTMLFormElement>('#chat-form')
  const input = qs<HTMLInputElement>('#chat-input')
  const meters = {
    state: qs('#m-state'),
    ambient: qs('#m-ambient'),
    glance: qs('#m-glance'),
    partner: qs('#m-partner'),
    bot: qs('#m-bot'),
    hush: qs('#m-hush'),
    proactive: qs('#m-proactive'),
    llm: qs('#m-llm'),
    clock: qs('#m-clock'),
  }

  let guard = new Guard()
  let now = 0
  let lastTick = performance.now()
  let pending: IncomingEvent[] = []
  let flushTimer = 0
  let mainCalls = 0
  let glanceCalls = 0
  let hushPending = false
  let botReplies = 0
  const timers = new Set<number>()

  const later = (fn: () => void, ms: number): void => {
    const id = window.setTimeout(() => {
      timers.delete(id)
      fn()
    }, ms)
    timers.add(id)
  }

  function set(el: HTMLElement, text: string, cls = ''): void {
    el.textContent = text
    el.className = cls
  }

  function paint(): void {
    const s = guard.snapshot(now)
    const o = guard.opts
    const secs = (ms: number): string => String(Math.ceil(ms / 1000)) + 's'
    const mins = (ms: number): string => String(Math.ceil(ms / 60000)) + ' 分钟'
    const partner = s.partners[0]

    if (s.hushRemainingMs > 0) set(meters.state, '闭麦中', 'is-warn')
    else if (s.activeRemainingMs > 0) set(meters.state, 'Active Window ' + secs(s.activeRemainingMs), 'is-hot')
    else if (partner) set(meters.state, '搭档窗口 ' + secs(partner.remainingMs), 'is-hot')
    else set(meters.state, '潜伏')

    set(meters.ambient, s.ambientCount + ' / ' + o.glanceMinMessages)
    set(meters.glance, s.glanceCooldownRemainingMs > 0 ? secs(s.glanceCooldownRemainingMs) : '可 glance')
    set(meters.partner, partner ? (NAMES[partner.actorId] ?? partner.actorId) + ' ' + partner.followUps + '/' + MAX_PARTNER_FOLLOW_UPS : '—')
    set(meters.bot, s.botCooldownRemainingMs > 0 ? '冷却 ' + mins(s.botCooldownRemainingMs) : s.botChain + ' / ' + o.maxBotChain)
    set(meters.hush, s.hushRemainingMs > 0 ? mins(s.hushRemainingMs) : '—', s.hushRemainingMs > 0 ? 'is-warn' : '')
    set(meters.proactive, s.proactiveThisHour + ' / ' + o.groupProactiveLimit + ' · 本小时')
    set(meters.llm, '主循环 ' + mainCalls + ' · glance ' + glanceCalls)
    const total = Math.floor(now / 1000)
    set(meters.clock, '演示时钟 ' + String(Math.floor(total / 60)).padStart(2, '0') + ':' + String(total % 60).padStart(2, '0'))
  }

  function addMsg(actor: Actor, text: string, meta?: string, sticker?: Sticker): void {
    const li = document.createElement('li')
    li.className = 'msg' + (actor.self ? ' msg--self' : '') + (actor.isBot ? ' msg--bot' : '')
    const avatar = document.createElement('div')
    avatar.className = 'msg__avatar'
    if (actor.self) {
      const face = document.createElement('img')
      face.src = AVATAR
      face.alt = ''
      face.width = 32
      face.height = 32
      avatar.append(face)
    } else {
      avatar.textContent = actor.avatar
    }
    const body = document.createElement('div')
    const metaEl = document.createElement('div')
    metaEl.className = 'msg__meta'
    metaEl.textContent = actor.name + (meta ? ' · ' + meta : '')
    const textEl = document.createElement('div')
    textEl.className = 'msg__text'
    if (sticker) {
      const img = document.createElement('img')
      img.className = 'msg__sticker'
      img.src = sticker.src
      img.alt = '[表情包：' + sticker.label + ']'
      img.width = 120
      img.height = 120
      img.loading = 'lazy'
      textEl.append(img)
    } else {
      textEl.textContent = text
    }
    body.append(metaEl, textEl)
    li.append(avatar, body)
    list.append(li)
    list.scrollTop = list.scrollHeight
  }

  function addSys(text: string): void {
    const li = document.createElement('li')
    li.className = 'msg--sys'
    li.textContent = text
    list.append(li)
  }

  function note(tag: string, text: string, kind: 'run' | 'glance' | 'store'): void {
    const li = document.createElement('li')
    li.className = 'is-' + kind
    const b = document.createElement('b')
    b.textContent = tag
    li.append(b, document.createTextNode(text))
    log.prepend(li)
    while (log.children.length > 14) log.lastElementChild?.remove()
  }

  function say(actor: Actor, text: string, opts: SayOptions = {}): void {
    const sticker = opts.sticker ? STICKERS[opts.sticker] : undefined
    addMsg(actor, text, opts.reply ? '回复月白' : undefined, sticker)
    const ev: IncomingEvent = {
      actorId: actor.id,
      isBot: actor.isBot === true,
      addressedToSelf: opts.self === true,
      addressedToOther: opts.other === true,
      content: sticker ? '' : text,
      stickerOnly: sticker !== undefined,
    }
    if (guard.noteIncoming(ev, now)) {
      hushPending = true
      window.dispatchEvent(new CustomEvent('albedo:pulse'))
      note('闭麦', '收到「安静点」类指令 → 闭麦 ' + Math.round(guard.opts.hushDurationMs / 60000) + ' 分钟，退出 Active Window', 'glance')
    }
    pending.push(ev)
    clearTimeout(flushTimer)
    flushTimer = window.setTimeout(flush, DEBOUNCE_MS)
    paint()
  }

  function flush(): void {
    const batch = pending
    pending = []
    if (batch.length === 0) return
    const r = guard.decideGroupBatch(batch, now)
    note(r.decision === 'run' ? 'RUN' : r.decision === 'glance' ? 'GLANCE' : 'STORE', r.reason, r.decision)
    if (r.decision !== 'store') window.dispatchEvent(new CustomEvent('albedo:pulse'))

    if (r.decision === 'run') {
      mainCalls++
      const addressed = batch.some((e) => e.addressedToSelf)
      const partnerIds = [...new Set(batch.filter((e) => !e.isBot).map((e) => e.actorId))]
      const hushed = hushPending
      const line = hushed ? '好，我先安静一会儿。' : addressed ? '在的，怎么啦？' : r.fromActivePartner ? '接着说，我听着。' : '我也这么觉得。'
      hushPending = false
      later(() => {
        if (r.botOnly) {
          addMsg(ACTORS.self, '', '主循环', STICKERS[botReplies++ % 2 === 0 ? 'smug' : 'confused'])
        } else {
          addMsg(ACTORS.self, line, '主循环')
          if (hushed) addMsg(ACTORS.self, '', '主循环', STICKERS.speechless)
        }
        guard.markSpoke({ botOnlyTurn: r.botOnly, addressedTurn: addressed, partnerTurn: !addressed && r.fromActivePartner, partnerIds }, now)
        paint()
      }, REPLY_MS)
    } else if (r.decision === 'glance') {
      glanceCalls++
      const join = JOIN_HINT.test(batch.map((e) => e.content).join(' '))
      note('glance', join ? '关键词命中 → JOIN' : '普通闲聊 → SKIP', 'glance')
      if (join) {
        const allow = guard.allowSend(false, now)
        if (!allow.ok) {
          note('主动发言', '被拒：' + allow.reason, 'store')
        } else {
          later(() => {
            addMsg(ACTORS.self, '插一句：这个我也有兴趣。', 'glance → JOIN')
            guard.recordProactiveSend(now)
            paint()
          }, REPLY_MS)
        }
      }
    }
    paint()
  }

  function sendText(text: string): void {
    const self = /@?月白|@?月宝/.test(text)
    const other = !self && /@小满|@Kiro|@阿澈/i.test(text)
    say(ACTORS.che, text, { self, other })
  }

  function quick(act: string): void {
    const text = input.value.trim()
    input.value = ''
    if (act === 'mention') say(ACTORS.che, '@月白 ' + (text || '在吗'), { self: true })
    else if (act === 'reply') say(ACTORS.che, text || '那就这么定了', { self: true, reply: true })
    else if (act === 'sticker') say(ACTORS.man, '', { sticker: HUMAN_STICKERS[Math.floor(Math.random() * HUMAN_STICKERS.length)] })
    else if (act === 'other') say(ACTORS.che, '@小满 ' + (text || '你那边好了吗'), { other: true })
    else if (act === 'hush') say(ACTORS.che, '@月白 安静点', { self: true })
  }

  const scenes: Record<string, () => void> = {
    mention: () => say(ACTORS.che, '@月白 中午吃什么', { self: true }),
    followup: () => {
      say(ACTORS.che, '@月白 在吗', { self: true })
      later(() => say(ACTORS.che, '我刚学了道新菜'), 1800)
      later(() => say(ACTORS.che, '下次做给你尝尝'), 3600)
      later(() => say(ACTORS.che, '记得带猫粮'), 5400)
      later(() => say(ACTORS.che, '算了，先这样'), 7200)
    },
    chatter: () => {
      say(ACTORS.man, '今天周五了')
      later(() => say(ACTORS.che, '终于'), 500)
      later(() => say(ACTORS.man, '晚上吃啥'), 1000)
      later(() => say(ACTORS.che, '随便'), 1500)
      later(() => say(ACTORS.man, '火锅？'), 2000)
    },
    other: () => say(ACTORS.che, '@小满 你那边好了吗', { other: true }),
    sticker: () => say(ACTORS.man, '', { sticker: 'happy' }),
    bots: () => {
      say(ACTORS.kiro, '@月白 算一卦', { self: true })
      later(() => say(ACTORS.kiro, '@月白 再算一次', { self: true }), 2200)
      later(() => say(ACTORS.kiro, '@月白 最后一次', { self: true }), 4400)
    },
    hush: () => {
      say(ACTORS.che, '@月白 安静点', { self: true })
      later(() => {
        addSys('演示时钟快进 60 秒')
        now += 60_000
        say(ACTORS.man, '继续聊')
      }, 1800)
    },
  }

  function reset(): void {
    timers.forEach((id) => clearTimeout(id))
    timers.clear()
    clearTimeout(flushTimer)
    guard = new Guard()
    now = 0
    lastTick = performance.now()
    pending = []
    mainCalls = 0
    glanceCalls = 0
    hushPending = false
    list.replaceChildren()
    log.replaceChildren()
    addSys('群聊开始：月白处于潜伏状态，零 LLM 开销')
    paint()
  }

  root.querySelectorAll<HTMLButtonElement>('[data-scene]').forEach((btn) => {
    btn.addEventListener('click', () => scenes[btn.dataset.scene ?? '']?.())
  })
  root.querySelectorAll<HTMLButtonElement>('[data-act]').forEach((btn) => {
    btn.addEventListener('click', () => quick(btn.dataset.act ?? ''))
  })
  form.addEventListener('submit', (e) => {
    e.preventDefault()
    const text = input.value.trim()
    if (text === '') return
    input.value = ''
    sendText(text)
  })
  qs('#ff-30').addEventListener('click', () => {
    now += 30_000
    paint()
  })
  qs('#ff-300').addEventListener('click', () => {
    now += 300_000
    paint()
  })
  qs('#sb-reset').addEventListener('click', reset)
  window.setInterval(() => {
    const t = performance.now()
    now += t - lastTick
    lastTick = t
    paint()
  }, 250)

  reset()
}
