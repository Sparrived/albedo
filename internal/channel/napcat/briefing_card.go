package napcat

import (
	"bytes"
	"context"
	"fmt"
	"html"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
)

const (
	briefingMaxCardItems   = 25
	briefingSummaryMaxRune = 100
)

// RenderBriefingCardHTML renders a bespoke "Albedo · Briefing Folio" HTML card
// designed specifically for scannable headline digests (clean numbered rows, source/time/tag
// metadata, zero raw URLs). Full links and excerpts travel in the paired forward message.
func RenderBriefingCardHTML(personaName string, briefing channel.Briefing, now time.Time) string {
	if strings.TrimSpace(personaName) == "" {
		personaName = "月白"
	}
	norm := briefing.Normalize()
	items := norm.Items
	truncated := 0
	if len(items) > briefingMaxCardItems {
		truncated = len(items) - briefingMaxCardItems
		items = items[:briefingMaxCardItems]
	}

	stamp := now.Format("2006.01.02 · 15:04")
	countLabel := fmt.Sprintf("%d 条", len(norm.Items))

	var rows strings.Builder
	for i, it := range items {
		numClass := "item-num"
		if i < 3 {
			numClass = "item-num top"
		}
		var metaParts []string
		if it.Source != "" {
			metaParts = append(metaParts, fmt.Sprintf(`<span class="meta-src">%s</span>`, html.EscapeString(it.Source)))
		}
		if it.Time != "" {
			metaParts = append(metaParts, fmt.Sprintf(`<span class="meta-time">%s</span>`, html.EscapeString(it.Time)))
		}
		var metaHTML strings.Builder
		if len(metaParts) > 0 || it.Badge != "" || it.IsNew {
			metaHTML.WriteString(`<div class="item-meta">`)
			if len(metaParts) > 0 {
				metaHTML.WriteString(strings.Join(metaParts, `<span class="meta-dot">·</span>`))
			}
			if it.Badge != "" {
				metaHTML.WriteString(fmt.Sprintf(`<span class="chip chip-badge">%s</span>`, html.EscapeString(it.Badge)))
			}
			if it.IsNew {
				metaHTML.WriteString(`<span class="chip chip-new">NEW</span>`)
			}
			metaHTML.WriteString(`</div>`)
		}
		fmt.Fprintf(
			&rows,
			`<li class="item"><span class="%s">%02d</span><div class="item-body"><div class="item-title">%s</div>%s</div></li>`,
			numClass,
			i+1,
			html.EscapeString(it.Title),
			metaHTML.String(),
		)
	}
	if truncated > 0 {
		fmt.Fprintf(&rows, `<li class="item-more">其余 %d 条详见下方合并转发</li>`, truncated)
	}

	subtitleHTML := ""
	if norm.Subtitle != "" {
		subtitleHTML = fmt.Sprintf(`<div class="subtitle">%s</div>`, html.EscapeString(norm.Subtitle))
	}

	footerText := norm.Footer
	if footerText == "" {
		footerText = fmt.Sprintf("完整原文链接与导语见下方合并转发 · 喊%s「看看第 N 条」可精读", personaName)
	}

	return fmt.Sprintf(`<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    width: 760px;
    background: #0d1321;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }
  #albedo-card {
    position: relative;
    width: 760px;
    padding: 26px 26px 24px;
    background:
      radial-gradient(circle at 88%% 6%%, rgba(214, 228, 255, 0.26) 0%%, rgba(147, 178, 255, 0.09) 30%%, transparent 60%%),
      radial-gradient(circle at 10%% 94%%, rgba(99, 124, 232, 0.16) 0%%, transparent 48%%),
      linear-gradient(155deg, #0c1220 0%%, #141e33 52%%, #19253d 100%%);
    font-family: "WenQuanYi Zen Hei", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif;
    overflow: hidden;
  }
  .orbit-deco {
    position: absolute;
    top: -68px;
    right: -46px;
    width: 250px;
    height: 250px;
    pointer-events: none;
    opacity: 0.22;
  }
  .sheet {
    position: relative;
    background: #fafbfd;
    border-radius: 20px;
    border: 1px solid rgba(255, 255, 255, 0.88);
    box-shadow:
      0 22px 54px rgba(3, 8, 20, 0.48),
      0 2px 6px rgba(15, 23, 42, 0.12),
      inset 0 1px 0 rgba(255, 255, 255, 0.92);
    padding: 24px 30px 20px;
  }
  .masthead {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding-bottom: 14px;
    border-bottom: 1px solid #e2e8f0;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }
  .emblem {
    width: 26px;
    height: 26px;
    flex-shrink: 0;
  }
  .brand-word {
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 2.8px;
    color: #0f172a;
    text-transform: uppercase;
  }
  .topic-pill {
    display: inline-flex;
    align-items: center;
    padding: 3px 11px;
    border-radius: 999px;
    background: linear-gradient(135deg, #eef2ff 0%%, #e8f0fe 100%%);
    border: 1px solid #d4e0fa;
    color: #274489;
    font-size: 13.5px;
    font-weight: 700;
    letter-spacing: 0.4px;
    white-space: nowrap;
  }
  .meta {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 12px;
    color: #64748b;
  }
  .count-pill {
    padding: 2px 8px;
    border-radius: 999px;
    background: #f1f5f9;
    border: 1px solid #e2e8f0;
    color: #334155;
    font-weight: 700;
    font-size: 11.5px;
  }
  .subtitle {
    margin-top: 10px;
    padding: 7px 12px;
    border-radius: 10px;
    background: #f3f6fc;
    color: #475569;
    font-size: 13px;
    line-height: 1.5;
  }
  .list {
    list-style: none;
    margin: 8px 0 0;
    padding: 0;
  }
  .item {
    display: flex;
    align-items: flex-start;
    gap: 13px;
    padding: 11px 2px;
    border-bottom: 1px solid #ebf0f6;
  }
  .item:last-child {
    border-bottom: 0;
    padding-bottom: 6px;
  }
  .item-num {
    flex-shrink: 0;
    width: 32px;
    height: 26px;
    margin-top: 1px;
    border-radius: 8px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 13px;
    font-weight: 700;
    background: #f1f5f9;
    color: #475569;
    border: 1px solid #e2e8f0;
  }
  .item-num.top {
    background: linear-gradient(135deg, #eef2ff 0%%, #e0e7ff 100%%);
    color: #3b5bdb;
    border-color: #c7d6fe;
  }
  .item-body {
    flex: 1;
    min-width: 0;
  }
  .item-title {
    color: #0f172a;
    font-size: 17px;
    font-weight: 600;
    line-height: 1.44;
    word-break: break-word;
  }
  .item-meta {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 4px;
    font-size: 12.5px;
    line-height: 1.3;
    color: #64748b;
  }
  .meta-src {
    color: #475569;
    font-weight: 500;
  }
  .meta-dot {
    color: #cbd5e1;
  }
  .meta-time {
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 11.8px;
    color: #7c8aa0;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    padding: 1px 6px;
    border-radius: 5px;
    font-size: 10.8px;
    font-weight: 700;
    letter-spacing: 0.3px;
  }
  .chip-badge {
    background: #fef3c7;
    color: #92400e;
    border: 1px solid #fde68a;
  }
  .chip-new {
    background: #e0f2fe;
    color: #0369a1;
    border: 1px solid #bae6fd;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
  }
  .item-more {
    padding: 10px 4px 2px;
    text-align: center;
    font-size: 13px;
    color: #64748b;
  }
  .colophon {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-top: 14px;
    padding-top: 12px;
    border-top: 1px solid #e2e8f0;
    font-size: 12px;
    color: #7c8aa0;
  }
  .colophon-right {
    flex-shrink: 0;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 11.5px;
    color: #637ce8;
    letter-spacing: 0.8px;
  }
</style>
</head>
<body>
<article id="albedo-card">
  <svg class="orbit-deco" viewBox="0 0 240 240" fill="none" aria-hidden="true">
    <circle cx="130" cy="110" r="88" stroke="#dbeafe" stroke-width="1"/>
    <ellipse cx="130" cy="110" rx="112" ry="34" transform="rotate(-24 130 110)" stroke="#93c5fd" stroke-width="1"/>
    <circle cx="204" cy="78" r="3" fill="#e2e8f0"/>
  </svg>
  <div class="sheet">
    <header class="masthead">
      <div class="brand">
        <svg class="emblem" viewBox="0 0 32 32" fill="none" aria-hidden="true">
          <circle cx="16" cy="16" r="11" fill="#0f172a"/>
          <path d="M16 5A11 11 0 0 1 16 27A7.2 11 0 0 0 16 5Z" fill="#dbeafe"/>
          <ellipse cx="16" cy="16" rx="14.5" ry="4.8" transform="rotate(-22 16 16)" stroke="#637ce8" stroke-width="1.3"/>
        </svg>
        <span class="brand-word">ALBEDO</span>
        <span class="topic-pill">%s</span>
      </div>
      <div class="meta">
        <span>%s</span>
        <span class="count-pill">%s</span>
      </div>
    </header>
    %s
    <ol class="list">%s</ol>
    <footer class="colophon">
      <span>%s</span>
      <span class="colophon-right">◐ %s</span>
    </footer>
  </div>
</article>
</body>
</html>`,
		html.EscapeString(norm.Title),
		html.EscapeString(stamp),
		html.EscapeString(countLabel),
		subtitleHTML,
		rows.String(),
		html.EscapeString(footerText),
		html.EscapeString(personaName),
	)
}

// RenderBriefingCardPNG renders a Briefing digest card to a crisp 2x PNG via Playwright Chromium.
func RenderBriefingCardPNG(ctx context.Context, personaName string, briefing channel.Briefing, now time.Time) ([]byte, error) {
	py := findPlaywrightPython()
	if py == "" {
		return nil, fmt.Errorf("playwright python not available")
	}
	tmpDir, err := os.MkdirTemp("", "albedo-briefing-*")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tmpDir)

	htmlPath := filepath.Join(tmpDir, "briefing.html")
	pngPath := filepath.Join(tmpDir, "briefing.png")
	if err := os.WriteFile(htmlPath, []byte(RenderBriefingCardHTML(personaName, briefing, now)), 0o644); err != nil {
		return nil, err
	}

	renderCtx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	cmd := exec.CommandContext(renderCtx, py, "-c", playwrightRenderScript, htmlPath, pngPath)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		return nil, fmt.Errorf("playwright briefing render failed: %w (%s)", err, strings.TrimSpace(stderr.String()))
	}
	return os.ReadFile(pngPath)
}

// BuildBriefingForwardNodes builds structured OneBot forward nodes paired with the
// Briefing Card: node 1 is an overview header, followed by one clean node per item
// carrying its clickable URL, source, timestamp, and short excerpt.
func BuildBriefingForwardNodes(briefing channel.Briefing, now time.Time) []string {
	norm := briefing.Normalize()
	if len(norm.Items) == 0 {
		return nil
	}
	nodes := make([]string, 0, len(norm.Items)+1)

	var head strings.Builder
	fmt.Fprintf(&head, "【%s】%s · 共 %d 条", norm.Title, now.Format("2006-01-02 15:04"), len(norm.Items))
	if norm.Subtitle != "" {
		head.WriteString("\n" + norm.Subtitle)
	}
	head.WriteString("\n下方编号与上方小卡片一一对应，点链接即可查看原文；想精读哪条直接喊我「看看第 N 条」～")
	nodes = append(nodes, head.String())

	for i, it := range norm.Items {
		var b strings.Builder
		fmt.Fprintf(&b, "%02d. %s", i+1, it.Title)
		if it.Badge != "" {
			b.WriteString(" [" + it.Badge + "]")
		}
		if it.IsNew {
			b.WriteString(" [NEW]")
		}
		var meta []string
		if it.Source != "" {
			meta = append(meta, it.Source)
		}
		if it.Time != "" {
			meta = append(meta, it.Time)
		}
		if len(meta) > 0 {
			b.WriteString("\n来源：" + strings.Join(meta, " · "))
		}
		if sum := trimBriefingExcerpt(it.Summary, it.Title, briefingSummaryMaxRune); sum != "" {
			b.WriteString("\n导语：" + sum)
		}
		if it.URL != "" {
			b.WriteString("\n链接：" + it.URL)
		}
		nodes = append(nodes, b.String())
	}
	return nodes
}

func trimBriefingExcerpt(summary, title string, maxRunes int) string {
	s := strings.TrimSpace(summary)
	if s == "" || s == strings.TrimSpace(title) {
		return ""
	}
	if r := []rune(s); len(r) > maxRunes {
		return string(r[:maxRunes]) + "…"
	}
	return s
}
