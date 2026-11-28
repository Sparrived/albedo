package tools

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/json"
	"encoding/xml"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
)

// ---------------------------------------------------------------------------
// read_document (PDF via pypdf + pure-Go DOCX / XLSX / PPTX / HTML / Text)
// ---------------------------------------------------------------------------

type readDocumentTool struct{}

func (t *readDocumentTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "read_document",
			Description: "直接解析并阅读本地文档（支持 PDF、Word .docx、Excel .xlsx、PPT .pptx、HTML、Markdown、CSV、JSON 与纯文本），支持按页码或字符区间分页查看。",
			Parameters: schema(map[string]any{
				"path":       map[string]any{"type": "string", "description": "文档路径（支持 ~/ 开头，如 ~/group_files/report.pdf 或聊天收到的文件路径）"},
				"start_page": map[string]any{"type": "integer", "description": "可选：PDF/PPT 起始页码（从 1 开始）"},
				"end_page":   map[string]any{"type": "integer", "description": "可选：PDF/PPT 结束页码（含）"},
				"max_chars":  map[string]any{"type": "integer", "description": "最大返回字符数（默认 12000，最大 24000）"},
			}, "path"),
		},
	}
}

func (t *readDocumentTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path      string `json:"path"`
		StartPage int    `json:"start_page"`
		EndPage   int    `json:"end_page"`
		MaxChars  int    `json:"max_chars"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Path) == "" {
		return core.ToolResult{Output: "path 不能为空", IsError: true}
	}
	full, err := resolveReadableMediaPath(tc.Being, args.Path)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	limit := args.MaxChars
	if limit <= 0 || limit > 24000 {
		limit = 12000
	}

	ext := strings.ToLower(filepath.Ext(full))
	var text string
	switch ext {
	case ".pdf":
		text, err = extractPDFText(ctx, full, args.StartPage, args.EndPage)
	case ".docx":
		text, err = extractDOCXText(full)
	case ".xlsx":
		text, err = extractXLSXText(full)
	case ".pptx":
		text, err = extractPPTXText(full, args.StartPage, args.EndPage)
	case ".html", ".htm":
		b, rerr := os.ReadFile(full)
		if rerr != nil {
			err = rerr
		} else {
			s := scriptStyleRe.ReplaceAllString(string(b), " ")
			s = htmlTagRe.ReplaceAllString(s, "\n")
			s = multiSpaceRe.ReplaceAllString(s, " ")
			s = multiNewline.ReplaceAllString(s, "\n\n")
			text = strings.TrimSpace(s)
		}
	default:
		b, rerr := os.ReadFile(full)
		if rerr != nil {
			err = rerr
		} else {
			text = string(b)
		}
	}
	if err != nil {
		return core.ToolResult{Output: "文档解析失败: " + err.Error(), IsError: true}
	}
	text = strings.TrimSpace(text)
	if text == "" {
		return core.ToolResult{Output: "(文档中未提取到可读文字，若是纯扫描版图片 PDF 可转为图片后用 read_image 查看)"}
	}
	if runes := []rune(text); len(runes) > limit {
		text = string(runes[:limit]) + fmt.Sprintf("\n...(文档共 %d 字，已截断；可用 start_page/end_page 分页查看)", len(runes))
	}
	return core.ToolResult{Output: text}
}

func extractPDFText(ctx context.Context, path string, startPage, endPage int) (string, error) {
	py := "/app/.venv/bin/python3"
	if _, err := os.Stat(py); err != nil {
		py = "python3"
	}
	script := `import sys
from pypdf import PdfReader
p = sys.argv[1]
sp = int(sys.argv[2])
ep = int(sys.argv[3])
r = PdfReader(p)
total = len(r.pages)
start = max(1, sp) if sp > 0 else 1
end = min(total, ep) if ep > 0 else min(total, start + 19)
out = [f"PDF 共 {total} 页（当前第 {start}~{end} 页）："]
for i in range(start - 1, end):
    t = (r.pages[i].extract_text() or "").strip()
    out.append(f"\n--- 第 {i+1} 页 ---\n{t}")
print("\n".join(out))
`
	runCtx, cancel := context.WithTimeout(ctx, 25*time.Second)
	defer cancel()
	cmd := exec.CommandContext(runCtx, py, "-c", script, path, strconv.Itoa(startPage), strconv.Itoa(endPage))
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		return "", fmt.Errorf("%v (%s)", err, strings.TrimSpace(stderr.String()))
	}
	return stdout.String(), nil
}

// extractDOCXText reads word/document.xml from a .docx zip archive using only Go stdlib.
func extractDOCXText(path string) (string, error) {
	zr, err := zip.OpenReader(path)
	if err != nil {
		return "", err
	}
	defer zr.Close()
	for _, f := range zr.File {
		if f.Name == "word/document.xml" {
			rc, err := f.Open()
			if err != nil {
				return "", err
			}
			defer rc.Close()
			return parseWordXML(rc)
		}
	}
	return "", fmt.Errorf("未找到 word/document.xml")
}

func parseWordXML(r io.Reader) (string, error) {
	dec := xml.NewDecoder(r)
	var lines []string
	var cur strings.Builder
	for {
		tok, err := dec.Token()
		if err == io.EOF {
			break
		}
		if err != nil {
			return "", err
		}
		switch t := tok.(type) {
		case xml.StartElement:
			if t.Name.Local == "t" {
				var s string
				if err := dec.DecodeElement(&s, &t); err == nil {
					cur.WriteString(s)
				}
			} else if t.Name.Local == "tab" {
				cur.WriteString("\t")
			} else if t.Name.Local == "br" {
				cur.WriteString("\n")
			}
		case xml.EndElement:
			if t.Name.Local == "p" {
				if line := strings.TrimSpace(cur.String()); line != "" {
					lines = append(lines, line)
				}
				cur.Reset()
			}
		}
	}
	if line := strings.TrimSpace(cur.String()); line != "" {
		lines = append(lines, line)
	}
	return strings.Join(lines, "\n"), nil
}

// extractXLSXText reads shared strings and worksheets from a .xlsx archive using only Go stdlib.
func extractXLSXText(path string) (string, error) {
	zr, err := zip.OpenReader(path)
	if err != nil {
		return "", err
	}
	defer zr.Close()

	var shared []string
	var sheetFiles []*zip.File
	for _, f := range zr.File {
		if f.Name == "xl/sharedStrings.xml" {
			if rc, err := f.Open(); err == nil {
				shared = parseSharedStrings(rc)
				_ = rc.Close()
			}
		} else if strings.HasPrefix(f.Name, "xl/worksheets/sheet") && strings.HasSuffix(f.Name, ".xml") {
			sheetFiles = append(sheetFiles, f)
		}
	}
	sort.Slice(sheetFiles, func(i, j int) bool { return sheetFiles[i].Name < sheetFiles[j].Name })
	if len(sheetFiles) == 0 {
		return "", fmt.Errorf("未找到 Excel 工作表")
	}

	var out strings.Builder
	for idx, sf := range sheetFiles {
		rc, err := sf.Open()
		if err != nil {
			continue
		}
		rows := parseWorksheetXML(rc, shared)
		_ = rc.Close()
		if len(rows) == 0 {
			continue
		}
		out.WriteString(fmt.Sprintf("=== Sheet %d (%s) ===\n", idx+1, filepath.Base(sf.Name)))
		for _, row := range rows {
			out.WriteString(strings.Join(row, "\t") + "\n")
		}
		out.WriteString("\n")
	}
	return out.String(), nil
}

func parseSharedStrings(r io.Reader) []string {
	var doc struct {
		SI []struct {
			T string `xml:"t"`
			R []struct {
				T string `xml:"t"`
			} `xml:"r"`
		} `xml:"si"`
	}
	_ = xml.NewDecoder(r).Decode(&doc)
	out := make([]string, 0, len(doc.SI))
	for _, item := range doc.SI {
		if item.T != "" {
			out = append(out, item.T)
			continue
		}
		var b strings.Builder
		for _, run := range item.R {
			b.WriteString(run.T)
		}
		out = append(out, b.String())
	}
	return out
}

func parseWorksheetXML(r io.Reader, shared []string) [][]string {
	var doc struct {
		Rows []struct {
			Cells []struct {
				Type   string `xml:"t,attr"`
				Value  string `xml:"v"`
				Inline struct {
					T string `xml:"t"`
				} `xml:"is"`
			} `xml:"c"`
		} `xml:"sheetData>row"`
	}
	if err := xml.NewDecoder(r).Decode(&doc); err != nil {
		return nil
	}
	var rows [][]string
	for _, r := range doc.Rows {
		var vals []string
		hasNonEmpty := false
		for _, c := range r.Cells {
			v := c.Value
			switch c.Type {
			case "s":
				if idx, err := strconv.Atoi(strings.TrimSpace(v)); err == nil && idx >= 0 && idx < len(shared) {
					v = shared[idx]
				}
			case "inlineStr":
				v = c.Inline.T
			}
			v = strings.TrimSpace(strings.ReplaceAll(v, "\n", " "))
			if v != "" {
				hasNonEmpty = true
			}
			vals = append(vals, v)
		}
		if hasNonEmpty {
			rows = append(rows, vals)
		}
	}
	return rows
}

// extractPPTXText extracts slide text from ppt/slides/slide*.xml using only Go stdlib.
func extractPPTXText(path string, startPage, endPage int) (string, error) {
	zr, err := zip.OpenReader(path)
	if err != nil {
		return "", err
	}
	defer zr.Close()

	type slideFile struct {
		num int
		f   *zip.File
	}
	var slides []slideFile
	for _, f := range zr.File {
		if strings.HasPrefix(f.Name, "ppt/slides/slide") && strings.HasSuffix(f.Name, ".xml") {
			numStr := strings.TrimSuffix(strings.TrimPrefix(f.Name, "ppt/slides/slide"), ".xml")
			if n, err := strconv.Atoi(numStr); err == nil {
				slides = append(slides, slideFile{num: n, f: f})
			}
		}
	}
	sort.Slice(slides, func(i, j int) bool { return slides[i].num < slides[j].num })
	if len(slides) == 0 {
		return "", fmt.Errorf("未找到 PPT 幻灯片")
	}
	start := 1
	if startPage > 1 {
		start = startPage
	}
	end := len(slides)
	if endPage > 0 && endPage < end {
		end = endPage
	}
	var out strings.Builder
	out.WriteString(fmt.Sprintf("PPT 共 %d 页（当前第 %d~%d 页）：\n", len(slides), start, end))
	for _, s := range slides {
		if s.num < start || s.num > end {
			continue
		}
		rc, err := s.f.Open()
		if err != nil {
			continue
		}
		txt := extractDrawingTextXML(rc)
		_ = rc.Close()
		out.WriteString(fmt.Sprintf("\n--- 第 %d 页 ---\n%s\n", s.num, txt))
	}
	return out.String(), nil
}

func extractDrawingTextXML(r io.Reader) string {
	dec := xml.NewDecoder(r)
	var lines []string
	var cur strings.Builder
	for {
		tok, err := dec.Token()
		if err != nil {
			break
		}
		switch t := tok.(type) {
		case xml.StartElement:
			if t.Name.Local == "t" {
				var s string
				if err := dec.DecodeElement(&s, &t); err == nil {
					cur.WriteString(s)
				}
			}
		case xml.EndElement:
			if t.Name.Local == "p" {
				if line := strings.TrimSpace(cur.String()); line != "" {
					lines = append(lines, line)
				}
				cur.Reset()
			}
		}
	}
	if line := strings.TrimSpace(cur.String()); line != "" {
		lines = append(lines, line)
	}
	return strings.Join(lines, "\n")
}
