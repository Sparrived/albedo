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

func TestPruneVisionMessagesBatchDelaysUntilThreshold(t *testing.T) {
	makeMsgs := func(n int) []llm.Message {
		var msgs []llm.Message
		for i := 0; i < n; i++ {
			msgs = append(msgs,
				llm.Message{Role: "user", Content: []llm.ContentPart{
					{Type: "text", Text: "看图"},
					{Type: "image_url", ImageURL: &llm.ImageURL{URL: "/tmp/img.png"}},
				}},
				llm.Message{Role: "assistant", Content: "ok"},
			)
		}
		return msgs
	}

	// Below or equal to maxInline=8: zero mutations so KV cache stays intact.
	under := makeMsgs(6)
	if pruned := pruneVisionMessagesBatch(under, 8, 2); pruned != 0 {
		t.Fatalf("expected 0 pruned when inline media <= 8, got %d", pruned)
	}
	for i := 0; i < len(under); i += 2 {
		if _, ok := under[i].Content.([]llm.ContentPart); !ok {
			t.Fatalf("expected message %d to remain unmutated []ContentPart", i)
		}
	}

	// Strictly above maxInline=8 (9 images): folds 7 earliest in a single batch, keeping latest 2.
	over := makeMsgs(9)
	if pruned := pruneVisionMessagesBatch(over, 8, 2); pruned != 7 {
		t.Fatalf("expected 7 pruned in batch, got %d", pruned)
	}
	for i := 0; i < 7; i++ {
		if _, ok := over[i*2].Content.(string); !ok {
			t.Fatalf("expected image %d folded to string", i)
		}
	}
	for i := 7; i < 9; i++ {
		if _, ok := over[i*2].Content.([]llm.ContentPart); !ok {
			t.Fatalf("expected recent image %d preserved as []ContentPart", i)
		}
	}
}

func TestPruneVisionMessagesBatchFoldsAudioAndVideo(t *testing.T) {
	msgs := []llm.Message{
		{Role: "user", Content: []llm.ContentPart{
			{Type: "text", Text: "听"},
			{Type: "input_audio", InputAudio: &llm.InputAudio{Data: "/tmp/a.mp3"}},
		}},
		{Role: "assistant", Content: "ok"},
		{Role: "user", Content: []llm.ContentPart{
			{Type: "text", Text: "看"},
			{Type: "input_video", InputVideo: &llm.InputVideo{Data: "/tmp/v.mp4"}},
		}},
	}

	if pruned := pruneVisionMessagesBatch(msgs, 1, 1); pruned != 1 {
		t.Fatalf("expected 1 pruned, got %d", pruned)
	}
	folded, ok := msgs[0].Content.(string)
	if !ok || !strings.Contains(folded, "已听过音频") {
		t.Fatalf("expected audio folded to placeholder, got %#v", msgs[0].Content)
	}
	if _, ok := msgs[2].Content.([]llm.ContentPart); !ok {
		t.Fatalf("expected latest video message kept intact")
	}
}
