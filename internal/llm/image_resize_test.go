package llm

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"image"
	"image/color"
	"image/gif"
	"image/png"
	"math/rand"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestCompressImageForAPIResizesLargePNGAndKeepsSmall(t *testing.T) {
	dir := t.TempDir()

	// 1. Large 2000x1000 photo-like PNG (>2MB) should downscale to 1280x640 JPEG and shrink drastically.
	rng := rand.New(rand.NewSource(42))
	big := image.NewRGBA(image.Rect(0, 0, 2000, 1000))
	for y := 0; y < 1000; y++ {
		for x := 0; x < 2000; x++ {
			n := rng.Intn(40)
			big.SetRGBA(x, y, color.RGBA{
				R: uint8((x*200/2000 + n) % 256),
				G: uint8((y*200/1000 + n) % 256),
				B: uint8(((x+y)*180/3000 + n) % 256),
				A: 255,
			})
		}
	}
	bigPath := filepath.Join(dir, "big.png")
	var buf bytes.Buffer
	if err := png.Encode(&buf, big); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(bigPath, buf.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}
	origSize := len(buf.Bytes())

	data, mime, err := CompressImageForAPI(bigPath, 1280, 512*1024, 85)
	if err != nil {
		t.Fatal(err)
	}
	if mime != "image/jpeg" {
		t.Fatalf("expected image/jpeg, got %s", mime)
	}
	if len(data) >= origSize/2 {
		t.Fatalf("expected substantial compression: orig=%d compressed=%d", origSize, len(data))
	}
	cfg, _, err := image.DecodeConfig(bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Width != 1280 || cfg.Height != 640 {
		t.Fatalf("expected 1280x640, got %dx%d", cfg.Width, cfg.Height)
	}

	// 2. Small 64x64 PNG stays untouched.
	small := image.NewRGBA(image.Rect(0, 0, 64, 64))
	smallPath := filepath.Join(dir, "small.png")
	buf.Reset()
	_ = png.Encode(&buf, small)
	_ = os.WriteFile(smallPath, buf.Bytes(), 0o644)
	sdata, smime, err := CompressImageForAPI(smallPath, 1280, 512*1024, 85)
	if err != nil {
		t.Fatal(err)
	}
	if smime != "image/png" || !bytes.Equal(sdata, buf.Bytes()) {
		t.Fatalf("expected small PNG untouched, got mime=%s len=%d", smime, len(sdata))
	}
}

func TestInlineLocalImagesDegradesMissingFileGracefully(t *testing.T) {
	msg := Message{
		Role: "user",
		Content: []ContentPart{
			{Type: "text", Text: "看图"},
			{Type: "image_url", ImageURL: &ImageURL{URL: filepath.Join(t.TempDir(), "deleted_tmp.png")}},
		},
	}
	got, err := inlineLocalImages(msg)
	if err != nil {
		t.Fatalf("expected missing image to degrade gracefully, got error: %v", err)
	}
	parts, ok := got.Content.([]ContentPart)
	if !ok || len(parts) != 2 {
		t.Fatalf("unexpected parts: %#v", got.Content)
	}
	if parts[1].Type != "text" || !strings.Contains(parts[1].Text, "deleted_tmp.png") {
		t.Fatalf("expected text fallback noting missing file, got %#v", parts[1])
	}
}

func TestGenerateImageForwardsSizeQualityAndFallsBackOn400(t *testing.T) {
	pngB64 := base64.StdEncoding.EncodeToString([]byte("\x89PNG\r\n\x1a\nfake"))
	var seen []map[string]any
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		seen = append(seen, body)
		if body["size"] == "4K" {
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte(`{"error":{"message":"unsupported size 4K"}}`))
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"data": []map[string]string{{"b64_json": pngB64}},
		})
	}))
	defer srv.Close()

	cli := NewClient(srv.URL, "k", "ws", 5*time.Second, 5*time.Second, 0)

	// 1. Supported size + quality forwarded cleanly
	res, err := cli.GenerateImage(context.Background(), ImageRequest{
		Model:   "image_generate",
		Prompt:  "starry night",
		Size:    "1536x1024",
		Quality: "high",
	})
	if err != nil || res.ParamsFallback {
		t.Fatalf("expected direct success without fallback, got err=%v fallback=%v", err, res != nil && res.ParamsFallback)
	}
	if seen[0]["size"] != "1536x1024" || seen[0]["quality"] != "high" {
		t.Fatalf("expected size/quality forwarded, got %#v", seen[0])
	}

	// 2. Unsupported size (4K -> HTTP 400) retries automatically with default params and flags ParamsFallback=true
	seen = nil
	res2, err := cli.GenerateImage(context.Background(), ImageRequest{
		Model:   "image_generate",
		Prompt:  "starry night",
		Size:    "4K",
		Quality: "high",
	})
	if err != nil || !res2.ParamsFallback {
		t.Fatalf("expected fallback success with ParamsFallback=true, got err=%v res=%+v", err, res2)
	}
	if len(seen) != 2 || seen[0]["size"] != "4K" || seen[1]["size"] != nil || seen[1]["quality"] != nil {
		t.Fatalf("expected 1st call with 4K and 2nd call without size/quality, got %#v", seen)
	}
}

func TestGenerateImageBodyDownloadExtendsPastHeaderTimeout(t *testing.T) {
	pngBytes := []byte("\x89PNG\r\n\x1a\n" + strings.Repeat("abcdef0123456789", 64))
	payload, _ := json.Marshal(map[string]any{
		"data": []map[string]string{{"b64_json": base64.StdEncoding.EncodeToString(pngBytes)}},
	})

	// 1. Headers take 100ms + active chunked body takes 150ms = 250ms total > 150ms ImageTimeout -> MUST SUCCEED.
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		flusher, _ := w.(http.Flusher)
		time.Sleep(100 * time.Millisecond)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		if flusher != nil {
			flusher.Flush()
		}
		chunkSize := (len(payload) + 5) / 6
		for off := 0; off < len(payload); off += chunkSize {
			end := off + chunkSize
			if end > len(payload) {
				end = len(payload)
			}
			_, _ = w.Write(payload[off:end])
			if flusher != nil {
				flusher.Flush()
			}
			time.Sleep(25 * time.Millisecond)
		}
	}))
	defer srv.Close()

	cli := NewClient(srv.URL, "k", "ws", 5*time.Second, 150*time.Millisecond, 0)
	res, err := cli.GenerateImage(context.Background(), ImageRequest{Model: "image_generate", Prompt: "slow download"})
	if err != nil {
		t.Fatalf("expected active body download to succeed past header timeout, got err=%v", err)
	}
	if !bytes.Equal(res.Bytes, pngBytes) {
		t.Fatalf("decoded image bytes mismatch: got %d want %d", len(res.Bytes), len(pngBytes))
	}

	// 2. Stalled body after headers MUST still fail with TIMEOUT.
	stallSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		flusher, _ := w.(http.Flusher)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"data":[{"b64_json":"`))
		if flusher != nil {
			flusher.Flush()
		}
		select {
		case <-r.Context().Done():
		case <-time.After(2 * time.Second):
		}
	}))
	defer stallSrv.Close()

	stallCli := NewClient(stallSrv.URL, "k", "ws", 5*time.Second, 120*time.Millisecond, 0)
	_, err = stallCli.GenerateImage(context.Background(), ImageRequest{Model: "image_generate", Prompt: "stalled"})
	if err == nil {
		t.Fatalf("expected stalled body to time out")
	}
	var llmErr *Error
	if !errors.As(err, &llmErr) || llmErr.Code != "TIMEOUT" {
		t.Fatalf("expected TIMEOUT error on stalled body, got %v", err)
	}
}

func TestPreferIPv4TransportDialsIPv4(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}))
	defer srv.Close()

	cli := &http.Client{Transport: newPreferIPv4Transport()}
	resp, err := cli.Get(srv.URL)
	if err != nil {
		t.Fatalf("expected IPv4 request to succeed, got %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200, got %d", resp.StatusCode)
	}
}

func TestPrepareReferenceImageForEditConvertsDisguisedGIFToStaticPNG(t *testing.T) {
	dir := t.TempDir()
	// Build a 2-frame animated GIF saved with a misleading .png extension (like NapCat media_cache).
	pal := color.Palette{color.RGBA{255, 255, 255, 255}, color.RGBA{40, 120, 220, 255}}
	f1 := image.NewPaletted(image.Rect(0, 0, 32, 32), pal)
	f2 := image.NewPaletted(image.Rect(0, 0, 32, 32), pal)
	for y := 4; y < 28; y++ {
		for x := 4; x < 28; x++ {
			f1.SetColorIndex(x, y, 1)
			f2.SetColorIndex(x, y, 0)
		}
	}
	var gifBuf bytes.Buffer
	if err := gif.EncodeAll(&gifBuf, &gif.GIF{
		Image: []*image.Paletted{f1, f2},
		Delay: []int{10, 10},
	}); err != nil {
		t.Fatal(err)
	}
	disguisedPath := filepath.Join(dir, "b3bb2f20d1498828a14e2b21.png")
	if err := os.WriteFile(disguisedPath, gifBuf.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}

	data, mime, err := PrepareReferenceImageForEdit(disguisedPath, 1280, 512*1024, 88)
	if err != nil {
		t.Fatalf("PrepareReferenceImageForEdit failed: %v", err)
	}
	if mime != "image/png" && mime != "image/jpeg" {
		t.Fatalf("expected static PNG/JPEG mime, got %q", mime)
	}
	if detectImageMIME(data, "x.bin") != mime {
		t.Fatalf("magic bytes mismatch: got %q want %q", detectImageMIME(data, "x.bin"), mime)
	}

	// Both multipart and JSON edit builders must emit static PNG/JPEG, never image/gif.
	mpBuf, _, err := buildEditMultipart(ImageRequest{Model: "image_generate", Prompt: "redraw", ReferencePaths: []string{disguisedPath}})
	if err != nil {
		t.Fatalf("buildEditMultipart failed: %v", err)
	}
	if strings.Contains(mpBuf.String(), "image/gif") {
		t.Fatalf("multipart payload must not contain image/gif")
	}

	jsonBytes, err := buildEditJSON(ImageRequest{Model: "image_generate", Prompt: "redraw", ReferencePaths: []string{disguisedPath}})
	if err != nil {
		t.Fatalf("buildEditJSON failed: %v", err)
	}
	if strings.Contains(string(jsonBytes), "data:image/gif") {
		t.Fatalf("json payload must not contain data:image/gif: %s", string(jsonBytes))
	}
	if !strings.Contains(string(jsonBytes), "data:"+mime+";base64,") {
		t.Fatalf("expected data:%s data URL in edit JSON", mime)
	}
}
