import { findRanges, search, tokenize, type MemoryFile } from '../core/memory-search'
import { DEMO_MEMORY } from '../data/demo-memory'
import { escapeHtml, highlight, qs } from '../lib/dom'

export function initMemoryCabinet(): void {
  const tree = qs('#mem-tree')
  const pathEl = qs('#mem-path')
  const content = qs('#mem-content')
  const hits = qs('#mem-hits')
  const input = qs<HTMLInputElement>('#mem-q')

  let current: MemoryFile = DEMO_MEMORY[0]!
  let query = ''
  hits.hidden = true

  function renderTree(): void {
    tree.innerHTML = DEMO_MEMORY.map(
      (file) =>
        '<li role="presentation"><button type="button" role="tab" aria-selected="' +
        (file.path === current.path) +
        '" data-path="' +
        escapeHtml(file.path) +
        '">' +
        escapeHtml(file.path) +
        '</button></li>',
    ).join('')
  }

  function renderViewer(line?: number): void {
    pathEl.textContent = current.path
    const tokens = tokenize(query)
    content.innerHTML = current.content
      .split('\n')
      .map((text, i) => {
        const ranges = tokens.length > 0 ? findRanges(text, tokens) : []
        return '<span data-line="' + (i + 1) + '">' + highlight(text, ranges) + '</span>'
      })
      .join('\n')
    if (line !== undefined) content.querySelector('[data-line="' + line + '"]')?.scrollIntoView({ block: 'center' })
  }

  function renderHits(): void {
    const tokens = tokenize(query)
    if (tokens.length === 0) {
      hits.hidden = true
      hits.innerHTML = ''
      return
    }
    hits.hidden = false
    const found = search(DEMO_MEMORY, query)
    if (found.length > 0) window.dispatchEvent(new CustomEvent('albedo:pulse'))
    if (found.length === 0) {
      hits.innerHTML = '<div class="hits__empty">没有命中「' + escapeHtml(query) + '」。试试：咖啡、订阅、调试、抽卡。</div>'
      return
    }
    hits.innerHTML =
      '<div class="hits__head">' +
      found.length +
      ' 条命中 · FTS5 + 中文子串回退（演示）</div>' +
      found
        .map(
          (hit) =>
            '<button type="button" class="hit" data-path="' +
            escapeHtml(hit.path) +
            '" data-line="' +
            hit.line +
            '"><span class="hit__path">' +
            escapeHtml(hit.path) +
            ':' +
            hit.line +
            '</span><span class="hit__text">' +
            highlight(hit.text, hit.ranges) +
            '</span></button>',
        )
        .join('')
  }

  function open(path: string, line?: number): void {
    const file = DEMO_MEMORY.find((f) => f.path === path)
    if (!file) return
    current = file
    renderTree()
    renderViewer(line)
  }

  tree.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('button[data-path]')
    if (btn?.dataset.path) open(btn.dataset.path)
  })
  hits.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('button[data-path]')
    if (btn?.dataset.path) open(btn.dataset.path, Number(btn.dataset.line))
  })
  input.addEventListener('input', () => {
    query = input.value.trim()
    renderViewer()
    renderHits()
  })

  renderTree()
  renderViewer()
}
