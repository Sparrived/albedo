package napcat

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// replyPureLongURL is the quoted image URL used across the pure parsing tests.
// It carries a long fileid plus an escaped rkey, mirroring real QQ CDN links.
func replyPureLongURL() string {
	return "https://multimedia.nt.qq.com.cn/download?fileid=" + strings.Repeat("a", 190) + "&rkey=x%2Fy"
}

// replyPureCachedPath returns the cache path replyFromGetMsg should resolve for url:
// the first 24 hex chars of sha256(url) plus the ".png" extension.
func replyPureCachedPath(cacheDir, url string) string {
	sum := sha256.Sum256([]byte(url))
	return filepath.Join(cacheDir, hex.EncodeToString(sum[:12])+".png")
}

// replyPurePayload builds a get_msg payload for a single-image message without text.
func replyPurePayload(t *testing.T, url, rawMessage string, message any) json.RawMessage {
	t.Helper()
	body := map[string]any{
		"group_id":    123,
		"user_id":     456,
		"sender":      map[string]any{"user_id": "456", "nickname": "李四"},
		"raw_message": rawMessage,
	}
	if message != nil {
		body["message"] = message
	}
	data, err := json.Marshal(body)
	if err != nil {
		t.Fatalf("marshal payload: %v", err)
	}
	return data
}

// TestReplyPureImageOnlySegmentKeepsFullURLAndCachedFile checks that a quoted message
// holding only one image segment (no text) resolves to the full URL, the cached file and
// the replied-to-self flag.
func TestReplyPureImageOnlySegmentKeepsFullURLAndCachedFile(t *testing.T) {
	a := &Adapter{cacheDir: t.TempDir()}
	url := replyPureLongURL()
	cached := replyPureCachedPath(a.cacheDir, url)
	if err := os.WriteFile(cached, []byte("\x89PNG\r\n\x1a\nfake"), 0o644); err != nil {
		t.Fatalf("seed cached reply image: %v", err)
	}

	message := []map[string]any{
		{"type": "image", "data": map[string]any{"url": url}},
	}
	payload := replyPurePayload(t, url, "", message)

	summary, images, self := a.replyFromGetMsg(context.Background(), payload, "456", "qq:group:123")

	if !strings.Contains(summary, url) {
		t.Fatalf("full quoted URL missing from summary: %q", summary)
	}
	if strings.Contains(summary, "…") || strings.Contains(summary, "...") {
		t.Fatalf("quoted URL was truncated: %q", summary)
	}
	if !strings.HasPrefix(summary, "李四: ") {
		t.Fatalf("expected sender prefix, got %q", summary)
	}
	if len(images) != 1 {
		t.Fatalf("expected exactly 1 cached reply image, got %d: %v", len(images), images)
	}
	if images[0] != cached {
		t.Fatalf("cached path mismatch: got %q want %q", images[0], cached)
	}
	if !strings.HasPrefix(images[0], a.cacheDir) {
		t.Fatalf("cached path %q not under cacheDir %q", images[0], a.cacheDir)
	}
	if _, err := os.Stat(images[0]); err != nil {
		t.Fatalf("cached reply image missing: %v", err)
	}
	if !self {
		t.Fatalf("expected self=true when quoted sender equals self id")
	}
}

// TestReplyPureOtherGroupAndPrivateDrop checks that quoted content from another group, or
// any group reply surfacing in a private chat, is dropped entirely.
func TestReplyPureOtherGroupAndPrivateDrop(t *testing.T) {
	a := &Adapter{cacheDir: t.TempDir()}
	url := replyPureLongURL()
	cached := replyPureCachedPath(a.cacheDir, url)
	if err := os.WriteFile(cached, []byte("\x89PNG\r\n\x1a\nfake"), 0o644); err != nil {
		t.Fatalf("seed cached reply image: %v", err)
	}
	message := []map[string]any{
		{"type": "image", "data": map[string]any{"url": url}},
	}
	payload := replyPurePayload(t, url, "", message)

	summary, images, self := a.replyFromGetMsg(context.Background(), payload, "456", "qq:group:999")
	if summary != "" || images != nil || self {
		t.Fatalf("quoted message from another group must be dropped: summary=%q images=%v self=%v", summary, images, self)
	}

	summary, images, self = a.replyFromGetMsg(context.Background(), payload, "456", "qq:private:456")
	if summary != "" || images != nil || self {
		t.Fatalf("group quote in private chat must be dropped: summary=%q images=%v self=%v", summary, images, self)
	}
}

// TestReplyPureRawFallbackUnescapesCQURL checks that a CQ-code raw_message with an
// HTML-escaped ampersand restores the real "&" in the quoted link.
func TestReplyPureRawFallbackUnescapesCQURL(t *testing.T) {
	a := &Adapter{cacheDir: t.TempDir()}
	url := replyPureLongURL()
	escaped := strings.Replace(url, "&", "&amp;", 1)
	raw := "[CQ:image,file=abc.png,url=" + escaped + "]"
	payload := replyPurePayload(t, url, raw, nil)

	summary, images, self := a.replyFromGetMsg(context.Background(), payload, "456", "qq:group:123")

	if strings.Contains(summary, "&amp;") {
		t.Fatalf("HTML-escaped ampersand was not restored: %q", summary)
	}
	if !strings.Contains(summary, url) {
		t.Fatalf("restored URL missing from raw fallback summary: %q", summary)
	}
	if !strings.Contains(summary, "&rkey=x%2Fy") {
		t.Fatalf("rkey query part lost in raw fallback summary: %q", summary)
	}
	if len(images) != 0 {
		t.Fatalf("raw fallback must not download images, got %v", images)
	}
	if !self {
		t.Fatalf("expected self=true for raw fallback from self id")
	}
}
