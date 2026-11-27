package napcat

import (
	"bytes"
	"context"
	"fmt"
	"html"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/alecthomas/chroma/v2"
	chromahtml "github.com/alecthomas/chroma/v2/formatters/html"
	"github.com/alecthomas/chroma/v2/lexers"
)

var (
	albedoCodeStyle = chroma.MustNewStyle("albedo-observatory", chroma.StyleEntries{
		chroma.Background:          "#e2e8f0 bg:#111827",
		chroma.Comment:             "italic #64748b",
		chroma.Keyword:             "bold #93c5fd",
		chroma.KeywordType:         "#c4b5fd",
		chroma.Operator:            "#94a3b8",
		chroma.Punctuation:         "#94a3b8",
		chroma.NameFunction:        "#7dd3fc",
		chroma.NameClass:           "bold #c4b5fd",
		chroma.NameBuiltin:         "#a5b4fc",
		chroma.NameDecorator:       "#f0abfc",
		chroma.NameTag:             "bold #93c5fd",
		chroma.NameAttribute:       "#cbd5e1",
		chroma.LiteralString:       "#86efac",
		chroma.LiteralStringEscape: "#fde68a",
		chroma.LiteralNumber:       "#fda4af",
		chroma.GenericInserted:     "#86efac",
		chroma.GenericDeleted:      "#fca5a5",
		chroma.GenericHeading:      "bold #e2e8f0",
		chroma.Error:               "#fca5a5",
	})
	codeLangAliases = map[string]string{
		"yml": "yaml", "jsonc": "json", "patch": "diff", "kt": "kotlin",
		"sh": "bash", "shell": "bash", "zsh": "bash", "py": "python", "ts": "typescript", "js": "javascript",
	}
)

func highlightCodeHTML(code, lang string) string {
	key := strings.ToLower(strings.TrimSpace(lang))
	if alias, ok := codeLangAliases[key]; ok {
		key = alias
	}
	var lexer chroma.Lexer
	if key != "" {
		lexer = lexers.Get(key)
	}
	if lexer == nil {
		lexer = lexers.Analyse(code)
	}
	if lexer == nil {
		return html.EscapeString(code)
	}
	lexer = chroma.Coalesce(lexer)
	it, err := lexer.Tokenise(nil, code)
	if err != nil {
		return html.EscapeString(code)
	}
	formatter := chromahtml.New(
		chromahtml.PreventSurroundingPre(true),
		chromahtml.WithClasses(false),
	)
	var buf bytes.Buffer
	if err := formatter.Format(&buf, albedoCodeStyle, it); err != nil {
		return html.EscapeString(code)
	}
	return buf.String()
}

const (
	cardMaxContentRunes = 12000
	cardLongTextRunes   = 220
	forwardNodeMaxRunes = 800
)

var (
	mdFenceRe       = regexp.MustCompile("^\\s{0,3}([`~]{3,})([^\\r\\n]*)$")
	mdHeadingRe     = regexp.MustCompile(`^(#{1,6})\s+(.+)$`)
	mdQuoteRe       = regexp.MustCompile(`^>\s*(.*)$`)
	mdOrderedRe     = regexp.MustCompile(`^\d+[.)]\s+(.+)$`)
	mdBulletRe      = regexp.MustCompile(`^[-*+]\s+(.+)$`)
	mdHRRe          = regexp.MustCompile(`^(?:-{3,}|\*{3,}|_{3,}|—{2,}|－{3,})$`)
	mdTableSepCell  = regexp.MustCompile(`^:?-{3,}:?$`)
	inlineCodeRe    = regexp.MustCompile("`([^`]+)`")
	inlineBoldRe    = regexp.MustCompile(`\*\*(.+?)\*\*|__(.+?)__`)
	inlineStrikeRe  = regexp.MustCompile(`~~(.+?)~~`)
	inlineItalicRe  = regexp.MustCompile(`\*([^*\n]+)\*`)
	inlineLinkRe    = regexp.MustCompile(`\[([^\]]+)\]\((https?://[^)\s]+)\)`)
)

// HasRichStructure detects block-level Markdown formatting that plain chat bubbles cannot preserve.
func HasRichStructure(text string) bool {
	src := normalizeFences(text)
	if strings.TrimSpace(src) == "" {
		return false
	}
	if strings.Contains(src, "\t") {
		return true
	}
	tableRows := 0
	listItems := 0
	for _, raw := range strings.Split(src, "\n") {
		line := strings.TrimSpace(raw)
		if line == "" {
			listItems = 0
			continue
		}
		if mdFenceRe.MatchString(line) || mdHRRe.MatchString(line) || mdHeadingRe.MatchString(line) || (strings.HasPrefix(line, ">") && len(strings.TrimSpace(line[1:])) > 0) {
			return true
		}
		if strings.Count(line, "|") >= 2 {
			tableRows++
			if tableRows >= 2 {
				return true
			}
			continue
		}
		if mdOrderedRe.MatchString(line) || mdBulletRe.MatchString(line) {
			listItems++
			if listItems >= 2 {
				return true
			}
			continue
		}
		listItems = 0
	}
	return false
}

// ShouldRenderAsCard decides whether a reply should be sent as an Albedo Note Card + Forward Message.
func ShouldRenderAsCard(text string) bool {
	trimmed := strings.TrimSpace(text)
	if trimmed == "" {
		return false
	}
	if HasRichStructure(trimmed) {
		return true
	}
	if len([]rune(trimmed)) > cardLongTextRunes {
		return true
	}
	nonEmptyLines := 0
	for _, line := range strings.Split(trimmed, "\n") {
		if strings.TrimSpace(line) != "" {
			nonEmptyLines++
		}
	}
	return nonEmptyLines >= 5
}

// SplitForwardNodes chunks raw text by lines into <= maxRunes segments for OneBot forward nodes.
func SplitForwardNodes(text string, maxRunes int) []string {
	if maxRunes <= 0 {
		maxRunes = forwardNodeMaxRunes
	}
	var chunks []string
	var cur strings.Builder
	curLen := 0

	flush := func() {
		if cur.Len() > 0 {
			chunks = append(chunks, cur.String())
			cur.Reset()
			curLen = 0
		}
	}

	for _, line := range strings.Split(strings.TrimSpace(text), "\n") {
		r := []rune(line)
		for len(r) > maxRunes {
			flush()
			chunks = append(chunks, string(r[:maxRunes]))
			r = r[maxRunes:]
		}
		lineStr := string(r)
		lineLen := len(r)
		if curLen == 0 {
			cur.WriteString(lineStr)
			curLen = lineLen
		} else if curLen+1+lineLen <= maxRunes {
			cur.WriteByte('\n')
			cur.WriteString(lineStr)
			curLen += 1 + lineLen
		} else {
			flush()
			cur.WriteString(lineStr)
			curLen = lineLen
		}
	}
	flush()
	if len(chunks) == 0 {
		return []string{""}
	}
	return chunks
}

// RenderAlbedoCardHTML builds a bespoke "Albedo · Lunar Observatory Folio" HTML card.
// Design ethos: Albedo (α) = light reflected cleanly from the real world —
// deep celestial slate outer mat with subtle lunar halo + luminous alabaster sheet,
// dark observatory code blocks, and razor-sharp editorial typography.
func RenderAlbedoCardHTML(personaName, content string, now time.Time) string {
	if strings.TrimSpace(personaName) == "" {
		personaName = "月白"
	}
	r := []rune(strings.TrimSpace(content))
	if len(r) > cardMaxContentRunes {
		content = string(r[:cardMaxContentRunes]) + "\n\n*(内容较长，完整原文见下方合并转发)*"
	}
	bodyHTML := renderMarkdownBody(normalizeFences(content))
	stamp := now.Format("2006.01.02 · 15:04")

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
    padding: 30px 28px 28px;
    background:
      radial-gradient(circle at 88%% 6%%, rgba(214, 228, 255, 0.24) 0%%, rgba(147, 178, 255, 0.08) 28%%, transparent 58%%),
      radial-gradient(circle at 12%% 94%%, rgba(99, 124, 232, 0.14) 0%%, transparent 48%%),
      linear-gradient(155deg, #0c1220 0%%, #141e33 52%%, #19253d 100%%);
    font-family: "WenQuanYi Zen Hei", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif;
    overflow: hidden;
  }
  .orbit-deco {
    position: absolute;
    top: -64px;
    right: -46px;
    width: 260px;
    height: 260px;
    pointer-events: none;
    opacity: 0.22;
  }
  .sheet {
    position: relative;
    background: #fafbfd;
    border-radius: 20px;
    border: 1px solid rgba(255, 255, 255, 0.85);
    box-shadow:
      0 22px 54px rgba(3, 8, 20, 0.48),
      0 2px 6px rgba(15, 23, 42, 0.12),
      inset 0 1px 0 rgba(255, 255, 255, 0.9);
    padding: 28px 34px 24px;
  }
  .masthead {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 16px;
    margin-bottom: 22px;
    border-bottom: 1px solid #e2e8f0;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 11px;
  }
  .emblem {
    width: 28px;
    height: 28px;
    flex-shrink: 0;
  }
  .brand-word {
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 14px;
    font-weight: 700;
    letter-spacing: 3.2px;
    color: #0f172a;
    text-transform: uppercase;
  }
  .persona-pill {
    display: inline-flex;
    align-items: center;
    padding: 2px 10px;
    border-radius: 999px;
    background: #eef3fb;
    border: 1px solid #d9e3f5;
    color: #36508a;
    font-size: 13px;
    font-weight: 600;
    letter-spacing: 0.5px;
  }
  .meta {
    display: flex;
    align-items: center;
    gap: 10px;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 12.5px;
    color: #64748b;
    letter-spacing: 0.4px;
  }
  .meta-alpha {
    color: #4f6df5;
    font-weight: 600;
  }
  .content {
    color: #1e293b;
    font-size: 17.5px;
    line-height: 1.78;
    word-break: break-word;
  }
  .content > *:first-child { margin-top: 0; }
  .content > *:last-child { margin-bottom: 0; }
  p { margin: 0 0 14px; }
  h2 {
    margin: 22px 0 12px;
    padding-left: 12px;
    border-left: 3.5px solid #4f6df5;
    font-size: 21px;
    line-height: 1.4;
    color: #0f172a;
    font-weight: 700;
  }
  h3 {
    margin: 18px 0 10px;
    font-size: 19px;
    line-height: 1.45;
    color: #1e293b;
    font-weight: 700;
  }
  h4 {
    margin: 15px 0 8px;
    font-size: 17.5px;
    line-height: 1.45;
    color: #334155;
    font-weight: 700;
  }
  strong {
    color: #0f172a;
    font-weight: 700;
    background: linear-gradient(transparent 66%%, rgba(99, 132, 248, 0.22) 66%%);
    padding: 0 2px;
  }
  em {
    color: #475569;
    font-style: italic;
  }
  del {
    color: #94a3b8;
  }
  a {
    color: #3b5bdb;
    text-decoration: none;
    border-bottom: 1px solid rgba(59, 91, 219, 0.35);
  }
  code {
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 15px;
    background: #eef3fa;
    border: 1px solid #dce5f2;
    color: #264585;
    padding: 1px 6px;
    border-radius: 6px;
  }
  blockquote {
    margin: 14px 0 16px;
    padding: 12px 16px;
    background: #f2f5fb;
    border-left: 3.5px solid #637ce8;
    border-radius: 0 12px 12px 0;
    color: #334155;
  }
  ul, ol {
    margin: 8px 0 16px;
    padding-left: 24px;
  }
  li {
    margin: 6px 0;
  }
  ul li::marker {
    color: #5b76e8;
  }
  ol li::marker {
    color: #5b76e8;
    font-weight: 600;
  }
  hr {
    border: 0;
    height: 1px;
    margin: 20px 0;
    background: linear-gradient(90deg, transparent 0%%, #cbd5e1 25%%, #94a3b8 50%%, #cbd5e1 75%%, transparent 100%%);
  }
  figure.code-block {
    margin: 14px 0 18px;
    border-radius: 14px;
    overflow: hidden;
    background: #111827;
    border: 1px solid #1e293b;
    box-shadow: 0 8px 20px rgba(15, 23, 42, 0.14);
  }
  .code-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 8px 14px;
    background: #182234;
    border-bottom: 1px solid #243247;
  }
  .code-phase {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .code-phase i {
    display: inline-block;
    width: 7px;
    height: 7px;
    border-radius: 50%%;
    background: #475569;
  }
  .code-phase i:first-child { background: #93c5fd; }
  .code-phase i:nth-child(2) { background: #64748b; }
  .code-lang {
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 12px;
    color: #94a3b8;
    letter-spacing: 0.6px;
    text-transform: lowercase;
  }
  pre {
    margin: 0;
    padding: 14px 16px;
    color: #e2e8f0;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 14.5px;
    line-height: 1.62;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  pre code {
    background: transparent;
    border: 0;
    color: inherit;
    padding: 0;
    font-size: inherit;
  }
  table {
    width: 100%%;
    margin: 14px 0 18px;
    border-collapse: separate;
    border-spacing: 0;
    border: 1px solid #dce3ee;
    border-radius: 12px;
    overflow: hidden;
    table-layout: fixed;
    font-size: 15.5px;
    line-height: 1.55;
  }
  th, td {
    padding: 9px 12px;
    text-align: left;
    vertical-align: top;
    overflow-wrap: anywhere;
    border-bottom: 1px solid #e7edf5;
  }
  th + th, td + td { border-left: 1px solid #e7edf5; }
  tbody tr:last-child td { border-bottom: 0; }
  th {
    background: #eef3fb;
    color: #0f172a;
    font-weight: 700;
  }
  tbody tr:nth-child(even) td { background: #f8fafd; }
  .colophon {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-top: 22px;
    padding-top: 13px;
    border-top: 1px solid #e2e8f0;
    font-family: "WenQuanYi Zen Hei Mono", ui-monospace, "Cascadia Mono", Consolas, monospace;
    font-size: 12px;
    color: #94a3b8;
    letter-spacing: 0.6px;
  }
  .colophon-mark {
    color: #637ce8;
    font-size: 13px;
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
        <span class="persona-pill">%s</span>
      </div>
      <div class="meta">
        <span class="meta-alpha">α</span>
        <span>%s</span>
      </div>
    </header>
    <div class="content">%s</div>
    <footer class="colophon">
      <span>albedo · reflected from live space</span>
      <span class="colophon-mark">◐</span>
    </footer>
  </div>
</article>
</body>
</html>`, html.EscapeString(personaName), html.EscapeString(stamp), bodyHTML)
}

const playwrightRenderScript = `
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

html_path, out_path = sys.argv[1], sys.argv[2]
with sync_playwright() as p:
    browser = p.chromium.launch(args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])
    try:
        page = browser.new_page(viewport={"width": 760, "height": 600}, device_scale_factor=2)
        page.goto(Path(html_path).resolve().as_uri(), wait_until="load")
        card = page.locator("#albedo-card")
        box = card.bounding_box()
        if box and box["height"] > 7000:
            page.set_viewport_size({"width": 760, "height": 7000})
            page.screenshot(path=out_path, clip={"x": 0, "y": 0, "width": 760, "height": 7000})
        else:
            card.screenshot(path=out_path)
    finally:
        browser.close()
`

// RenderCardPNG renders an Albedo HTML card to a crisp 2x PNG using Playwright Chromium.
func RenderCardPNG(ctx context.Context, personaName, content string, now time.Time) ([]byte, error) {
	py := findPlaywrightPython()
	if py == "" {
		return nil, fmt.Errorf("playwright python not available")
	}
	tmpDir, err := os.MkdirTemp("", "albedo-card-*")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tmpDir)

	htmlPath := filepath.Join(tmpDir, "card.html")
	pngPath := filepath.Join(tmpDir, "card.png")
	if err := os.WriteFile(htmlPath, []byte(RenderAlbedoCardHTML(personaName, content, now)), 0o644); err != nil {
		return nil, err
	}

	renderCtx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	cmd := exec.CommandContext(renderCtx, py, "-c", playwrightRenderScript, htmlPath, pngPath)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		return nil, fmt.Errorf("playwright render failed: %w (%s)", err, strings.TrimSpace(stderr.String()))
	}
	return os.ReadFile(pngPath)
}

func findPlaywrightPython() string {
	for _, cand := range []string{"/app/.venv/bin/python3", "python3", "python"} {
		if filepath.IsAbs(cand) {
			if _, err := os.Stat(cand); err == nil {
				return cand
			}
			continue
		}
		if p, err := exec.LookPath(cand); err == nil {
			return p
		}
	}
	return ""
}

func normalizeFences(text string) string {
	text = strings.ReplaceAll(text, "｀", "`")
	text = strings.ReplaceAll(text, "～", "~")
	return text
}

func renderMarkdownBody(content string) string {
	var blocks []string
	var para []string
	var listItems []string
	listTag := ""
	var tableLines []string
	var codeLines []string
	codeLang := ""
	inCode := false
	quoteOpen := false

	flushPara := func() {
		if len(para) == 0 {
			return
		}
		rendered := make([]string, len(para))
		for i, l := range para {
			rendered[i] = renderInline(l)
		}
		blocks = append(blocks, "<p>"+strings.Join(rendered, "<br>")+"</p>")
		para = nil
	}
	flushList := func() {
		if len(listItems) == 0 {
			return
		}
		blocks = append(blocks, "<"+listTag+">"+strings.Join(listItems, "")+"</"+listTag+">")
		listItems = nil
		listTag = ""
	}
	flushCode := func() {
		if len(codeLines) == 0 {
			codeLang = ""
			return
		}
		langBadge := ""
		if codeLang != "" {
			langBadge = fmt.Sprintf(`<span class="code-lang">%s</span>`, html.EscapeString(codeLang))
		}
		blocks = append(blocks, fmt.Sprintf(
			`<figure class="code-block"><div class="code-head"><span class="code-phase"><i></i><i></i><i></i></span>%s</div><pre><code>%s</code></pre></figure>`,
			langBadge, highlightCodeHTML(strings.Join(codeLines, "\n"), codeLang),
		))
		codeLines = nil
		codeLang = ""
	}
	flushTable := func() {
		if len(tableLines) == 0 {
			return
		}
		if len(tableLines) < 2 || !isTableSep(tableLines[1]) {
			for _, l := range tableLines {
				blocks = append(blocks, "<p>"+renderInline(l)+"</p>")
			}
			tableLines = nil
			return
		}
		headers := splitTableRow(tableLines[0])
		aligns := tableAlignments(tableLines[1])
		cols := len(headers)
		var rows [][]string
		for _, rline := range tableLines[2:] {
			cells := splitTableRow(rline)
			if len(cells) > cols {
				cols = len(cells)
			}
			rows = append(rows, cells)
		}
		var b strings.Builder
		b.WriteString("<table><thead><tr>")
		for i := 0; i < cols; i++ {
			val := ""
			if i < len(headers) {
				val = headers[i]
			}
			b.WriteString(tableCell("th", val, alignAt(aligns, i)))
		}
		b.WriteString("</tr></thead><tbody>")
		for _, row := range rows {
			b.WriteString("<tr>")
			for i := 0; i < cols; i++ {
				val := ""
				if i < len(row) {
					val = row[i]
				}
				b.WriteString(tableCell("td", val, alignAt(aligns, i)))
			}
			b.WriteString("</tr>")
		}
		b.WriteString("</tbody></table>")
		blocks = append(blocks, b.String())
		tableLines = nil
	}

	for _, raw := range strings.Split(strings.TrimSpace(content), "\n") {
		line := strings.TrimRight(raw, " \t\r")
		wasQuote := quoteOpen
		quoteOpen = false

		if m := mdFenceRe.FindStringSubmatch(line); m != nil {
			flushTable()
			flushPara()
			flushList()
			if inCode {
				flushCode()
			} else {
				fields := strings.Fields(strings.TrimSpace(m[2]))
				if len(fields) > 0 {
					codeLang = fields[0]
				}
			}
			inCode = !inCode
			continue
		}
		if inCode {
			codeLines = append(codeLines, line)
			continue
		}
		clean := strings.TrimSpace(line)
		if clean == "" {
			flushTable()
			flushPara()
			flushList()
			continue
		}
		if mdHRRe.MatchString(clean) {
			flushTable()
			flushPara()
			flushList()
			blocks = append(blocks, "<hr>")
			continue
		}
		if m := mdHeadingRe.FindStringSubmatch(clean); m != nil {
			flushTable()
			flushPara()
			flushList()
			lvl := len(m[1]) + 1
			if lvl > 4 {
				lvl = 4
			}
			blocks = append(blocks, fmt.Sprintf("<h%d>%s</h%d>", lvl, renderInline(m[2]), lvl))
			continue
		}
		if m := mdQuoteRe.FindStringSubmatch(clean); m != nil {
			flushTable()
			flushPara()
			flushList()
			q := renderInline(m[1])
			if wasQuote && len(blocks) > 0 && strings.HasSuffix(blocks[len(blocks)-1], "</blockquote>") {
				blocks[len(blocks)-1] = strings.TrimSuffix(blocks[len(blocks)-1], "</blockquote>") + "<br>" + q + "</blockquote>"
			} else {
				blocks = append(blocks, "<blockquote>"+q+"</blockquote>")
			}
			quoteOpen = true
			continue
		}
		if m := mdOrderedRe.FindStringSubmatch(clean); m != nil {
			flushTable()
			flushPara()
			if listTag != "" && listTag != "ol" {
				flushList()
			}
			listTag = "ol"
			listItems = append(listItems, "<li>"+renderInline(m[1])+"</li>")
			continue
		}
		if m := mdBulletRe.FindStringSubmatch(clean); m != nil {
			flushTable()
			flushPara()
			if listTag != "" && listTag != "ul" {
				flushList()
			}
			listTag = "ul"
			listItems = append(listItems, "<li>"+renderInline(m[1])+"</li>")
			continue
		}
		flushList()
		if strings.Count(clean, "|") >= 2 {
			flushPara()
			tableLines = append(tableLines, clean)
		} else {
			flushTable()
			para = append(para, line)
		}
	}
	if inCode {
		flushCode()
	}
	flushTable()
	flushPara()
	flushList()
	return strings.Join(blocks, "")
}

func splitTableRow(line string) []string {
	s := strings.TrimSpace(line)
	s = strings.TrimPrefix(s, "|")
	s = strings.TrimSuffix(s, "|")
	raw := strings.Split(s, "|")
	out := make([]string, len(raw))
	for i, c := range raw {
		out[i] = strings.TrimSpace(c)
	}
	return out
}

func isTableSep(line string) bool {
	cells := splitTableRow(line)
	if len(cells) == 0 {
		return false
	}
	for _, c := range cells {
		if !mdTableSepCell.MatchString(c) {
			return false
		}
	}
	return true
}

func tableAlignments(line string) []string {
	cells := splitTableRow(line)
	out := make([]string, len(cells))
	for i, c := range cells {
		left := strings.HasPrefix(c, ":")
		right := strings.HasSuffix(c, ":")
		if left && right {
			out[i] = "center"
		} else if right {
			out[i] = "right"
		} else if left {
			out[i] = "left"
		}
	}
	return out
}

func alignAt(aligns []string, idx int) string {
	if idx >= 0 && idx < len(aligns) {
		return aligns[idx]
	}
	return ""
}

func tableCell(tag, val, align string) string {
	if align != "" {
		return fmt.Sprintf(`<%s style="text-align:%s">%s</%s>`, tag, align, renderInline(val), tag)
	}
	return fmt.Sprintf("<%s>%s</%s>", tag, renderInline(val), tag)
}

func renderInline(s string) string {
	// Protect inline code spans first so markdown markers inside code stay literal.
	var placeholders []string
	escaped := html.EscapeString(s)
	escaped = inlineCodeRe.ReplaceAllStringFunc(escaped, func(m string) string {
		inner := m[1 : len(m)-1]
		idx := len(placeholders)
		placeholders = append(placeholders, "<code>"+inner+"</code>")
		return fmt.Sprintf("\x00CODE%d\x00", idx)
	})
	escaped = inlineLinkRe.ReplaceAllString(escaped, `<a href="$2">$1</a>`)
	escaped = inlineBoldRe.ReplaceAllStringFunc(escaped, func(m string) string {
		sub := inlineBoldRe.FindStringSubmatch(m)
		body := sub[1]
		if body == "" {
			body = sub[2]
		}
		return "<strong>" + body + "</strong>"
	})
	escaped = inlineStrikeRe.ReplaceAllString(escaped, "<del>$1</del>")
	escaped = inlineItalicRe.ReplaceAllString(escaped, "<em>$1</em>")
	for i, code := range placeholders {
		escaped = strings.ReplaceAll(escaped, fmt.Sprintf("\x00CODE%d\x00", i), code)
	}
	return escaped
}
