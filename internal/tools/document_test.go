package tools

import (
	"archive/zip"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type captureImageProvider struct {
	lastReq llm.ImageRequest
}

func (p *captureImageProvider) Chat(_ context.Context, _ llm.ChatRequest) (*llm.ChatResult, error) {
	return &llm.ChatResult{Content: "ok"}, nil
}

func (p *captureImageProvider) GenerateImage(_ context.Context, req llm.ImageRequest) (*llm.ImageResult, error) {
	p.lastReq = req
	return &llm.ImageResult{Bytes: []byte{0x89, 'P', 'N', 'G'}, MimeType: "image/png"}, nil
}

func writeZipFile(t *testing.T, dst string, entries map[string]string) {
	t.Helper()
	f, err := os.Create(dst)
	if err != nil {
		t.Fatal(err)
	}
	zw := zip.NewWriter(f)
	for name, body := range entries {
		w, err := zw.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	_ = f.Close()
}

func TestReadDocumentDOCXXLSXPPTX(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()
	being := core.NewBeing(cfg, nil, ws, store, nil)
	RegisterBuiltin(being)
	tc := &core.TurnContext{Being: being}

	// DOCX
	docxPath := filepath.Join(cfg.HomeDir, "demo.docx")
	writeZipFile(t, docxPath, map[string]string{
		"word/document.xml": `<w:document><w:body><w:p><w:r><w:t>月白文档测试</w:t></w:r></w:p><w:p><w:r><w:t>第二段内容</w:t></w:r></w:p></w:body></w:document>`,
	})
	res := being.Tools.Execute(context.Background(), tc, "read_document", `{"path":"~/demo.docx"}`)
	if res.IsError || !strings.Contains(res.Output, "月白文档测试") || !strings.Contains(res.Output, "第二段内容") {
		t.Fatalf("unexpected docx result: %+v", res)
	}

	// XLSX
	xlsxPath := filepath.Join(cfg.HomeDir, "demo.xlsx")
	writeZipFile(t, xlsxPath, map[string]string{
		"xl/sharedStrings.xml": `<sst><si><t>项目</t></si><si><t>分数</t></si></sst>`,
		"xl/worksheets/sheet1.xml": `<worksheet><sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row><row><c t="inlineStr"><is><t>ENFP</t></is></c><c><v>94</v></c></row></sheetData></worksheet>`,
	})
	res2 := being.Tools.Execute(context.Background(), tc, "read_document", `{"path":"~/demo.xlsx"}`)
	if res2.IsError || !strings.Contains(res2.Output, "项目\t分数") || !strings.Contains(res2.Output, "ENFP\t94") {
		t.Fatalf("unexpected xlsx result: %+v", res2)
	}

	// PPTX
	pptxPath := filepath.Join(cfg.HomeDir, "demo.pptx")
	writeZipFile(t, pptxPath, map[string]string{
		"ppt/slides/slide1.xml": `<p:sld><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>第一页标题</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>`,
	})
	res3 := being.Tools.Execute(context.Background(), tc, "read_document", `{"path":"~/demo.pptx"}`)
	if res3.IsError || !strings.Contains(res3.Output, "第一页标题") {
		t.Fatalf("unexpected pptx result: %+v", res3)
	}
}

func TestPortraitsAutoAttachAndFilteredHistorySearch(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	prov := &captureImageProvider{}
	being := core.NewBeing(cfg, prov, ws, store, nil)
	RegisterBuiltin(being)
	tc := &core.TurnContext{Being: being}

	// Register a portrait for 临雀 and place legacy yuebai sheet
	refSrc := filepath.Join(cfg.HomeDir, "linque.png")
	_ = os.WriteFile(refSrc, []byte{0x89, 'P', 'N', 'G', 1, 2, 3}, 0o644)
	_ = os.WriteFile(filepath.Join(cfg.DataDir, "assets", "yuebai_front.png"), []byte{0x89, 'P', 'N', 'G', 4, 5, 6}, 0o644)

	regRes := being.Tools.Execute(context.Background(), tc, "manage_portraits", `{"action":"register","character":"临雀","path":"~/linque.png"}`)
	if regRes.IsError {
		t.Fatalf("manage_portraits register failed: %+v", regRes)
	}
	genArgs, _ := json.Marshal(map[string]any{
		"prompt":     "两人在星空下散步",
		"characters": []string{"月白", "临雀"},
	})
	genRes := being.Tools.Execute(context.Background(), tc, "generate_image", string(genArgs))
	if genRes.IsError || len(prov.lastReq.ReferencePaths) != 2 {
		t.Fatalf("expected 2 auto-attached portrait references, got err=%v refs=%v", genRes.IsError, prov.lastReq.ReferencePaths)
	}

	// Filtered multi-keyword CJK history search
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "h1", Source: "qq", Channel: "qq:group:1", Role: "user",
		ActorID: "10001", ActorName: "临雀", Kind: "message",
		Content: "神舟二十号火箭发射成功啦", Timestamp: time.Now().UTC(),
	})
	hits, err := store.SearchHistoryFiltered("神舟 发射", "qq:group:1", "临雀", time.Now().UTC().Add(-time.Hour), 10)
	if err != nil || len(hits) != 1 || hits[0].ID != "h1" {
		t.Fatalf("expected filtered multi-keyword hit, got err=%v hits=%+v", err, hits)
	}
}
