package core

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/memory"
)

type slashRoute struct {
	prefixes []string
	endpoint string
	headers  map[string]string
}

type slashResponse struct {
	Handled        bool     `json:"handled"`
	Text           string   `json:"text"`
	Images         []string `json:"images"`
	HistorySummary string   `json:"history_summary"`
}

// RegisterSlashRoute registers a zero-LLM direct HTTP fast-path for explicit slash commands
// (e.g. /抽卡, /图鉴) backed by a sidecar MCP server.
func (b *Being) RegisterSlashRoute(prefixes []string, endpoint string, headers map[string]string) {
	ep := strings.TrimSpace(endpoint)
	if ep == "" || len(prefixes) == 0 {
		return
	}
	cleaned := make([]string, 0, len(prefixes))
	for _, p := range prefixes {
		if s := strings.ToLower(strings.TrimSpace(p)); s != "" {
			cleaned = append(cleaned, s)
		}
	}
	if len(cleaned) == 0 {
		return
	}
	hdrCopy := make(map[string]string, len(headers))
	for k, v := range headers {
		hdrCopy[k] = v
	}
	b.slashMu.Lock()
	b.slashRoutes = append(b.slashRoutes, slashRoute{
		prefixes: cleaned,
		endpoint: ep,
		headers:  hdrCopy,
	})
	b.slashMu.Unlock()
}

func (b *Being) matchSlashRoute(content string) (slashRoute, bool) {
	trimmed := strings.TrimSpace(content)
	if trimmed == "" {
		return slashRoute{}, false
	}
	lower := strings.ToLower(trimmed)
	b.slashMu.RLock()
	defer b.slashMu.RUnlock()
	for _, rt := range b.slashRoutes {
		for _, pfx := range rt.prefixes {
			if lower == pfx {
				return rt, true
			}
			if strings.HasPrefix(lower, pfx) {
				rest := lower[len(pfx):]
				if len(rest) > 0 && (rest[0] == ' ' || rest[0] == '\t' || rest[0] == '\n') {
					return rt, true
				}
			}
		}
	}
	return slashRoute{}, false
}

// handleSlashAsync executes a matched slash command outside the single-writer main loop
// so /抽卡 /图鉴 etc. stay instant even while the Being is busy with a multi-step turn.
func (b *Being) handleSlashAsync(ev Event) {
	b.persistEvents([]Event{ev})
	if b.tryHandleSlash(b.baseContext(), ev) {
		return
	}
	// Sidecar declined or failed transiently: fall back to the normal batch queue.
	b.enqueueBatch([]Event{ev})
}

func (b *Being) tryHandleSlash(ctx context.Context, ev Event) bool {
	rt, ok := b.matchSlashRoute(ev.Content)
	if !ok {
		return false
	}
	ch, found := b.ChannelFor(ev.Channel)
	if !found {
		return false
	}

	reqBody, _ := json.Marshal(map[string]string{"text": strings.TrimSpace(ev.Content)})
	reqCtx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(reqCtx, http.MethodPost, rt.endpoint, bytes.NewReader(reqBody))
	if err != nil {
		b.Logger.Warn("slash fast-path request build failed", "endpoint", rt.endpoint, "err", err)
		return false
	}
	req.Header.Set("Content-Type", "application/json")
	for k, v := range rt.headers {
		req.Header.Set(k, v)
	}
	masterFlag := "false"
	if ev.Actor.IsMaster {
		masterFlag = "true"
	}
	req.Header.Set("X-Albedo-Master", masterFlag)
	req.Header.Set("X-Albedo-Channel", ev.Channel)
	req.Header.Set("X-Albedo-Actor-Id", ev.Actor.ID)
	req.Header.Set("X-Albedo-Actor", url.QueryEscape(ev.Actor.Name))

	cli := &http.Client{Timeout: 45 * time.Second}
	resp, err := cli.Do(req)
	if err != nil {
		b.Logger.Warn("slash fast-path http failed", "endpoint", rt.endpoint, "err", err)
		return false
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 256*1024))
	if err != nil || resp.StatusCode >= 400 {
		b.Logger.Warn("slash fast-path error response", "status", resp.StatusCode, "err", err)
		return false
	}

	var out slashResponse
	if err := json.Unmarshal(raw, &out); err != nil || !out.Handled {
		return false
	}

	resolvedImages := make([]string, 0, len(out.Images))
	absHome, _ := filepath.Abs(b.Config.HomeDir)
	for _, img := range out.Images {
		p := strings.TrimSpace(img)
		if p == "" {
			continue
		}
		if strings.HasPrefix(p, "~/") || strings.HasPrefix(p, `~\`) {
			p = filepath.Join(absHome, p[2:])
		} else if !filepath.IsAbs(p) {
			p = filepath.Join(absHome, p)
		}
		absP, err := filepath.Abs(p)
		if err != nil || (absP != absHome && !strings.HasPrefix(absP, absHome+string(filepath.Separator))) {
			continue
		}
		if _, err := os.Stat(absP); err == nil {
			resolvedImages = append(resolvedImages, absP)
		}
	}

	text := strings.TrimSpace(out.Text)
	if text == "" && len(resolvedImages) == 0 {
		return true
	}

	if _, err := ch.Send(ctx, channel.OutgoingMessage{
		Channel:    ev.Channel,
		Text:       text,
		ImagePaths: resolvedImages,
		ReplyToID:  ev.PlatformMsgID,
	}); err != nil {
		b.Logger.Warn("slash fast-path send failed", "channel", ev.Channel, "err", err)
		return true
	}

	summary := strings.TrimSpace(out.HistorySummary)
	if summary == "" {
		summary = text
		if len(resolvedImages) > 0 {
			if summary != "" {
				summary += " "
			}
			summary += fmt.Sprintf("[发了 %d 张图]", len(resolvedImages))
		}
	}
	_ = b.Store.AppendEvent(memory.HistoryEntry{
		ID:        fmt.Sprintf("slash-%d", time.Now().UnixNano()),
		Source:    ch.Name(),
		Channel:   ev.Channel,
		Role:      "assistant",
		ActorID:   "self",
		ActorName: b.Config.Name,
		Kind:      "message",
		Content:   summary,
		Timestamp: time.Now().UTC(),
	})
	b.Logger.Info("slash fast-path handled", "channel", ev.Channel, "cmd", truncate(ev.Content, 32), "images", len(resolvedImages))
	return true
}
