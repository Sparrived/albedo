package sensor

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"sync/atomic"
	"testing"
)

func TestFetchQQNewsFiltersRetriesAndDedupe(t *testing.T) {
	var calls int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt32(&calls, 1)
		if n == 1 {
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = w.Write([]byte("transient"))
			return
		}
		var req map[string]any
		_ = json.NewDecoder(r.Body).Decode(&req)
		if req["channel_id"] != "news_news_tech" {
			t.Errorf("unexpected channel_id: %v", req["channel_id"])
		}
		w.Header().Set("Content-Type", "application/json")
		if n == 2 {
			_, _ = w.Write([]byte(`{
				"code": 0,
				"data": [
					{"id":"hot1","title":"热点精选","articletype":"525","sub_item":[{"id":"s1"}]},
					{"id":"a1","title":"  第一条   科技新闻 ","articletype":"0","publish_time":"2026-12-26 10:30:00","desc":"摘要一","link_info":{"url":"https://new.qq.com/rain/a/a1"},"media_info":{"chl_name":"界面新闻"}},
					{"id":"a1","title":"第一条 科技新闻","articletype":"0","publish_time":"2026-12-26 10:30:00","desc":"重复ID","link_info":{"url":"https://new.qq.com/rain/a/a1"},"media_info":{"chl_name":"界面新闻"}},
					{"id":"v2","title":"第二条视频","articletype":"4","publish_time":"2026-12-26 11:00:00","desc":"第二条视频","link_info":{"share_url":"http://view.inews.qq.com/a/v2"},"media_info":{"chl_name":"科技频道"}},
					{"id":"a3","title":"第三条无link兜底","articletype":"0","publish_time":"2026-12-26 11:15:00","desc":"第三条摘要","media_info":{"chl_name":"IT之家"}}
				]
			}`))
			return
		}
		// Third request simulates a newer item "a4" appearing alongside seen "a1" and "v2".
		_, _ = w.Write([]byte(`{
			"code": 0,
			"data": [
				{"id":"hot1","title":"热点精选","articletype":"525","sub_item":[{"id":"s1"}]},
				{"id":"a1","title":"第一条 科技新闻","articletype":"0","publish_time":"2026-12-26 10:30:00","desc":"摘要一","link_info":{"url":"https://new.qq.com/rain/a/a1"},"media_info":{"chl_name":"界面新闻"}},
				{"id":"a4","title":"全新爆发新闻","articletype":"0","publish_time":"2026-12-26 12:00:00","desc":"最新进展","link_info":{"url":"https://news.qq.com/rain/a/a4"},"media_info":{"chl_name":"澎湃新闻"}}
			]
		}`))
	}))
	defer srv.Close()

	statePath := filepath.Join(t.TempDir(), "state.json")

	// First run: retries past 503, skips type=525 & dup ID, canonicalizes URLs, graceful <limit count, no IsNew spam on baseline.
	b1, err := FetchQQNews(context.Background(), QQNewsOptions{
		Channel:    "科技",
		Limit:      12,
		DedupeMode: "keep_top",
		StatePath:  statePath,
		Endpoint:   srv.URL,
	})
	if err != nil {
		t.Fatalf("FetchQQNews #1: %v", err)
	}
	if b1.Title != "腾讯新闻 · 科技" {
		t.Fatalf("unexpected title: %q", b1.Title)
	}
	if len(b1.Items) != 3 {
		t.Fatalf("expected 3 filtered items, got %d: %+v", len(b1.Items), b1.Items)
	}
	if b1.Items[0].Title != "第一条 科技新闻" || b1.Items[0].URL != "https://news.qq.com/rain/a/a1" || b1.Items[0].Time != "12-26 10:30" {
		t.Fatalf("unexpected item[0]: %+v", b1.Items[0])
	}
	if b1.Items[1].Badge != "视频" || b1.Items[1].Summary != "" || b1.Items[1].URL != "https://view.inews.qq.com/a/v2" {
		t.Fatalf("unexpected item[1]: %+v", b1.Items[1])
	}
	if b1.Items[2].URL != "https://news.qq.com/rain/a/a3" {
		t.Fatalf("expected fallback URL, got %q", b1.Items[2].URL)
	}
	if b1.Items[0].IsNew || b1.Items[1].IsNew {
		t.Fatalf("baseline run should not mark all items IsNew")
	}

	// Second run with prefer_new: "a4" should be marked IsNew and sorted ahead of seen "a1".
	b2, err := FetchQQNews(context.Background(), QQNewsOptions{
		Channel:    "tech",
		Limit:      12,
		DedupeMode: "prefer_new",
		StatePath:  statePath,
		Endpoint:   srv.URL,
	})
	if err != nil {
		t.Fatalf("FetchQQNews #2: %v", err)
	}
	if len(b2.Items) != 2 || b2.Items[0].ID != "a4" || !b2.Items[0].IsNew || b2.Items[1].IsNew {
		t.Fatalf("unexpected prefer_new ordering/flags: %+v", b2.Items)
	}
}
