package core

import (
	"bytes"
	"image"
	"image/color"
	"image/gif"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestFormatEventLinesAttachesAudioAndVideo(t *testing.T) {
	now := time.Now()
	batch := []Event{
		{Kind: "message", Actor: Actor{ID: "1", Name: "临雀"}, Content: "听听这个", Timestamp: now,
			Media: []MediaAttachment{{Kind: "audio", Path: "/tmp/voice.mp3"}}},
		{Kind: "message", Actor: Actor{ID: "1", Name: "临雀"}, Content: "再看这个", Timestamp: now,
			Media: []MediaAttachment{{Kind: "video", Path: "/tmp/clip.mp4", Name: "片段.mp4"}}},
	}

	lines, media := formatEventLines(batch, now)
	if len(media) != 2 ||
		media[0].Type != "input_audio" || media[0].InputAudio == nil || media[0].InputAudio.Data != "/tmp/voice.mp3" ||
		media[1].Type != "input_video" || media[1].InputVideo == nil || media[1].InputVideo.Data != "/tmp/clip.mp4" {
		t.Fatalf("unexpected media parts: %+v", media)
	}
	if !strings.Contains(lines, "[附带音频: /tmp/voice.mp3]") || !strings.Contains(lines, "[附带视频: 片段.mp4 | /tmp/clip.mp4]") {
		t.Fatalf("unexpected lines: %q", lines)
	}
}

func TestFormatEventLinesAndHistoryAnnotateAnimatedGIF(t *testing.T) {
	dir := t.TempDir()
	pal := color.Palette{color.RGBA{255, 255, 255, 255}, color.RGBA{0, 128, 255, 255}}
	f1 := image.NewPaletted(image.Rect(0, 0, 24, 24), pal)
	f2 := image.NewPaletted(image.Rect(0, 0, 24, 24), pal)
	f3 := image.NewPaletted(image.Rect(0, 0, 24, 24), pal)
	var buf bytes.Buffer
	if err := gif.EncodeAll(&buf, &gif.GIF{
		Image: []*image.Paletted{f1, f2, f3},
		Delay: []int{10, 10, 10},
	}); err != nil {
		t.Fatal(err)
	}
	// Save as legacy .png extension to verify magic-byte fallback detection works too.
	legacyGIF := filepath.Join(dir, "legacy_anim.png")
	if err := os.WriteFile(legacyGIF, buf.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}

	now := time.Now()
	batch := []Event{{
		Kind:           "message",
		Actor:          Actor{ID: "1", Name: "临雀"},
		Content:        "换成月白",
		Timestamp:      now,
		ReplyToSummary: "张三: [图片]",
		ReplyImages:    []string{legacyGIF},
		Media: []MediaAttachment{
			{Kind: "image", Path: legacyGIF},
			{Kind: "sticker", Path: legacyGIF, Caption: "抓狂", MimeType: "image/gif", Frames: 20, DurationMs: 1600},
		},
	}}
	lines, _ := formatEventLines(batch, now)
	if !strings.Contains(lines, "[引用GIF动图 (3帧, 24x24, 约0.3s") {
		t.Fatalf("expected quoted animated GIF annotation, got: %q", lines)
	}
	if !strings.Contains(lines, "[附带GIF动图 (3帧, 24x24, 约0.3s") {
		t.Fatalf("expected attached animated GIF annotation, got: %q", lines)
	}
	if !strings.Contains(lines, "[GIF动图表情包 (20帧, 约1.6s): 抓狂") {
		t.Fatalf("expected sticker animated GIF annotation, got: %q", lines)
	}

	hist := formatHistoryMedia(`[{"kind":"image","path":"/cache/a.gif","mime_type":"image/gif","frames":20,"duration_ms":1600}]`)
	if !strings.Contains(hist, "[GIF动图(20帧, 约1.6s): /cache/a.gif]") {
		t.Fatalf("expected history GIF annotation, got: %q", hist)
	}
}
