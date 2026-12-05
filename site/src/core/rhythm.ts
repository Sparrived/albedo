export interface RhythmConfig {
  /** 深夜静默起点（分钟） */
  deepNightStartMin: number
  /** 深夜静默终点（分钟） */
  deepNightEndMin: number
  /** 每天静默整理记忆的本地小时 */
  consolidateHour: number
  /** 连续空闲多少小时后触发闲逛漫游 */
  idleWanderHours: number
  /** 每天最多自唤醒次数 */
  maxDailyWakes: number
}

/** loop.go：深夜静默 00:30–08:30；config.go：consolidate_hour 3、idle_wander_hours 3、max_daily_wakes 36。 */
export const DEFAULT_RHYTHM: RhythmConfig = {
  deepNightStartMin: 30,
  deepNightEndMin: 510,
  consolidateHour: 3,
  idleWanderHours: 3,
  maxDailyWakes: 36,
}

export const ACTIVE_END_MIN = 1350

export type Phase = 'deep-night' | 'consolidate' | 'active' | 'quiet'

export interface MomentEvent {
  at: string
  text: string
}

export interface Moment {
  minutes: number
  phase: Phase
  title: string
  events: MomentEvent[]
}

const CONSOLIDATE_SPAN_MIN = 30

export function formatTime(minutes: number): string {
  const m = ((Math.round(minutes) % 1440) + 1440) % 1440
  return `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
}

export function describe(minutes: number, cfg: RhythmConfig = DEFAULT_RHYTHM): Moment {
  const m = ((Math.round(minutes) % 1440) + 1440) % 1440
  const consolidateStart = cfg.consolidateHour * 60
  const inDeepNight = m >= cfg.deepNightStartMin && m < cfg.deepNightEndMin

  if (m >= consolidateStart && m < consolidateStart + CONSOLIDATE_SPAN_MIN) {
    return {
      minutes: m,
      phase: 'consolidate',
      title: '凌晨 · 静默整理记忆',
      events: [
        { at: formatTime(consolidateStart), text: 'consolidate_hour：每天一次静默记忆整理' },
        { at: '00:30–08:30', text: '深夜静默：闲逛漫游跳过这段时段' },
      ],
    }
  }
  if (inDeepNight) {
    return {
      minutes: m,
      phase: 'deep-night',
      title: '深夜 · 静默',
      events: [
        { at: '00:30–08:30', text: '闲逛漫游跳过深夜；群聊消息照常归档' },
        { at: '任意时刻', text: '主动预约的 schedule_wake 照常触发' },
      ],
    }
  }
  if (m >= cfg.deepNightEndMin && m < ACTIVE_END_MIN) {
    return {
      minutes: m,
      phase: 'active',
      title: '白天 · 群聊活跃',
      events: [
        { at: '群聊消息', text: '防抖聚合 → Guard 门控 → 单写者循环' },
        { at: `空闲 ${cfg.idleWanderHours} 小时`, text: 'idle_wander_hours：带随机抖动地醒来闲逛' },
        { at: '09:30 / 15:00', text: 'schedule_wake：到点自唤醒（示例）' },
      ],
    }
  }
  return {
    minutes: m,
    phase: 'quiet',
    title: '夜里 · 渐静',
    events: [
      { at: '22:30–00:30', text: '以潜伏为主：攒够 5 条消息才 glance' },
      { at: '21:40', text: 'schedule_wake：到点自唤醒（示例）' },
      { at: `每日上限 ${cfg.maxDailyWakes} 次`, text: 'max_daily_wakes：自唤醒次数封顶' },
    ],
  }
}
