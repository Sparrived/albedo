export interface Point {
  x: number
  y: number
}

/** 全页共享的「光」：由 light-field 每帧更新，其余组件只读。 */
export const light: Point = { x: 0, y: 0 }

/** 指针位置与最近一次移动的时间。 */
export const pointer: Point & { lastMove: number } = { x: 0, y: 0, lastMove: -1e9 }

type FrameListener = (now: number) => void
const listeners = new Set<FrameListener>()

export function onLightFrame(fn: FrameListener): void {
  listeners.add(fn)
}

export function emitLightFrame(now: number): void {
  for (const fn of listeners) fn(now)
}
