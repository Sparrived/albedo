export interface GuardOptions {
  activeWindowMs: number
  glanceMinMessages: number
  glanceCooldownMs: number
  groupProactiveLimit: number
  groupProactiveGapMs: number
  hushDurationMs: number
  maxUnaddressedReplies: number
  maxBotChain: number
  botChainCooldownMs: number
}

/** internal/config/config.go 的默认值（internal/core/guard.go 的兜底值与此一致）。 */
export const DEFAULT_GUARD_OPTIONS: GuardOptions = {
  activeWindowMs: 45_000,
  glanceMinMessages: 5,
  glanceCooldownMs: 180_000,
  groupProactiveLimit: 4,
  groupProactiveGapMs: 300_000,
  hushDurationMs: 120 * 60_000,
  maxUnaddressedReplies: 1,
  maxBotChain: 2,
  botChainCooldownMs: 600_000,
}

export const MAX_PARTNER_FOLLOW_UPS = 3

export const HUSH_PHRASES: readonly string[] = [
  '别吵',
  '安静点',
  '安静一点',
  '安静会',
  '闭嘴',
  '别说话',
  '少说两句',
  '别插话',
  '别刷屏',
  'shut up',
]

export interface IncomingEvent {
  actorId: string
  isBot: boolean
  addressedToSelf: boolean
  addressedToOther: boolean
  content: string
  stickerOnly: boolean
}

export type Decision = 'store' | 'glance' | 'run'

export interface DecisionResult {
  decision: Decision
  botOnly: boolean
  inConversation: boolean
  fromActivePartner: boolean
  reason: string
}

export interface PartnerWindow {
  actorId: string
  remainingMs: number
  followUps: number
}

export interface GuardSnapshot {
  activeRemainingMs: number
  partners: PartnerWindow[]
  ambientCount: number
  glanceCooldownRemainingMs: number
  botChain: number
  botCooldownRemainingMs: number
  hushRemainingMs: number
  proactiveThisHour: number
}

interface GroupState {
  activeUntil: number
  partnerActiveUntil: Map<string, number>
  partnerFollowUps: Map<string, number>
  silentStreak: number
  unaddressedReplies: number
  ambientCount: number
  lastGlanceAt: number | null
  proactiveTimes: number[]
  lastProactiveAt: number | null
  hushUntil: number
  botChain: number
  botCooldownUntil: number
}

const PARTNER_MIN_WINDOW_MS = 90_000
const PARTNER_TAIL_MS = 75_000
const HOUR_MS = 3_600_000

/**
 * internal/core/guard.go 的浏览器端移植（群聊注意力门控）。
 * 决策分支与原实现一一对应；时间以毫秒注入，reason 是给界面用的中文解释。
 */
export class Guard {
  readonly opts: GuardOptions
  private readonly st: GroupState

  constructor(opts: Partial<GuardOptions> = {}) {
    this.opts = { ...DEFAULT_GUARD_OPTIONS, ...opts }
    this.st = {
      activeUntil: 0,
      partnerActiveUntil: new Map(),
      partnerFollowUps: new Map(),
      silentStreak: 0,
      unaddressedReplies: 0,
      ambientCount: 0,
      lastGlanceAt: null,
      proactiveTimes: [],
      lastProactiveAt: null,
      hushUntil: 0,
      botChain: 0,
      botCooldownUntil: 0,
    }
  }

  /** 点名消息里出现「安静点」类短语时闭麦。返回是否触发了闭麦。 */
  noteIncoming(ev: IncomingEvent, now: number): boolean {
    if (!ev.addressedToSelf) return false
    const lower = ev.content.toLowerCase()
    if (!HUSH_PHRASES.some((p) => lower.includes(p))) return false
    this.st.hushUntil = now + this.opts.hushDurationMs
    this.st.activeUntil = 0
    return true
  }

  decideGroupBatch(batch: readonly IncomingEvent[], now: number): DecisionResult {
    const st = this.st
    const o = this.opts

    let hasHuman = false
    let addressed = false
    let allAddressedToOther = batch.length > 0
    for (const ev of batch) {
      if (!ev.isBot) hasHuman = true
      if (ev.addressedToSelf) addressed = true
      if (!ev.addressedToOther || ev.addressedToSelf) allAddressedToOther = false
    }
    const botOnly = !hasHuman

    if (hasHuman) {
      st.botChain = 0
      st.botCooldownUntil = 0
    }

    if (batch.length > 0 && batch.every((ev) => ev.stickerOnly)) {
      return { decision: 'store', botOnly, inConversation: false, fromActivePartner: false, reason: '纯表情包 → 静默入库（0 次 LLM）' }
    }
    if (allAddressedToOther) {
      return { decision: 'store', botOnly, inConversation: false, fromActivePartner: false, reason: '@ 的是别人 → 静默入库，不打断当前对话' }
    }
    if (botOnly) {
      if (!addressed) {
        return { decision: 'store', botOnly: true, inConversation: false, fromActivePartner: false, reason: '其他 Bot 的闲聊 → 静默入库' }
      }
      if (now < st.botCooldownUntil || st.botChain >= o.maxBotChain) {
        return {
          decision: 'store',
          botOnly: true,
          inConversation: false,
          fromActivePartner: false,
          reason: `Bot 互聊已达上限 ${o.maxBotChain} 次 → 冷却中，静默入库`,
        }
      }
    }

    if (addressed) {
      st.ambientCount = 0
      st.silentStreak = 0
      st.unaddressedReplies = 0
      st.activeUntil = now + o.activeWindowMs
      const pw = o.activeWindowMs > PARTNER_MIN_WINDOW_MS ? o.activeWindowMs : PARTNER_MIN_WINDOW_MS
      for (const ev of batch) {
        if (ev.actorId !== '' && !ev.isBot) {
          st.partnerActiveUntil.set(ev.actorId, now + pw)
          st.partnerFollowUps.set(ev.actorId, 0)
        }
      }
      return { decision: 'run', botOnly, inConversation: true, fromActivePartner: true, reason: '被点名 → 唤醒主循环，进入 Active Window' }
    }

    for (const ev of batch) {
      if (ev.actorId === '' || ev.isBot) continue
      const until = st.partnerActiveUntil.get(ev.actorId)
      const used = st.partnerFollowUps.get(ev.actorId) ?? 0
      if (until !== undefined && now < until && used < MAX_PARTNER_FOLLOW_UPS) {
        st.ambientCount = 0
        st.silentStreak = 0
        return {
          decision: 'run',
          botOnly: false,
          inConversation: true,
          fromActivePartner: true,
          reason: `搭档追问（${used + 1}/${MAX_PARTNER_FOLLOW_UPS}）→ 唤醒主循环`,
        }
      }
    }

    if (now < st.activeUntil) {
      let allExhausted = batch.length > 0
      for (const ev of batch) {
        if (ev.actorId === '' || (st.partnerFollowUps.get(ev.actorId) ?? 0) < MAX_PARTNER_FOLLOW_UPS) {
          allExhausted = false
          break
        }
      }
      if (!allExhausted) {
        st.ambientCount = 0
        return { decision: 'run', botOnly, inConversation: true, fromActivePartner: false, reason: '处于 Active Window → 免 @ 续话' }
      }
    }

    if (hasHuman) st.ambientCount += batch.length
    if (o.glanceCooldownMs <= 0) {
      return { decision: 'store', botOnly, inConversation: false, fromActivePartner: false, reason: '未配置 glance → 静默入库' }
    }
    if (!this.proactiveAllowed(now)) {
      let reason = '主动发言额度已满 → 静默入库'
      if (now < st.hushUntil) reason = '闭麦中 → 静默入库'
      else if (st.lastProactiveAt !== null && now - st.lastProactiveAt < o.groupProactiveGapMs) reason = '主动发言最小间隔未到 → 静默入库'
      return { decision: 'store', botOnly, inConversation: false, fromActivePartner: false, reason }
    }
    if (st.ambientCount >= o.glanceMinMessages && (st.lastGlanceAt === null || now - st.lastGlanceAt >= o.glanceCooldownMs)) {
      st.ambientCount = 0
      st.lastGlanceAt = now
      return { decision: 'glance', botOnly, inConversation: false, fromActivePartner: false, reason: `攒够 ${o.glanceMinMessages} 条 → glance 一次` }
    }
    return {
      decision: 'store',
      botOnly,
      inConversation: false,
      fromActivePartner: false,
      reason: `潜伏中，已攒 ${st.ambientCount}/${o.glanceMinMessages} 条`,
    }
  }

  markSpoke(turn: { botOnlyTurn: boolean; addressedTurn: boolean; partnerTurn: boolean; partnerIds: readonly string[] }, now: number): void {
    const st = this.st
    const o = this.opts
    st.silentStreak = 0
    st.ambientCount = 0
    if (turn.addressedTurn) {
      st.unaddressedReplies = 0
      st.activeUntil = now + o.activeWindowMs
      const pw = o.activeWindowMs > PARTNER_MIN_WINDOW_MS ? o.activeWindowMs : PARTNER_MIN_WINDOW_MS
      for (const id of turn.partnerIds) {
        if (id === '') continue
        st.partnerActiveUntil.set(id, now + pw)
        st.partnerFollowUps.set(id, 0)
      }
    } else if (turn.partnerTurn) {
      for (const id of turn.partnerIds) {
        if (id === '') continue
        const used = (st.partnerFollowUps.get(id) ?? 0) + 1
        st.partnerFollowUps.set(id, used)
        if (used >= MAX_PARTNER_FOLLOW_UPS) {
          st.partnerActiveUntil.delete(id)
          st.activeUntil = 0
        } else {
          st.partnerActiveUntil.set(id, now + PARTNER_TAIL_MS)
        }
      }
    } else {
      st.unaddressedReplies++
      if (st.unaddressedReplies >= o.maxUnaddressedReplies) {
        st.activeUntil = 0
      } else {
        const tail = o.activeWindowMs / 2
        st.activeUntil = now + (tail < 20_000 ? o.activeWindowMs : tail)
      }
    }
    if (turn.botOnlyTurn) {
      st.botChain++
      if (st.botChain >= o.maxBotChain) {
        st.botCooldownUntil = now + o.botChainCooldownMs
        st.activeUntil = 0
      }
    }
  }

  markSilent(): void {
    this.st.silentStreak++
    if (this.st.silentStreak >= 2) this.st.activeUntil = 0
  }

  allowSend(inConversation: boolean, now: number): { ok: boolean; reason: string } {
    if (inConversation) return { ok: true, reason: '' }
    if (this.proactiveAllowed(now)) return { ok: true, reason: '' }
    if (now < this.st.hushUntil) return { ok: false, reason: '该群近期要求安静一会儿，先不主动发言' }
    return { ok: false, reason: '该群主动插话处于冷却或本小时额度已满，先不打扰大家' }
  }

  recordProactiveSend(now: number): void {
    this.st.proactiveTimes.push(now)
    this.st.lastProactiveAt = now
  }

  snapshot(now: number): GuardSnapshot {
    const st = this.st
    const o = this.opts
    this.pruneProactive(now)
    const partners: PartnerWindow[] = []
    for (const [actorId, until] of st.partnerActiveUntil) {
      if (now < until) partners.push({ actorId, remainingMs: until - now, followUps: st.partnerFollowUps.get(actorId) ?? 0 })
    }
    return {
      activeRemainingMs: Math.max(0, st.activeUntil - now),
      partners,
      ambientCount: st.ambientCount,
      glanceCooldownRemainingMs: st.lastGlanceAt === null ? 0 : Math.max(0, o.glanceCooldownMs - (now - st.lastGlanceAt)),
      botChain: st.botChain,
      botCooldownRemainingMs: Math.max(0, st.botCooldownUntil - now),
      hushRemainingMs: Math.max(0, st.hushUntil - now),
      proactiveThisHour: st.proactiveTimes.length,
    }
  }

  private pruneProactive(now: number): void {
    const cutoff = now - HOUR_MS
    this.st.proactiveTimes = this.st.proactiveTimes.filter((t) => t > cutoff)
  }

  private proactiveAllowed(now: number): boolean {
    const st = this.st
    if (now < st.hushUntil) return false
    if (st.lastProactiveAt !== null && now - st.lastProactiveAt < this.opts.groupProactiveGapMs) return false
    this.pruneProactive(now)
    return st.proactiveTimes.length < this.opts.groupProactiveLimit
  }
}
