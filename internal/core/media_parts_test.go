package core

import (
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
