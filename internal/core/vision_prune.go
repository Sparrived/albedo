package core

import (
	"fmt"
	"path/filepath"
	"strings"

	"github.com/Sparrived/albedo/internal/llm"
)

// pruneOldVisionMessages folds inline image/audio parts in earlier user messages of a long
// multi-step turn into lightweight text placeholders, keeping only the most recent keepLast
// multimodal messages intact so prompt tokens never snowball across 10+ screenshot/read_image steps.
func pruneOldVisionMessages(msgs []llm.Message, keepLast int) {
	if keepLast < 1 {
		keepLast = 1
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
			if (p.Type == "image_url" && p.ImageURL != nil) || (p.Type == "input_audio" && p.InputAudio != nil) {
				hasMedia = true
				break
			}
		}
		if hasMedia {
			mediaIndices = append(mediaIndices, i)
		}
	}
	if len(mediaIndices) <= keepLast {
		return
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
			}
		}
		msgs[idx].Content = strings.Join(folded, "\n")
	}
}
