package napcat

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/gif"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"sync/atomic"
	"testing"
)

func TestReplySummaryLongLinkAndCachedImages(t *testing.T) {
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.Header().Set("Content-Type", "image/png")
		_, _ = w.Write([]byte("\x89PNG\r\n\x1a\nfake"))
	}))
	defer srv.Close()
	u, _ := url.Parse(srv.URL)
	old := replyImageHosts
	replyImageHosts = append(append([]string{}, old...), u.Hostname())
	defer func() { replyImageHosts = old }()

	longURL := "https://example.com/very/long/path/to/article?query=full&token=abcdef123456&page=2#frag"
	payload := fmt.Sprintf(`{
		"user_id": 111,
		"sender": {"user_id": 111, "nickname": "张三"},
		"raw_message": "fallback [CQ:image,file=abc.jpg,url=%s/raw.png] 看看这个",
		"message": [
			{"type": "text", "data": {"text": "看看这个 %s"}},
			{"type": "image", "data": {"url": "%s/one.png", "file": "one.png"}},
			{"type": "mface", "data": {"url": "%s/two.png", "summary": "[书呆子]"}},
			{"type": "file", "data": {"file": "doc.pdf", "url": "https://evil.example.com/doc.pdf"}},
			{"type": "image", "data": {"url": "http://evil.example.com/not-qq.png", "file": "x.png"}},
			{"type": "image", "data": {"file": "relative/path/three.png"}}
		]
	}`, srv.URL, longURL, srv.URL, srv.URL)

	a := &Adapter{cacheDir: t.TempDir()}
	summary, images, repliedToSelf := a.replyFromGetMsg(context.Background(), json.RawMessage(payload), "999", "qq:private:111")
	if repliedToSelf {
		t.Fatalf("should not be replied to self")
	}
	if !strings.Contains(summary, longURL) {
		t.Fatalf("long link truncated in reply summary: %q", summary)
	}
	if !strings.HasPrefix(summary, "张三: ") {
		t.Fatalf("sender prefix lost: %q", summary)
	}
	if len(images) != 2 {
		t.Fatalf("expected 2 cached reply images, got %d: %v", len(images), images)
	}
	for _, p := range images {
		if !strings.HasPrefix(p, a.cacheDir) {
			t.Fatalf("expected cached path, got %q", p)
		}
		if _, err := os.Stat(p); err != nil {
			t.Fatalf("cached file missing: %q", p)
		}
	}
	if !strings.Contains(summary, srv.URL+"/one.png") || !strings.Contains(summary, srv.URL+"/two.png") {
		t.Fatalf("downloaded image links should appear as text: %q", summary)
	}
	// Non-QQ host / path links stay as text, not downloaded.
	if !strings.Contains(summary, "http://evil.example.com/not-qq.png") {
		t.Fatalf("non-QQ image link should be preserved: %q", summary)
	}
	if hits.Load() != 2 {
		t.Fatalf("expected 2 downloads, got %d", hits.Load())
	}

	// Second pass must reuse the cache.
	_, images2, _ := a.replyFromGetMsg(context.Background(), json.RawMessage(payload), "999", "qq:private:111")
	if len(images2) != 2 || hits.Load() != 2 {
		t.Fatalf("expected cache reuse, hits=%d images=%v", hits.Load(), images2)
	}
}

func TestReplySummaryLimitAndRawFallback(t *testing.T) {
	longURL := "https://example.com/a/very/long/link?x=1&y=2&z=" + strings.Repeat("q", 150)
	longText := strings.Repeat("文", 300)
	payload, _ := json.Marshal(map[string]any{
		"user_id":     222,
		"sender":      map[string]any{"user_id": 222, "card": "李四"},
		"raw_message": longText + " " + longURL,
	})
	a := &Adapter{cacheDir: t.TempDir()}
	summary, images, repliedToSelf := a.replyFromGetMsg(context.Background(), payload, "222", "qq:private:222")
	if !repliedToSelf {
		t.Fatalf("expected repliedToSelf")
	}
	if len(images) != 0 {
		t.Fatalf("raw fallback with text only should not download: %v", images)
	}
	if !strings.Contains(summary, longURL) {
		t.Fatalf("raw fallback truncated long link: %q", summary)
	}
	if len([]rune(summary)) > 400 {
		t.Fatalf("long non-link text not limited: %d runes", len([]rune(summary)))
	}

	payload2, _ := json.Marshal(map[string]any{
		"user_id":     333,
		"raw_message": "[CQ:image,file=a.jpg,url=https://gchat.qpic.cn/gchatpic_new/1/2?term=2] 看 " + longURL,
	})
	s2, _, _ := a.replyFromGetMsg(context.Background(), payload2, "333", "qq:private:333")
	if !strings.Contains(s2, longURL) {
		t.Fatalf("raw fallback lost long link: %q", s2)
	}
	if !strings.Contains(s2, "[图片: https://gchat.qpic.cn/gchatpic_new/1/2?term=2]") {
		t.Fatalf("CQ image fallback lost its URL: %q", s2)
	}
}

func TestReplySummaryMixedAttachmentsAndImageCap(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("\x89PNG\r\n\x1a\nfake"))
	}))
	defer srv.Close()
	u, _ := url.Parse(srv.URL)
	old := replyImageHosts
	replyImageHosts = append(append([]string{}, old...), u.Hostname())
	defer func() { replyImageHosts = old }()

	segs := []map[string]any{{"type": "text", "data": map[string]any{"text": "合集 https://example.com/a?b=1&c=2"}}}
	for i := 0; i < 6; i++ {
		segs = append(segs, map[string]any{"type": "image", "data": map[string]any{"url": fmt.Sprintf("%s/%d.png", srv.URL, i)}})
	}
	segs = append(segs,
		map[string]any{"type": "mface", "data": map[string]any{"url": srv.URL + "/m.png", "summary": "[微笑]"}},
		map[string]any{"type": "file", "data": map[string]any{"file": "report.pdf", "url": srv.URL + "/report.pdf"}},
	)
	payload, _ := json.Marshal(map[string]any{"user_id": 444, "sender": map[string]any{"user_id": 444, "nickname": "王五"}, "message": segs})
	a := &Adapter{cacheDir: t.TempDir()}
	summary, images, _ := a.replyFromGetMsg(context.Background(), payload, "999", "qq:private:444")
	if len(images) != 4 {
		t.Fatalf("expected 4 cached images cap, got %d", len(images))
	}
	if !strings.Contains(summary, "https://example.com/a?b=1&c=2") || !strings.Contains(summary, "[文件: report.pdf]") {
		t.Fatalf("mixed reply text/file lost: %q", summary)
	}
	if strings.Contains(summary, "/report.pdf]") {
		t.Fatalf("file should not be downloaded: %q", summary)
	}
}

func TestDownloadMediaSavesTrueGIFExtensionAndInspectsFrames(t *testing.T) {
	pal := color.Palette{color.RGBA{255, 255, 255, 255}, color.RGBA{255, 0, 0, 255}}
	f1 := image.NewPaletted(image.Rect(0, 0, 16, 16), pal)
	f2 := image.NewPaletted(image.Rect(0, 0, 16, 16), pal)
	var gifBuf bytes.Buffer
	if err := gif.EncodeAll(&gifBuf, &gif.GIF{Image: []*image.Paletted{f1, f2}, Delay: []int{12, 12}}); err != nil {
		t.Fatal(err)
	}
	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.Header().Set("Content-Type", "image/gif")
		_, _ = w.Write(gifBuf.Bytes())
	}))
	defer srv.Close()

	a := &Adapter{cacheDir: t.TempDir()}
	u := srv.URL + "/download?fileid=anim123"
	got1 := a.downloadMedia(context.Background(), u, ".png", maxMediaDownloadBytes)
	if !strings.HasSuffix(got1, ".gif") {
		t.Fatalf("expected downloaded GIF to be saved with .gif extension, got %q", got1)
	}
	got2 := a.downloadMedia(context.Background(), u, ".png", maxMediaDownloadBytes)
	if got2 != got1 || hits.Load() != 1 {
		t.Fatalf("expected cache reuse for .gif file, got1=%q got2=%q hits=%d", got1, got2, hits.Load())
	}
	att := buildImageAttachment("image", got1, "")
	if att.MimeType != "image/gif" || att.Frames != 2 || att.DurationMs != 240 {
		t.Fatalf("unexpected GIF attachment metadata: %+v", att)
	}
}
