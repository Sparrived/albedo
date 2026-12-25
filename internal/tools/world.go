package tools

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"html"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
	"github.com/Sparrived/albedo/internal/sensor"
)

// ---------------------------------------------------------------------------
// browse_world_feed
// ---------------------------------------------------------------------------

type browseWorldFeedTool struct{}

func (t *browseWorldFeedTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "browse_world_feed",
			Description: "翻看你订阅的世界动态（RSS / Atom / GitHub Releases 等新内容）。看到感兴趣的可以接着用 web_fetch 细读，没兴趣直接略过。",
			Parameters: schema(map[string]any{
				"only_unread": map[string]any{"type": "boolean", "description": "是否只看未读（默认 true）"},
				"limit":       map[string]any{"type": "integer", "description": "最多返回条数（默认 15，最大 30）"},
				"mark_read":   map[string]any{"type": "boolean", "description": "翻完后是否标为已读（默认 true）"},
			}),
		},
	}
}

func (t *browseWorldFeedTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	args := struct {
		OnlyUnread *bool `json:"only_unread"`
		Limit      int   `json:"limit"`
		MarkRead   *bool `json:"mark_read"`
	}{}
	_ = json.Unmarshal(raw, &args)
	onlyUnread := true
	if args.OnlyUnread != nil {
		onlyUnread = *args.OnlyUnread
	}
	markRead := true
	if args.MarkRead != nil {
		markRead = *args.MarkRead
	}
	limit := args.Limit
	if limit <= 0 || limit > 30 {
		limit = 15
	}

	items, err := tc.Being.Store.ListFeedItems(onlyUnread, limit)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	if len(items) == 0 {
		if onlyUnread {
			return core.ToolResult{Output: "桌上目前没有未读的新订阅内容。你可以传 only_unread=false 看看之前的，或者用 manage_subscriptions(action=refresh) 立刻刷新一下。"}
		}
		return core.ToolResult{Output: "目前还没有任何订阅条目；可以先用 manage_subscriptions 添加你感兴趣的 RSS/Atom 源。"}
	}

	loc := tc.Being.Config.Location()
	var lines []string
	var ids []string
	for _, it := range items {
		ids = append(ids, it.ID)
		ts := it.FetchedAt
		if !it.PublishedAt.IsZero() {
			ts = it.PublishedAt
		}
		line := fmt.Sprintf("- [%s | %s] %s", it.Source, ts.In(loc).Format("01-02 15:04"), it.Title)
		if it.Link != "" {
			line += "\n  链接: " + it.Link
		}
		if it.Summary != "" {
			line += "\n  摘要: " + it.Summary
		}
		lines = append(lines, line)
	}
	if markRead {
		_ = tc.Being.Store.MarkFeedRead(ids)
	}
	return core.ToolResult{Output: strings.Join(lines, "\n")}
}

// ---------------------------------------------------------------------------
// manage_subscriptions
// ---------------------------------------------------------------------------

type manageSubscriptionsTool struct{}

func (t *manageSubscriptionsTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "manage_subscriptions",
			Description: "管理你自己在关注的外部 RSS / Atom / GitHub Releases 订阅源（保存在 memory/subscriptions.yaml）。你可以按兴趣随时增删源或手动刷新。",
			Parameters: schema(map[string]any{
				"action": map[string]any{"type": "string", "enum": []string{"list", "add", "remove", "refresh"}, "description": "操作类型：list / add / remove / refresh"},
				"name":   map[string]any{"type": "string", "description": "add 或 remove 时的订阅名称"},
				"url":    map[string]any{"type": "string", "description": "add 时的 RSS/Atom URL（GitHub 仓库发布页可直接填 https://github.com/owner/repo/releases.atom）"},
				"tags":   map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选标签列表"},
			}, "action"),
		},
	}
}

func (t *manageSubscriptionsTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Action string   `json:"action"`
		Name   string   `json:"name"`
		URL    string   `json:"url"`
		Tags   []string `json:"tags"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	action := strings.ToLower(strings.TrimSpace(args.Action))
	subs, err := tc.Being.Workspace.LoadSubscriptions()
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}

	switch action {
	case "list":
		if len(subs) == 0 {
			return core.ToolResult{Output: "还没有订阅任何外部源。"}
		}
		var lines []string
		for _, s := range subs {
			tagStr := ""
			if len(s.Tags) > 0 {
				tagStr = " [" + strings.Join(s.Tags, ", ") + "]"
			}
			lines = append(lines, fmt.Sprintf("- %s%s: %s", s.Name, tagStr, s.URL))
		}
		return core.ToolResult{Output: strings.Join(lines, "\n")}

	case "add":
		name := strings.TrimSpace(args.Name)
		u := strings.TrimSpace(args.URL)
		if name == "" || (!strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://")) {
			return core.ToolResult{Output: "add 需要合法的 name 和 http(s):// url", IsError: true}
		}
		for i, s := range subs {
			if strings.EqualFold(s.Name, name) || s.URL == u {
				subs[i] = memory.Subscription{Name: name, URL: u, Tags: args.Tags}
				if err := tc.Being.Workspace.SaveSubscriptions(subs); err != nil {
					return core.ToolResult{Output: err.Error(), IsError: true}
				}
				return core.ToolResult{Output: fmt.Sprintf("已更新订阅「%s」。", name)}
			}
		}
		subs = append(subs, memory.Subscription{Name: name, URL: u, Tags: args.Tags})
		if err := tc.Being.Workspace.SaveSubscriptions(subs); err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		added, errs := sensor.FetchAllFeeds(ctx, tc.Being.Workspace, tc.Being.Store)
		msg := fmt.Sprintf("已添加订阅「%s」，顺手拉取到 %d 条新内容。", name, added)
		if len(errs) > 0 {
			msg += "（部分源拉取报错: " + strings.Join(errs, "; ") + "）"
		}
		return core.ToolResult{Output: msg}

	case "remove":
		name := strings.TrimSpace(args.Name)
		u := strings.TrimSpace(args.URL)
		var kept []memory.Subscription
		removed := false
		for _, s := range subs {
			if (name != "" && strings.EqualFold(s.Name, name)) || (u != "" && s.URL == u) {
				removed = true
				continue
			}
			kept = append(kept, s)
		}
		if !removed {
			return core.ToolResult{Output: "没有找到对应的订阅源", IsError: true}
		}
		if err := tc.Being.Workspace.SaveSubscriptions(kept); err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: "已取消该订阅。"}

	case "refresh":
		added, errs := sensor.FetchAllFeeds(ctx, tc.Being.Workspace, tc.Being.Store)
		msg := fmt.Sprintf("刷新完成，新增 %d 条未读内容。", added)
		if len(errs) > 0 {
			msg += "\n失败源: " + strings.Join(errs, "; ")
		}
		return core.ToolResult{Output: msg}

	default:
		return core.ToolResult{Output: "未知 action，请使用 list / add / remove / refresh", IsError: true}
	}
}

// ---------------------------------------------------------------------------
// web_search (Tavily API primary -> SearXNG JSON -> DuckDuckGo HTML fallback)
// ---------------------------------------------------------------------------

const tavilySearchURL = "https://api.tavily.com/search"

type webSearchTool struct{}

func (t *webSearchTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "web_search",
			Description: "在互联网上搜索实时信息、资料、新闻或文档，返回快速摘要、标题、链接与正文片段。支持单条 query 或用 queries 一次并发搜最多 4 个关键词。",
			Parameters: schema(map[string]any{
				"query":   map[string]any{"type": "string", "description": "单条搜索关键词（与 queries 二选一）"},
				"queries": map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：批量并发搜索的关键词列表（最多 4 条），比连续多轮搜快得多"},
				"limit":   map[string]any{"type": "integer", "description": "每条搜索返回结果条数（默认 6，最大 12）"},
			}),
		},
	}
}

type searchHit struct {
	Title   string
	URL     string
	Snippet string
}

func (t *webSearchTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Query   string   `json:"query"`
		Queries []string `json:"queries"`
		Limit   int      `json:"limit"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	var qs []string
	if q := strings.TrimSpace(args.Query); q != "" {
		qs = append(qs, q)
	}
	for _, q := range args.Queries {
		if q = strings.TrimSpace(q); q != "" {
			qs = append(qs, q)
		}
	}
	if len(qs) == 0 {
		return core.ToolResult{Output: "query 或 queries 不能为空", IsError: true}
	}
	if len(qs) > 4 {
		qs = qs[:4]
	}
	limit := args.Limit
	if limit <= 0 || limit > 12 {
		limit = 6
	}

	reqCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()

	runOne := func(q string) (string, []searchHit, error) {
		cfg := tc.Being.Config
		if cfg.Sensors.TavilyViaAMKR {
			base := strings.TrimRight(strings.TrimSpace(cfg.LLM.BaseURL), "/")
			key := strings.TrimSpace(cfg.LLM.APIKey)
			if base == "" || key == "" {
				return "", nil, fmt.Errorf("AMKR search requires a base URL and inference key")
			}
			return searchTavilyWithAnswer(reqCtx, base+"/search", key, q, limit)
		}
		if key := strings.TrimSpace(cfg.Sensors.TavilyAPIKey); key != "" {
			return searchTavilyWithAnswer(reqCtx, tavilySearchURL, key, q, limit)
		}
		if ep := strings.TrimSpace(tc.Being.Config.Sensors.SearchEndpoint); ep != "" {
			h, err := searchSearXNG(reqCtx, ep, q, limit)
			return "", h, err
		}
		h, err := searchDuckDuckGoHTML(reqCtx, q, limit)
		return "", h, err
	}

	maxOutBytes := 9000
	if tc != nil && tc.Runner == "subtask" {
		maxOutBytes = 7000
	}

	formatResult := func(answer string, hits []searchHit, seenURL map[string]bool) string {
		var lines []string
		if ans := trimSearchSnippet(answer, 400); ans != "" {
			lines = append(lines, "【快速摘要】"+ans)
		}
		idx := 0
		for _, h := range hits {
			key := normalizeSearchURL(h.URL)
			if seenURL != nil && key != "" && seenURL[key] {
				continue
			}
			if seenURL != nil && key != "" {
				seenURL[key] = true
			}
			idx++
			entry := fmt.Sprintf("%d. %s\n   %s", idx, h.Title, h.URL)
			if sn := trimSearchSnippet(h.Snippet, 320); sn != "" {
				entry += "\n   " + sn
			}
			lines = append(lines, entry)
		}
		if len(lines) == 0 {
			return "没有搜到直接匹配的新结果，可以换个关键词试试。"
		}
		return strings.Join(lines, "\n")
	}

	if len(qs) == 1 {
		ans, hits, err := runOne(qs[0])
		if err != nil {
			return core.ToolResult{Output: "搜索失败: " + err.Error(), IsError: true}
		}
		out := formatResult(ans, hits, nil)
		if truncated, ok := core.TruncateUTF8Head(out, maxOutBytes); ok {
			out = truncated + "\n...(搜索结果已截断)"
		}
		return core.ToolResult{Output: out}
	}

	type batchRes struct {
		ans  string
		hits []searchHit
		err  error
	}
	results := make([]batchRes, len(qs))
	var wg sync.WaitGroup
	for i, q := range qs {
		idx, query := i, q
		wg.Add(1)
		go func() {
			defer wg.Done()
			ans, hits, err := runOne(query)
			results[idx] = batchRes{ans: ans, hits: hits, err: err}
		}()
	}
	wg.Wait()

	seenURL := make(map[string]bool)
	sections := make([]string, len(qs))
	for i, q := range qs {
		r := results[i]
		if r.err != nil {
			sections[i] = fmt.Sprintf("### 搜索：%s\n搜索失败: %v", q, r.err)
			continue
		}
		sections[i] = fmt.Sprintf("### 搜索：%s\n%s", q, formatResult(r.ans, r.hits, seenURL))
	}
	out := strings.Join(sections, "\n\n")
	if truncated, ok := core.TruncateUTF8Head(out, maxOutBytes); ok {
		out = truncated + "\n...(批量搜索结果已去重并截断)"
	}
	return core.ToolResult{Output: out}
}

func trimSearchSnippet(s string, maxRunes int) string {
	s = strings.TrimSpace(multiSpaceRe.ReplaceAllString(s, " "))
	if maxRunes > 0 {
		if runes := []rune(s); len(runes) > maxRunes {
			return string(runes[:maxRunes]) + "…"
		}
	}
	return s
}

func normalizeSearchURL(raw string) string {
	u := strings.TrimSpace(strings.ToLower(raw))
	u = strings.TrimRight(u, "/")
	return u
}

func searchTavilyWithAnswer(ctx context.Context, endpoint, apiKey, query string, limit int) (string, []searchHit, error) {
	if limit <= 0 {
		limit = 5
	}
	if limit > 10 {
		limit = 10
	}
	payload, err := json.Marshal(map[string]any{
		"query":          query,
		"topic":          "general",
		"search_depth":   "basic",
		"max_results":    limit,
		"include_answer": true,
	})
	if err != nil {
		return "", nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(payload))
	if err != nil {
		return "", nil, err
	}
	req.Header.Set("Authorization", "Bearer "+apiKey)
	req.Header.Set("Content-Type", "application/json")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return "", nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return "", nil, fmt.Errorf("tavily HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}
	var doc struct {
		Answer  string `json:"answer"`
		Results []struct {
			Title   string `json:"title"`
			URL     string `json:"url"`
			Content string `json:"content"`
		} `json:"results"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 512*1024)).Decode(&doc); err != nil {
		return "", nil, err
	}
	hits := make([]searchHit, 0, len(doc.Results))
	for _, r := range doc.Results {
		if len(hits) >= limit {
			break
		}
		snippet := trimSearchSnippet(r.Content, 320)
		hits = append(hits, searchHit{
			Title:   strings.TrimSpace(r.Title),
			URL:     strings.TrimSpace(r.URL),
			Snippet: snippet,
		})
	}
	answer := strings.TrimSpace(multiSpaceRe.ReplaceAllString(doc.Answer, " "))
	return answer, hits, nil
}

func searchSearXNG(ctx context.Context, endpoint, query string, limit int) ([]searchHit, error) {
	u := strings.TrimRight(endpoint, "/") + "/search?format=json&q=" + url.QueryEscape(query)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return nil, err
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return nil, fmt.Errorf("searxng HTTP %d", resp.StatusCode)
	}
	var doc struct {
		Results []struct {
			Title   string `json:"title"`
			URL     string `json:"url"`
			Content string `json:"content"`
		} `json:"results"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 512*1024)).Decode(&doc); err != nil {
		return nil, err
	}
	var hits []searchHit
	for _, r := range doc.Results {
		if len(hits) >= limit {
			break
		}
		hits = append(hits, searchHit{
			Title:   strings.TrimSpace(r.Title),
			URL:     strings.TrimSpace(r.URL),
			Snippet: strings.TrimSpace(r.Content),
		})
	}
	return hits, nil
}

var (
	ddgLinkRe    = regexp.MustCompile(`(?is)<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>`)
	ddgSnippetRe = regexp.MustCompile(`(?is)<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>|<div[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</div>`)
)

func searchDuckDuckGoHTML(ctx context.Context, query string, limit int) ([]searchHit, error) {
	u := "https://html.duckduckgo.com/html/?q=" + url.QueryEscape(query)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return nil, fmt.Errorf("search HTTP %d", resp.StatusCode)
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
	if err != nil {
		return nil, err
	}
	return ParseDuckDuckGoHTML(string(raw), limit), nil
}

// ParseDuckDuckGoHTML extracts search hits from DuckDuckGo's lightweight HTML page.
func ParseDuckDuckGoHTML(page string, limit int) []searchHit {
	linkMatches := ddgLinkRe.FindAllStringSubmatch(page, limit)
	snipMatches := ddgSnippetRe.FindAllStringSubmatch(page, limit)
	hits := make([]searchHit, 0, len(linkMatches))
	for i, m := range linkMatches {
		href := html.UnescapeString(m[1])
		if parsed, err := url.Parse(href); err == nil {
			if uddg := parsed.Query().Get("uddg"); uddg != "" {
				href = uddg
			}
		}
		title := stripHTMLInline(m[2])
		snippet := ""
		if i < len(snipMatches) {
			rawSnip := snipMatches[i][1]
			if rawSnip == "" {
				rawSnip = snipMatches[i][2]
			}
			snippet = stripHTMLInline(rawSnip)
		}
		if title != "" && href != "" {
			hits = append(hits, searchHit{Title: title, URL: href, Snippet: snippet})
		}
	}
	return hits
}

func stripHTMLInline(s string) string {
	s = htmlTagRe.ReplaceAllString(s, " ")
	s = html.UnescapeString(s)
	return strings.TrimSpace(multiSpaceRe.ReplaceAllString(s, " "))
}
