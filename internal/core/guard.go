package core

import (
	"strings"
	"sync"
	"time"
)

var hushPhrases = []string{
	"别吵", "安静点", "安静一点", "安静会", "闭嘴", "别说话", "少说两句", "别插话", "别刷屏", "shut up",
}

// GroupDecision is the lightweight attention decision for an incoming group batch.
type GroupDecision int

const (
	// DecisionStoreOnly persists messages to history without waking any LLM.
	DecisionStoreOnly GroupDecision = iota
	// DecisionGlance triggers a tiny cheap glance check ("JOIN" vs "SKIP").
	DecisionGlance
	// DecisionRunMain wakes the main Agent Loop directly.
	DecisionRunMain
)

// GuardConfigInput supplies the minimal physical tuning parameters to Guard.
type GuardOptions struct {
	ActiveWindow          time.Duration
	GlanceMinMessages     int
	GlanceCooldown        time.Duration
	GroupProactiveLimit   int
	GroupProactiveGap     time.Duration
	HushDuration          time.Duration
	MaxUnaddressedReplies int
	MaxBotChain           int
	BotChainCooldown      time.Duration
}

const maxPartnerFollowUps = 3

type groupState struct {
	activeUntil        time.Time
	partnerActiveUntil map[string]time.Time // actorID -> dedicated follow-up window so side-chatter never drops an active partner
	partnerFollowUps   map[string]int       // actorID -> consecutive unaddressed follow-up replies (capped at maxPartnerFollowUps)
	silentStreak       int
	unaddressedReplies int
	ambientCount       int
	lastGlanceAt       time.Time
	proactiveTimes     []time.Time
	lastProactiveAt    time.Time
	hushUntil          time.Time
	botChain           int
	botCooldownUntil   time.Time
}

// Guard implements human-like two-state group attention (Active Window + Ambient Glance),
// bounded bot-to-bot banter, and gentle public-group anti-spam limits.
// Private master chat and local $HOME work are never restricted.
type Guard struct {
	mu   sync.Mutex
	opts GuardOptions
	grp  map[string]*groupState
}

// NewGuard creates a Guard with sane defaults.
func NewGuard(opts GuardOptions) *Guard {
	if opts.ActiveWindow <= 0 {
		opts.ActiveWindow = 45 * time.Second
	}
	if opts.GlanceMinMessages <= 0 {
		opts.GlanceMinMessages = 5
	}
	if opts.GroupProactiveLimit <= 0 {
		opts.GroupProactiveLimit = 4
	}
	if opts.GroupProactiveGap <= 0 {
		opts.GroupProactiveGap = 5 * time.Minute
	}
	if opts.HushDuration <= 0 {
		opts.HushDuration = 120 * time.Minute
	}
	if opts.MaxUnaddressedReplies <= 0 {
		opts.MaxUnaddressedReplies = 1
	}
	if opts.MaxBotChain <= 0 {
		opts.MaxBotChain = 2
	}
	if opts.BotChainCooldown <= 0 {
		opts.BotChainCooldown = 10 * time.Minute
	}
	return &Guard{
		opts: opts,
		grp:  make(map[string]*groupState),
	}
}

func (g *Guard) stateLocked(ch string) *groupState {
	st := g.grp[ch]
	if st == nil {
		st = &groupState{
			partnerActiveUntil: make(map[string]time.Time),
			partnerFollowUps:   make(map[string]int),
		}
		g.grp[ch] = st
	}
	return st
}

func (g *Guard) partnerWindow() time.Duration {
	if g.opts.ActiveWindow > 90*time.Second {
		return g.opts.ActiveWindow
	}
	return 90 * time.Second
}

// NoteIncoming checks whether an addressed group message asks the agent to quiet down.
func (g *Guard) NoteIncoming(ev Event) {
	if ev.Kind != "message" || !strings.Contains(ev.Channel, ":group:") || !ev.AddressedToSelf {
		return
	}
	lower := strings.ToLower(ev.Content)
	for _, phrase := range hushPhrases {
		if strings.Contains(lower, phrase) {
			g.mu.Lock()
			st := g.stateLocked(ev.Channel)
			st.hushUntil = time.Now().Add(g.opts.HushDuration)
			st.activeUntil = time.Time{}
			g.mu.Unlock()
			return
		}
	}
}

// DecideGroupBatch decides whether a coalesced group message batch should:
// - wake the main loop (directly addressed, active conversation partner follow-up, or group active window),
// - run a cheap ambient glance, or
// - just stay stored in history with 0 LLM calls.
//
// Also returns:
// - botOnly=true when every event in the batch came from another bot,
// - inConversation=true when the wake is part of a direct/active conversation,
// - fromActivePartner=true when the message came from someone actively conversing with the being.
func (g *Guard) DecideGroupBatch(ch string, batch []Event, now time.Time) (decision GroupDecision, botOnly bool, inConversation bool, fromActivePartner bool) {
	if !strings.Contains(ch, ":group:") {
		return DecisionRunMain, false, true, true
	}

	hasHuman := false
	addressed := false
	allAddressedToOther := len(batch) > 0
	for _, ev := range batch {
		if !ev.Actor.IsBot {
			hasHuman = true
		}
		if ev.AddressedToSelf {
			addressed = true
		}
		if !ev.AddressedToOther || ev.AddressedToSelf {
			allAddressedToOther = false
		}
	}
	botOnly = !hasHuman

	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(ch)

	// Any human speaking naturally resets the consecutive bot-to-bot chain.
	if hasHuman {
		st.botChain = 0
		st.botCooldownUntil = time.Time{}
	}

	// Standalone stickers (sub_type=1 / mface with no text or normal images) are cached into history
	// without waking the main LLM or triggering a reply.
	if IsStickerOnlyBatch(batch) {
		return DecisionStoreOnly, botOnly, false, false
	}

	// Messages explicitly @mentioning someone else (and not self) belong to another thread:
	// store them without waking or disturbing any active conversation partner window.
	if allAddressedToOther {
		return DecisionStoreOnly, botOnly, false, false
	}

	// If this batch is purely from other bots:
	// - never wake on unaddressed bot side-chatter (e.g. another bot bantering with someone else),
	// - enforce bounded banter when addressed to prevent ping-pong loops.
	if botOnly {
		if !addressed {
			return DecisionStoreOnly, true, false, false
		}
		if now.Before(st.botCooldownUntil) || st.botChain >= g.opts.MaxBotChain {
			return DecisionStoreOnly, true, false, false
		}
	}

	// 1. Directly addressed (mention, name, reply to self, poke).
	if addressed {
		st.ambientCount = 0
		st.silentStreak = 0
		st.unaddressedReplies = 0
		st.activeUntil = now.Add(g.opts.ActiveWindow)
		pw := g.partnerWindow()
		for _, ev := range batch {
			if ev.Actor.ID != "" && !ev.Actor.IsBot {
				st.partnerActiveUntil[ev.Actor.ID] = now.Add(pw)
				st.partnerFollowUps[ev.Actor.ID] = 0
			}
		}
		return DecisionRunMain, botOnly, true, true
	}

	// 2. Active conversation partner follow-up (isolated from other group members' side-chatter,
	// bounded to maxPartnerFollowUps unaddressed turns so she naturally steps back once a topic drifts).
	for _, ev := range batch {
		if ev.Actor.ID != "" && !ev.Actor.IsBot {
			if until, ok := st.partnerActiveUntil[ev.Actor.ID]; ok && now.Before(until) && st.partnerFollowUps[ev.Actor.ID] < maxPartnerFollowUps {
				st.ambientCount = 0
				st.silentStreak = 0
				return DecisionRunMain, false, true, true
			}
		}
	}

	// 3. Currently in the sliding group Active Window (conversation continuity without needing @ every line).
	// Skip if every actor in the batch already exhausted their unaddressed partner follow-up cap.
	if now.Before(st.activeUntil) {
		allExhausted := len(batch) > 0
		for _, ev := range batch {
			if ev.Actor.ID == "" || st.partnerFollowUps[ev.Actor.ID] < maxPartnerFollowUps {
				allExhausted = false
				break
			}
		}
		if !allExhausted {
			st.ambientCount = 0
			return DecisionRunMain, botOnly, true, false
		}
	}

	// 4. Ambient / lurking mode: accumulate messages with zero LLM calls; glance occasionally.
	if hasHuman {
		st.ambientCount += len(batch)
	}
	if g.opts.GlanceCooldown <= 0 {
		return DecisionStoreOnly, botOnly, false, false
	}
	if !g.proactiveAllowedLocked(st, now) {
		return DecisionStoreOnly, botOnly, false, false
	}
	if st.ambientCount >= g.opts.GlanceMinMessages && (st.lastGlanceAt.IsZero() || now.Sub(st.lastGlanceAt) >= g.opts.GlanceCooldown) {
		st.ambientCount = 0
		st.lastGlanceAt = now
		return DecisionGlance, botOnly, false, false
	}
	return DecisionStoreOnly, botOnly, false, false
}

// DecidePrivateBatch enforces bounded bot-to-bot banter on private channels so
// enabling non-whitelisted/temp private messages never triggers infinite ping-pong
// loops with another bot. Human private messages always wake immediately.
func (g *Guard) DecidePrivateBatch(ch string, batch []Event, now time.Time) (decision GroupDecision, botOnly bool) {
	if len(batch) == 0 {
		return DecisionStoreOnly, false
	}
	hasHuman := false
	for _, ev := range batch {
		if !ev.Actor.IsBot {
			hasHuman = true
			break
		}
	}
	if hasHuman {
		return DecisionRunMain, false
	}
	if IsStickerOnlyBatch(batch) {
		return DecisionStoreOnly, true
	}

	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(ch)
	if !st.botCooldownUntil.IsZero() {
		if now.Before(st.botCooldownUntil) {
			return DecisionStoreOnly, true
		}
		st.botChain = 0
		st.botCooldownUntil = time.Time{}
	}
	if st.botChain >= g.opts.MaxBotChain {
		return DecisionStoreOnly, true
	}
	return DecisionRunMain, true
}

// IsStickerOnlyBatch reports whether every event in batch contains only sticker media
// (no text, no normal photo, no file, no poke).
func IsStickerOnlyBatch(batch []Event) bool {
	if len(batch) == 0 {
		return false
	}
	for _, ev := range batch {
		if ev.Kind != "message" || strings.TrimSpace(ev.Content) != "" || len(ev.Media) == 0 {
			return false
		}
		for _, m := range ev.Media {
			if m.Kind != "sticker" {
				return false
			}
		}
	}
	return true
}

// MarkSpoke updates group & partner Active Windows after the agent sends a message in a group.
// Only explicit addressed turns renew the global group Active Window and reset bystander caps;
// unaddressed partner follow-ups only renew that partner's bounded window (max 3 unaddressed turns)
// so casual group chatter doesn't trigger endless replies to every line.
func (g *Guard) MarkSpoke(ch string, botOnlyTurn bool, addressedTurn bool, partnerTurn bool, partnerIDs []string, now time.Time) {
	if !strings.Contains(ch, ":group:") {
		if !botOnlyTurn {
			return
		}
		g.mu.Lock()
		defer g.mu.Unlock()
		st := g.stateLocked(ch)
		st.botChain++
		if st.botChain >= g.opts.MaxBotChain {
			st.botCooldownUntil = now.Add(g.opts.BotChainCooldown)
		}
		return
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(ch)
	st.silentStreak = 0
	st.ambientCount = 0
	if addressedTurn {
		st.unaddressedReplies = 0
		st.activeUntil = now.Add(g.opts.ActiveWindow)
		pw := g.partnerWindow()
		for _, id := range partnerIDs {
			if id != "" {
				st.partnerActiveUntil[id] = now.Add(pw)
				st.partnerFollowUps[id] = 0
			}
		}
	} else if partnerTurn {
		// Keep the direct partner's personal follow-up window bounded without re-opening the global bystander window.
		tail := 75 * time.Second
		for _, id := range partnerIDs {
			if id == "" {
				continue
			}
			st.partnerFollowUps[id]++
			if st.partnerFollowUps[id] >= maxPartnerFollowUps {
				delete(st.partnerActiveUntil, id)
				st.activeUntil = time.Time{} // partner hit their cap; step back instead of falling through as a bystander
			} else {
				st.partnerActiveUntil[id] = now.Add(tail)
			}
		}
	} else {
		st.unaddressedReplies++
		if st.unaddressedReplies >= g.opts.MaxUnaddressedReplies {
			st.activeUntil = time.Time{} // step back cleanly instead of endlessly chiming in
		} else {
			tail := g.opts.ActiveWindow / 2
			if tail < 20*time.Second {
				tail = g.opts.ActiveWindow
			}
			st.activeUntil = now.Add(tail)
		}
	}
	if botOnlyTurn {
		st.botChain++
		if st.botChain >= g.opts.MaxBotChain {
			st.botCooldownUntil = now.Add(g.opts.BotChainCooldown)
			st.activeUntil = time.Time{} // exit active window so bot-only replies pause cleanly
		}
	}
}

// MarkSilent records that the agent chose not to speak during a group turn.
// After two consecutive silent turns, exit the global Active Window early without
// wiping dedicated active-partner windows belonging to other group members.
func (g *Guard) MarkSilent(ch string) {
	if !strings.Contains(ch, ":group:") {
		return
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(ch)
	st.silentStreak++
	if st.silentStreak >= 2 {
		st.activeUntil = time.Time{}
	}
}

// AllowSend checks whether sending to targetChannel is allowed.
// inConversation is true when replying inside a direct or active conversation on that channel.
func (g *Guard) AllowSend(targetChannel string, inConversation bool, now time.Time) (bool, string) {
	if !strings.Contains(targetChannel, ":group:") {
		return true, ""
	}
	if inConversation {
		return true, ""
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(targetChannel)
	if !g.proactiveAllowedLocked(st, now) {
		if now.Before(st.hushUntil) {
			return false, "该群近期要求安静一会儿，先不主动发言"
		}
		return false, "该群主动插话处于冷却或本小时额度已满，先不打扰大家"
	}
	return true, ""
}

// AllowScheduledSend checks whether an explicit self-scheduled wake may send to targetChannel.
// It still strictly honors group hush requests, but decouples deliberate pre-scheduled wakes
// (such as countdowns or promised reminders) from ambient glance cooldowns and hourly quotas.
func (g *Guard) AllowScheduledSend(targetChannel string, now time.Time) (bool, string) {
	if !strings.Contains(targetChannel, ":group:") {
		return true, ""
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(targetChannel)
	if now.Before(st.hushUntil) {
		return false, "该群近期要求安静一会儿，先不主动发言"
	}
	return true, ""
}

// RecordProactiveGroupSend logs an unprompted group send in the sliding hourly window.
func (g *Guard) RecordProactiveGroupSend(targetChannel string, now time.Time) {
	if !strings.Contains(targetChannel, ":group:") {
		return
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(targetChannel)
	st.proactiveTimes = append(st.proactiveTimes, now)
	st.lastProactiveAt = now
}

// RecordScheduledGroupSend updates the last proactive send timestamp after a scheduled wake
// speaks in a group so ambient glances politely cool down afterward without counting against
// or being blocked by prior ambient glances.
func (g *Guard) RecordScheduledGroupSend(targetChannel string, now time.Time) {
	if !strings.Contains(targetChannel, ":group:") {
		return
	}
	g.mu.Lock()
	defer g.mu.Unlock()
	st := g.stateLocked(targetChannel)
	st.lastProactiveAt = now
}

// HasAnyActiveWindow reports whether any group currently has an open global or partner
// conversation window, so background quiet-moment turns avoid firing mid-conversation.
func (g *Guard) HasAnyActiveWindow(now time.Time) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	for _, st := range g.grp {
		if now.Before(st.activeUntil) {
			return true
		}
		for _, until := range st.partnerActiveUntil {
			if now.Before(until) {
				return true
			}
		}
	}
	return false
}

func (g *Guard) proactiveAllowedLocked(st *groupState, now time.Time) bool {
	if now.Before(st.hushUntil) {
		return false
	}
	if !st.lastProactiveAt.IsZero() && now.Sub(st.lastProactiveAt) < g.opts.GroupProactiveGap {
		return false
	}
	cutoff := now.Add(-time.Hour)
	kept := st.proactiveTimes[:0]
	for _, t := range st.proactiveTimes {
		if t.After(cutoff) {
			kept = append(kept, t)
		}
	}
	st.proactiveTimes = kept
	return len(kept) < g.opts.GroupProactiveLimit
}
