package tools

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestParseDuckDuckGoHTML(t *testing.T) {
	sample := `
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fgo.dev%2Fdoc%2F">The <b>Go</b> Documentation</a>
  <a class="result__snippet">Official Go programming language docs.</a>
</div>`
	hits := ParseDuckDuckGoHTML(sample, 5)
	if len(hits) != 1 {
		t.Fatalf("expected 1 hit, got %d", len(hits))
	}
	if hits[0].URL != "https://go.dev/doc/" || hits[0].Title != "The Go Documentation" {
		t.Fatalf("unexpected hit: %+v", hits[0])
	}
}

func TestSearchTavily(t *testing.T) {
	var gotBody map[string]any
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/search" || r.Header.Get("Authorization") != "Bearer test-inference" {
			t.Error("expected authenticated search")
		}
		if r.Method != http.MethodPost {
			t.Errorf("expected POST, got %s", r.Method)
		}
		if err := json.NewDecoder(r.Body).Decode(&gotBody); err != nil {
			t.Errorf("decode request: %v", err)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"results":[{"title":"Go 1.24","url":"https://go.dev/","content":"  Hello   world  "}]}`))
	}))
	defer srv.Close()

	_, hits, err := searchTavilyWithAnswer(context.Background(), srv.URL+"/search", "test-inference", "golang", 12)
	if err != nil {
		t.Fatalf("searchTavily error: %v", err)
	}
	if _, leaked := gotBody["api_key"]; leaked || gotBody["query"] != "golang" {
		t.Fatalf("unexpected request payload: %+v", gotBody)
	}
	if gotBody["max_results"] != float64(10) || gotBody["search_depth"] != "basic" {
		t.Fatalf("unexpected limit/depth: %+v", gotBody)
	}
	if len(hits) != 1 || hits[0].Title != "Go 1.24" || hits[0].URL != "https://go.dev/" || !strings.EqualFold(hits[0].Snippet, "Hello world") {
		t.Fatalf("unexpected hits: %+v", hits)
	}
}
