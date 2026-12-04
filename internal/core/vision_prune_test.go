package core

import (
	"strings"
	"testing"

	"github.com/Sparrived/albedo/internal/llm"
)

func TestPruneOldVisionMessagesKeepsLatestAndFoldsEarlier(t *testing.T) {
	msgs := []llm.Message{
		{Role: "user", Content: []llm.ContentPart{
			{Type: "text", Text: "第一张图"},
			{Type: "image_url", ImageURL: &llm.ImageURL{URL: "/tmp/shot1.png"}},
		}},
		{Role: "assistant", Content: "看到了第一张"},
		{Role: "user", Content: []llm.ContentPart{
			{Type: "text", Text: "第二张图"},
			{Type: "image_url", ImageURL: &llm.ImageURL{URL: "/tmp/shot2.png"}},
		}},
		{Role: "assistant", Content: "看到了第二张"},
		{Role: "user", Content: []llm.ContentPart{
			{Type: "text", Text: "第三张图"},
			{Type: "image_url", ImageURL: &llm.ImageURL{URL: "/tmp/shot3.png"}},
		}},
	}

	pruneOldVisionMessages(msgs, 2)

	first, ok := msgs[0].Content.(string)
	if !ok {
		t.Fatalf("expected earliest vision message folded to string, got %T", msgs[0].Content)
	}
	if !strings.Contains(first, "shot1.png") || !strings.Contains(first, "read_image") {
		t.Fatalf("expected folded placeholder mentioning shot1.png, got %q", first)
	}
	if _, ok := msgs[2].Content.([]llm.ContentPart); !ok {
		t.Fatalf("expected 2nd-latest vision message kept intact")
	}
	if _, ok := msgs[4].Content.([]llm.ContentPart); !ok {
		t.Fatalf("expected latest vision message kept intact")
	}
}
