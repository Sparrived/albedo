package channel

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// BriefingItem is one structured entry inside a Briefing Card + Link Forward delivery.
type BriefingItem struct {
	Title   string `json:"title"`
	URL     string `json:"url,omitempty"`
	Source  string `json:"source,omitempty"`
	Time    string `json:"time,omitempty"`
	Summary string `json:"summary,omitempty"`
	Badge   string `json:"badge,omitempty"`
	IsNew   bool   `json:"is_new,omitempty"`
	ID      string `json:"id,omitempty"`
}

// Briefing is the universal structured digest payload used by built-in fetchers and
// external scripts to render a clean Albedo Briefing Card PNG + a link-bearing forward message.
type Briefing struct {
	Title    string         `json:"title"`
	Subtitle string         `json:"subtitle,omitempty"`
	Footer   string         `json:"footer,omitempty"`
	Items    []BriefingItem `json:"items"`
}

// Normalize trims fields and drops empty-title entries, returning a clean copy.
func (b Briefing) Normalize() Briefing {
	out := Briefing{
		Title:    strings.TrimSpace(b.Title),
		Subtitle: strings.TrimSpace(b.Subtitle),
		Footer:   strings.TrimSpace(b.Footer),
	}
	if out.Title == "" {
		out.Title = "快讯速递"
	}
	for _, it := range b.Items {
		title := collapseSpaces(it.Title)
		if title == "" {
			continue
		}
		out.Items = append(out.Items, BriefingItem{
			Title:   title,
			URL:     strings.TrimSpace(it.URL),
			Source:  collapseSpaces(it.Source),
			Time:    collapseSpaces(it.Time),
			Summary: collapseSpaces(it.Summary),
			Badge:   collapseSpaces(it.Badge),
			IsNew:   it.IsNew,
			ID:      strings.TrimSpace(it.ID),
		})
	}
	return out
}

// ParseBriefingJSON decodes a Briefing from raw JSON text (tolerating leading/trailing whitespace
// or a single JSON object emitted after log lines on stdout).
func ParseBriefingJSON(raw string) (*Briefing, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return nil, fmt.Errorf("empty briefing JSON")
	}
	var b Briefing
	if err := json.Unmarshal([]byte(trimmed), &b); err != nil {
		// Tolerate leading diagnostic lines if the JSON object starts on a later line.
		if idx := strings.IndexByte(trimmed, '{'); idx > 0 {
			if err2 := json.Unmarshal([]byte(trimmed[idx:]), &b); err2 == nil {
				norm := b.Normalize()
				return &norm, nil
			}
		}
		return nil, fmt.Errorf("parse briefing JSON: %w", err)
	}
	norm := b.Normalize()
	return &norm, nil
}

// FormatHistorySummary renders a compact, lossless assistant history record containing
// every item's number, title, source, and URL so the being always remembers exactly what
// was delivered (and can answer follow-ups like "看看第 9 条" or search_history days later).
func (b Briefing) FormatHistorySummary(now time.Time, taskID string) string {
	norm := b.Normalize()
	var sb strings.Builder
	stamp := now.Format("15:04")
	if strings.TrimSpace(taskID) != "" {
		fmt.Fprintf(&sb, "[自动推送快讯小卡片+带链接合并转发 · %s（%s，共 %d 条，任务 %s）]", norm.Title, stamp, len(norm.Items), strings.TrimSpace(taskID))
	} else {
		fmt.Fprintf(&sb, "[已发送快讯小卡片+带链接合并转发 · %s（%s，共 %d 条）]", norm.Title, stamp, len(norm.Items))
	}
	for i, it := range norm.Items {
		fmt.Fprintf(&sb, "\n%02d. %s", i+1, it.Title)
		if it.Source != "" {
			sb.WriteString(" — " + it.Source)
		}
		if it.URL != "" {
			sb.WriteString(" (" + it.URL + ")")
		}
	}
	return sb.String()
}

func collapseSpaces(s string) string {
	return strings.Join(strings.Fields(strings.TrimSpace(s)), " ")
}
