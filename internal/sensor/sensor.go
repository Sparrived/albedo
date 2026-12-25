package sensor

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
)

// Runner runs configured HTTP poll sensors and optional webhook ingress,
// turning real-world changes into unified core.Event notifications.
type Runner struct {
	cfg    config.SensorsConfig
	being  *core.Being
	logger *slog.Logger
}

// NewRunner constructs a world sensor runner.
func NewRunner(cfg config.SensorsConfig, being *core.Being, logger *slog.Logger) *Runner {
	if logger == nil {
		logger = slog.Default()
	}
	return &Runner{cfg: cfg, being: being, logger: logger}
}

// Start launches all configured pollers, RSS/Atom feed poller, and webhook listener in background goroutines.
func (r *Runner) Start(ctx context.Context) {
	for _, poll := range r.cfg.Polls {
		p := poll
		go r.runPoller(ctx, p)
	}
	if r.cfg.FeedPollMinutes > 0 {
		go r.runFeedPoller(ctx)
	}
	if strings.TrimSpace(r.cfg.WebhookListen) != "" {
		go r.runWebhookServer(ctx)
	}
}

func (r *Runner) runFeedPoller(ctx context.Context) {
	interval := time.Duration(r.cfg.FeedPollMinutes) * time.Minute
	if interval < 15*time.Minute {
		interval = 15 * time.Minute
	}
	// Short initial delay so startup stays instant.
	select {
	case <-ctx.Done():
		return
	case <-time.After(10 * time.Second):
	}
	pollOnce := func() {
		started := time.Now()
		added, errs := FetchAllFeeds(ctx, r.being.Workspace, r.being.Store)
		durMs := time.Since(started).Milliseconds()
		if len(errs) > 0 {
			r.logger.Warn("world feed poll finished with errors", "new_items", added, "errors", len(errs), "details", strings.Join(errs, "; "))
			r.being.RecordAuditEventDetail(memory.AuditEvent{
				Category:   "sensor",
				Action:     "feed_poll",
				Target:     "feeds",
				Status:     "error",
				DurationMs: durMs,
				Summary:    fmt.Sprintf("feed poll: %d new, %d errors", added, len(errs)),
			}, map[string]any{"new_items": added, "errors": errs})
		} else if added > 0 {
			r.logger.Info("world feed poll finished", "new_items", added, "errors", 0)
			r.being.RecordAuditEventDetail(memory.AuditEvent{
				Category:   "sensor",
				Action:     "feed_poll",
				Target:     "feeds",
				Status:     "ok",
				DurationMs: durMs,
				Summary:    fmt.Sprintf("feed poll: %d new items", added),
			}, map[string]any{"new_items": added})
		}
	}
	pollOnce()
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			pollOnce()
		}
	}
}

func (r *Runner) runPoller(ctx context.Context, poll config.PollSensor) {
	interval := time.Duration(poll.IntervalSeconds) * time.Second
	if interval < 30*time.Second {
		interval = 5 * time.Minute
	}
	lastHash := ""
	r.logger.Info("world poll sensor started", "name", poll.Name, "interval", interval)

	check := func() {
		reqCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
		defer cancel()
		req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, poll.URL, nil)
		if err != nil {
			return
		}
		for k, v := range poll.Headers {
			req.Header.Set(k, v)
		}
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			r.logger.Debug("poll sensor failed", "name", poll.Name, "err", err)
			return
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
		if err != nil || resp.StatusCode >= 400 {
			return
		}
		sum := sha256.Sum256(body)
		hash := hex.EncodeToString(sum[:])
		if lastHash == "" {
			// Baseline snapshot stays silent to avoid noise on startup.
			lastHash = hash
			return
		}
		if hash == lastHash {
			return
		}
		lastHash = hash
		snippet := strings.TrimSpace(string(body))
		if len([]rune(snippet)) > 1500 {
			snippet = string([]rune(snippet)[:1500]) + "\n...(已截断)"
		}
		evID := fmt.Sprintf("sensor:%s:%s", poll.Name, hash[:12])
		r.being.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:  evID,
			Category: "sensor",
			Action:   "poll_change",
			Channel:  "internal",
			Target:   poll.Name,
			Status:   "ok",
			Summary:  fmt.Sprintf("poll sensor %s changed (hash=%s)", poll.Name, hash[:12]),
		}, map[string]any{"url": poll.URL, "hash": hash[:12], "bytes": len(body)})
		r.being.Submit(core.Event{
			ID:        evID,
			Source:    "sensor:" + poll.Name,
			Channel:   "internal",
			Actor:     core.Actor{ID: poll.Name, Name: poll.Name},
			Kind:      "world_change",
			Content:   fmt.Sprintf("监听源「%s」(%s) 发生了变化：\n%s", poll.Name, poll.Description, snippet),
			Timestamp: time.Now().UTC(),
			Meta:      map[string]any{"parent_trace_id": evID, "root_trace_id": evID},
		})
	}

	check()
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			check()
		}
	}
}

func (r *Runner) runWebhookServer(ctx context.Context) {
	mux := http.NewServeMux()
	mux.HandleFunc("/event", func(w http.ResponseWriter, req *http.Request) {
		if req.Method != http.MethodPost {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		if secret := strings.TrimSpace(r.cfg.WebhookSecret); secret != "" {
			if req.Header.Get("Authorization") != "Bearer "+secret {
				r.being.RecordAuditEventDetail(memory.AuditEvent{
					Category: "sensor",
					Action:   "webhook_rejected",
					Target:   "/event",
					Status:   "denied",
					Summary:  "webhook unauthorized",
				}, map[string]any{"remote": req.RemoteAddr})
				http.Error(w, "unauthorized", http.StatusUnauthorized)
				return
			}
		}
		var payload struct {
			Source    string `json:"source"`
			Channel   string `json:"channel"`
			Kind      string `json:"kind"`
			Content   string `json:"content"`
			IsMaster  bool   `json:"is_master"`
			ActorID   string `json:"actor_id"`
			ActorName string `json:"actor_name"`
			Addressed bool   `json:"addressed"`
		}
		if err := json.NewDecoder(io.LimitReader(req.Body, 64*1024)).Decode(&payload); err != nil || strings.TrimSpace(payload.Content) == "" {
			r.being.RecordAuditEventDetail(memory.AuditEvent{
				Category: "sensor",
				Action:   "webhook_rejected",
				Target:   "/event",
				Status:   "error",
				Summary:  "webhook invalid payload",
			}, map[string]any{"remote": req.RemoteAddr})
			http.Error(w, "invalid payload", http.StatusBadRequest)
			return
		}
		src := strings.TrimSpace(payload.Source)
		if src == "" {
			src = "webhook"
		}
		ch := strings.TrimSpace(payload.Channel)
		if ch == "" {
			ch = "internal"
		}
		kind := strings.TrimSpace(payload.Kind)
		if kind == "" {
			kind = "world_change"
		}
		actorID := strings.TrimSpace(payload.ActorID)
		if actorID == "" {
			actorID = src
		}
		actorName := strings.TrimSpace(payload.ActorName)
		if actorName == "" {
			actorName = src
		}
		evID := fmt.Sprintf("webhook:%d", time.Now().UnixNano())
		parentTrace := strings.TrimSpace(req.Header.Get("X-Albedo-Trace-Id"))
		rootTrace := strings.TrimSpace(req.Header.Get("X-Albedo-Root-Trace-Id"))
		if rootTrace == "" {
			if parentTrace != "" {
				rootTrace = parentTrace
			} else {
				rootTrace = evID
			}
		}
		r.being.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:       evID,
			ParentTraceID: parentTrace,
			RootTraceID:   rootTrace,
			Category:      "sensor",
			Action:        "webhook_received",
			Channel:       ch,
			ActorID:       actorID,
			ActorName:     actorName,
			Target:        "sensor:" + src,
			Status:        "ok",
			Summary:       memory.SanitizeAuditText(strings.TrimSpace(payload.Content), 200),
		}, map[string]any{"kind": kind, "addressed": payload.Addressed, "is_master": payload.IsMaster})
		r.being.Submit(core.Event{
			ID:              evID,
			Source:          "sensor:" + src,
			Channel:         ch,
			Actor:           core.Actor{ID: actorID, Name: actorName, IsMaster: payload.IsMaster},
			Kind:            kind,
			Content:         strings.TrimSpace(payload.Content),
			AddressedToSelf: payload.Addressed,
			Timestamp:       time.Now().UTC(),
			Meta:            map[string]any{"parent_trace_id": evID, "root_trace_id": rootTrace},
		})
		w.WriteHeader(http.StatusAccepted)
		_, _ = w.Write([]byte(`{"ok":true}`))
	})

	srv := &http.Server{Addr: r.cfg.WebhookListen, Handler: mux}
	go func() {
		<-ctx.Done()
		shutCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutCtx)
	}()
	r.logger.Info("world webhook sensor listening", "addr", r.cfg.WebhookListen)
	if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
		r.logger.Error("webhook sensor stopped", "err", err)
	}
}
