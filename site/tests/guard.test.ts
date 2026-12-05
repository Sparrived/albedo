import { describe, expect, it } from 'vitest'
import { Guard, type IncomingEvent } from '../src/core/guard'

function human(id: string, content: string, opts: Partial<IncomingEvent> = {}): IncomingEvent {
  return { actorId: id, isBot: false, addressedToSelf: false, addressedToOther: false, content, stickerOnly: false, ...opts }
}

function bot(id: string, content: string, opts: Partial<IncomingEvent> = {}): IncomingEvent {
  return { actorId: id, isBot: true, addressedToSelf: false, addressedToOther: false, content, stickerOnly: false, ...opts }
}

describe('Guard', () => {
  it('wakes the main loop when addressed and opens the active window', () => {
    const g = new Guard()
    const r = g.decideGroupBatch([human('a', '@月白 在吗', { addressedToSelf: true })], 0)
    expect(r.decision).toBe('run')
    expect(g.snapshot(0).activeRemainingMs).toBe(45_000)
  })

  it('stores sticker-only batches and messages addressed to others', () => {
    const g = new Guard()
    expect(g.decideGroupBatch([human('a', '', { stickerOnly: true })], 0).decision).toBe('store')
    expect(g.decideGroupBatch([human('a', '@小满 好了吗', { addressedToOther: true })], 0).decision).toBe('store')
    expect(g.snapshot(0).ambientCount).toBe(0)
  })

  it('accumulates ambient messages and glances at the threshold, respecting the cooldown', () => {
    const g = new Guard()
    for (let i = 0; i < 4; i++) expect(g.decideGroupBatch([human('a', '闲聊 ' + i)], 0).decision).toBe('store')
    expect(g.snapshot(0).ambientCount).toBe(4)
    expect(g.decideGroupBatch([human('a', '闲聊 4')], 0).decision).toBe('glance')
    for (let i = 0; i < 5; i++) expect(g.decideGroupBatch([human('a', '再聊 ' + i)], 1000).decision).toBe('store')
    expect(g.decideGroupBatch([human('a', '冷却后')], 180_000).decision).toBe('glance')
  })

  it('caps unaddressed partner follow-ups at three turns', () => {
    const g = new Guard()
    g.decideGroupBatch([human('a', '@月白 在吗', { addressedToSelf: true })], 0)
    g.markSpoke({ botOnlyTurn: false, addressedTurn: true, partnerTurn: false, partnerIds: ['a'] }, 0)
    for (let i = 0; i < 3; i++) {
      const r = g.decideGroupBatch([human('a', '接着说 ' + i)], 1000 + i * 1000)
      expect(r.decision).toBe('run')
      expect(r.fromActivePartner).toBe(true)
      g.markSpoke({ botOnlyTurn: false, addressedTurn: false, partnerTurn: true, partnerIds: ['a'] }, 1000 + i * 1000)
    }
    expect(g.decideGroupBatch([human('a', '第四句')], 5000).decision).toBe('store')
  })

  it('bounds bot-to-bot banter and resets when a human speaks', () => {
    const g = new Guard()
    for (let i = 0; i < 2; i++) {
      expect(g.decideGroupBatch([bot('k', '@月白 算一卦', { addressedToSelf: true })], i * 1000).decision).toBe('run')
      g.markSpoke({ botOnlyTurn: true, addressedTurn: true, partnerTurn: false, partnerIds: [] }, i * 1000)
    }
    expect(g.decideGroupBatch([bot('k', '@月白 再来', { addressedToSelf: true })], 3000).decision).toBe('store')
    g.decideGroupBatch([human('a', '我回来了')], 4000)
    expect(g.snapshot(4000).botChain).toBe(0)
  })

  it('goes quiet after a hush phrase and refuses proactive sends', () => {
    const g = new Guard()
    expect(g.noteIncoming(human('a', '@月白 安静点', { addressedToSelf: true }), 0)).toBe(true)
    expect(g.snapshot(0).hushRemainingMs).toBe(120 * 60_000)
    expect(g.allowSend(false, 0).ok).toBe(false)
    expect(g.decideGroupBatch([human('a', '继续聊')], 1000).decision).toBe('store')
  })
})
