import { describe, expect, it } from 'vitest'
import { Pipeline, type PipelineEvent } from '../src/core/pipeline'

function run(model: Pipeline, from: number, to: number, stepMs = 10): PipelineEvent[] {
  const all: PipelineEvent[] = []
  for (let t = from; t <= to; t += stepMs) all.push(...model.step(t))
  return all
}

describe('Pipeline', () => {
  it('merges a burst in the same channel into one batch', () => {
    const model = new Pipeline()
    model.emit('qq', 0)
    model.emit('qq', 140)
    model.emit('qq', 280)
    const events = run(model, 0, 6000)
    const batches = events.filter((e) => e.type === 'toGuard')
    expect(batches).toHaveLength(1)
    expect(batches[0]).toMatchObject({ size: 3, sources: ['qq'] })
    expect(events.some((e) => e.type === 'guard' && e.decision === 'join')).toBe(true)
    expect(events.some((e) => e.type === 'done')).toBe(true)
  })

  it('stores a single unaddressed group message without waking the loop', () => {
    const model = new Pipeline()
    model.emit('qq', 0)
    const events = run(model, 0, 3000)
    expect(events.some((e) => e.type === 'guard' && e.decision === 'skip')).toBe(true)
    expect(model.depth).toBe(0)
    expect(events.some((e) => e.type === 'toBeing')).toBe(false)
  })

  it('runs one batch at a time and keeps the rest queued', () => {
    const model = new Pipeline()
    model.emit('wake', 0)
    model.emit('world', 0)
    const events = run(model, 0, 9000)
    const starts = events.filter((e) => e.type === 'toBeing')
    expect(starts).toHaveLength(2)
    const firstDone = events.findIndex((e) => e.type === 'done')
    expect(events.indexOf(starts[1]!)).toBeGreaterThan(firstDone)
    expect(model.depth).toBe(0)
  })
})
