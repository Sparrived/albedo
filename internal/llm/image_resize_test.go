package llm

import (
	"bytes"
	"image"
	"image/color"
	"image/png"
	"math/rand"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
