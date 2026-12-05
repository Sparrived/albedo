import { initTabs } from './tabs'

function legacyCopy(text: string): boolean {
  const ta = document.createElement('textarea')
  ta.value = text
  ta.setAttribute('readonly', '')
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.append(ta)
  ta.select()
  let ok = false
  try {
    ok = document.execCommand('copy')
  } catch {
    ok = false
  }
  ta.remove()
  return ok
}

export function initQuickstart(): void {
  const root = document.getElementById('quickstart')
  if (!root) return
  initTabs(root)
  root.querySelectorAll<HTMLButtonElement>('[data-copy]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const code = btn.closest('.code')?.querySelector('code')?.textContent ?? ''
      let ok = false
      try {
        await navigator.clipboard.writeText(code)
        ok = true
      } catch {
        ok = legacyCopy(code)
      }
      btn.textContent = ok ? '已复制' : '复制失败'
      window.setTimeout(() => {
        btn.textContent = '复制'
      }, 1600)
    })
  })
}
