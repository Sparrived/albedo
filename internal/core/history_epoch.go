package core

import (
	"fmt"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

const defaultEpochIdleTTL = 5 * time.Minute

// channelHistoryEpoch maintains an append-only, cache-friendly history snapshot for one channel.
//
// Instead of sliding RecentChannelEvents(ch, N) forward by 1 message every turn (which mutates
// line 1 of messages[0] and causes 100% cross-turn KV/session cache misses), an epoch freezes
// the initial N-event transcript as an immutable anchor block (messages[0]) and appends newly
// arrived events strictly to the tail (messages[1]) until either deltaCount exceeds maxDelta
// or the channel stays idle longer than idleTTL (matching upstream implicit prompt-cache TTL).
type channelHistoryEpoch struct {
	epochID     string
	anchorText  string
	lastSeq     int64
	seenIDs     map[string]bool
	deltaLines  []string
	recentTexts []string // rolling tail of non-empty contents for meme hint matching
	lastUsedAt  time.Time
}

func formatHistoryEntryLine(h memory.HistoryEntry, loc *time.Location, selfName string) string {
	ts := h.Timestamp.In(loc).Format("01-02 15:04")
	var body string
	if h.Kind == "briefing" {
		// Preserve numbered titles + URLs intact so the being always knows every item she delivered.
		body = truncate(strings.TrimSpace(h.Content), 2400)
	} else {
		body = truncate(strings.ReplaceAll(strings.TrimSpace(h.Content), "\n", " "), 240)
	}
	if mediaNote := formatHistoryMedia(h.MediaJSON); mediaNote != "" {
		if body != "" {
			body += " " + mediaNote
		} else {
			body = mediaNote
		}
	}
	if h.Role == "assistant" {
		return fmt.Sprintf("[%s] %s(你): %s", ts, selfName, body)
	}
	who := h.ActorName
	if who == "" {
		who = h.ActorID
	}
	return fmt.Sprintf("[%s] %s (id=%s): %s", ts, who, h.ActorID, body)
}

func appendRecentText(dst []string, content string) []string {
	if strings.TrimSpace(content) == "" {
		return dst
	}
	dst = append(dst, content)
	if len(dst) > 6 {
		dst = dst[len(dst)-6:]
	}
	return dst
}

// buildAnchoredChannelHistory returns cache-stable alternating prefix messages
// (frozen user anchor + neutral assistant bridge so OpenAI->Gemini gateways never
// merge the anchor with the triggering user turn), an optional append-only delta block
// to prepend to the triggering user message, recent texts for meme hints, and a stable epoch key.
func (b *Being) buildAnchoredChannelHistory(
	channel string,
	batchIDs map[string]bool,
	now time.Time,
) (prefixMsgs []llm.Message, deltaBlock string, recentTexts []string, cacheKey string) {
	if channel == "" || channel == "internal" {
		return nil, "", nil, "internal"
	}

	baseWindow := b.Config.Loop.HistoryMessages
	if baseWindow <= 0 {
		baseWindow = 30
	}
	maxDelta := baseWindow
	if maxDelta < 20 {
		maxDelta = 20
	}
	idleTTL := b.epochIdleTTL
	if idleTTL <= 0 {
		idleTTL = defaultEpochIdleTTL
	}
	loc := now.Location()
	nowUTC := now.UTC()

	b.epochMu.Lock()
	defer b.epochMu.Unlock()

	if b.historyEpochs == nil {
		b.historyEpochs = make(map[string]*channelHistoryEpoch)
	}

	ep := b.historyEpochs[channel]
	needRoll := ep == nil ||
		ep.anchorText == "" ||
		(!ep.lastUsedAt.IsZero() && nowUTC.Sub(ep.lastUsedAt) > idleTTL)

	if !needRoll {
		// Incrementally pull events strictly after ep.lastSeq.
		newer, err := b.Store.ChannelEventsAfterSeq(channel, ep.lastSeq, maxDelta+len(batchIDs)+16)
		if err != nil {
			needRoll = true
		} else {
			var toAppend []string
			var appendTexts []string
			var appendIDs []string
			newLastSeq := ep.lastSeq
			hitBatch := false
			for _, h := range newer {
				if batchIDs[h.ID] {
					hitBatch = true
					continue
				}
				if ep.seenIDs[h.ID] {
					if !hitBatch && h.Seq > newLastSeq {
						newLastSeq = h.Seq
					}
					continue
				}
				toAppend = append(toAppend, formatHistoryEntryLine(h, loc, b.Config.Name))
				appendTexts = append(appendTexts, h.Content)
				appendIDs = append(appendIDs, h.ID)
				if !hitBatch && h.Seq > newLastSeq {
					newLastSeq = h.Seq
				}
			}
			if len(ep.deltaLines)+len(toAppend) > maxDelta {
				needRoll = true
			} else {
				for i, line := range toAppend {
					ep.deltaLines = append(ep.deltaLines, line)
					ep.seenIDs[appendIDs[i]] = true
					ep.recentTexts = appendRecentText(ep.recentTexts, appendTexts[i])
				}
				ep.lastSeq = newLastSeq
				ep.lastUsedAt = nowUTC
			}
		}
	}

	if needRoll {
		hist, err := b.Store.RecentChannelEvents(channel, baseWindow+len(batchIDs))
		if err != nil {
			return nil, "", nil, channel
		}
		b.epochSeq++
		newEp := &channelHistoryEpoch{
			epochID:    fmt.Sprintf("%s#ep%d", channel, b.epochSeq),
			seenIDs:    make(map[string]bool, len(hist)),
			lastUsedAt: nowUTC,
		}
		var lines []string
		for _, h := range hist {
			if batchIDs[h.ID] {
				continue
			}
			lines = append(lines, formatHistoryEntryLine(h, loc, b.Config.Name))
			newEp.seenIDs[h.ID] = true
			newEp.recentTexts = appendRecentText(newEp.recentTexts, h.Content)
			if h.Seq > newEp.lastSeq {
				newEp.lastSeq = h.Seq
			}
		}
		if len(lines) > 0 {
			newEp.anchorText = fmt.Sprintf("[该通道最近记录 | %s]\n%s", channel, strings.Join(lines, "\n"))
		}
		b.historyEpochs[channel] = newEp
		ep = newEp
	}

	if ep.anchorText != "" {
		prefixMsgs = append(prefixMsgs,
			llm.Message{Role: "user", Content: ep.anchorText},
			llm.Message{Role: "assistant", Content: "（已同步该通道背景记录）"},
		)
	}
	if len(ep.deltaLines) > 0 {
		deltaBlock = fmt.Sprintf("[该通道后续记录 | %s]\n%s", channel, strings.Join(ep.deltaLines, "\n"))
	}
	recentTexts = append([]string(nil), ep.recentTexts...)
	return prefixMsgs, deltaBlock, recentTexts, ep.epochID
}
