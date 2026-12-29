package sensor

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
)

const (
	defaultQQNewsEndpoint = "https://i.news.qq.com/web_feed/getPCList"
	qqNewsUserAgent       = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
	qqNewsMaxSeenHistory  = 160
)

// QQNewsChannelSpec maps a friendly alias to Tencent News's channel_id and display title.
type QQNewsChannelSpec struct {
	Alias     string
	ChannelID string
	Label     string
}

var qqNewsChannelCatalog = []QQNewsChannelSpec{
	{Alias: "tech", ChannelID: "news_news_tech", Label: "腾讯新闻 · 科技"},
	{Alias: "finance", ChannelID: "news_news_finance", Label: "腾讯新闻 · 财经"},
	{Alias: "game", ChannelID: "news_news_game", Label: "腾讯新闻 · 游戏"},
	{Alias: "world", ChannelID: "news_news_world", Label: "腾讯新闻 · 国际"},
	{Alias: "auto", ChannelID: "news_news_auto", Label: "腾讯新闻 · 汽车"},
	{Alias: "mil", ChannelID: "news_news_mil", Label: "腾讯新闻 · 军事"},
	{Alias: "sports", ChannelID: "news_news_sports", Label: "腾讯新闻 · 体育"},
	{Alias: "ent", ChannelID: "news_news_ent", Label: "腾讯新闻 · 娱乐"},
}

// ResolveQQNewsChannel resolves a friendly alias (e.g. "tech", "科技") or raw channel_id
// (e.g. "news_news_tech") into a canonical channel_id and display label.
func ResolveQQNewsChannel(input string) (channelID, label string) {
	q := strings.ToLower(strings.TrimSpace(input))
	if q == "" {
		q = "tech"
	}
	cnAliases := map[string]string{
		"科技": "tech", "财经": "finance", "金融": "finance",
		"游戏": "game", "国际": "world", "汽车": "auto",
		"军事": "mil", "体育": "sports", "娱乐": "ent",
	}
	if mapped, ok := cnAliases[q]; ok {
		q = mapped
	}
	for _, spec := range qqNewsChannelCatalog {
		if spec.Alias == q || strings.EqualFold(spec.ChannelID, q) {
			return spec.ChannelID, spec.Label
		}
	}
	if strings.HasPrefix(q, "news_") {
		return q, "腾讯新闻 · " + strings.TrimPrefix(q, "news_news_")
	}
	return "news_news_" + q, "腾讯新闻 · " + q
}

// QQNewsOptions controls how FetchQQNews queries Tencent News and handles dedupe/NEW tags.
type QQNewsOptions struct {
	Channel    string       // alias ("tech", "finance", ...) or raw channel_id
	Limit      int          // target item count (default 12, range 1..20)
	DedupeMode string       // "keep_top" (default) | "prefer_new" | "only_new"
	StatePath  string       // optional seen-IDs JSON file for IsNew tagging & dedupe ("none" disables)
	Endpoint   string       // optional override for tests
	HTTPClient *http.Client // optional override for tests
}

type qqNewsAPIResp struct {
	Code int              `json:"code"`
	Msg  string           `json:"msg"`
	Data []qqNewsRawEntry `json:"data"`
}

type qqNewsRawEntry struct {
	ID          string            `json:"id"`
	Title       string            `json:"title"`
	ArticleType json.RawMessage   `json:"articletype"`
	PublishTime string            `json:"publish_time"`
	Desc        string            `json:"desc"`
	SubItem     []json.RawMessage `json:"sub_item"`
	LinkInfo    struct {
		URL      string `json:"url"`
		ShareURL string `json:"share_url"`
		ShortURL string `json:"short_url"`
		OrgURL   string `json:"org_url"`
	} `json:"link_info"`
	MediaInfo struct {
		ChlName string `json:"chl_name"`
	} `json:"media_info"`
}

type qqNewsSeenState struct {
	SeenIDs   []string  `json:"seen_ids"`
	UpdatedAt time.Time `json:"updated_at"`
}

// FetchQQNews queries Tencent News anonymously (no cookies/device IDs), filters out
// aggregate/placeholder cards structurally, retries transient failures, optionally tags
// newly-appeared headlines against StatePath, and returns a universal channel.Briefing.
func FetchQQNews(ctx context.Context, opts QQNewsOptions) (*channel.Briefing, error) {
	channelID, label := ResolveQQNewsChannel(opts.Channel)
	limit := opts.Limit
	if limit <= 0 {
		limit = 12
	}
	if limit > 20 {
		limit = 20
	}
	dedupeMode := strings.ToLower(strings.TrimSpace(opts.DedupeMode))
	if dedupeMode == "" {
		dedupeMode = "keep_top"
	}
	switch dedupeMode {
	case "keep_top", "prefer_new", "only_new":
	default:
		return nil, fmt.Errorf("unsupported dedupe mode %q (use keep_top, prefer_new, or only_new)", opts.DedupeMode)
	}

	endpoint := strings.TrimSpace(opts.Endpoint)
	if endpoint == "" {
		endpoint = defaultQQNewsEndpoint
	}
	cli := opts.HTTPClient
	if cli == nil {
		cli = &http.Client{Timeout: 12 * time.Second}
	}

	requestCount := limit + 6
	if requestCount < 18 {
		requestCount = 18
	}
	if requestCount > 30 {
		requestCount = 30
	}

	var apiResp qqNewsAPIResp
	var lastErr error
	backoffs := []time.Duration{0, 1 * time.Second, 2 * time.Second}
	for attempt, wait := range backoffs {
		if wait > 0 {
			timer := time.NewTimer(wait)
			select {
			case <-ctx.Done():
				timer.Stop()
				return nil, ctx.Err()
			case <-timer.C:
			}
		}
		respObj, err := fetchQQNewsOnce(ctx, cli, endpoint, channelID, requestCount)
		if err == nil {
			apiResp = respObj
			lastErr = nil
			break
		}
		lastErr = err
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if attempt == len(backoffs)-1 {
			return nil, fmt.Errorf("qqnews %s failed after %d attempts: %w", channelID, len(backoffs), lastErr)
		}
	}

	parsed := filterQQNewsEntries(apiResp.Data)
	if len(parsed) == 0 {
		return nil, fmt.Errorf("qqnews %s returned 0 valid articles", channelID)
	}

	// Optional cross-run state for IsNew badge and prefer_new/only_new dedupe.
	statePath := resolveQQNewsStatePath(opts.StatePath, channelID)
	var prevSeen map[string]bool
	var prevOrder []string
	hasBaseline := false
	if statePath != "" {
		if st, ok := loadQQNewsState(statePath); ok && len(st.SeenIDs) > 0 {
			hasBaseline = true
			prevOrder = st.SeenIDs
			prevSeen = make(map[string]bool, len(st.SeenIDs))
			for _, id := range st.SeenIDs {
				prevSeen[id] = true
			}
		}
	}

	if hasBaseline {
		for i := range parsed {
			key := qqNewsItemKey(parsed[i])
			if key != "" && !prevSeen[key] {
				parsed[i].IsNew = true
			}
		}
	}

	var selected []channel.BriefingItem
	switch dedupeMode {
	case "keep_top":
		selected = parsed
	case "prefer_new":
		var fresh, old []channel.BriefingItem
		for _, it := range parsed {
			if it.IsNew {
				fresh = append(fresh, it)
			} else {
				old = append(old, it)
			}
		}
		selected = append(fresh, old...)
	case "only_new":
		if !hasBaseline {
			selected = parsed
		} else {
			for _, it := range parsed {
				if it.IsNew {
					selected = append(selected, it)
				}
			}
		}
	}

	if len(selected) > limit {
		selected = selected[:limit]
	}

	if statePath != "" && len(selected) > 0 {
		updated := mergeQQNewsSeenIDs(prevOrder, selected, qqNewsMaxSeenHistory)
		_ = saveQQNewsState(statePath, qqNewsSeenState{
			SeenIDs:   updated,
			UpdatedAt: time.Now().UTC(),
		})
	}

	return &channel.Briefing{
		Title: label,
		Items: selected,
	}, nil
}

func fetchQQNewsOnce(ctx context.Context, cli *http.Client, endpoint, channelID string, itemCount int) (qqNewsAPIResp, error) {
	payload, err := json.Marshal(map[string]any{
		"base_req":       map[string]any{"from": "pc"},
		"forward":        "2",
		"flush_num":      1,
		"channel_id":     channelID,
		"item_count":     itemCount,
		"is_local_chlid": "0",
	})
	if err != nil {
		return qqNewsAPIResp{}, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(payload))
	if err != nil {
		return qqNewsAPIResp{}, err
	}
	req.Header.Set("Content-Type", "application/json;charset=UTF-8")
	req.Header.Set("Origin", "https://news.qq.com")
	req.Header.Set("Referer", "https://news.qq.com/")
	req.Header.Set("Accept", "application/json, text/plain, */*")
	req.Header.Set("User-Agent", qqNewsUserAgent)

	resp, err := cli.Do(req)
	if err != nil {
		return qqNewsAPIResp{}, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 2*1024*1024))
	if err != nil {
		return qqNewsAPIResp{}, err
	}
	if resp.StatusCode >= 400 {
		return qqNewsAPIResp{}, fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body[:min(len(body), 200)])))
	}
	var doc qqNewsAPIResp
	if err := json.Unmarshal(body, &doc); err != nil {
		return qqNewsAPIResp{}, fmt.Errorf("invalid JSON response: %w", err)
	}
	if doc.Code != 0 {
		return qqNewsAPIResp{}, fmt.Errorf("api code=%d msg=%s", doc.Code, strings.TrimSpace(doc.Msg))
	}
	return doc, nil
}

func filterQQNewsEntries(raw []qqNewsRawEntry) []channel.BriefingItem {
	seenID := make(map[string]bool, len(raw))
	seenTitle := make(map[string]bool, len(raw))
	out := make([]channel.BriefingItem, 0, len(raw))

	for _, x := range raw {
		artType := decodeRawScalar(x.ArticleType)
		// Skip aggregate / hot-picks placeholder cards (e.g. articletype=525 "热点精选" with nested sub_item).
		if artType == "525" || len(x.SubItem) > 0 {
			continue
		}
		title := strings.Join(strings.Fields(strings.TrimSpace(x.Title)), " ")
		if title == "" {
			continue
		}
		urlStr := resolveQQNewsURL(x)
		if urlStr == "" {
			continue
		}
		id := strings.TrimSpace(x.ID)
		if id != "" && seenID[id] {
			continue
		}
		titleKey := strings.ToLower(title)
		if seenTitle[titleKey] {
			continue
		}
		if id != "" {
			seenID[id] = true
		}
		seenTitle[titleKey] = true

		badge := ""
		if artType == "4" || artType == "56" || artType == "118" {
			badge = "视频"
		}
		summary := strings.Join(strings.Fields(strings.TrimSpace(x.Desc)), " ")
		if summary == title {
			summary = ""
		}
		if r := []rune(summary); len(r) > 120 {
			summary = string(r[:120]) + "…"
		}

		out = append(out, channel.BriefingItem{
			ID:      id,
			Title:   title,
			URL:     urlStr,
			Source:  strings.Join(strings.Fields(strings.TrimSpace(x.MediaInfo.ChlName)), " "),
			Time:    compactQQNewsTime(x.PublishTime),
			Summary: summary,
			Badge:   badge,
		})
	}
	return out
}

func decodeRawScalar(raw json.RawMessage) string {
	s := strings.TrimSpace(string(raw))
	s = strings.Trim(s, `"`)
	return strings.TrimSpace(s)
}

func resolveQQNewsURL(x qqNewsRawEntry) string {
	for _, cand := range []string{x.LinkInfo.URL, x.LinkInfo.ShareURL, x.LinkInfo.ShortURL, x.LinkInfo.OrgURL} {
		u := strings.TrimSpace(cand)
		if u == "" {
			continue
		}
		if strings.HasPrefix(u, "//") {
			u = "https:" + u
		} else if strings.HasPrefix(u, "http://") {
			u = "https://" + strings.TrimPrefix(u, "http://")
		}
		// Canonicalize new.qq.com/rain/a/ -> news.qq.com/rain/a/ (matches live Tencent News web URL).
		u = strings.Replace(u, "https://new.qq.com/rain/a/", "https://news.qq.com/rain/a/", 1)
		if strings.HasPrefix(u, "https://") {
			return u
		}
	}
	if id := strings.TrimSpace(x.ID); id != "" {
		return "https://news.qq.com/rain/a/" + id
	}
	return ""
}

func compactQQNewsTime(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	for _, layout := range []string{"2006-01-02 15:04:05", "2006-01-02 15:04", time.RFC3339} {
		if t, err := time.Parse(layout, s); err == nil {
			return t.Format("01-02 15:04")
		}
	}
	return s
}

func qqNewsItemKey(it channel.BriefingItem) string {
	if it.ID != "" {
		return it.ID
	}
	return strings.ToLower(strings.TrimSpace(it.Title))
}

func resolveQQNewsStatePath(raw, channelID string) string {
	s := strings.TrimSpace(raw)
	if strings.EqualFold(s, "none") || strings.EqualFold(s, "off") {
		return ""
	}
	if s != "" {
		return s
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return ""
	}
	return filepath.Join(home, ".cache", "albedo_qqnews_"+channelID+".json")
}

func loadQQNewsState(path string) (qqNewsSeenState, bool) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return qqNewsSeenState{}, false
	}
	var st qqNewsSeenState
	if err := json.Unmarshal(raw, &st); err != nil {
		return qqNewsSeenState{}, false
	}
	return st, true
}

func saveQQNewsState(path string, st qqNewsSeenState) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	data, err := json.Marshal(st)
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func mergeQQNewsSeenIDs(prev []string, items []channel.BriefingItem, maxKeep int) []string {
	seen := make(map[string]bool, len(prev)+len(items))
	out := make([]string, 0, len(prev)+len(items))
	for _, it := range items {
		k := qqNewsItemKey(it)
		if k != "" && !seen[k] {
			seen[k] = true
			out = append(out, k)
		}
	}
	for _, k := range prev {
		if k != "" && !seen[k] {
			seen[k] = true
			out = append(out, k)
		}
	}
	if maxKeep > 0 && len(out) > maxKeep {
		out = out[:maxKeep]
	}
	return out
}
