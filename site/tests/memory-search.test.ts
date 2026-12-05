import { describe, expect, it } from 'vitest'
import { search, type MemoryFile } from '../src/core/memory-search'

const files: MemoryFile[] = [
  { path: 'MEMORY.md', content: '咖啡不加糖\n订阅了 Atom 源' },
  { path: 'memory/项目.md', content: '静态托管\nRSS 订阅更新在周二' },
]

describe('memory search', () => {
  it('returns nothing for an empty query', () => {
    expect(search(files, '   ')).toEqual([])
  })

  it('finds a Chinese substring and reports highlight ranges', () => {
    const hits = search(files, '咖啡')
    expect(hits).toHaveLength(1)
    expect(hits[0]).toMatchObject({ path: 'MEMORY.md', line: 1 })
    expect(hits[0]!.ranges).toEqual([[0, 2]])
  })

  it('requires every token on the same line and is case-insensitive', () => {
    expect(search(files, 'rss 订阅').map((h) => h.path)).toEqual(['memory/项目.md'])
    expect(search(files, '咖啡 RSS')).toEqual([])
  })
})
