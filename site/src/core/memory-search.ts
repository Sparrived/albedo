export interface MemoryFile {
  path: string
  content: string
}

export interface Hit {
  path: string
  line: number
  text: string
  ranges: [number, number][]
}

export function tokenize(query: string): string[] {
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
}

function mergeRanges(ranges: [number, number][]): [number, number][] {
  const sorted = [...ranges].sort((a, b) => a[0] - b[0])
  const out: [number, number][] = []
  for (const range of sorted) {
    const last = out[out.length - 1]
    if (last && range[0] <= last[1]) last[1] = Math.max(last[1], range[1])
    else out.push([range[0], range[1]])
  }
  return out
}

/** 一行文本里所有关键词的命中区间（大小写不敏感的子串匹配）。 */
export function findRanges(text: string, tokens: readonly string[]): [number, number][] {
  const lower = text.toLowerCase()
  const ranges: [number, number][] = []
  for (const token of tokens) {
    let from = 0
    for (;;) {
      const i = lower.indexOf(token, from)
      if (i < 0) break
      ranges.push([i, i + token.length])
      from = i + token.length
    }
  }
  return mergeRanges(ranges)
}

/**
 * 演示检索：同一行包含全部关键词即命中，按命中次数排序。
 * 对应真实系统的 SQLite FTS5 + 中文子串回退（internal/memory/store.go）。
 */
export function search(files: readonly MemoryFile[], query: string, limit = 8): Hit[] {
  const tokens = tokenize(query)
  if (tokens.length === 0) return []
  const scored: (Hit & { score: number })[] = []
  for (const file of files) {
    file.content.split('\n').forEach((text, idx) => {
      const lower = text.toLowerCase()
      if (!tokens.every((t) => lower.includes(t))) return
      const ranges = findRanges(text, tokens)
      scored.push({ path: file.path, line: idx + 1, text, ranges, score: ranges.length })
    })
  }
  scored.sort((a, b) => b.score - a.score || a.path.localeCompare(b.path) || a.line - b.line)
  return scored.slice(0, limit).map(({ score: _score, ...hit }) => hit)
}
