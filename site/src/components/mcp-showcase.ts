import { MCP_SERVERS } from '../data/mcp'
import { escapeHtml } from '../lib/dom'

/** MCP 桥接展示：四个通过标准协议接入的外部能力。 */
export function initMcpShowcase(): void {
  const list = document.getElementById('mcp-list')
  if (!list) return
  list.innerHTML = MCP_SERVERS.map(
    (server) =>
      '<li class="mcp__card"><div class="mcp__name"><span>' +
      escapeHtml(server.name) +
      '</span><span class="mcp__file">' +
      escapeHtml(server.file) +
      '</span></div><p class="mcp__desc">' +
      escapeHtml(server.desc) +
      '</p><ul class="mcp__points">' +
      server.points.map((point) => '<li>' + escapeHtml(point) + '</li>').join('') +
      '</ul><div class="mcp__sample">' +
      escapeHtml(server.sample) +
      '</div></li>',
  ).join('')
}
