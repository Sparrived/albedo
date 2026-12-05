/** 滚动揭示：只做位移与淡入，reduced-motion 下直接显示。 */
export function initReveal(): void {
  const targets = Array.from(document.querySelectorAll<HTMLElement>('.ch-head, .stage, .steps, .sandbox, .tools, .feeds, .cabinet, .qs'))
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches || !('IntersectionObserver' in window)) return
  targets.forEach((el) => el.classList.add('reveal'))
  const io = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add('is-in')
          io.unobserve(entry.target)
        }
      }
    },
    { rootMargin: '0px 0px -8% 0px' },
  )
  targets.forEach((el) => io.observe(el))
}
