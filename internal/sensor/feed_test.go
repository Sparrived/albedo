package sensor

import (
	"context"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"

	"github.com/Sparrived/albedo/internal/memory"
)

func TestParseFeedXMLRSSAndAtomAndPoller(t *testing.T) {
	rssXML := `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>APOD</title>
  <item>
    <guid>apod-1</guid>
    <title>Sirius Rising Over Winter Mountains</title>
    <link>https://apod.nasa.gov/apod/ap261128.html</link>
    <description>&lt;p&gt;Brightest star in the night sky.&lt;/p&gt;</description>
    <pubDate>Fri, 28 Nov 2026 00:00:00 +0000</pubDate>
  </item>
</channel></rss>`

	atomXML := `<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>GitHub Releases</title>
  <entry>
    <id>tag:github.com,2008:Repository/1/v1.0.0</id>
    <title>v1.0.0 Released</title>
    <link rel="alternate" href="https://github.com/example/repo/releases/tag/v1.0.0"/>
    <updated>2026-11-28T00:00:00Z</updated>
    <content type="html">&lt;b&gt;New features&lt;/b&gt; added.</content>
  </entry>
</feed>`

	rssItems, err := ParseFeedXML("APOD", []byte(rssXML))
	if err != nil || len(rssItems) != 1 || rssItems[0].Title != "Sirius Rising Over Winter Mountains" {
		t.Fatalf("unexpected RSS parse: %+v err=%v", rssItems, err)
	}
	if rssItems[0].Summary != "Brightest star in the night sky." {
		t.Fatalf("expected stripped HTML summary, got %q", rssItems[0].Summary)
	}

	atomItems, err := ParseFeedXML("GH", []byte(atomXML))
	if err != nil || len(atomItems) != 1 || atomItems[0].Link != "https://github.com/example/repo/releases/tag/v1.0.0" {
		t.Fatalf("unexpected Atom parse: %+v err=%v", atomItems, err)
	}

	// End-to-end FetchAllFeeds deduplication check.
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(rssXML))
	}))
	defer srv.Close()

	dir := t.TempDir()
	ws, err := memory.NewWorkspace(dir, filepath.Join(dir, "home"))
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	_ = ws.SaveSubscriptions([]memory.Subscription{{Name: "APOD", URL: srv.URL, Tags: []string{"astronomy"}}})
	added, errs := FetchAllFeeds(context.Background(), ws, store)
	if added != 1 || len(errs) != 0 {
		t.Fatalf("expected 1 new item, got added=%d errs=%v", added, errs)
	}
	// Second poll must deduplicate cleanly.
	added2, _ := FetchAllFeeds(context.Background(), ws, store)
	if added2 != 0 {
		t.Fatalf("expected 0 duplicates on second poll, got %d", added2)
	}
	if unread, _ := store.CountUnreadFeed(); unread != 1 {
		t.Fatalf("expected 1 unread item, got %d", unread)
	}
}
