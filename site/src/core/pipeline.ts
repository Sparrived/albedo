export type SourceId = 'qq' | 'cli' | 'wake' | 'background' | 'world'

export const SOURCES: readonly SourceId[] = ['qq', 'cli', 'wake', 'background', 'world']

export interface Timings {
  /** 同通道防抖窗口 */
  debounceMs: number
  /** 事件源 → 防抖节点 */
  toDebounceMs: number
  /** 防抖节点 → Guard */
  toGuardMs: number
  /** Guard → 循环 */
  toLoopMs: number
  /** 循环 → Being */
  toBeingMs: number
  /** Being 思考 */
  thinkMs: number
  /** 每个工具调用 */
  toolMs: number
}

export const DEFAULT_TIMINGS: Timings = {
  debounceMs: 700,
  toDebounceMs: 520,
  toGuardMs: 420,
  toLoopMs: 380,
  toBeingMs: 380,
  thinkMs: 900,
  toolMs: 620,
}

export interface EmitOptions {
  /** 群聊消息是否点名了 Being（@、叫名字、回复） */
  addressed?: boolean
}

export interface BatchInfo {
  sources: SourceId[]
  size: number
  addressed: boolean
}

export interface GuardVerdict {
  decision: 'join' | 'skip'
  reason: string
}

/** 演示用的门控判定：真实逻辑见 internal/core/guard.go。 */
export function judge(batch: BatchInfo): GuardVerdict {
  if (batch.sources.includes('qq')) {
    if (batch.addressed) return { decision: 'join', reason: '被点名 → 直接唤醒主循环' }
    if (batch.size >= 3) return { decision: 'join', reason: `攒够 ${batch.size} 条 → glance → JOIN` }
    return { decision: 'skip', reason: `${batch.size} 条未达阈值 → 静默入库` }
  }
  return { decision: 'join', reason: '自发唤醒，不经群聊门控' }
}

export function toolsFor(sources: readonly SourceId[]): string[] {
  if (sources.includes('qq')) return ['search_history', 'send_message']
  if (sources.includes('background')) return ['file_read', 'send_message']
  if (sources.includes('world')) return ['web_fetch', 'memory_write']
  if (sources.includes('wake')) return ['browse_world_feed', 'memory_write']
  return ['file_read', 'send_message']
}

export type PipelineEvent =
  | { type: 'toGuard'; batchId: number; size: number; sources: SourceId[]; durMs: number }
  | { type: 'guard'; batchId: number; decision: 'join' | 'skip'; reason: string }
  | { type: 'toLoop'; batchId: number; durMs: number }
  | { type: 'enqueued'; batchId: number; depth: number }
  | { type: 'toBeing'; batchId: number; durMs: number }
  | { type: 'thinking'; batchId: number }
  | { type: 'tool'; batchId: number; tool: string }
  | { type: 'done'; batchId: number }

interface Pulse {
  source: SourceId
  addressed: boolean
}

type Phase = 'toGuard' | 'toLoop' | 'toBeing' | 'think' | 'tool'

interface Batch {
  id: number
  info: BatchInfo
  phase: Phase
  until: number
  tools: string[]
  toolIndex: number
}

/**
 * 事件管线的浏览器端模型：防抖合并 → 门控 → 单写者循环。
 * 时间由调用方注入（step(now)），因此可以用假时钟做单元测试。
 */
export class Pipeline {
  private readonly t: Timings
  private nextPulseId = 1
  private nextBatchId = 1
  private readonly pending = new Map<string, Pulse[]>()
  private readonly due = new Map<string, number>()
  private readonly traveling: Batch[] = []
  private readonly queue: Batch[] = []
  private active: Batch | null = null

  constructor(timings: Partial<Timings> = {}) {
    this.t = { ...DEFAULT_TIMINGS, ...timings }
  }

  /** 发射一个事件脉冲，返回脉冲编号；同通道的后续脉冲会并入同一批次。 */
  emit(source: SourceId, now: number, opts: EmitOptions = {}): number {
    const id = this.nextPulseId++
    const channel = source === 'qq' ? 'group' : `self:${source}`
    const list = this.pending.get(channel) ?? []
    list.push({ source, addressed: opts.addressed ?? false })
    this.pending.set(channel, list)
    const arrive = now + this.t.toDebounceMs
    const current = this.due.get(channel)
    this.due.set(channel, current === undefined ? arrive + this.t.debounceMs : Math.max(current, arrive + 150))
    return id
  }

  /** 循环里的批次数：排队中的 + 正在执行的。 */
  get depth(): number {
    return this.queue.length + (this.active ? 1 : 0)
  }

  step(now: number): PipelineEvent[] {
    const out: PipelineEvent[] = []

    for (const [channel, pulses] of this.pending) {
      const due = this.due.get(channel) ?? 0
      if (now < due) continue
      this.pending.delete(channel)
      this.due.delete(channel)
      const sources = [...new Set(pulses.map((p) => p.source))]
      const batch: Batch = {
        id: this.nextBatchId++,
        info: { sources, size: pulses.length, addressed: pulses.some((p) => p.addressed) },
        phase: 'toGuard',
        until: now + this.t.toGuardMs,
        tools: toolsFor(sources),
        toolIndex: 0,
      }
      this.traveling.push(batch)
      out.push({ type: 'toGuard', batchId: batch.id, size: batch.info.size, sources, durMs: this.t.toGuardMs })
    }

    for (let i = this.traveling.length - 1; i >= 0; i--) {
      const batch = this.traveling[i]!
      if (now < batch.until) continue
      this.traveling.splice(i, 1)
      if (batch.phase === 'toGuard') {
        const verdict = judge(batch.info)
        out.push({ type: 'guard', batchId: batch.id, decision: verdict.decision, reason: verdict.reason })
        if (verdict.decision === 'join') {
          batch.phase = 'toLoop'
          batch.until = now + this.t.toLoopMs
          this.traveling.push(batch)
          out.push({ type: 'toLoop', batchId: batch.id, durMs: this.t.toLoopMs })
        }
      } else if (batch.phase === 'toLoop') {
        this.queue.push(batch)
        out.push({ type: 'enqueued', batchId: batch.id, depth: this.queue.length })
      }
    }

    if (!this.active && this.queue.length > 0) this.start(now, out)

    const active = this.active
    if (active && now >= active.until) {
      if (active.phase === 'toBeing') {
        active.phase = 'think'
        active.until = now + this.t.thinkMs
        out.push({ type: 'thinking', batchId: active.id })
      } else if (active.phase === 'think') {
        active.phase = 'tool'
        active.toolIndex = 0
        active.until = now + this.t.toolMs
        out.push({ type: 'tool', batchId: active.id, tool: active.tools[0]! })
      } else if (active.phase === 'tool') {
        active.toolIndex++
        if (active.toolIndex < active.tools.length) {
          active.until = now + this.t.toolMs
          out.push({ type: 'tool', batchId: active.id, tool: active.tools[active.toolIndex]! })
        } else {
          this.active = null
          out.push({ type: 'done', batchId: active.id })
          if (this.queue.length > 0) this.start(now, out)
        }
      }
    }

    return out
  }

  private start(now: number, out: PipelineEvent[]): void {
    const batch = this.queue.shift()!
    batch.phase = 'toBeing'
    batch.until = now + this.t.toBeingMs
    this.active = batch
    out.push({ type: 'toBeing', batchId: batch.id, durMs: this.t.toBeingMs })
  }
}
