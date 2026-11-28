package tools

import (
	"bytes"
	"image"
	"image/color"
	"image/jpeg"
	"strings"
	"testing"
)

func TestWatchVideoHelpers(t *testing.T) {
	u, isURL := normalizeVideoSource("BV1xx411c7mD")
	if !isURL || u != "https://www.bilibili.com/video/BV1xx411c7mD" {
		t.Fatalf("unexpected BV normalization: %q isURL=%v", u, isURL)
	}
	u2, isURL2 := normalizeVideoSource("~/demo.mp4")
	if isURL2 || u2 != "~/demo.mp4" {
		t.Fatalf("expected local path, got %q isURL=%v", u2, isURL2)
	}

	c, r := pickVideoGrid(16, false)
	if c != 4 || r != 4 {
		t.Fatalf("expected 4x4 grid for 16 frames, got %dx%d", c, r)
	}
	c2, r2 := pickVideoGrid(24, true)
	if c2 != 4 || r2 != 6 {
		t.Fatalf("expected 4x6 portrait grid for 24 frames, got %dx%d", c2, r2)
	}

	// Stitch 16 synthetic frames into one JPEG and verify valid JPEG output dimensions.
	var frames []timestampedFrame
	for i := 0; i < 16; i++ {
		im := image.NewRGBA(image.Rect(0, 0, 160, 90))
		im.SetRGBA(10, 10, color.RGBA{uint8(i * 15), 120, 200, 255})
		frames = append(frames, timestampedFrame{sec: float64(i) * 30, img: im})
	}
	jpg, cols, rows, err := stitchStoryboardJPEG(frames, 75)
	if err != nil {
		t.Fatalf("stitchStoryboardJPEG failed: %v", err)
	}
	if cols != 4 || rows != 4 {
		t.Fatalf("unexpected grid %dx%d", cols, rows)
	}
	decoded, err := jpeg.Decode(bytes.NewReader(jpg))
	if err != nil {
		t.Fatalf("invalid JPEG output: %v", err)
	}
	if decoded.Bounds().Dx() <= 640 || decoded.Bounds().Dy() <= 360 {
		t.Fatalf("unexpected stitched dimensions: %v", decoded.Bounds())
	}

	// Subtitle VTT cleanup deduplicates repeated cue lines and strips tags/timestamps.
	vtt := "WEBVTT\nKind: captions\n\n1\n00:00:01.000 --> 00:00:03.000\n<c>大家好呀</c>\n\n2\n00:00:03.000 --> 00:00:05.000\n大家好呀\n欢迎收看本期视频\n"
	sub := cleanSubtitleText(vtt)
	if !strings.Contains(sub, "大家好呀") || !strings.Contains(sub, "欢迎收看本期视频") || strings.Contains(sub, "-->") || strings.Contains(sub, "<c>") {
		t.Fatalf("unexpected cleaned subtitle: %q", sub)
	}
}
