package core

import (
	"fmt"
	"path/filepath"
	"strings"

	"github.com/Sparrived/albedo/internal/llm"
)

// pruneOldVisionMessages folds inline image/audio parts in earlier user messages of a long
// multi-step turn into lightweight text placeholders, keeping only the most recent keepLast
// multimodal messages intact.
func pruneOldVisionMessages(msgs []llm.Message, keepLast int) {
	pruneVisionMessagesBatch(msgs, keepLast, keepLast)
}

// pruneVisionMessagesBatch delays folding inline multimodal messages until their count strictly
// exceeds maxInline, then folds all earlier ones down to keepLast in a single batch.
// This avoids mutating earlier prompt messages on every single read_image step (which repeatedly
// invalidates downstream KV prompt caches on Gemini/OpenAI/Anthropic).
func pruneVisionMessagesBatch(msgs []llm.Message, maxInline, keepLast int) int {
	if keepLast < 1 {
		keepLast = 1
	}
	if maxInline < keepLast {
		maxInline = keepLast
	}
	var mediaIndices []int
	for i, m := range msgs {
		if m.Role != "user" {
			continue
		}
		parts, ok := m.Content.([]llm.ContentPart)
		if !ok || len(parts) == 0 {
			continue
		}
		hasMedia := false
		for _, p := range parts {
			if (p.Type == "image_url" && p.ImageURL != nil) || (p.Type == "input_audio" && p.InputAudio != nil) || (p.Type == "input_video" && p.InputVideo != nil) {
				hasMedia = true
				break
			}
		}
		if hasMedia {
			mediaIndices = append(mediaIndices, i)
		}
	}
	if len(mediaIndices) <= maxInline {
		return 0
	}
	cutoff := len(mediaIndices) - keepLast
	for _, idx := range mediaIndices[:cutoff] {
		parts := msgs[idx].Content.([]llm.ContentPart)
		var folded []string
		for _, p := range parts {
			switch {
			case p.Type == "text":
				if s := strings.TrimSpace(p.Text); s != "" {
					folded = append(folded, s)
				}
			case p.Type == "image_url" && p.ImageURL != nil:
				label := strings.TrimSpace(p.ImageURL.URL)
				if label == "" || strings.HasPrefix(label, "data:") {
					folded = append(folded, "（较早步骤已查看过图片）")
				} else {
					folded = append(folded, fmt.Sprintf("（较早步骤已查看过图片：%s，如需再细看可调 read_image）", filepath.Base(label)))
				}
			case p.Type == "input_audio" && p.InputAudio != nil:
				folded = append(folded, "（较早步骤已听过音频）")
			case p.Type == "input_video" && p.InputVideo != nil:
				folded = append(folded, "（较早步骤已看过视频）")
			}
		}
		msgs[idx].Content = strings.Join(folded, "\n")
	}
	return cutoff
}
