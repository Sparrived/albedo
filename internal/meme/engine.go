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

// Engine coordinates background jargon/expression learning and zero-LLM turn hint injection
// over a unified global library shared across all groups and private chats.
type Engine struct {
	cfg    *config.Config
	llm    llm.Provider
	hist   *memory.Store
	store  *Store
	logger *slog.Logger

	mu             sync.Mutex
	jargonInflight map[string]bool
	exprInflight   map[string]bool
	termMus        map[string]*sync.Mutex

	taskMu               sync.Mutex
	memeTaskUnboundUntil time.Time
	glanceUnboundUntil   time.Time

	sem chan struct{}
	wg  sync.WaitGroup
}

// NewEngine initializes the meme Engine sharing hist's SQLite state.db.
func NewEngine(cfg *config.Config, provider llm.Provider, hist *memory.Store, logger *slog.Logger) (*Engine, error) {
	if cfg == nil {
		cfg = config.Default()
	}
	if hist == nil || hist.DB() == nil {
		return nil, fmt.Errorf("meme engine requires initialized memory store")
	}
	if logger == nil {
		logger = slog.Default()
	}
	st, err := NewStore(hist.DB())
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
		exprInflight:   make(map[string]bool),
		termMus:        make(map[string]*sync.Mutex),
		sem:            make(chan struct{}, 2),
	}, nil
}

// Store exposes the underlying meme Store for tools and CLI management.
func (e *Engine) Store() *Store {
	if e == nil {
		return nil
	}
	return e.store
}

// Wait blocks until all currently queued background meme learner goroutines finish.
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

// ObserveChannel checks per-channel jargon and expression cursors independently and
// dispatches background learning when enough unread user messages have accumulated.
// Works uniformly for both group chats and private chats.
func (e *Engine) ObserveChannel(ctx context.Context, channel string) {
	if e.shouldSkipChannel(channel) || e.llm == nil {
		return
	}
	minMsgs := e.cfg.Meme.MinMessagesPerBatch
	if minMsgs <= 0 {
		minMsgs = 12
	}
	cooldown := time.Duration(e.cfg.Meme.LearnCooldownSeconds) * time.Second
	if cooldown <= 0 {
		cooldown = 120 * time.Second
	}
	now := time.Now().UTC()

	e.maybeDispatchLearner(ctx, channel, LearnerJargon, minMsgs, cooldown, now)
	e.maybeDispatchLearner(ctx, channel, LearnerExpression, minMsgs, cooldown, now)
}

// FlushIdleChannels checks active channels from the past 24h and flushes pending messages
// once a conversation has been quiet for IdleFlushMinutes with >= IdleFlushMinMessages.
func (e *Engine) FlushIdleChannels(ctx context.Context, now time.Time) {
	if e == nil || !e.cfg.Meme.IsEnabled() || e.llm == nil {
		return
	}
	channels, err := e.hist.ActiveChatChannelsSince(now.UTC().Add(-24 * time.Hour))
	if err != nil {
		return
	}
	idleWindow := time.Duration(e.cfg.Meme.IdleFlushMinutes) * time.Minute
	if idleWindow <= 0 {
		idleWindow = 5 * time.Minute
	}
	minIdle := e.cfg.Meme.IdleFlushMinMessages
	if minIdle <= 0 {
		minIdle = 6
	}
	cooldown := time.Duration(e.cfg.Meme.LearnCooldownSeconds) * time.Second
	if cooldown <= 0 {
		cooldown = 120 * time.Second
	}

	for _, ch := range channels {
		if e.shouldSkipChannel(ch) {
			continue
		}
		lastTS, _, err := e.hist.LatestChannelUserMessageTime(ch)
		if err != nil || lastTS.IsZero() || now.UTC().Sub(lastTS) < idleWindow {
			continue
		}
		e.maybeDispatchLearner(ctx, ch, LearnerJargon, minIdle, cooldown, now.UTC())
		e.maybeDispatchLearner(ctx, ch, LearnerExpression, minIdle, cooldown, now.UTC())
	}
}

func (e *Engine) maybeDispatchLearner(
	ctx context.Context,
	channel, learner string,
	minMsgs int,
	cooldown time.Duration,
	now time.Time,
) {
	lastSeq, lastRun, err := e.store.GetCursor(channel, learner)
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
	inflightMap := e.jargonInflight
	if learner == LearnerExpression {
		inflightMap = e.exprInflight
	}
	if inflightMap[channel] {
		e.mu.Unlock()
		return
	}
	inflightMap[channel] = true
	e.mu.Unlock()

	if ctx == nil {
		ctx = context.Background()
	}
	e.wg.Add(1)
	go func() {
		defer e.wg.Done()
		defer func() {
			e.mu.Lock()
			delete(inflightMap, channel)
			e.mu.Unlock()
		}()

		select {
		case e.sem <- struct{}{}:
		case <-ctx.Done():
			return
		}
		defer func() { <-e.sem }()

		e.runLearnerOnce(ctx, channel, learner)
	}()
}

// RunChannelBatchNow runs both jargon and expression learners synchronously for channel (for tests/CLI).
func (e *Engine) RunChannelBatchNow(ctx context.Context, channel string) {
	if e.shouldSkipChannel(channel) || e.llm == nil {
		return
	}
	e.runLearnerOnce(ctx, channel, LearnerJargon)
	e.runLearnerOnce(ctx, channel, LearnerExpression)
}

func (e *Engine) runLearnerOnce(ctx context.Context, channel, learner string) {
	lastSeq, _, err := e.store.GetCursor(channel, learner)
	if err != nil {
		return
	}
	entries, err := e.hist.UserMessagesAfterSeq(channel, lastSeq, 60)
	if err != nil || len(entries) == 0 {
		return
	}
	maxSeq := entries[len(entries)-1].Seq

	runCtx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()

	switch learner {
	case LearnerJargon:
		e.learnJargons(runCtx, entries)
	case LearnerExpression:
		e.learnExpressions(runCtx, entries)
	}
	_ = e.store.SetCursor(channel, learner, maxSeq, time.Now().UTC())
}

// BuildTurnHint performs zero-LLM matching & selection and returns a compact reference block
// for buildTurnMessages (never touching buildSystemPrompt so KV cache stays warm).
func (e *Engine) BuildTurnHint(in TurnInput) string {
	if e.shouldSkipChannel(in.Channel) {
		return ""
	}
	totalBudget := e.cfg.Meme.MaxInjectChars
	if totalBudget <= 0 {
		totalBudget = 650
	}

	jargonBudget := (totalBudget * 55) / 100
	exprBudget := totalBudget - jargonBudget

	matchedJargons := e.MatchJargons(in.CurrentTexts, in.RecentTexts, e.cfg.Meme.JargonMaxInject, jargonBudget)
	cooldown := time.Duration(e.cfg.Meme.ExpressionCooldownSeconds) * time.Second
	selectedExprs := e.SelectExpressions(
		in.CurrentTexts,
		in.RecentTexts,
		in.RecentAssistantTexts,
		e.cfg.Meme.ExpressionMaxInject,
		cooldown,
		exprBudget,
	)

	if len(matchedJargons) == 0 && len(selectedExprs) == 0 {
		return ""
	}

	var b strings.Builder
	b.WriteString("[语境与梗参考（内部笔记，不必刻意提及）]")

	if len(matchedJargons) > 0 {
		b.WriteString("\n• 当前提及的常见梗/黑话（基于过往聊天推测，仅供参考，含义未必绝对准确）：")
		for _, m := range matchedJargons {
			j := m.Jargon
			if j.Vibe != "" {
				b.WriteString(fmt.Sprintf("\n  - 「%s」：%s（语境：%s）", j.Term, j.Meaning, j.Vibe))
			} else {
				b.WriteString(fmt.Sprintf("\n  - 「%s」：%s", j.Term, j.Meaning))
			}
		}
	}

	if len(selectedExprs) > 0 {
		b.WriteString("\n• 契合当前话题的接梗灵感（仅作氛围参考；一切以你原本的性格与说话习惯为准，气氛合适就顺嘴自然化用，不合适直接忽略，切忌生硬套模板或复读）：")
		for _, s := range selectedExprs {
			b.WriteString(fmt.Sprintf("\n  - 当「%s」时，常接/调侃：「%s」", s.Expression.Situation, s.Expression.Style))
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
		if i < len(candidates)-1 && isUnconfiguredTaskErr(err) {
			e.markTaskUnbound(task)
			continue
		}
		return "", err
	}
	return "", lastErr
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
