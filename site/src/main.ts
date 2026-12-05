import './styles/main.css'
import { initBeing } from './components/being'
import { initDayClock } from './components/day-clock'
import { initWorldFeed } from './components/world-feed'
import { initHeroPipeline } from './components/hero-pipeline'
import { initHeroWordmark } from './components/hero-wordmark'
import { initLightField } from './components/light-field'
import { initMcpShowcase } from './components/mcp-showcase'
import { initMemoryCabinet } from './components/memory-cabinet'
import { initReveal } from './components/nav'
import { initQuickstart } from './components/quickstart'
import { initRhythmRing } from './components/rhythm-ring'
import { initSandbox } from './components/sandbox'
import { initTabs } from './components/tabs'
import { initToolWall } from './components/tool-wall'

function safe(name: string, init: () => void): void {
  try {
    init()
  } catch (err) {
    console.error('[albedo] ' + name + ' 初始化失败', err)
  }
}

safe('light', initLightField)
safe('clock', initDayClock)
safe('wordmark', initHeroWordmark)
safe('being', initBeing)
safe('reveal', initReveal)
safe('map', initRhythmRing)
safe('pipeline', initHeroPipeline)
safe('kernel', () => {
  const el = document.getElementById('kernel-steps')
  if (el) initTabs(el)
})
safe('sandbox', initSandbox)
safe('tools', initToolWall)
safe('mcp', initMcpShowcase)
safe('feeds', initWorldFeed)
safe('memory', initMemoryCabinet)
safe('quickstart', initQuickstart)
