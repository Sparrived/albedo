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
		added, errs := FetchAllFeeds(ctx, r.being.Workspace, r.being.Store)
		if len(errs) > 0 {
			r.logger.Warn("world feed poll finished with errors", "new_items", added, "errors", len(errs), "details", strings.Join(errs, "; "))
		} else if added > 0 {
			r.logger.Info("world feed poll finished", "new_items", added, "errors", 0)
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
		r.being.Submit(core.Event{
			ID:        fmt.Sprintf("sensor:%s:%s", poll.Name, hash[:12]),
			Source:    "sensor:" + poll.Name,
			Channel:   "internal",
			Actor:     core.Actor{ID: poll.Name, Name: poll.Name},
			Kind:      "world_change",
			Content:   fmt.Sprintf("监听源「%s」(%s) 发生了变化：\n%s", poll.Name, poll.Description, snippet),
			Timestamp: time.Now().UTC(),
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
		r.being.Submit(core.Event{
			ID:              fmt.Sprintf("webhook:%d", time.Now().UnixNano()),
			Source:          "sensor:" + src,
			Channel:         ch,
			Actor:           core.Actor{ID: actorID, Name: actorName, IsMaster: payload.IsMaster},
			Kind:            kind,
			Content:         strings.TrimSpace(payload.Content),
			AddressedToSelf: payload.Addressed,
			Timestamp:       time.Now().UTC(),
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
