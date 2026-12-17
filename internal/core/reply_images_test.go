package core

import (
	"strings"
	"testing"
	"time"
)

func TestFormatEventLinesReplyImages(t *testing.T) {
	evs := []Event{{
		Timestamp:      time.Now(),
		Actor:          Actor{ID: "100", Name: "张三"},
		Content:        "这个不错",
		ReplyToSummary: "李四: 看这个 https://example.com/path?x=1",
		ReplyImages:    []string{"/cache/reply1.png"},
		Media:          []MediaAttachment{{Kind: "image", Path: "/cache/cur1.png"}},
	}}
	out, paths := formatEventLines(evs, time.Now())
	if !strings.Contains(out, "(引用：李四: 看这个 https://example.com/path?x=1)") {
		t.Fatalf("reply summary missing: %q", out)
	}
	if !strings.Contains(out, "[引用图") || !strings.Contains(out, "/cache/reply1.png") {
		t.Fatalf("reply image not annotated: %q", out)
	}
	if strings.Index(out, "/cache/reply1.png") > strings.Index(out, "[附带图片: /cache/cur1.png") {
		t.Fatalf("reply image should be labelled under the quote, before current attachments: %q", out)
	}
	if len(paths) != 2 || paths[0].Type != "image_url" || paths[0].ImageURL == nil || paths[0].ImageURL.URL != "/cache/reply1.png" ||
		paths[1].Type != "image_url" || paths[1].ImageURL == nil || paths[1].ImageURL.URL != "/cache/cur1.png" {
		t.Fatalf("unexpected media parts: %+v", paths)
	}
}
