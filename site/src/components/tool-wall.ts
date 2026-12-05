import { CATEGORIES, TOOLS, type CategoryId, type ToolItem } from '../data/tools'
import { escapeHtml, qs } from '../lib/dom'

type Filter = CategoryId | 'all'

export function initToolWall(): void {
  const root = document.getElementById('tools')
  if (!root) return
  const filters = qs('#tools-filters')
  const grid = qs('#tools-grid')
  const detail = qs('#tools-detail')
  const input = qs<HTMLInputElement>('#tools-q')

  let cat: Filter = 'all'
  let keyword = ''
  let selected: string | null = TOOLS[0]!.name
  let inView = false

  const catLabel = (id: CategoryId): string => CATEGORIES.find((c) => c.id === id)?.label ?? id
  const visible = (): ToolItem[] =>
    TOOLS.filter(
      (t) =>
        (cat === 'all' || t.cat === cat) &&
        (keyword === '' || t.name.includes(keyword) || t.desc.includes(keyword) || catLabel(t.cat).includes(keyword)),
    )

  function renderFilters(): void {
    const all: { id: Filter; label: string }[] = [{ id: 'all', label: '全部' }, ...CATEGORIES]
    filters.innerHTML = all
      .map((c) => '<button type="button" class="chip" data-cat="' + c.id + '" aria-pressed="' + (c.id === cat) + '">' + escapeHtml(c.label) + '</button>')
      .join('')
  }

  function renderDetail(tool: ToolItem | null): void {
    detail.innerHTML = tool
      ? '<h3>' + escapeHtml(tool.name) + '</h3><p>' + escapeHtml(tool.desc) + '</p><pre><code>' + escapeHtml(tool.sample) + '</code></pre>'
      : '<p>选择上面的工具查看说明与示例调用。</p>'
  }

  function renderGrid(): void {
    const list = visible()
    if (list.length === 0) {
      grid.innerHTML = '<p class="tools__empty">没有匹配的工具。</p>'
      renderDetail(null)
      return
    }
    if (!list.some((t) => t.name === selected)) selected = list[0]!.name
    grid.innerHTML = list
      .map(
        (t) =>
          '<button type="button" class="tool" data-tool="' +
          escapeHtml(t.name) +
          '" aria-expanded="' +
          (t.name === selected) +
          '"><span class="tool__name">' +
          escapeHtml(t.name) +
          '</span><span class="tool__cat">' +
          escapeHtml(catLabel(t.cat)) +
          '</span></button>',
      )
      .join('')
    renderDetail(list.find((t) => t.name === selected) ?? null)
  }

  filters.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('button[data-cat]')
    if (!btn) return
    cat = (btn.dataset.cat as Filter) ?? 'all'
    renderFilters()
    renderGrid()
  })
  grid.addEventListener('click', (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('button[data-tool]')
    if (!btn?.dataset.tool) return
    selected = btn.dataset.tool
    renderGrid()
  })
  input.addEventListener('input', () => {
    keyword = input.value.trim().toLowerCase()
    renderGrid()
  })
  document.addEventListener('keydown', (e) => {
    if (e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey || !inView) return
    const t = e.target as HTMLElement | null
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
    e.preventDefault()
    input.focus()
  })
  new IntersectionObserver((entries) => {
    for (const entry of entries) inView = entry.isIntersecting
  }).observe(root)

  renderFilters()
  renderGrid()
}
