package core

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// activeTurnInbox buffers same-channel chat events that arrive while a
// multi-step ProcessBatch turn is running. Access is serialized by Being.activeMu.
type activeTurnInbox struct {
	channel         string
	isGroup         bool
	masterOnly      bool
	requesterActors map[string]bool
	stash           []Event
	flushPending    bool
}

func (b *Being) attachActiveTurn(channel string, isGroup bool, requesterActors []string, masterOnly bool) *activeTurnInbox {
	if channel == "" || channel == "internal" {
		return nil
	}
	req := make(map[string]bool, len(requesterActors))
	for _, id := range requesterActors {
		if id != "" {
			req[id] = true
		}
	}
	inbox := &activeTurnInbox{
		channel:         channel,
		isGroup:         isGroup,
		masterOnly:      masterOnly,
		requesterActors: req,
	}
	b.activeMu.Lock()
	b.activeTurn = inbox
	b.activeMu.Unlock()
	return inbox
}

func (b *Being) detachActiveTurn(inbox *activeTurnInbox) []Event {
	if inbox == nil {
		return nil
	}
	b.activeMu.Lock()
	if b.activeTurn == inbox {
		b.activeTurn = nil
	}
	unflushed := inbox.stash
	inbox.stash = nil
	inbox.flushPending = false
	b.activeMu.Unlock()
	return unflushed
}

// tryInterceptActiveTurn captures incoming same-channel chat batches into the
// currently running turn's inbox. Returns true if intercepted.
func (b *Being) tryInterceptActiveTurn(batch []Event) bool {
	if len(batch) == 0 {
		return false
	}
	ch := batch[0].Channel
	if ch == "" || ch == "internal" {
		return false
	}
	for _, ev := range batch {
		if ev.Channel != ch || (ev.Kind != "message" && ev.Kind != "poke") {
			return false
		}
	}

	b.activeMu.Lock()
	defer b.activeMu.Unlock()
	inbox := b.activeTurn
	if inbox == nil || inbox.channel != ch {
		return false
	}
	inbox.stash = append(inbox.stash, batch...)
	if !inbox.isGroup {
		inbox.flushPending = true
		return true
	}
	if IsStickerOnlyBatch(batch) {
		return true
	}
	for _, ev := range batch {
		// In a master-started group turn, only Master's own steering messages inject mid-turn.
		// Non-master messages (even @mentions) stay stashed for replay after the turn finishes,
		// so they neither escalate privileges nor strip Master's ongoing Phone/Hermes permissions.
		if inbox.masterOnly {
			if ev.Actor.IsMaster && !ev.AddressedToOther {
				inbox.flushPending = true
				break
			}
			continue
		}
		if ev.AddressedToSelf {
			inbox.flushPending = true
			break
		}
		if !ev.AddressedToOther && (ev.Actor.IsMaster || inbox.requesterActors[ev.Actor.ID]) {
			inbox.flushPending = true
			break
		}
	}
	return true
}

func (b *Being) takeFlushedActiveTurn(inbox *activeTurnInbox) []Event {
	if inbox == nil {
		return nil
	}
	b.activeMu.Lock()
	defer b.activeMu.Unlock()
	if !inbox.flushPending || len(inbox.stash) == 0 {
		return nil
	}
	inbox.flushPending = false
	if inbox.masterOnly && inbox.isGroup {
		var flushed, kept []Event
		for _, ev := range inbox.stash {
			if ev.Actor.IsMaster {
				flushed = append(flushed, ev)
			} else {
				kept = append(kept, ev)
			}
		}
		inbox.stash = kept
		return flushed
	}
	flushed := inbox.stash
	inbox.stash = nil
	return flushed
}

func (b *Being) persistEvents(batch []Event) {
	observed := make(map[string]bool)
	for _, ev := range batch {
		role := "event"
		if ev.Kind == "message" || ev.Kind == "poke" {
			role = "user"
		}
		if err := b.Store.AppendEvent(memory.HistoryEntry{
			ID:        ev.ID,
			Source:    ev.Source,
			Channel:   ev.Channel,
			Role:      role,
			ActorID:   ev.Actor.ID,
			ActorName: ev.Actor.Name,
			Kind:      ev.Kind,
			Content:   ev.Content,
			MediaJSON: memory.EncodeMedia(ev.Media),
			Timestamp: ev.Timestamp,
		}); err != nil {
			b.Logger.Warn("persist incoming event failed", "id", ev.ID, "channel", ev.Channel, "err", err)
		}
		if role == "user" && ev.Kind == "message" && ev.Channel != "" && ev.Channel != "internal" {
			observed[ev.Channel] = true
		}
	}
	if b.Meme != nil {
		for ch := range observed {
			b.Meme.ObserveChannel(b.baseContext(), ch)
		}
	}
}

// injectMidTurnMessages drains any triggered mid-turn messages, persists them,
// updates TurnContext trust/routing flags, and appends them as a single user
// message at the tail of messages (preserving KV prompt cache on prior turns).
func (b *Being) injectMidTurnMessages(
	ctx context.Context,
	inbox *activeTurnInbox,
	tc *TurnContext,
	messages *[]llm.Message,
	seenActors map[string]bool,
	pendingAssistantText string,
) bool {
	flushed := b.takeFlushedActiveTurn(inbox)
	if len(flushed) == 0 {
		return false
	}
	if strings.TrimSpace(pendingAssistantText) != "" {
		*messages = append(*messages, llm.Message{Role: "assistant", Content: pendingAssistantText})
	}
	b.ensureStickerCaptions(ctx, flushed)
	b.persistEvents(flushed)

	for _, ev := range flushed {
		if !ev.Actor.IsMaster {
			// Prevent privilege escalation if a non-master injects into a master-started group turn.
			tc.TriggerIsMaster = false
		}
		if ev.AddressedToSelf {
			tc.AddressedTurn = true
			tc.DirectTrigger = true
		}
		if ev.Actor.ID != "" && !ev.Actor.IsBot && !seenActors[ev.Actor.ID] {
			seenActors[ev.Actor.ID] = true
			tc.TriggerActors = append(tc.TriggerActors, ev.Actor.ID)
		}
	}

	now := time.Now().In(b.Config.Location())
	lines, media := formatEventLines(flushed, now)
	header := fmt.Sprintf(
		"[中途新消息 | 时间=%s | 通道=%s]\n（你正在处理手头任务时，当前通道新发来了以下消息。如果对方在补充要求、改主意、提供新线索或让你先停下，请顺势调整并回应；如果只是顺带的旁白，继续手头的事即可。）\n",
		now.Format("2006-01-02 15:04 (Mon)"),
		inbox.channel,
	)
	text := strings.TrimSpace(header + lines)
	if len(media) > 0 {
		*messages = append(*messages, llm.Message{Role: "user", Content: append([]llm.ContentPart{{Type: "text", Text: text}}, media...)})
	} else {
		*messages = append(*messages, llm.Message{Role: "user", Content: text})
	}
	b.Logger.Info("mid-turn messages injected", "channel", inbox.channel, "count", len(flushed))
	evIDs := make([]string, 0, len(flushed))
	for _, ev := range flushed {
		evIDs = append(evIDs, ev.ID)
	}
	b.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:     tc.TraceID,
		RootTraceID: tc.RootTraceID,
		Category:    "turn",
		Action:      "midturn_inject",
		Channel:     inbox.channel,
		ActorID:     flushed[len(flushed)-1].Actor.ID,
		ActorName:   flushed[len(flushed)-1].Actor.Name,
		Status:      "ok",
		Summary:     fmt.Sprintf("injected %d mid-turn message(s)", len(flushed)),
	}, map[string]any{"count": len(flushed), "event_ids": evIDs, "step": tc.Step})
	return true
}

func formatEventLines(batch []Event, now time.Time) (string, []llm.ContentPart) {
	var textBuf strings.Builder
	var media []llm.ContentPart
	for _, ev := range batch {
		ts := ev.Timestamp.In(now.Location()).Format("15:04:05")
		who := ev.Actor.Name
		if who == "" {
			who = ev.Actor.ID
		}
		flags := ""
		if ev.Actor.IsMaster {
			flags += " [主人]"
		}
		if ev.AddressedToSelf {
			flags += " [叫了你]"
		}
		if ev.PlatformMsgID != "" {
			flags += fmt.Sprintf(" [msg_id=%s]", ev.PlatformMsgID)
		}
		if ev.ReplyToSummary != "" {
			textBuf.WriteString(fmt.Sprintf("  (引用：%s)\n", ev.ReplyToSummary))
			for _, p := range ev.ReplyImages {
				if p == "" {
					continue
				}
				media = append(media, llm.ContentPart{Type: "image_url", ImageURL: &llm.ImageURL{URL: p}})
				if tag, animated := gifTagForPath(p); tag != "" {
					if animated {
						textBuf.WriteString(fmt.Sprintf("  [引用GIF动图 (%s，视觉仅看首帧): %s]\n", tag, p))
					} else {
						textBuf.WriteString(fmt.Sprintf("  [引用GIF (%s): %s]\n", tag, p))
					}
				} else {
					textBuf.WriteString(fmt.Sprintf("  [引用图: %s]\n", p))
				}
			}
		}
		textBuf.WriteString(fmt.Sprintf("[%s] %s (id=%s)%s: %s\n", ts, who, ev.Actor.ID, flags, ev.Content))
		for _, m := range ev.Media {
			switch m.Kind {
			case "sticker":
				capText := strings.TrimSpace(m.Caption)
				if capText == "" {
					capText = "动画表情"
				}
				tag, animated := gifTagForAttachment(m)
				if m.Path != "" {
					if tag != "" && animated {
						textBuf.WriteString(fmt.Sprintf("  [GIF动图表情包 (%s): %s | 缓存位置: %s]\n", tag, capText, m.Path))
					} else if tag != "" {
						textBuf.WriteString(fmt.Sprintf("  [GIF表情包 (%s): %s | 缓存位置: %s]\n", tag, capText, m.Path))
					} else {
						textBuf.WriteString(fmt.Sprintf("  [表情包: %s | 缓存位置: %s]\n", capText, m.Path))
					}
				} else {
					textBuf.WriteString(fmt.Sprintf("  [表情包: %s]\n", capText))
				}
			case "image":
				if m.Path != "" {
					media = append(media, llm.ContentPart{Type: "image_url", ImageURL: &llm.ImageURL{URL: m.Path}})
					if tag, animated := gifTagForAttachment(m); tag != "" {
						if animated {
							textBuf.WriteString(fmt.Sprintf("  [附带GIF动图 (%s，视觉仅看首帧): %s]\n", tag, m.Path))
						} else {
							textBuf.WriteString(fmt.Sprintf("  [附带GIF (%s): %s]\n", tag, m.Path))
						}
					} else {
						textBuf.WriteString(fmt.Sprintf("  [附带图片: %s]\n", m.Path))
					}
				}
			case "audio":
				if m.Path != "" {
					media = append(media, llm.ContentPart{Type: "input_audio", InputAudio: &llm.InputAudio{Data: m.Path}})
					textBuf.WriteString(fmt.Sprintf("  [附带音频: %s]\n", mediaLabel(m)))
				}
			case "video":
				if m.Path != "" {
					media = append(media, llm.ContentPart{Type: "input_video", InputVideo: &llm.InputVideo{Data: m.Path}})
					textBuf.WriteString(fmt.Sprintf("  [附带视频: %s]\n", mediaLabel(m)))
				}
			default:
				if m.Path != "" {
					textBuf.WriteString(fmt.Sprintf("  [附带文件: %s (%s)]\n", m.Name, m.Path))
				}
			}
		}
	}
	return textBuf.String(), media
}

func gifTagForPath(path string) (string, bool) {
	if strings.TrimSpace(path) == "" {
		return "", false
	}
	meta := llm.InspectImageFile(path)
	if meta.MIME != "image/gif" {
		return "", false
	}
	return llm.FormatGIFSummary(meta.Frames, meta.DurationMs, meta.Width, meta.Height), meta.Animated
}

func gifTagForAttachment(m MediaAttachment) (string, bool) {
	if m.MimeType == "image/gif" {
		frames := m.Frames
		if frames <= 0 {
			frames = 1
		}
		return llm.FormatGIFSummary(frames, m.DurationMs, 0, 0), frames > 1
	}
	if m.MimeType != "" || strings.TrimSpace(m.Path) == "" {
		return "", false
	}
	return gifTagForPath(m.Path)
}

// mediaLabel keeps the sender's original file name visible for media that arrived as a chat file.
func mediaLabel(m MediaAttachment) string {
	if m.Name != "" {
		return m.Name + " | " + m.Path
	}
	return m.Path
}
