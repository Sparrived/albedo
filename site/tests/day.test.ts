import { describe, expect, it } from 'vitest'
import { CHAPTERS, arcOf, clock, luminance, skyAt, timeAt } from '../src/core/day'

describe('day cycle', () => {
  it('interpolates time between chapters and clamps at both ends', () => {
    const anchors = [
      { pos: 0, minutes: 330 },
      { pos: 1000, minutes: 420 },
      { pos: 3000, minutes: 1620 },
    ]
    expect(timeAt(anchors, -50)).toBe(330)
    expect(timeAt(anchors, 500)).toBe(375)
    expect(timeAt(anchors, 2000)).toBe(1020)
    expect(timeAt(anchors, 9999)).toBe(1620)
  })

  it('keeps chapter times in order across midnight', () => {
    for (let i = 1; i < CHAPTERS.length; i++) expect(CHAPTERS[i]!.minutes).toBeGreaterThan(CHAPTERS[i - 1]!.minutes)
    expect(clock(CHAPTERS[6]!.minutes)).toBe('03:00')
    expect(clock(CHAPTERS[7]!.minutes)).toBe('05:00')
  })

  it('switches phase at sunrise and sunset', () => {
    expect(skyAt(330).phase).toBe('night')
    expect(skyAt(420).phase).toBe('day')
    expect(skyAt(720).phase).toBe('day')
    expect(skyAt(1140).phase).toBe('day')
    expect(skyAt(1215).phase).toBe('night')
    expect(skyAt(1620).phase).toBe('night')
    expect(luminance(skyAt(360).top)).toBeLessThan(luminance(skyAt(382).top))
    expect(luminance(skyAt(382).top)).toBeLessThan(luminance(skyAt(420).top))
  })

  it('keeps sky and horizon equally bright at the phase flips', () => {
    for (const m of [382, 1193]) {
      const sky = skyAt(m)
      expect(Math.abs(luminance(sky.top) - luminance(sky.bottom))).toBeLessThan(0.12)
    }
  })

  it('paints a warm horizon at golden hour and stays dark at night', () => {
    const dusk = skyAt(1140)
    expect(dusk.bottom[0]).toBeGreaterThan(dusk.bottom[2] + 40)
    expect(dusk.warmth).toBeGreaterThan(0.5)
    const night = skyAt(1620)
    expect(Math.max(...night.top, ...night.bottom)).toBeLessThan(70)
    expect(night.dayness).toBe(0)
  })

  it('tracks the sun and the moon across the day', () => {
    expect(arcOf(330).sun).toBe(-1)
    expect(arcOf(775).sun).toBeCloseTo(0.5)
    expect(arcOf(1300).sun).toBe(-1)
    expect(arcOf(1300).moon).toBeGreaterThan(0)
    expect(arcOf(300).moon).toBeGreaterThan(0.9)
    expect(arcOf(720).moon).toBe(-1)
  })
})
