package meme

import (
	"context"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// Engine coordinates background jargon learning and zero-LLM turn hint injection
// over a unified global dictionary shared across all groups and private chats.
type Engine struct {
	cfg    *config.Config
	llm    llm.Provider
	hist   *memory.Store
	ws     *memory.Workspace
	store  *Store
	logger *slog.Logger

	mu             sync.Mutex
	jargonInflight map[string]bool
	termMus        map[string]*sync.Mutex
	lastPruneAt    time.Time

	taskMu               sync.Mutex
	memeTaskUnboundUntil time.Time
	glanceUnboundUntil   time.Time
	rateLimitedUntil     time.Time

	sem chan struct{}
	wg  sync.WaitGroup
}

// NewEngine initializes the jargon Engine sharing hist's configured storage backend(s).
func NewEngine(cfg *config.Config, provider llm.Provider, hist *memory.Store, logger *slog.Logger) (*Engine, error) {
	if cfg == nil {
		cfg = config.Default()
	}
	if hist == nil || (hist.DB() == nil && hist.PGPool() == nil) {
		return nil, fmt.Errorf("meme engine requires initialized memory store")
	}
	if logger == nil {
		logger = slog.Default()
	}
	st, err := NewStoreFromMemory(hist, logger)
	if err != nil {
		return nil, err
	}
	return &Engine{
		cfg:            cfg,
		llm:            provider,
		hist:           hist,
		store:          st,
		logger:         logger,
		jargonInflight: make(map[string]bool),
		termMus:        make(map[string]*sync.Mutex),
		sem:            make(chan struct{}, 2),
	}, nil
}

// SetWorkspace attaches the Workspace so the jargon learner automatically excludes
// known portrait keys and aliases from being mislearned as slang.
func (e *Engine) SetWorkspace(ws *memory.Workspace) {
	if e == nil {
		return
	}
	e.mu.Lock()
	e.ws = ws
	e.mu.Unlock()
}

// Store exposes the underlying meme Store for tools and CLI management.
func (e *Engine) Store() *Store {
	if e == nil {
		return nil
	}
	return e.store
}

// Wait blocks until all currently queued background jargon learner goroutines finish.
func (e *Engine) Wait() {
	if e == nil {
		return
	}
	e.wg.Wait()
}

func (e *Engine) termLock(norm string) *sync.Mutex {
	e.mu.Lock()
	defer e.mu.Unlock()
	m := e.termMus[norm]
	if m == nil {
		m = &sync.Mutex{}
		e.termMus[norm] = m
	}
	return m
}

func (e *Engine) shouldSkipChannel(channel string) bool {
	if e == nil || !e.cfg.Meme.IsEnabled() {
		return true
	}
	ch := strings.TrimSpace(channel)
	if ch == "" || ch == "internal" {
		return true
	}
	return e.cfg.Meme.IsChannelDisabled(ch)
}

// ObserveChannel checks the per-channel jargon cursor and dispatches background learning
// when enough unread user messages have accumulated (works for both group and private chats).
func (e *Engine) ObserveChannel(ctx context.Context, channel string) {
	if e.shouldSkipChannel(channel) || e.llm == nil {
		return
	}
	minMsgs := e.cfg.Meme.MinMessagesPerBatch
	if minMsgs <= 0 {
		minMsgs = 45
	}
	cooldown := time.Duration(e.cfg.Meme.LearnCooldownSeconds) * time.Second
	if cooldown <= 0 {
		cooldown = 1800 * time.Second
	}
	e.maybeDispatchLearner(ctx, channel, minMsgs, cooldown, time.Now().UTC())
}

// FlushIdleChannels checks active channels from the past 24h and flushes pending messages
// once a conversation has been quiet for IdleFlushMinutes with >= IdleFlushMinMessages.
func (e *Engine) FlushIdleChannels(ctx context.Context, now time.Time) {
	if e == nil || !e.cfg.Meme.IsEnabled() || e.llm == nil {
		return
	}
	e.maybePruneStaleCandidates(now)
	channels, err := e.hist.ActiveChatChannelsSince(now.UTC().Add(-24 * time.Hour))
	if err != nil {
		return
	}
	idleWindow := time.Duration(e.cfg.Meme.IdleFlushMinutes) * time.Minute
	if idleWindow <= 0 {
		idleWindow = 15 * time.Minute
	}
	minIdle := e.cfg.Meme.IdleFlushMinMessages
	if minIdle <= 0 {
		minIdle = 15
	}
	cooldown := time.Duration(e.cfg.Meme.LearnCooldownSeconds) * time.Second
	if cooldown <= 0 {
		cooldown = 1800 * time.Second
	}

	for _, ch := range channels {
		if e.shouldSkipChannel(ch) {
			continue
		}
		lastTS, _, err := e.hist.LatestChannelUserMessageTime(ch)
		if err != nil || lastTS.IsZero() || now.UTC().Sub(lastTS) < idleWindow {
			continue
		}
		e.maybeDispatchLearner(ctx, ch, minIdle, cooldown, now.UTC())
	}
}

func (e *Engine) maybePruneStaleCandidates(now time.Time) {
	e.mu.Lock()
	if !e.lastPruneAt.IsZero() && now.Sub(e.lastPruneAt) < 6*time.Hour {
		e.mu.Unlock()
		return
	}
	e.lastPruneAt = now
	e.mu.Unlock()

	if n, err := e.store.PruneStaleCandidates(now.UTC().AddDate(0, 0, -14), 2); err == nil && n > 0 {
		e.logger.Info("pruned stale meme candidate jargons", "removed", n)
	}
}

func (e *Engine) maybeDispatchLearner(
	ctx context.Context,
	channel string,
	minMsgs int,
	cooldown time.Duration,
	now time.Time,
) {
	e.taskMu.Lock()
	rateLimited := time.Now().Before(e.rateLimitedUntil)
	e.taskMu.Unlock()
	if rateLimited {
		return
	}
	lastSeq, lastRun, err := e.store.GetCursor(channel, LearnerJargon)
	if err != nil {
		return
	}
	if !lastRun.IsZero() && now.Sub(lastRun) < cooldown {
		return
	}
	cnt, err := e.hist.CountUserMessagesAfterSeq(channel, lastSeq)
	if err != nil || cnt < minMsgs {
		return
	}

	e.mu.Lock()
	if e.jargonInflight[channel] {
		e.mu.Unlock()
		return
	}
	e.jargonInflight[channel] = true
	e.mu.Unlock()

	if ctx == nil {
		ctx = context.Background()
	}
	e.wg.Add(1)
	go func() {
		defer e.wg.Done()
		defer func() {
			e.mu.Lock()
			delete(e.jargonInflight, channel)
			e.mu.Unlock()
		}()

		select {
		case e.sem <- struct{}{}:
		case <-ctx.Done():
			return
		}
		defer func() { <-e.sem }()

		e.runLearnerOnce(ctx, channel)
	}()
}

// RunChannelBatchNow runs the jargon learner synchronously for channel (for tests/CLI).
func (e *Engine) RunChannelBatchNow(ctx context.Context, channel string) {
	if e.shouldSkipChannel(channel) || e.llm == nil {
		return
	}
	e.runLearnerOnce(ctx, channel)
}

func (e *Engine) runLearnerOnce(ctx context.Context, channel string) {
	lastSeq, _, err := e.store.GetCursor(channel, LearnerJargon)
	if err != nil {
		return
	}
	entries, err := e.hist.UserMessagesAfterSeq(channel, lastSeq, 60)
	if err != nil || len(entries) == 0 {
		return
	}
	startSeq := entries[0].Seq
	maxSeq := entries[len(entries)-1].Seq
	started := time.Now()

	runCtx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()

	e.learnJargons(runCtx, entries)
	_ = e.store.SetCursor(channel, LearnerJargon, maxSeq, time.Now().UTC())
	if e.hist != nil && (e.cfg == nil || e.cfg.Audit.IsEnabled()) {
		_ = e.hist.AppendAuditEvent(memory.AuditEvent{
			Category:   "meme",
			Action:     "learn_batch",
			Channel:    channel,
			Target:     LearnerJargon,
			Status:     "ok",
			DurationMs: time.Since(started).Milliseconds(),
			Summary:    fmt.Sprintf("meme learner processed %d messages (seq %d..%d)", len(entries), startSeq, maxSeq),
			DetailJSON: memory.EncodeAuditJSON(map[string]any{
				"messages":  len(entries),
				"start_seq": startSeq,
				"end_seq":   maxSeq,
			}, 2048, "{}"),
			Timestamp: time.Now().UTC(),
		})
	}
}

// BuildTurnHint performs zero-LLM jargon matching and returns a compact reference block
// for buildTurnMessages (never touching buildSystemPrompt so KV cache stays warm).
func (e *Engine) BuildTurnHint(in TurnInput) string {
	if e.shouldSkipChannel(in.Channel) {
		return ""
	}
	totalBudget := e.cfg.Meme.MaxInjectChars
	if totalBudget <= 0 {
		totalBudget = 360
	}
	maxInject := e.cfg.Meme.JargonMaxInject
	if maxInject <= 0 {
		maxInject = 4
	}

	matchedJargons := e.MatchJargons(in.CurrentTexts, in.RecentTexts, maxInject, totalBudget)
	if len(matchedJargons) == 0 {
		return ""
	}

	var b strings.Builder
	b.WriteString("[语境与梗参考（内部笔记，不必刻意提及，也无需科普词义）]")
	b.WriteString("\n• 当前提及的常见黑话/梗（基于过往聊天推测，仅供参考，含义未必绝对准确；看懂气氛自然接梗即可）：")
	for _, m := range matchedJargons {
		j := m.Jargon
		if j.Vibe != "" {
			b.WriteString(fmt.Sprintf("\n  - 「%s」：%s（语境：%s）", j.Term, j.Meaning, j.Vibe))
		} else {
			b.WriteString(fmt.Sprintf("\n  - 「%s」：%s", j.Term, j.Meaning))
		}
	}
	return truncateRunes(b.String(), totalBudget)
}

// BuildGlanceHint returns a tiny jargon-only gloss (<= 3 items, <= 180 chars) for shouldJoinFromGlance.
func (e *Engine) BuildGlanceHint(channel string, texts []string) string {
	if e.shouldSkipChannel(channel) || len(texts) == 0 {
		return ""
	}
	matched := e.MatchJargons(texts, nil, 3, 180)
	if len(matched) == 0 {
		return ""
	}
	var parts []string
	for _, m := range matched {
		parts = append(parts, fmt.Sprintf("「%s」≈%s", m.Jargon.Term, truncateRunes(m.Jargon.Meaning, 36)))
	}
	return "（附注：近期记录里出现的常见梗：" + strings.Join(parts, "；") + "）"
}

func (e *Engine) chatWithMemeTask(ctx context.Context, sysPrompt, userPrompt string) (string, error) {
	if e.llm == nil {
		return "", fmt.Errorf("llm provider is nil")
	}
	e.taskMu.Lock()
	rateLimited := time.Now().Before(e.rateLimitedUntil)
	e.taskMu.Unlock()
	if rateLimited {
		return "", fmt.Errorf("meme learner paused during quota cooldown")
	}

	req := llm.ChatRequest{
		SystemPrompt: sysPrompt,
		Messages:     []llm.Message{{Role: "user", Content: userPrompt}},
	}

	candidates := e.orderedTaskCandidates()
	var lastErr error
	for i, task := range candidates {
		req.Model = task
		res, err := e.llm.Chat(ctx, req)
		if err == nil {
			return res.Content, nil
		}
		lastErr = err
		if isQuotaHoldErr(err) {
			e.taskMu.Lock()
			e.rateLimitedUntil = time.Now().Add(10 * time.Minute)
			e.taskMu.Unlock()
			e.logger.Warn("meme learning model hit quota/pool limit, pausing background learning for 10m", "task", task)
			return "", err
		}
		if i < len(candidates)-1 && isUnconfiguredTaskErr(err) {
			e.markTaskUnbound(task)
			continue
		}
		return "", err
	}
	return "", lastErr
}

func isQuotaHoldErr(err error) bool {
	if err == nil {
		return false
	}
	lower := strings.ToLower(err.Error())
	return strings.Contains(lower, "model_limit_hold") ||
		strings.Contains(lower, "no_healthy_account") ||
		strings.Contains(lower, "rate_limited") ||
		strings.Contains(lower, "http 429")
}

func (e *Engine) orderedTaskCandidates() []string {
	now := time.Now()
	e.taskMu.Lock()
	memeUnbound := now.Before(e.memeTaskUnboundUntil)
	glanceUnbound := now.Before(e.glanceUnboundUntil)
	e.taskMu.Unlock()

	var raw []string
	if m := strings.TrimSpace(e.cfg.LLM.MemeTask); m != "" && !memeUnbound {
		raw = append(raw, m)
	}
	if g := strings.TrimSpace(e.cfg.LLM.GlanceTask); g != "" && !glanceUnbound {
		raw = append(raw, g)
	}
	if c := strings.TrimSpace(e.cfg.LLM.ChatTask); c != "" {
		raw = append(raw, c)
	}
	seen := make(map[string]bool, len(raw))
	var out []string
	for _, t := range raw {
		if !seen[t] {
			seen[t] = true
			out = append(out, t)
		}
	}
	return out
}

func (e *Engine) markTaskUnbound(task string) {
	until := time.Now().Add(30 * time.Minute)
	e.taskMu.Lock()
	switch task {
	case strings.TrimSpace(e.cfg.LLM.MemeTask):
		e.memeTaskUnboundUntil = until
	case strings.TrimSpace(e.cfg.LLM.GlanceTask):
		e.glanceUnboundUntil = until
	}
	e.taskMu.Unlock()
	e.logger.Info("meme learning task not bound in AMKR yet, caching fallback for 30m", "task", task)
}

func isUnconfiguredTaskErr(err error) bool {
	if err == nil {
		return false
	}
	msg := err.Error()
	return strings.Contains(msg, "HTTP 404") || strings.Contains(msg, "HTTP 400") || strings.Contains(msg, "未配置")
}

func (e *Engine) isBotActor(actorID string) bool {
	id := strings.TrimSpace(actorID)
	if id == "" {
		return false
	}
	if id == "self" || (e.cfg.NapCat.SelfID != "" && id == e.cfg.NapCat.SelfID) {
		return true
	}
	for _, bid := range e.cfg.NapCat.KnownBotIDs {
		if strings.TrimSpace(bid) == id {
			return true
		}
	}
	return false
}

func (e *Engine) allSelfNames() []string {
	names := []string{e.cfg.Name}
	names = append(names, e.cfg.Aliases...)
	return names
}

func (e *Engine) botNamesHint() string {
	var out []string
	for _, n := range e.allSelfNames() {
		if strings.TrimSpace(n) != "" {
			out = append(out, strings.TrimSpace(n))
		}
	}
	if len(out) == 0 {
		return "bot"
	}
	return strings.Join(out, " / ")
}
