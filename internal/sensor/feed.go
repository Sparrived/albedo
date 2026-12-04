package sensor

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/xml"
	"fmt"
	"html"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

var (
	feedHTMLTagRe = regexp.MustCompile(`<[^>]+>`)
	feedSpaceRe   = regexp.MustCompile(`\s+`)
)

// FetchAllFeeds reads memory/subscriptions.yaml, fetches every RSS/Atom feed,
// and stores newly discovered entries into state.db without interrupting the being.
func FetchAllFeeds(ctx context.Context, ws *memory.Workspace, store *memory.Store) (int, []string) {
	subs, err := ws.LoadSubscriptions()
	if err != nil || len(subs) == 0 {
		return 0, nil
	}
	totalNew := 0
	var errs []string
	cli := &http.Client{Timeout: 15 * time.Second}

	for _, sub := range subs {
		u := strings.TrimSpace(sub.URL)
		if u == "" {
			continue
		}
		reqCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
		req, rerr := http.NewRequestWithContext(reqCtx, http.MethodGet, u, nil)
		if rerr != nil {
			cancel()
			errs = append(errs, sub.Name+": "+rerr.Error())
			continue
		}
		req.Header.Set("User-Agent", "Mozilla/5.0 (compatible; AlbedoFeed/1.0)")
		resp, derr := cli.Do(req)
		if derr != nil {
			cancel()
			errs = append(errs, sub.Name+": "+derr.Error())
			continue
		}
		raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1024*1024))
		resp.Body.Close()
		cancel()
		if resp.StatusCode >= 400 {
			errs = append(errs, sub.Name+": HTTP "+resp.Status)
			continue
		}
		items, perr := ParseFeedXML(sub.Name, raw)
		if perr != nil {
			errs = append(errs, sub.Name+": "+perr.Error())
			continue
		}
		// Keep at most the latest 12 items per feed per poll so initial subscription doesn't flood.
		if len(items) > 12 {
			items = items[:12]
		}
		for _, it := range items {
			if inserted, uerr := store.UpsertFeedItem(it); uerr == nil && inserted {
				totalNew++
			}
		}
	}
	return totalNew, errs
}

// ParseFeedXML parses both RSS 2.0 (<rss><channel><item>) and Atom (<feed><entry>) XML.
func ParseFeedXML(source string, raw []byte) ([]memory.FeedItem, error) {
	trimmed := strings.TrimSpace(string(raw))
	head := strings.ToLower(trimmed[:min(len(trimmed), 400)])
	if strings.HasPrefix(head, "<!doctype html") || strings.HasPrefix(head, "<html") {
		return nil, fmt.Errorf("returned HTML page instead of RSS/Atom XML")
	}
	if strings.Contains(head, "<feed") {
		return parseAtom(source, raw)
	}
	items, err := parseRSS(source, raw)
	if err == nil && len(items) > 0 {
		return items, nil
	}
	if atomItems, aerr := parseAtom(source, raw); aerr == nil && len(atomItems) > 0 {
		return atomItems, nil
	}
	return items, err
}

func parseRSS(source string, raw []byte) ([]memory.FeedItem, error) {
	var doc struct {
		Channel struct {
			Items []struct {
				GUID        string `xml:"guid"`
				Title       string `xml:"title"`
				Link        string `xml:"link"`
				Description string `xml:"description"`
				PubDate     string `xml:"pubDate"`
			} `xml:"item"`
		} `xml:"channel"`
	}
	if err := xml.Unmarshal(raw, &doc); err != nil {
		return nil, err
	}
	now := time.Now().UTC()
	out := make([]memory.FeedItem, 0, len(doc.Channel.Items))
	for _, item := range doc.Channel.Items {
		title := cleanFeedText(item.Title, 180)
		if title == "" {
			continue
		}
		key := strings.TrimSpace(item.GUID)
		if key == "" {
			key = strings.TrimSpace(item.Link)
		}
		if key == "" {
			key = source + ":" + title
		}
		out = append(out, memory.FeedItem{
			ID:          feedID(source, key),
			Source:      source,
			Title:       title,
			Link:        strings.TrimSpace(item.Link),
			Summary:     cleanFeedText(item.Description, 280),
			PublishedAt: parseFeedDate(item.PubDate),
			FetchedAt:   now,
		})
	}
	return out, nil
}

func parseAtom(source string, raw []byte) ([]memory.FeedItem, error) {
	var doc struct {
		Entries []struct {
			ID      string `xml:"id"`
			Title   string `xml:"title"`
			Links   []struct {
				Href string `xml:"href,attr"`
				Rel  string `xml:"rel,attr"`
			} `xml:"link"`
			Summary string `xml:"summary"`
			Content string `xml:"content"`
			Updated string `xml:"updated"`
			Pub     string `xml:"published"`
		} `xml:"entry"`
	}
	if err := xml.Unmarshal(raw, &doc); err != nil {
		return nil, err
	}
	now := time.Now().UTC()
	out := make([]memory.FeedItem, 0, len(doc.Entries))
	for _, e := range doc.Entries {
		title := cleanFeedText(e.Title, 180)
		if title == "" {
			continue
		}
		link := ""
		for _, l := range e.Links {
			if l.Rel == "" || l.Rel == "alternate" {
				link = strings.TrimSpace(l.Href)
				break
			}
		}
		if link == "" && len(e.Links) > 0 {
			link = strings.TrimSpace(e.Links[0].Href)
		}
		summarySrc := e.Summary
		if strings.TrimSpace(summarySrc) == "" {
			summarySrc = e.Content
		}
		key := strings.TrimSpace(e.ID)
		if key == "" {
			key = link
		}
		if key == "" {
			key = source + ":" + title
		}
		dateStr := e.Pub
		if dateStr == "" {
			dateStr = e.Updated
		}
		out = append(out, memory.FeedItem{
			ID:          feedID(source, key),
			Source:      source,
			Title:       title,
			Link:        link,
			Summary:     cleanFeedText(summarySrc, 280),
			PublishedAt: parseFeedDate(dateStr),
			FetchedAt:   now,
		})
	}
	return out, nil
}

func feedID(source, key string) string {
	sum := sha256.Sum256([]byte(source + "\x00" + key))
	return "feed:" + hex.EncodeToString(sum[:12])
}

func cleanFeedText(raw string, maxRunes int) string {
	s := feedHTMLTagRe.ReplaceAllString(raw, " ")
	s = html.UnescapeString(s)
	s = strings.TrimSpace(feedSpaceRe.ReplaceAllString(s, " "))
	if r := []rune(s); len(r) > maxRunes {
		return string(r[:maxRunes]) + "..."
	}
	return s
}

func parseFeedDate(s string) time.Time {
	s = strings.TrimSpace(s)
	if s == "" {
		return time.Time{}
	}
	for _, layout := range []string{
		time.RFC3339,
		time.RFC1123Z,
		time.RFC1123,
		time.RFC822Z,
		time.RFC822,
		"Mon, 2 Jan 2006 15:04:05 -0700",
		"Mon, 2 Jan 2006 15:04:05 MST",
		"2006-01-02 15:04:05",
	} {
		if t, err := time.Parse(layout, s); err == nil {
			return t.UTC()
		}
	}
	return time.Time{}
}
