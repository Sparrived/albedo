package tools

import "testing"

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
