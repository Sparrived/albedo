package napcat

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"html"
	"io"
	"log/slog"
	"math/rand"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode"

	"github.com/gorilla/websocket"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

const (
	maxMediaDownloadBytes     = 20 << 20
	maxVideoDownloadBytes     = 100 << 20
	maxInlineMediaBytes       = 12 << 20 // base64 内联后约 16MB，贴近上游请求体上限
	napcatTempFallbackGroupID = "284840486"
	napcatTempPlaceholderName = "临时会话"
)

// 聊天里当文件发来的音视频按扩展名走原生多模态输入，其余仍当普通文件。
var (
	videoFileExts = map[string]bool{".mp4": true, ".mov": true, ".webm": true, ".mkv": true}
	audioFileExts = map[string]bool{".mp3": true, ".wav": true, ".ogg": true, ".flac": true, ".m4a": true, ".aac": true, ".aiff": true, ".opus": true, ".wma": true, ".amr": true}
)

// Adapter bridges a NapCat OneBot v11 forward WebSocket to an Albedo Being.
type Adapter struct {
	cfg      config.NapCatConfig
	being    *core.Being
	cacheDir string
	logger   *slog.Logger

	allowedGroups  map[string]bool
	allowedPrivate map[string]bool
	knownBots      map[string]bool
	annual         annualConfig
	annualBusy     sync.Map
	annualCount    atomic.Int32

	tempMu     sync.RWMutex
	tempGroups map[string]string // userID -> observed real groupID for temp session fallback
	userNames  map[string]string // userID -> cached non-placeholder display name

	connMu  sync.Mutex
	conn    *websocket.Conn
	writeMu sync.Mutex
	pending map[string]chan onebotResp
	pendMu  sync.Mutex
	echoSeq atomic.Uint64
	selfID  atomic.Value // string
}

type onebotResp struct {
	Status  string          `json:"status"`
	RetCode int             `json:"retcode"`
	Data    json.RawMessage `json:"data"`
	Message string          `json:"message"`
	Echo    string          `json:"echo"`
}

// NewAdapter constructs a NapCat adapter bound to a Being.
func NewAdapter(cfg config.NapCatConfig, being *core.Being, logger *slog.Logger) *Adapter {
	if logger == nil {
		logger = slog.Default()
	}
	ag := make(map[string]bool, len(cfg.AllowedGroups))
	for _, g := range cfg.AllowedGroups {
		if g = strings.TrimSpace(g); g != "" {
			ag[g] = true
		}
	}
	ap := make(map[string]bool, len(cfg.AllowedPrivate)+1)
	for _, u := range cfg.AllowedPrivate {
		if u = strings.TrimSpace(u); u != "" {
			ap[u] = true
		}
	}
	if m := strings.TrimSpace(cfg.MasterID); m != "" {
		ap[m] = true
	}
	kb := make(map[string]bool, len(cfg.KnownBotIDs))
	for _, b := range cfg.KnownBotIDs {
		if b = strings.TrimSpace(b); b != "" {
			kb[b] = true
		}
	}
	annual, reason := annualConfigFromEnv(os.Getenv)
	if reason != "" {
		logger.Warn("annual entry disabled", "reason", reason)
	}
	a := &Adapter{
		cfg:            cfg,
		being:          being,
		cacheDir:       filepath.Join(being.Config.DataDir, "media_cache"),
		logger:         logger,
		allowedGroups:  ag,
		allowedPrivate: ap,
		knownBots:      kb,
		annual:         annual,
		pending:        make(map[string]chan onebotResp),
	}
	a.selfID.Store(strings.TrimSpace(cfg.SelfID))
	_ = os.MkdirAll(a.cacheDir, 0o755)
	return a
}

// Name returns the canonical channel prefix "qq".
func (a *Adapter) Name() string { return "qq" }

// Run maintains the WebSocket connection with exponential backoff until ctx is cancelled.
func (a *Adapter) Run(ctx context.Context) error {
	backoff := time.Second
	for {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		err := a.connectAndServe(ctx)
		if ctx.Err() != nil {
			return ctx.Err()
		}
		a.logger.Warn("napcat ws disconnected, retrying", "err", err, "backoff", backoff)
		if a.being != nil {
			a.being.RecordAuditEventDetail(memory.AuditEvent{
				Category: "channel",
				Action:   "napcat_disconnected",
				Target:   a.cfg.WSURL,
				Status:   "error",
				Summary:  fmt.Sprintf("napcat ws disconnected (retry in %s): %v", backoff, err),
			}, map[string]any{"backoff_ms": backoff.Milliseconds(), "err": fmt.Sprint(err)})
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(backoff):
		}
		backoff *= 2
		if backoff > 30*time.Second {
			backoff = 30 * time.Second
		}
	}
}

func (a *Adapter) connectAndServe(ctx context.Context) error {
	header := http.Header{}
	if token := strings.TrimSpace(a.cfg.AccessToken); token != "" {
		header.Set("Authorization", "Bearer "+token)
	}
	dialer := websocket.Dialer{HandshakeTimeout: 10 * time.Second}
	conn, _, err := dialer.DialContext(ctx, a.cfg.WSURL, header)
	if err != nil {
		return err
	}
	a.connMu.Lock()
	a.conn = conn
	a.connMu.Unlock()
	a.logger.Info("napcat ws connected", "url", a.cfg.WSURL)
	if a.being != nil {
		a.being.RecordAuditEventDetail(memory.AuditEvent{
			Category: "channel",
			Action:   "napcat_connected",
			Target:   a.cfg.WSURL,
			Status:   "ok",
			Summary:  "napcat websocket connected",
		}, map[string]any{"self_id": a.cfg.SelfID, "annual_enabled": a.annual.enabled})
	}
	if a.annual.enabled {
		notifyCtx, stop := context.WithCancel(ctx)
		defer stop()
		go a.pollAnnual(notifyCtx)
	}

	defer func() {
		a.connMu.Lock()
		if a.conn == conn {
			a.conn = nil
		}
		a.connMu.Unlock()
		_ = conn.Close()
		a.failAllPending()
	}()

	// Close socket on context cancellation.
	done := make(chan struct{})
	defer close(done)
	go func() {
		select {
		case <-ctx.Done():
			_ = conn.Close()
		case <-done:
		}
	}()

	for {
		_, data, err := conn.ReadMessage()
		if err != nil {
			return err
		}
		go a.handleFrame(ctx, data)
	}
}

func (a *Adapter) handleFrame(ctx context.Context, raw []byte) {
	var probe struct {
		Echo     string `json:"echo"`
		PostType string `json:"post_type"`
	}
	if err := json.Unmarshal(raw, &probe); err != nil {
		return
	}
	if probe.Echo != "" {
		var resp onebotResp
		if err := json.Unmarshal(raw, &resp); err == nil {
			a.pendMu.Lock()
			ch := a.pending[resp.Echo]
			delete(a.pending, resp.Echo)
			a.pendMu.Unlock()
			if ch != nil {
				ch <- resp
			}
		}
		return
	}

	switch probe.PostType {
	case "message":
		a.handleMessageEvent(ctx, raw)
	case "notice":
		a.handleNoticeEvent(raw)
	}
}

func (a *Adapter) handleNoticeEvent(raw []byte) {
	var ev struct {
		NoticeType string `json:"notice_type"`
		SubType    string `json:"sub_type"`
		GroupID    any    `json:"group_id"`
		UserID     any    `json:"user_id"`
		TargetID   any    `json:"target_id"`
		SelfID     any    `json:"self_id"`
	}
	if err := json.Unmarshal(raw, &ev); err != nil {
		return
	}
	if ev.NoticeType != "notify" || ev.SubType != "poke" {
		return
	}
	self := a.resolveSelfID(ev.SelfID)
	target := idString(ev.TargetID)
	if self == "" || target != self {
		return
	}
	senderID := idString(ev.UserID)
	if senderID == "" || senderID == self {
		return
	}
	gid := idString(ev.GroupID)
	var chID string
	if gid != "" && gid != "0" {
		if len(a.allowedGroups) > 0 && !a.allowedGroups[gid] {
			return
		}
		chID = "qq:group:" + gid
	} else {
		if !a.cfg.AllowAllPrivate && !a.allowedPrivate[senderID] {
			return
		}
		chID = "qq:private:" + senderID
	}
	name := a.cachedUserName(senderID)
	if name == "" {
		name = senderID
	}
	a.being.Submit(core.Event{
		ID:              fmt.Sprintf("qq:poke:%s:%d", senderID, time.Now().UnixNano()),
		Source:          "qq",
		Channel:         chID,
		Actor:           core.Actor{ID: senderID, Name: name, IsMaster: senderID == strings.TrimSpace(a.cfg.MasterID), IsBot: a.knownBots[senderID]},
		Kind:            "poke",
		Content:         "戳了你一下",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	})
}

func (a *Adapter) handleMessageEvent(ctx context.Context, raw []byte) {
	var ev struct {
		MessageType string          `json:"message_type"`
		SubType     string          `json:"sub_type"`
		MessageID   any             `json:"message_id"`
		UserID      any             `json:"user_id"`
		GroupID     any             `json:"group_id"`
		TempSource  any             `json:"temp_source"`
		SelfID      any             `json:"self_id"`
		RawMessage  string          `json:"raw_message"`
		Message     json.RawMessage `json:"message"`
		Sender      struct {
			Nickname string `json:"nickname"`
			Card     string `json:"card"`
		} `json:"sender"`
	}
	if err := json.Unmarshal(raw, &ev); err != nil {
		return
	}
	self := a.resolveSelfID(ev.SelfID)
	uid := idString(ev.UserID)
	if uid == "" || uid == self {
		return
	}

	// 年度报告入口：命中严格指令即接管，不进入 Being 事件流；长耗时放独立协程，不阻塞读循环。
	if a.annualMuted(ev.MessageType, uid, ev.RawMessage) {
		return
	}
	if a.annualIntercept(ev.MessageType, idString(ev.GroupID), uid, ev.RawMessage) {
		if _, busy := a.annualBusy.LoadOrStore(uid, true); busy {
			return
		}
		if a.annualCount.Add(1) > 16 {
			a.annualCount.Add(-1)
			a.annualBusy.Delete(uid)
			return
		}
		go func() {
			defer a.annualBusy.Delete(uid)
			defer a.annualCount.Add(-1)
			a.handleAnnualCommand(ctx, ev.MessageType == "group", idString(ev.GroupID), uid)
		}()
		return
	}

	var chID string
	var tempGID string
	addressed := false
	switch ev.MessageType {
	case "group":
		gid := idString(ev.GroupID)
		if gid == "" {
			return
		}
		if len(a.allowedGroups) > 0 && !a.allowedGroups[gid] {
			return
		}
		a.rememberUserGroup(uid, gid)
		chID = "qq:group:" + gid
	case "private":
		if !a.cfg.AllowAllPrivate && !a.allowedPrivate[uid] {
			if a.logger != nil {
				a.logger.Debug("private message ignored by whitelist", "user_id", uid, "sub_type", ev.SubType)
			}
			return
		}
		if ev.SubType == "group" || ev.TempSource != nil {
			if gid := idString(ev.GroupID); isRealTempGroupID(gid) {
				tempGID = gid
				a.rememberUserGroup(uid, gid)
			}
		}
		chID = "qq:private:" + uid
		addressed = true
	default:
		return
	}

	speaker := strings.TrimSpace(ev.Sender.Card)
	if speaker == "" {
		speaker = strings.TrimSpace(ev.Sender.Nickname)
	}
	if speaker == "" || speaker == napcatTempPlaceholderName {
		speaker = a.resolveTempSpeakerName(ctx, uid, tempGID)
	} else {
		a.rememberUserName(uid, speaker)
	}

	content, media, segAddressed, mentionedOther, replyID := a.parseSegments(ctx, ev.Message, ev.RawMessage, self)
	if a.annualMuted(ev.MessageType, uid, content) {
		return
	}
	if segAddressed || a.mentionsSelfName(content) || a.matchesCommandPrefix(content) {
		addressed = true
	}

	replySummary := ""
	var replyImages []string
	if replyID != "" {
		summary, repliedToSelf, images := a.fetchReplySummary(ctx, replyID, self, chID)
		replySummary = summary
		replyImages = images
		if repliedToSelf {
			addressed = true
		}
	}
	if strings.TrimSpace(content) == "" && len(media) == 0 {
		return
	}

	// A user can quote or paste the bot's private ticket into an ordinary conversation.
	content = stripAnnualTicket(content)
	replySummary = stripAnnualTicket(replySummary)
	msgID := idString(ev.MessageID)
	a.being.Submit(core.Event{
		ID:               fmt.Sprintf("qq:%s:%s", chID, msgID),
		Source:           "qq",
		Channel:          chID,
		Actor:            core.Actor{ID: uid, Name: speaker, IsMaster: uid == strings.TrimSpace(a.cfg.MasterID), IsBot: a.knownBots[uid]},
		Kind:             "message",
		Content:          strings.TrimSpace(content),
		Media:            media,
		PlatformMsgID:    msgID,
		ReplyToSummary:   replySummary,
		ReplyImages:      replyImages,
		AddressedToSelf:  addressed,
		AddressedToOther: mentionedOther && !addressed,
		Timestamp:        time.Now().UTC(),
	})
}

func (a *Adapter) mentionsSelfName(content string) bool {
	lower := strings.ToLower(content)
	if name := strings.TrimSpace(a.being.Config.Name); name != "" && strings.Contains(lower, strings.ToLower(name)) {
		return true
	}
	for _, alias := range a.being.Config.Aliases {
		if al := strings.TrimSpace(alias); al != "" && strings.Contains(lower, strings.ToLower(al)) {
			return true
		}
	}
	return false
}

func (a *Adapter) matchesCommandPrefix(content string) bool {
	trimmed := strings.TrimSpace(content)
	if trimmed == "" || len(a.cfg.CommandPrefixes) == 0 {
		return false
	}
	lower := strings.ToLower(trimmed)
	for _, raw := range a.cfg.CommandPrefixes {
		pfx := strings.ToLower(strings.TrimSpace(raw))
		if pfx == "" {
			continue
		}
		if lower == pfx {
			return true
		}
		if strings.HasPrefix(lower, pfx) {
			rest := lower[len(pfx):]
			if len(rest) > 0 && (rest[0] == ' ' || rest[0] == '\t' || rest[0] == '\n') {
				return true
			}
		}
	}
	return false
}

func (a *Adapter) parseSegments(ctx context.Context, raw json.RawMessage, fallback string, selfID string) (string, []core.MediaAttachment, bool, bool, string) {
	var segs []struct {
		Type string         `json:"type"`
		Data map[string]any `json:"data"`
	}
	if err := json.Unmarshal(raw, &segs); err != nil {
		return fallback, nil, false, false, ""
	}
	var text strings.Builder
	var media []core.MediaAttachment
	addressed := false
	mentionedOther := false
	replyID := ""

	for _, seg := range segs {
		switch seg.Type {
		case "text":
			text.WriteString(fmt.Sprint(seg.Data["text"]))
		case "at":
			qq := idString(seg.Data["qq"])
			if qq == selfID || qq == "all" {
				addressed = true
			} else if qq != "" {
				mentionedOther = true
			}
			if qq != "" {
				text.WriteString("@" + qq + " ")
			}
		case "reply":
			if replyID == "" {
				replyID = idString(seg.Data["id"])
			}
		case "face":
			text.WriteString(fmt.Sprintf("[QQ表情:%v]", seg.Data["id"]))
		case "image":
			u := strVal(seg.Data["url"])
			if u == "" {
				u = strVal(seg.Data["file"])
			}
			localPath := a.downloadMedia(ctx, u, ".png", maxMediaDownloadBytes)
			kind := "image"
			if strVal(seg.Data["sub_type"]) == "1" || strVal(seg.Data["subType"]) == "1" {
				kind = "sticker"
			}
			if localPath != "" {
				media = append(media, buildImageAttachment(kind, localPath, ""))
			} else if kind == "sticker" {
				media = append(media, core.MediaAttachment{Kind: "sticker", Caption: "动画表情"})
			} else {
				text.WriteString("[图片]")
			}
		case "mface":
			u := strVal(seg.Data["url"])
			summary := strings.TrimSpace(strVal(seg.Data["summary"]))
			localPath := ""
			if strings.HasPrefix(u, "http://") || strings.HasPrefix(u, "https://") {
				localPath = a.downloadMedia(ctx, u, ".png", maxMediaDownloadBytes)
			}
			if localPath != "" {
				media = append(media, buildImageAttachment("sticker", localPath, summary))
			} else if summary != "" {
				media = append(media, core.MediaAttachment{Kind: "sticker", Caption: summary})
			}
		case "file":
			name := strVal(seg.Data["file"])
			ext := strings.ToLower(filepath.Ext(name))
			kind := "file"
			localPath := ""
			switch {
			case videoFileExts[ext]:
				kind = "video"
				localPath = a.fetchVideo(ctx, seg.Data, ext)
			case audioFileExts[ext]:
				kind = "audio"
				localPath = a.fetchAudio(ctx, seg.Data, ext)
			default:
				u := strVal(seg.Data["url"])
				if strings.HasPrefix(u, "http://") || strings.HasPrefix(u, "https://") {
					if ext == "" {
						ext = ".bin"
					}
					localPath = a.downloadMedia(ctx, u, ext, maxMediaDownloadBytes)
				}
			}
			if localPath != "" {
				media = append(media, core.MediaAttachment{Kind: kind, Path: localPath, Name: name})
			} else if name != "" {
				text.WriteString(fmt.Sprintf("[文件: %s]", name))
			}
		case "forward":
			fid := strVal(seg.Data["id"])
			if fid != "" {
				if preview := a.fetchForwardSummary(ctx, fid); preview != "" {
					text.WriteString(preview)
				} else {
					text.WriteString(fmt.Sprintf("[合并转发消息 id=%s]", fid))
				}
			} else {
				text.WriteString("[合并转发消息]")
			}
		case "json":
			if card := parseJSONCard(strVal(seg.Data["data"])); card != "" {
				text.WriteString(card)
			} else {
				text.WriteString("[卡片消息]")
			}
		case "xml":
			if card := parseXMLCard(strVal(seg.Data["data"])); card != "" {
				text.WriteString(card)
			} else {
				text.WriteString("[XML卡片消息]")
			}
		case "video":
			if p := a.fetchVideo(ctx, seg.Data, ".mp4"); p != "" {
				media = append(media, core.MediaAttachment{Kind: "video", Path: p})
			} else {
				text.WriteString("[视频]")
			}
		case "record":
			if p := a.fetchVoice(ctx, seg.Data); p != "" {
				media = append(media, core.MediaAttachment{Kind: "audio", Path: p})
			} else {
				text.WriteString("[语音消息]")
			}
		}
	}
	return text.String(), media, addressed, mentionedOther, replyID
}

type forwardMsgNode struct {
	Sender struct {
		Nickname string `json:"nickname"`
		Card     string `json:"card"`
		UserID   any    `json:"user_id"`
	} `json:"sender"`
	RawMessage string          `json:"raw_message"`
	Message    json.RawMessage `json:"message"`
	Content    json.RawMessage `json:"content"`
}

func (a *Adapter) fetchForwardSummary(ctx context.Context, forwardID string) string {
	return a.fetchForwardSummaryDepth(ctx, forwardID, 0, 4)
}

func (a *Adapter) fetchForwardSummaryDepth(ctx context.Context, forwardID string, depth, maxDepth int) string {
	reqCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	resp, err := a.callAPI(reqCtx, "get_forward_msg", map[string]any{"message_id": forwardID, "id": forwardID})
	if err != nil || len(resp.Data) == 0 {
		return ""
	}
	var payload struct {
		Messages []forwardMsgNode `json:"messages"`
	}
	if err := json.Unmarshal(resp.Data, &payload); err != nil || len(payload.Messages) == 0 {
		return ""
	}
	return a.formatForwardNodes(ctx, forwardID, payload.Messages, depth, maxDepth)
}

func (a *Adapter) formatForwardNodes(ctx context.Context, forwardID string, nodes []forwardMsgNode, depth, maxDepth int) string {
	indent := strings.Repeat("  ", depth+1)
	var b strings.Builder
	if forwardID != "" {
		b.WriteString(fmt.Sprintf("[合并转发消息 id=%s，共%d条]", forwardID, len(nodes)))
	} else {
		b.WriteString(fmt.Sprintf("[合并转发消息，共%d条]", len(nodes)))
	}
	limit := len(nodes)
	if limit > 15 {
		limit = 15
	}
	for i := 0; i < limit; i++ {
		m := nodes[i]
		who := strings.TrimSpace(m.Sender.Card)
		if who == "" {
			who = strings.TrimSpace(m.Sender.Nickname)
		}
		if who == "" {
			who = idString(m.Sender.UserID)
		}
		rawMsg := m.Message
		if len(rawMsg) == 0 || string(rawMsg) == "null" {
			rawMsg = m.Content
		}
		line, hasNested := a.extractForwardNodeText(ctx, rawMsg, m.RawMessage, depth, maxDepth)
		if !hasNested && len([]rune(line)) > 200 {
			line = string([]rune(line)[:200]) + "..."
		}
		b.WriteString(fmt.Sprintf("\n%s- %s: %s", indent, who, line))
	}
	if len(nodes) > limit {
		b.WriteString(fmt.Sprintf("\n%s...(其余 %d 条略)", indent, len(nodes)-limit))
	}
	return b.String()
}

func (a *Adapter) extractForwardNodeText(ctx context.Context, raw json.RawMessage, fallback string, depth, maxDepth int) (string, bool) {
	var segs []struct {
		Type string         `json:"type"`
		Data map[string]any `json:"data"`
	}
	if err := json.Unmarshal(raw, &segs); err != nil || len(segs) == 0 {
		return strings.TrimSpace(fallback), false
	}
	var out strings.Builder
	hasNested := false
	for _, s := range segs {
		switch s.Type {
		case "text":
			out.WriteString(fmt.Sprint(s.Data["text"]))
		case "image":
			if strVal(s.Data["sub_type"]) == "1" || strVal(s.Data["subType"]) == "1" {
				out.WriteString("[表情包]")
			} else {
				out.WriteString("[图片]")
			}
		case "at":
			out.WriteString("@" + idString(s.Data["qq"]) + " ")
		case "file":
			out.WriteString("[文件:" + strVal(s.Data["file"]) + "]")
		case "forward":
			innerID := strVal(s.Data["id"])
			if depth < maxDepth {
				// 1. Prefer inline nested content array if NapCat already included it.
				if rawInline, ok := s.Data["content"]; ok && rawInline != nil {
					if b, err := json.Marshal(rawInline); err == nil {
						var inlineNodes []forwardMsgNode
						if err := json.Unmarshal(b, &inlineNodes); err == nil && len(inlineNodes) > 0 {
							out.WriteString(a.formatForwardNodes(ctx, innerID, inlineNodes, depth+1, maxDepth))
							hasNested = true
							continue
						}
					}
				}
				// 2. Otherwise fetch nested forward recursively via get_forward_msg.
				if innerID != "" {
					if nested := a.fetchForwardSummaryDepth(ctx, innerID, depth+1, maxDepth); nested != "" {
						out.WriteString(nested)
						hasNested = true
						continue
					}
				}
			}
			if innerID != "" {
				out.WriteString(fmt.Sprintf("[嵌套转发 id=%s]", innerID))
			} else {
				out.WriteString("[嵌套转发]")
			}
		case "json":
			if card := parseJSONCard(strVal(s.Data["data"])); card != "" {
				out.WriteString(card)
			} else {
				out.WriteString("[卡片消息]")
			}
		case "xml":
			if card := parseXMLCard(strVal(s.Data["data"])); card != "" {
				out.WriteString(card)
			} else {
				out.WriteString("[XML卡片消息]")
			}
		case "video":
			out.WriteString("[视频]")
		case "record":
			out.WriteString("[语音消息]")
		}
	}
	res := strings.TrimSpace(out.String())
	if res == "" {
		return strings.TrimSpace(fallback), hasNested
	}
	return res, hasNested
}

func extractPlainMessageText(raw json.RawMessage, fallback string) string {
	var segs []struct {
		Type string         `json:"type"`
		Data map[string]any `json:"data"`
	}
	if err := json.Unmarshal(raw, &segs); err != nil || len(segs) == 0 {
		return strings.TrimSpace(fallback)
	}
	var out strings.Builder
	for _, s := range segs {
		switch s.Type {
		case "text":
			out.WriteString(fmt.Sprint(s.Data["text"]))
		case "image":
			if strVal(s.Data["sub_type"]) == "1" || strVal(s.Data["subType"]) == "1" {
				out.WriteString("[表情包]")
			} else {
				out.WriteString("[图片]")
			}
		case "at":
			out.WriteString("@" + idString(s.Data["qq"]) + " ")
		case "file":
			out.WriteString("[文件:" + strVal(s.Data["file"]) + "]")
		case "forward":
			if fid := strVal(s.Data["id"]); fid != "" {
				out.WriteString(fmt.Sprintf("[合并转发 id=%s]", fid))
			} else {
				out.WriteString("[合并转发]")
			}
		case "json":
			if card := parseJSONCard(strVal(s.Data["data"])); card != "" {
				out.WriteString(card)
			} else {
				out.WriteString("[卡片消息]")
			}
		case "xml":
			if card := parseXMLCard(strVal(s.Data["data"])); card != "" {
				out.WriteString(card)
			} else {
				out.WriteString("[XML卡片消息]")
			}
		case "video":
			out.WriteString("[视频]")
		case "record":
			out.WriteString("[语音消息]")
		}
	}
	res := strings.TrimSpace(out.String())
	if res == "" {
		return strings.TrimSpace(fallback)
	}
	return res
}

// ExecuteAction exposes safe native OneBot v11 / NapCat queries & actions via channel.ActionExecutor.
func (a *Adapter) ExecuteAction(ctx context.Context, action string, params map[string]any) (string, error) {
	reqCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()

	switch strings.ToLower(strings.TrimSpace(action)) {
	case "group_members":
		gid := strings.TrimSpace(strVal(params["group_id"]))
		if gid == "" {
			return "", fmt.Errorf("group_members 需要 group_id")
		}
		query := strings.ToLower(strings.TrimSpace(strVal(params["query"])))
		resp, err := a.callAPI(reqCtx, "get_group_member_list", map[string]any{"group_id": toIntOrString(gid)})
		if err != nil {
			return "", err
		}
		var members []struct {
			UserID   any    `json:"user_id"`
			Nickname string `json:"nickname"`
			Card     string `json:"card"`
			Role     string `json:"role"`
			Title    string `json:"title"`
		}
		if err := json.Unmarshal(resp.Data, &members); err != nil {
			return string(resp.Data), nil
		}
		var lines []string
		for _, m := range members {
			uid := idString(m.UserID)
			name := strings.TrimSpace(m.Card)
			if name == "" {
				name = strings.TrimSpace(m.Nickname)
			}
			if query != "" && !strings.Contains(strings.ToLower(name+" "+m.Nickname+" "+uid), query) {
				continue
			}
			roleTag := ""
			if m.Role == "owner" || m.Role == "admin" {
				roleTag = " [" + m.Role + "]"
			}
			if m.Title != "" {
				roleTag += " <" + m.Title + ">"
			}
			extra := ""
			if m.Card != "" && m.Nickname != "" && m.Card != m.Nickname {
				extra = " (昵称: " + m.Nickname + ")"
			}
			lines = append(lines, fmt.Sprintf("- %s (QQ %s)%s%s", name, uid, extra, roleTag))
			if len(lines) >= 80 {
				break
			}
		}
		if len(lines) == 0 {
			return "没有匹配到群成员。", nil
		}
		return fmt.Sprintf("群 %s 成员（展示 %d / 共 %d 人）：\n%s", gid, len(lines), len(members), strings.Join(lines, "\n")), nil

	case "user_info":
		uid := strings.TrimSpace(strVal(params["user_id"]))
		if uid == "" {
			return "", fmt.Errorf("user_info 需要 user_id")
		}
		gid := strings.TrimSpace(strVal(params["group_id"]))
		if gid != "" {
			resp, err := a.callAPI(reqCtx, "get_group_member_info", map[string]any{
				"group_id": toIntOrString(gid),
				"user_id":  toIntOrString(uid),
				"no_cache": true,
			})
			if err == nil && len(resp.Data) > 0 {
				return string(resp.Data), nil
			}
		}
		resp, err := a.callAPI(reqCtx, "get_stranger_info", map[string]any{"user_id": toIntOrString(uid), "no_cache": true})
		if err != nil {
			return "", err
		}
		return string(resp.Data), nil

	case "group_files":
		gid := strings.TrimSpace(strVal(params["group_id"]))
		if gid == "" {
			return "", fmt.Errorf("group_files 需要 group_id")
		}
		folderID := strings.TrimSpace(strVal(params["folder_id"]))
		apiName := "get_group_root_files"
		reqParams := map[string]any{"group_id": toIntOrString(gid)}
		if folderID != "" {
			apiName = "get_group_files_by_folder"
			reqParams["folder_id"] = folderID
		}
		resp, err := a.callAPI(reqCtx, apiName, reqParams)
		if err != nil {
			return "", err
		}
		var doc struct {
			Files []struct {
				FileID   string `json:"file_id"`
				FileName string `json:"file_name"`
				BusID    any    `json:"busid"`
				FileSize int64  `json:"file_size"`
			} `json:"files"`
			Folders []struct {
				FolderID   string `json:"folder_id"`
				FolderName string `json:"folder_name"`
				TotalCount int    `json:"total_file_count"`
			} `json:"folders"`
		}
		if err := json.Unmarshal(resp.Data, &doc); err != nil {
			return string(resp.Data), nil
		}
		var lines []string
		for _, f := range doc.Folders {
			lines = append(lines, fmt.Sprintf("[文件夹] %s (folder_id=%s, %d个文件)", f.FolderName, f.FolderID, f.TotalCount))
		}
		for i, f := range doc.Files {
			if i >= 50 {
				break
			}
			lines = append(lines, fmt.Sprintf("[文件] %s (%.1fKB | file_id=%s | busid=%s)", f.FileName, float64(f.FileSize)/1024.0, f.FileID, idString(f.BusID)))
		}
		if len(lines) == 0 {
			return "该目录下暂无群文件。", nil
		}
		return strings.Join(lines, "\n"), nil

	case "download_group_file":
		gid := strings.TrimSpace(strVal(params["group_id"]))
		fid := strings.TrimSpace(strVal(params["file_id"]))
		if gid == "" || fid == "" {
			return "", fmt.Errorf("download_group_file 需要 group_id 和 file_id")
		}
		reqParams := map[string]any{"group_id": toIntOrString(gid), "file_id": fid}
		if bus := strings.TrimSpace(strVal(params["busid"])); bus != "" {
			reqParams["busid"] = toIntOrString(bus)
		}
		resp, err := a.callAPI(reqCtx, "get_group_file_url", reqParams)
		if err != nil {
			return "", err
		}
		var urlResp struct {
			URL string `json:"url"`
		}
		if err := json.Unmarshal(resp.Data, &urlResp); err != nil || strings.TrimSpace(urlResp.URL) == "" {
			return "", fmt.Errorf("未获取到群文件下载链接: %s", string(resp.Data))
		}
		fileName := filepath.Base(strings.TrimSpace(strVal(params["file_name"])))
		if fileName == "" || fileName == "." || fileName == "/" {
			fileName = "group_file_" + time.Now().Format("20060102_150405")
		}
		outDir := filepath.Join(a.being.Config.HomeDir, "group_files")
		_ = os.MkdirAll(outDir, 0o755)
		dst := filepath.Join(outDir, fileName)
		req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, urlResp.URL, nil)
		if err != nil {
			return "", err
		}
		httpResp, err := http.DefaultClient.Do(req)
		if err != nil {
			return "", err
		}
		defer httpResp.Body.Close()
		if httpResp.StatusCode >= 400 {
			return "", fmt.Errorf("下载群文件 HTTP %d", httpResp.StatusCode)
		}
		data, err := io.ReadAll(io.LimitReader(httpResp.Body, 32*1024*1024))
		if err != nil {
			return "", err
		}
		if err := os.WriteFile(dst, data, 0o644); err != nil {
			return "", err
		}
		return fmt.Sprintf("已下载群文件到 ~/group_files/%s (%.1fKB)，可用 read_document / read_image / file_read 查看。", fileName, float64(len(data))/1024.0), nil

	case "read_forward":
		fid := strings.TrimSpace(strVal(params["forward_id"]))
		if fid == "" {
			fid = strings.TrimSpace(strVal(params["message_id"]))
		}
		if fid == "" {
			return "", fmt.Errorf("read_forward 需要 forward_id")
		}
		summary := a.fetchForwardSummary(reqCtx, fid)
		if summary == "" {
			return "", fmt.Errorf("未能读取合并转发消息 %s", fid)
		}
		return summary, nil

	case "send_like":
		uid := strings.TrimSpace(strVal(params["user_id"]))
		if uid == "" {
			return "", fmt.Errorf("send_like 需要 user_id")
		}
		times := 1
		if tStr := strings.TrimSpace(strVal(params["times"])); tStr != "" {
			if n, err := strconv.Atoi(tStr); err == nil && n > 0 {
				times = n
			}
		}
		if times > 10 {
			times = 10
		}
		if _, err := a.callAPI(reqCtx, "send_like", map[string]any{"user_id": toIntOrString(uid), "times": times}); err != nil {
			return "", err
		}
		return fmt.Sprintf("已给 QQ %s 点了 %d 个赞。", uid, times), nil

	case "group_history":
		gid := strings.TrimSpace(strVal(params["group_id"]))
		if gid == "" {
			return "", fmt.Errorf("group_history 需要 group_id")
		}
		count := 20
		if cStr := strings.TrimSpace(strVal(params["count"])); cStr != "" {
			if n, err := strconv.Atoi(cStr); err == nil && n > 0 && n <= 40 {
				count = n
			}
		}
		resp, err := a.callAPI(reqCtx, "get_group_msg_history", map[string]any{
			"group_id": toIntOrString(gid),
			"count":    count,
		})
		if err != nil {
			return "", err
		}
		var hist struct {
			Messages []struct {
				Time   int64 `json:"time"`
				Sender struct {
					Nickname string `json:"nickname"`
					Card     string `json:"card"`
					UserID   any    `json:"user_id"`
				} `json:"sender"`
				RawMessage string          `json:"raw_message"`
				Message    json.RawMessage `json:"message"`
			} `json:"messages"`
		}
		if err := json.Unmarshal(resp.Data, &hist); err != nil {
			return string(resp.Data), nil
		}
		loc := a.being.Config.Location()
		var lines []string
		for _, m := range hist.Messages {
			who := strings.TrimSpace(m.Sender.Card)
			if who == "" {
				who = strings.TrimSpace(m.Sender.Nickname)
			}
			if who == "" {
				who = idString(m.Sender.UserID)
			}
			ts := time.Unix(m.Time, 0).In(loc).Format("01-02 15:04")
			txt := extractPlainMessageText(m.Message, m.RawMessage)
			if len([]rune(txt)) > 160 {
				txt = string([]rune(txt)[:160]) + "..."
			}
			lines = append(lines, fmt.Sprintf("[%s] %s: %s", ts, who, txt))
		}
		if len(lines) == 0 {
			return "没有拉取到群历史消息。", nil
		}
		return strings.Join(lines, "\n"), nil

	default:
		return "", fmt.Errorf("不支持的 QQ 操作 %q", action)
	}
}

// replyImageHosts lists the QQ image CDN hosts that are safe to download for quoted replies.
var replyImageHosts = []string{
	"multimedia.nt.qq.com.cn",
	"gchat.qpic.cn",
	"multimedia.qpic.cn",
}

// replyImageClient downloads quoted-reply images only, validating every redirect hop stays on QQ CDNs.
var replyImageClient = &http.Client{
	CheckRedirect: func(req *http.Request, via []*http.Request) error {
		if len(via) >= 5 {
			return fmt.Errorf("too many redirects")
		}
		if !isQQImageHost(req.URL.String()) {
			return fmt.Errorf("reply image redirect to non-QQ host %q", req.URL.Host)
		}
		return nil
	},
}

func isQQImageHost(rawURL string) bool {
	u, err := url.Parse(rawURL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") {
		return false
	}
	host := strings.ToLower(u.Hostname())
	for _, h := range replyImageHosts {
		h = strings.ToLower(h)
		if host == h || strings.HasSuffix(host, "."+h) {
			return true
		}
	}
	return false
}

func (a *Adapter) fetchReplySummary(ctx context.Context, msgID, selfID, chID string) (string, bool, []string) {
	reqCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	resp, err := a.callAPI(reqCtx, "get_msg", map[string]any{"message_id": toIntOrString(msgID)})
	if err != nil || len(resp.Data) == 0 {
		return "", false, nil
	}
	summary, images, repliedToSelf := a.replyFromGetMsg(ctx, resp.Data, selfID, chID)
	return summary, repliedToSelf, images
}

// replyFromGetMsg parses a get_msg payload into a quoted summary plus cached reply images.
// A quoted message that does not belong to the current channel (another group, or any group
// reply in a private chat) is dropped entirely so cross-group content never leaks.
func (a *Adapter) replyFromGetMsg(ctx context.Context, data json.RawMessage, selfID, chID string) (string, []string, bool) {
	var payload struct {
		MessageType string          `json:"message_type"`
		RawMessage  string          `json:"raw_message"`
		Message     json.RawMessage `json:"message"`
		UserID      any             `json:"user_id"`
		TargetID    any             `json:"target_id"`
		GroupID     any             `json:"group_id"`
		Sender      struct {
			UserID   any    `json:"user_id"`
			Nickname string `json:"nickname"`
			Card     string `json:"card"`
		} `json:"sender"`
	}
	if err := json.Unmarshal(data, &payload); err != nil {
		return "", nil, false
	}
	groupID := idString(payload.GroupID)
	if !replyChannelMatches(chID, payload.MessageType, groupID) {
		return "", nil, false
	}
	senderID := idString(payload.Sender.UserID)
	if senderID == "" {
		senderID = idString(payload.UserID)
	}
	repliedToSelf := selfID != "" && senderID == selfID
	if strings.HasPrefix(chID, "qq:private:") {
		if repliedToSelf {
			if targetID := idString(payload.TargetID); targetID != "" && targetID != "0" && chID != "qq:private:"+targetID {
				return "", nil, false
			}
		} else if chID != "qq:private:"+senderID {
			return "", nil, false
		}
	}
	who := payload.Sender.Card
	if who == "" {
		who = payload.Sender.Nickname
	}
	if who == napcatTempPlaceholderName {
		if cached := a.cachedUserName(senderID); cached != "" {
			who = cached
		}
	}

	text, images, ok := a.replySegments(ctx, payload.Message)
	if !ok {
		text, images = replyRawFallback(payload.RawMessage), nil
	}
	if who != "" {
		return fmt.Sprintf("%s: %s", who, text), images, repliedToSelf
	}
	return text, images, repliedToSelf
}

// replyChannelMatches reports whether a quoted message belongs to the current channel.
// Temp private messages in NapCat carry message_type="private" alongside a non-zero
// source group_id; checking message_type keeps them valid in private chats while
// preventing them from ever leaking into the source group.
func replyChannelMatches(chID, msgType, groupID string) bool {
	isGroup, id, err := parseQQChannel(chID)
	if err != nil || id == "" {
		return false
	}
	msgType = strings.TrimSpace(strings.ToLower(msgType))
	if !isGroup {
		if msgType == "private" {
			return true
		}
		if msgType == "group" {
			return false
		}
		return groupID == "" || groupID == "0"
	}
	if msgType == "private" {
		return false
	}
	return id == groupID
}

// replySegments renders the quoted message segments and caches up to 4 QQ images (6s budget).
// The bool reports whether the segment payload was usable at all (false triggers raw fallback).
func (a *Adapter) replySegments(ctx context.Context, raw json.RawMessage) (string, []string, bool) {
	var segs []struct {
		Type string         `json:"type"`
		Data map[string]any `json:"data"`
	}
	if len(raw) == 0 || json.Unmarshal(raw, &segs) != nil || len(segs) == 0 {
		return "", nil, false
	}
	dlCtx, cancel := context.WithTimeout(ctx, 6*time.Second)
	defer cancel()

	var sb strings.Builder
	var images []string
	for _, seg := range segs {
		switch seg.Type {
		case "text":
			writeBoundedText(&sb, fmt.Sprint(seg.Data["text"]))
		case "at":
			if qq := idString(seg.Data["qq"]); qq != "" {
				sb.WriteString("@" + qq + " ")
			}
		case "face":
			sb.WriteString(fmt.Sprintf("[QQ表情:%v]", seg.Data["id"]))
		case "image", "mface":
			u := strVal(seg.Data["url"])
			if u == "" {
				u = strVal(seg.Data["file"])
			}
			summary := strings.TrimSpace(strVal(seg.Data["summary"]))
			if !strings.HasPrefix(u, "https://") && !strings.HasPrefix(u, "http://") {
				u = ""
			}
			if len(images) < 4 && isQQImageHost(u) {
				if p := a.downloadReplyImage(dlCtx, u); p != "" {
					images = append(images, p)
				}
			}
			if seg.Type == "mface" && summary != "" {
				sb.WriteString(summary)
				if u != "" {
					sb.WriteString(" ")
				}
			}
			if u != "" {
				sb.WriteString(fmt.Sprintf("[图片: %s]", u))
			} else if seg.Type != "mface" || summary == "" {
				sb.WriteString("[图片]")
			}
		case "file":
			if name := strVal(seg.Data["file"]); name != "" {
				sb.WriteString(fmt.Sprintf("[文件: %s]", name))
			}
		default:
		}
	}
	return sb.String(), images, sb.Len() > 0 || len(images) > 0
}

// downloadReplyImage fetches a quoted-reply image through the QQ-only client.
func (a *Adapter) downloadReplyImage(ctx context.Context, rawURL string) string {
	return a.downloadMediaVia(ctx, rawURL, ".png", replyImageClient, maxMediaDownloadBytes)
}

// replyRawFallback renders raw_message/CQ codes without truncating links, limiting only non-link prose.
func replyRawFallback(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	cqRe := regexp.MustCompile(`\[CQ:([a-zA-Z_]+)((?:,[^\]]*)?)\]`)
	var sb strings.Builder
	last := 0
	for _, m := range cqRe.FindAllStringSubmatchIndex(raw, -1) {
		writeBoundedText(&sb, raw[last:m[0]])
		typ := raw[m[2]:m[3]]
		attrs := raw[m[4]:m[5]]
		switch typ {
		case "image", "mface":
			u := ""
			for _, kv := range strings.Split(attrs, ",") {
				if strings.HasPrefix(kv, "url=") {
					u = html.UnescapeString(strings.TrimPrefix(kv, "url="))
				}
			}
			if u == "" {
				sb.WriteString("[图片]")
			} else {
				sb.WriteString(fmt.Sprintf("[图片: %s]", u))
			}
		case "face":
			sb.WriteString("[QQ表情]")
		case "file":
			sb.WriteString("[文件]")
		default:
			sb.WriteString(fmt.Sprintf("[%s]", typ))
		}
		last = m[1]
	}
	writeBoundedText(&sb, raw[last:])
	return sb.String()
}

// writeBoundedText writes text, truncating long non-link prose but keeping http(s) links intact.
func writeBoundedText(sb *strings.Builder, text string) {
	if text == "" {
		return
	}
	linkRe := regexp.MustCompile(`https?://\S+`)
	urls := linkRe.FindAllStringIndex(text, -1)
	if len(urls) == 0 {
		sb.WriteString(limitNonLink(text, 200))
		return
	}
	// Keep every link whole; cap surrounding prose segments.
	last := 0
	for i, idx := range urls {
		sb.WriteString(limitNonLink(text[last:idx[0]], 60))
		if i > 0 {
			sb.WriteString(" ")
		}
		sb.WriteString(text[idx[0]:idx[1]])
		last = idx[1]
	}
	sb.WriteString(limitNonLink(text[last:], 60))
}

func limitNonLink(text string, max int) string {
	r := []rune(text)
	if len(r) <= max {
		return text
	}
	return string(r[:max]) + "..."
}

func (a *Adapter) downloadMedia(ctx context.Context, url, defaultExt string, maxBytes int64) string {
	return a.downloadMediaVia(ctx, url, defaultExt, http.DefaultClient, maxBytes)
}

func buildImageAttachment(kind, localPath, caption string) core.MediaAttachment {
	att := core.MediaAttachment{
		Kind:    kind,
		Path:    localPath,
		Caption: caption,
	}
	meta := llm.InspectImageFile(localPath)
	if meta.MIME != "" {
		att.MimeType = meta.MIME
	}
	if meta.MIME == "image/gif" {
		att.Frames = meta.Frames
		if meta.Animated && meta.DurationMs > 0 {
			att.DurationMs = meta.DurationMs
		}
	}
	return att
}

// downloadMediaVia downloads url into the media cache using the given HTTP client.
// For image downloads (defaultExt == ".png"), it sniffs actual magic bytes so GIF/JPEG/WebP
// files are stored with their true extension (.gif/.jpg/.webp) instead of disguising GIFs as .png.
func (a *Adapter) downloadMediaVia(ctx context.Context, url, defaultExt string, client *http.Client, maxBytes int64) string {
	if !strings.HasPrefix(url, "http://") && !strings.HasPrefix(url, "https://") {
		if _, err := os.Stat(url); err == nil {
			return url
		}
		return ""
	}
	sum := sha256.Sum256([]byte(url))
	stem := hex.EncodeToString(sum[:12])
	if defaultExt == ".png" {
		for _, ext := range []string{".gif", ".png", ".jpg", ".webp"} {
			cand := filepath.Join(a.cacheDir, stem+ext)
			if _, err := os.Stat(cand); err == nil {
				return cand
			}
		}
	} else {
		dst := filepath.Join(a.cacheDir, stem+defaultExt)
		if _, err := os.Stat(dst); err == nil {
			return dst
		}
	}
	dlCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(dlCtx, http.MethodGet, url, nil)
	if err != nil {
		return ""
	}
	resp, err := client.Do(req)
	if err != nil {
		return ""
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return ""
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxBytes))
	if err != nil || len(data) == 0 || int64(len(data)) >= maxBytes {
		return ""
	}
	ext := defaultExt
	if defaultExt == ".png" {
		ext = llm.SniffImageExtension(data, defaultExt)
	}
	dst := filepath.Join(a.cacheDir, stem+ext)
	if err := os.WriteFile(dst, data, 0o644); err != nil {
		return ""
	}
	return dst
}

// fetchVideo caches a video for native model input, shrinking it first unless it is already a small MP4.
func (a *Adapter) fetchVideo(ctx context.Context, data map[string]any, ext string) string {
	path := a.downloadMedia(ctx, mediaSource(data), ext, maxVideoDownloadBytes)
	if path == "" {
		return ""
	}
	st, err := os.Stat(path)
	if err != nil {
		return ""
	}
	if ext == ".mp4" && st.Size() <= maxInlineMediaBytes {
		return path
	}
	return a.shrinkVideo(ctx, path)
}

// fetchAudio caches an audio file for native model input, transcoding it unless it is already a small MP3/WAV.
func (a *Adapter) fetchAudio(ctx context.Context, data map[string]any, ext string) string {
	path := a.downloadMedia(ctx, mediaSource(data), ext, maxMediaDownloadBytes)
	if path == "" {
		return ""
	}
	st, err := os.Stat(path)
	if err != nil {
		return ""
	}
	if (ext == ".mp3" || ext == ".wav") && st.Size() <= maxInlineMediaBytes {
		return path
	}
	return a.transcodeAudio(ctx, path)
}

func mediaSource(data map[string]any) string {
	if u := strVal(data["url"]); u != "" {
		return u
	}
	return strVal(data["file"])
}

func (a *Adapter) shrinkVideo(ctx context.Context, src string) string {
	return a.runFFmpeg(ctx, src, ".small.mp4",
		"-vf", "scale='min(640,iw)':-2", "-r", "12",
		"-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
		"-c:a", "aac", "-b:a", "48k", "-ac", "1")
}

func (a *Adapter) transcodeAudio(ctx context.Context, src string) string {
	return a.runFFmpeg(ctx, src, ".small.mp3", "-vn", "-c:a", "libmp3lame", "-q:a", "5")
}

// runFFmpeg transcodes src into a cached file with the given suffix, returning it only when small enough to inline.
func (a *Adapter) runFFmpeg(ctx context.Context, src, suffix string, args ...string) string {
	ffmpegBin, err := exec.LookPath("ffmpeg")
	if err != nil {
		return ""
	}
	sum := sha256.Sum256([]byte(src))
	dst := filepath.Join(a.cacheDir, hex.EncodeToString(sum[:12])+suffix)
	if st, err := os.Stat(dst); err == nil && st.Size() > 0 && st.Size() <= maxInlineMediaBytes {
		return dst
	}
	ffCtx, cancel := context.WithTimeout(ctx, 120*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ffCtx, ffmpegBin, append(append([]string{"-y", "-v", "error", "-i", src}, args...), dst)...)
	if err := cmd.Run(); err != nil {
		_ = os.Remove(dst)
		return ""
	}
	st, err := os.Stat(dst)
	if err != nil || st.Size() == 0 || st.Size() > maxInlineMediaBytes {
		_ = os.Remove(dst)
		return ""
	}
	return dst
}

// fetchVoice has NapCat decode the SILK voice message to MP3 (ffmpeg cannot decode SILK)
// and copies the result into the local media cache.
func (a *Adapter) fetchVoice(ctx context.Context, data map[string]any) string {
	file := strVal(data["file"])
	if file == "" {
		return ""
	}
	resp, err := a.callAPI(ctx, "get_record", map[string]any{"file": file, "out_format": "mp3"})
	if err != nil {
		a.logger.Warn("voice: get_record failed, using text placeholder", "file", file, "err", err)
		return ""
	}
	var out struct {
		File   string `json:"file"`
		Base64 string `json:"base64"`
		URL    string `json:"url"`
	}
	if err := json.Unmarshal(resp.Data, &out); err != nil {
		return ""
	}
	var b []byte
	var readErr error
	if out.File != "" {
		b, readErr = os.ReadFile(out.File)
	}
	if len(b) == 0 && out.Base64 != "" {
		if decoded, derr := base64.StdEncoding.DecodeString(strings.TrimSpace(out.Base64)); derr == nil && len(decoded) > 0 {
			b = decoded
			readErr = nil
		}
	}
	if len(b) == 0 && (strings.HasPrefix(out.URL, "http://") || strings.HasPrefix(out.URL, "https://")) {
		if dl := a.downloadMedia(ctx, out.URL, ".mp3", maxMediaDownloadBytes); dl != "" {
			return dl
		}
	}
	if len(b) == 0 {
		if out.File != "" {
			a.logger.Warn("voice: converted file unreadable, mount NapCat's temp dir into albedo", "file", out.File, "err", readErr)
		}
		return ""
	}
	key := out.File
	if key == "" {
		key = file
	}
	sum := sha256.Sum256([]byte(key))
	dst := filepath.Join(a.cacheDir, hex.EncodeToString(sum[:12])+".mp3")
	if err := os.WriteFile(dst, b, 0o644); err != nil {
		return ""
	}
	return dst
}

// Send delivers an OutgoingMessage via OneBot v11 WebSocket APIs.
func (a *Adapter) Send(ctx context.Context, msg channel.OutgoingMessage) (string, error) {
	isGroup, targetID, err := parseQQChannel(msg.Channel)
	if err != nil {
		return "", err
	}

	// 1. Optional poke.
	if msg.PokeUserID != "" {
		if isGroup {
			_, _ = a.callAPI(ctx, "group_poke", map[string]any{
				"group_id": toIntOrString(targetID),
				"user_id":  toIntOrString(msg.PokeUserID),
			})
		} else {
			_, _ = a.callAPI(ctx, "friend_poke", map[string]any{
				"user_id": toIntOrString(msg.PokeUserID),
			})
		}
	}

	var lastMsgID string

	// 1b. Structured Briefing delivery -> bespoke Briefing Card PNG + link-bearing forward message.
	if msg.Briefing != nil && len(msg.Briefing.Items) > 0 {
		now := time.Now().In(a.being.Config.Location())
		pngBytes, rerr := RenderBriefingCardPNG(ctx, a.being.Config.Name, *msg.Briefing, now)
		if rerr == nil && len(pngBytes) > 0 {
			var segs []map[string]any
			if msg.ReplyToID != "" {
				segs = append(segs, map[string]any{"type": "reply", "data": map[string]any{"id": msg.ReplyToID}})
			}
			if isGroup {
				for _, uid := range msg.MentionIDs {
					if uid = strings.TrimSpace(uid); uid != "" {
						segs = append(segs, map[string]any{"type": "at", "data": map[string]any{"qq": uid}})
					}
				}
			}
			segs = append(segs, map[string]any{
				"type": "image",
				"data": map[string]any{"file": "base64://" + base64.StdEncoding.EncodeToString(pngBytes)},
			})
			mid, serr := a.sendSegments(ctx, isGroup, targetID, segs)
			if serr != nil {
				return lastMsgID, serr
			}
			if mid != "" {
				lastMsgID = mid
			}
			if err := sleepCtx(ctx, 700*time.Millisecond); err != nil {
				return lastMsgID, err
			}
		} else if rerr != nil {
			a.logger.Warn("briefing card render failed, falling back to forward message only", "err", rerr)
		}
		nodes := BuildBriefingForwardNodes(*msg.Briefing, now)
		if len(nodes) > 0 {
			if err := a.sendForwardNodes(ctx, isGroup, targetID, nodes); err != nil {
				return lastMsgID, err
			}
		}
	}

	// 2. Rich Markdown or long text -> Albedo Note Card PNG + copyable forward message.
	sentTextAsCard := false
	if strings.TrimSpace(msg.Text) != "" && ShouldRenderAsCard(msg.Text) {
		sentTextAsCard = true
		now := time.Now().In(a.being.Config.Location())
		pngBytes, rerr := RenderCardPNG(ctx, a.being.Config.Name, msg.Text, now)
		if rerr == nil && len(pngBytes) > 0 {
			var segs []map[string]any
			if msg.ReplyToID != "" {
				segs = append(segs, map[string]any{"type": "reply", "data": map[string]any{"id": msg.ReplyToID}})
			}
			if isGroup {
				for _, uid := range msg.MentionIDs {
					if uid = strings.TrimSpace(uid); uid != "" {
						segs = append(segs, map[string]any{"type": "at", "data": map[string]any{"qq": uid}})
					}
				}
			}
			segs = append(segs, map[string]any{
				"type": "image",
				"data": map[string]any{"file": "base64://" + base64.StdEncoding.EncodeToString(pngBytes)},
			})
			mid, serr := a.sendSegments(ctx, isGroup, targetID, segs)
			if serr != nil {
				return lastMsgID, serr
			}
			if mid != "" {
				lastMsgID = mid
			}
			if err := sleepCtx(ctx, 700*time.Millisecond); err != nil {
				return lastMsgID, err
			}
		} else if rerr != nil {
			a.logger.Warn("albedo card render failed, falling back to forward message only", "err", rerr)
		}
		// Always follow up with a copyable forward message containing the full raw text.
		if err := a.sendForwardText(ctx, isGroup, targetID, msg.Text); err != nil {
			return lastMsgID, err
		}
	}

	// 2b. Ordinary casual chat text (naturally packed bubbles + human-like typing cadence).
	var chunks []string
	if !sentTextAsCard {
		chunks = splitForDelivery(msg.Text)
	}
	for i, chunk := range chunks {
		var segs []map[string]any
		if i == 0 && msg.ReplyToID != "" {
			segs = append(segs, map[string]any{"type": "reply", "data": map[string]any{"id": msg.ReplyToID}})
		}
		if i == 0 && isGroup {
			for _, uid := range msg.MentionIDs {
				if uid = strings.TrimSpace(uid); uid != "" {
					segs = append(segs, map[string]any{"type": "at", "data": map[string]any{"qq": uid}})
					segs = append(segs, map[string]any{"type": "text", "data": map[string]any{"text": " "}})
				}
			}
		}
		segs = append(segs, map[string]any{"type": "text", "data": map[string]any{"text": chunk}})
		mid, serr := a.sendSegments(ctx, isGroup, targetID, segs)
		if serr != nil {
			return lastMsgID, serr
		}
		if mid != "" {
			lastMsgID = mid
		}
		if i < len(chunks)-1 {
			if err := sleepCtx(ctx, typingDelayFor(chunks[i+1])); err != nil {
				return lastMsgID, err
			}
		}
	}

	// 3. Normal images via base64:// (works cleanly across Docker container boundaries).
	for _, p := range msg.ImagePaths {
		if len(chunks) > 0 || sentTextAsCard {
			if err := sleepCtx(ctx, 800*time.Millisecond); err != nil {
				return lastMsgID, err
			}
		}
		b64, rerr := fileToBase64URI(p)
		if rerr != nil {
			return lastMsgID, rerr
		}
		mid, serr := a.sendSegments(ctx, isGroup, targetID, []map[string]any{
			{"type": "image", "data": map[string]any{"file": b64}},
		})
		if serr != nil {
			return lastMsgID, serr
		}
		if mid != "" {
			lastMsgID = mid
		}
	}

	// 3b. Stickers carry sub_type="1" so QQ renders them at sticker size instead of full image size.
	for i, p := range msg.StickerPaths {
		if len(chunks) > 0 || sentTextAsCard || len(msg.ImagePaths) > 0 || i > 0 {
			jitter := time.Duration(rand.Intn(400)) * time.Millisecond
			if err := sleepCtx(ctx, 750*time.Millisecond+jitter); err != nil {
				return lastMsgID, err
			}
		}
		b64, rerr := fileToBase64URI(p)
		if rerr != nil {
			return lastMsgID, rerr
		}
		mid, serr := a.sendSegments(ctx, isGroup, targetID, []map[string]any{
			{"type": "image", "data": map[string]any{"file": b64, "sub_type": "1"}},
		})
		if serr != nil {
			return lastMsgID, serr
		}
		if mid != "" {
			lastMsgID = mid
		}
	}

	// 4. Files via upload_group_file / upload_private_file using base64://.
	for _, p := range msg.FilePaths {
		b64, rerr := fileToBase64URI(p)
		if rerr != nil {
			return lastMsgID, rerr
		}
		action := "upload_private_file"
		params := map[string]any{
			"user_id": toIntOrString(targetID),
			"file":    b64,
			"name":    filepath.Base(p),
		}
		if isGroup {
			action = "upload_group_file"
			params = map[string]any{
				"group_id": toIntOrString(targetID),
				"file":     b64,
				"name":     filepath.Base(p),
			}
		}
		if _, serr := a.callAPI(ctx, action, params); serr != nil {
			return lastMsgID, serr
		}
	}

	return lastMsgID, nil
}

func (a *Adapter) sendSegments(ctx context.Context, isGroup bool, targetID string, segs []map[string]any) (string, error) {
	action := "send_private_msg"
	params := map[string]any{
		"user_id": toIntOrString(targetID),
		"message": segs,
	}
	if isGroup {
		action = "send_group_msg"
		params = map[string]any{
			"group_id": toIntOrString(targetID),
			"message":  segs,
		}
	}
	resp, err := a.callAPI(ctx, action, params)
	if err != nil && !isGroup && isTempSessionRequiredErr(err) {
		if gid := a.resolveVerifiedTempGroup(ctx, targetID); gid != "" {
			retryParams := map[string]any{
				"user_id":  toIntOrString(targetID),
				"group_id": toIntOrString(gid),
				"message":  segs,
			}
			if rresp, rerr := a.callAPI(ctx, action, retryParams); rerr == nil {
				resp, err = rresp, nil
			} else {
				err = rerr
			}
		}
	}
	if err != nil {
		return "", err
	}
	var out struct {
		MessageID any `json:"message_id"`
	}
	_ = json.Unmarshal(resp.Data, &out)
	return idString(out.MessageID), nil
}

func (a *Adapter) sendForwardText(ctx context.Context, isGroup bool, targetID, text string) error {
	parts := SplitForwardNodes(text, forwardNodeMaxRunes)
	return a.sendForwardNodes(ctx, isGroup, targetID, parts)
}

func (a *Adapter) sendForwardNodes(ctx context.Context, isGroup bool, targetID string, parts []string) error {
	if len(parts) == 0 {
		return nil
	}
	uin := a.resolveSelfID(nil)
	if uin == "" {
		uin = "10000"
	}
	nickname := strings.TrimSpace(a.being.Config.Name)
	if nickname == "" {
		nickname = "月白"
	}
	nodes := make([]map[string]any, 0, len(parts))
	for _, part := range parts {
		nodes = append(nodes, map[string]any{
			"type": "node",
			"data": map[string]any{
				"uin":      uin,
				"nickname": nickname,
				"content": []map[string]any{
					{"type": "text", "data": map[string]any{"text": part}},
				},
			},
		})
	}
	action := "send_private_forward_msg"
	params := map[string]any{"user_id": toIntOrString(targetID), "messages": nodes}
	if isGroup {
		action = "send_group_forward_msg"
		params = map[string]any{"group_id": toIntOrString(targetID), "messages": nodes}
	}
	_, err := a.callAPI(ctx, action, params)
	if err != nil && !isGroup && isTempSessionRequiredErr(err) {
		if gid := a.resolveVerifiedTempGroup(ctx, targetID); gid != "" {
			retryParams := map[string]any{
				"user_id":  toIntOrString(targetID),
				"group_id": toIntOrString(gid),
				"messages": nodes,
			}
			if _, rerr := a.callAPI(ctx, action, retryParams); rerr == nil {
				return nil
			} else {
				return rerr
			}
		}
	}
	return err
}

func isRealTempGroupID(gid string) bool {
	gid = strings.TrimSpace(gid)
	return gid != "" && gid != "0" && gid != napcatTempFallbackGroupID
}

func (a *Adapter) rememberUserGroup(uid, gid string) {
	uid = strings.TrimSpace(uid)
	if uid == "" || !isRealTempGroupID(gid) {
		return
	}
	a.tempMu.Lock()
	if a.tempGroups == nil {
		a.tempGroups = make(map[string]string)
	}
	a.tempGroups[uid] = strings.TrimSpace(gid)
	a.tempMu.Unlock()
}

func (a *Adapter) cachedUserGroup(uid string) string {
	a.tempMu.RLock()
	gid := a.tempGroups[strings.TrimSpace(uid)]
	a.tempMu.RUnlock()
	return gid
}

func (a *Adapter) rememberUserName(uid, name string) {
	uid = strings.TrimSpace(uid)
	name = strings.TrimSpace(name)
	if uid == "" || name == "" || name == napcatTempPlaceholderName {
		return
	}
	a.tempMu.Lock()
	if a.userNames == nil {
		a.userNames = make(map[string]string)
	}
	a.userNames[uid] = name
	a.tempMu.Unlock()
}

func (a *Adapter) cachedUserName(uid string) string {
	a.tempMu.RLock()
	name := a.userNames[strings.TrimSpace(uid)]
	a.tempMu.RUnlock()
	return name
}

// resolveTempSpeakerName recovers a real display name when NapCat sends a group temp
// message with an empty or placeholder ("临时会话") sender nickname.
func (a *Adapter) resolveTempSpeakerName(ctx context.Context, uid, gid string) string {
	if cached := a.cachedUserName(uid); cached != "" {
		return cached
	}
	if isRealTempGroupID(gid) {
		reqCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
		resp, err := a.callAPI(reqCtx, "get_group_member_info", map[string]any{
			"group_id": toIntOrString(gid),
			"user_id":  toIntOrString(uid),
		})
		cancel()
		if err == nil && len(resp.Data) > 0 {
			var m struct {
				Card     string `json:"card"`
				Nickname string `json:"nickname"`
			}
			if json.Unmarshal(resp.Data, &m) == nil {
				name := strings.TrimSpace(m.Card)
				if name == "" {
					name = strings.TrimSpace(m.Nickname)
				}
				if name != "" && name != napcatTempPlaceholderName {
					a.rememberUserName(uid, name)
					return name
				}
			}
		}
	}
	reqCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	resp, err := a.callAPI(reqCtx, "get_stranger_info", map[string]any{
		"user_id": toIntOrString(uid),
	})
	cancel()
	if err == nil && len(resp.Data) > 0 {
		var u struct {
			Nickname string `json:"nickname"`
		}
		if json.Unmarshal(resp.Data, &u) == nil {
			if name := strings.TrimSpace(u.Nickname); name != "" && name != napcatTempPlaceholderName {
				a.rememberUserName(uid, name)
				return name
			}
		}
	}
	return uid
}

func (a *Adapter) isGroupMember(ctx context.Context, gid, uid string) bool {
	if !isRealTempGroupID(gid) || strings.TrimSpace(uid) == "" {
		return false
	}
	reqCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	resp, err := a.callAPI(reqCtx, "get_group_member_info", map[string]any{
		"group_id": toIntOrString(gid),
		"user_id":  toIntOrString(uid),
		"no_cache": true,
	})
	if err != nil || resp.Status != "ok" || resp.RetCode != 0 || len(resp.Data) == 0 {
		return false
	}
	var member struct {
		GroupID any `json:"group_id"`
		UserID  any `json:"user_id"`
	}
	if json.Unmarshal(resp.Data, &member) != nil {
		return false
	}
	return idString(member.UserID) == uid && idString(member.GroupID) == gid
}

// resolveVerifiedTempGroup finds a group that uid actually belongs to before attaching
// group_id to send_private_msg. Verifying membership prevents NapCat's peer resolver
// from falling back to a public group send when a user_id cannot be resolved.
func (a *Adapter) resolveVerifiedTempGroup(ctx context.Context, uid string) string {
	tried := make(map[string]bool)
	if gid := a.cachedUserGroup(uid); isRealTempGroupID(gid) {
		tried[gid] = true
		if a.isGroupMember(ctx, gid, uid) {
			return gid
		}
	}
	for _, raw := range a.cfg.AllowedGroups {
		gid := strings.TrimSpace(raw)
		if !isRealTempGroupID(gid) || tried[gid] {
			continue
		}
		tried[gid] = true
		if a.isGroupMember(ctx, gid, uid) {
			a.rememberUserGroup(uid, gid)
			return gid
		}
	}
	for gid := range a.allowedGroups {
		if !isRealTempGroupID(gid) || tried[gid] {
			continue
		}
		tried[gid] = true
		if a.isGroupMember(ctx, gid, uid) {
			a.rememberUserGroup(uid, gid)
			return gid
		}
	}
	return ""
}

func isTempSessionRequiredErr(err error) bool {
	if err == nil {
		return false
	}
	msg := strings.ToLower(err.Error())
	return strings.Contains(msg, "添加对方为好友") ||
		strings.Contains(msg, "非好友") ||
		strings.Contains(msg, "临时会话")
}

func (a *Adapter) callAPI(ctx context.Context, action string, params map[string]any) (onebotResp, error) {
	a.connMu.Lock()
	conn := a.conn
	a.connMu.Unlock()
	if conn == nil {
		return onebotResp{}, fmt.Errorf("napcat ws not connected")
	}

	echo := fmt.Sprintf("albedo-%d", a.echoSeq.Add(1))
	ch := make(chan onebotResp, 1)
	a.pendMu.Lock()
	a.pending[echo] = ch
	a.pendMu.Unlock()

	payload, _ := json.Marshal(map[string]any{
		"action": action,
		"params": params,
		"echo":   echo,
	})

	a.writeMu.Lock()
	_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
	err := conn.WriteMessage(websocket.TextMessage, payload)
	a.writeMu.Unlock()
	if err != nil {
		a.pendMu.Lock()
		delete(a.pending, echo)
		a.pendMu.Unlock()
		return onebotResp{}, err
	}

	timer := time.NewTimer(15 * time.Second)
	defer timer.Stop()
	select {
	case resp, ok := <-ch:
		if !ok {
			return onebotResp{}, fmt.Errorf("napcat ws closed before ack")
		}
		if resp.RetCode != 0 && resp.Status != "ok" {
			return resp, fmt.Errorf("onebot %s failed (retcode=%d): %s", action, resp.RetCode, resp.Message)
		}
		return resp, nil
	case <-timer.C:
		a.pendMu.Lock()
		delete(a.pending, echo)
		a.pendMu.Unlock()
		return onebotResp{}, fmt.Errorf("onebot %s timed out", action)
	case <-ctx.Done():
		a.pendMu.Lock()
		delete(a.pending, echo)
		a.pendMu.Unlock()
		return onebotResp{}, ctx.Err()
	}
}

func (a *Adapter) failAllPending() {
	a.pendMu.Lock()
	for k, ch := range a.pending {
		close(ch)
		delete(a.pending, k)
	}
	a.pendMu.Unlock()
}

func (a *Adapter) resolveSelfID(raw any) string {
	if s := idString(raw); s != "" && s != "0" {
		a.selfID.Store(s)
		return s
	}
	if v, ok := a.selfID.Load().(string); ok {
		return v
	}
	return ""
}

func parseQQChannel(ch string) (isGroup bool, id string, err error) {
	if strings.HasPrefix(ch, "qq:group:") {
		return true, strings.TrimPrefix(ch, "qq:group:"), nil
	}
	if strings.HasPrefix(ch, "qq:private:") {
		return false, strings.TrimPrefix(ch, "qq:private:"), nil
	}
	return false, "", fmt.Errorf("invalid qq channel %q", ch)
}

func fileToBase64URI(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	return "base64://" + base64.StdEncoding.EncodeToString(data), nil
}

func idString(v any) string {
	switch x := v.(type) {
	case nil:
		return ""
	case string:
		return strings.TrimSpace(x)
	case float64:
		return strconv.FormatInt(int64(x), 10)
	case int64:
		return strconv.FormatInt(x, 10)
	case int:
		return strconv.Itoa(x)
	case json.Number:
		return x.String()
	default:
		return strings.TrimSpace(fmt.Sprint(x))
	}
}

func strVal(v any) string {
	if v == nil {
		return ""
	}
	return strings.TrimSpace(fmt.Sprint(v))
}

func toIntOrString(s string) any {
	if n, err := strconv.ParseInt(strings.TrimSpace(s), 10, 64); err == nil {
		return n
	}
	return s
}

var (
	xmlAttrBriefRe  = regexp.MustCompile(`brief="([^"]+)"`)
	xmlAttrURLRe    = regexp.MustCompile(`url="([^"]+)"`)
	xmlTagTitleRe   = regexp.MustCompile(`<title[^>]*>([^<]+)</title>`)
	xmlTagSummaryRe = regexp.MustCompile(`<summary[^>]*>([^<]+)</summary>`)
)

// parseJSONCard extracts readable source/title/description/URL fields from QQ Ark JSON cards
// (Bilibili miniapps, news/link shares, music cards, location cards, multimsg previews, etc.).
func parseJSONCard(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if !strings.HasPrefix(s, "{") {
		s = strings.TrimSpace(html.UnescapeString(s))
	}
	var doc map[string]any
	if err := json.Unmarshal([]byte(s), &doc); err != nil {
		// Retry after HTML unescaping in case CQ entities like &#44; or &amp; were inside JSON.
		unesc := strings.TrimSpace(html.UnescapeString(s))
		if err2 := json.Unmarshal([]byte(unesc), &doc); err2 != nil {
			return ""
		}
	}

	prompt := cleanCardField(strVal(doc["prompt"]))
	topDesc := cleanCardField(strVal(doc["desc"]))

	var tag, title, desc, link, extra string
	if meta, ok := doc["meta"].(map[string]any); ok {
		// 1. Mini-program share (e.g. Bilibili / Xiaohongshu / Zhihu / Weibo)
		if d1, ok := meta["detail_1"].(map[string]any); ok {
			tag = firstNonEmpty(cleanCardField(strVal(d1["title"])), cleanCardField(strVal(d1["desc"])))
			desc = cleanCardField(strVal(d1["desc"]))
			if tag == desc {
				tag = ""
			}
			link = firstNonEmpty(cleanCardField(strVal(d1["qqdocurl"])), cleanCardField(strVal(d1["url"])))
			if host, ok := d1["host"].(map[string]any); ok {
				if nick := cleanCardField(strVal(host["nick"])); nick != "" {
					extra = "分享者: " + nick
				}
			}
		}
		// 2. Link / article share (com.tencent.structmsg news)
		if news, ok := meta["news"].(map[string]any); ok {
			tag = firstNonEmpty(tag, cleanCardField(strVal(news["tag"])))
			title = firstNonEmpty(title, cleanCardField(strVal(news["title"])))
			desc = firstNonEmpty(desc, cleanCardField(strVal(news["desc"])))
			link = firstNonEmpty(link, cleanCardField(strVal(news["jumpUrl"])), cleanCardField(strVal(news["url"])))
		}
		// 3. Music share
		if music, ok := meta["music"].(map[string]any); ok {
			tag = firstNonEmpty(tag, cleanCardField(strVal(music["tag"])), "音乐")
			title = firstNonEmpty(title, cleanCardField(strVal(music["title"])))
			desc = firstNonEmpty(desc, cleanCardField(strVal(music["desc"])))
			link = firstNonEmpty(link, cleanCardField(strVal(music["jumpUrl"])), cleanCardField(strVal(music["musicUrl"])))
		}
		// 4. Location share
		if loc, ok := meta["Location.Search"].(map[string]any); ok {
			tag = firstNonEmpty(tag, "位置")
			title = firstNonEmpty(title, cleanCardField(strVal(loc["name"])))
			desc = firstNonEmpty(desc, cleanCardField(strVal(loc["address"])))
		}
		// 5. Forwarded preview card (com.tencent.multimsg)
		if det, ok := meta["detail"].(map[string]any); ok {
			tag = firstNonEmpty(tag, cleanCardField(strVal(det["source"])))
			title = firstNonEmpty(title, cleanCardField(strVal(det["summary"])))
			if items, ok := det["news"].([]any); ok && len(items) > 0 {
				var previews []string
				for i, it := range items {
					if i >= 4 {
						break
					}
					if m, ok := it.(map[string]any); ok {
						if txt := cleanCardField(strVal(m["text"])); txt != "" {
							previews = append(previews, txt)
						}
					}
				}
				if len(previews) > 0 {
					desc = firstNonEmpty(desc, strings.Join(previews, " / "))
				}
			}
		}
		// 6. Generic fallback across any other meta.<subobject>
		if title == "" && desc == "" && link == "" {
			for _, v := range meta {
				sub, ok := v.(map[string]any)
				if !ok {
					continue
				}
				tag = firstNonEmpty(tag, cleanCardField(strVal(sub["tag"])), cleanCardField(strVal(sub["source"])))
				title = firstNonEmpty(title, cleanCardField(strVal(sub["title"])), cleanCardField(strVal(sub["name"])))
				desc = firstNonEmpty(desc, cleanCardField(strVal(sub["desc"])), cleanCardField(strVal(sub["summary"])), cleanCardField(strVal(sub["text"])))
				link = firstNonEmpty(link, cleanCardField(strVal(sub["jumpUrl"])), cleanCardField(strVal(sub["qqdocurl"])), cleanCardField(strVal(sub["url"])), cleanCardField(strVal(sub["link"])))
			}
		}
	}

	if tag == "" && topDesc != "" && topDesc != desc && topDesc != title {
		tag = topDesc
	}

	var parts []string
	if title != "" {
		parts = append(parts, title)
	}
	if desc != "" && desc != title {
		parts = append(parts, desc)
	}
	if extra != "" {
		parts = append(parts, extra)
	}
	if link != "" {
		parts = append(parts, "链接: "+link)
	}

	header := "分享卡片"
	if tag != "" {
		header += " | " + tag
	}
	if len(parts) > 0 {
		return fmt.Sprintf("[%s] %s", header, strings.Join(parts, " | "))
	}
	if prompt != "" {
		return fmt.Sprintf("[%s] %s", header, prompt)
	}
	return ""
}

func parseXMLCard(raw string) string {
	s := strings.TrimSpace(html.UnescapeString(raw))
	if s == "" {
		return ""
	}
	var parts []string
	if m := xmlTagTitleRe.FindStringSubmatch(s); len(m) > 1 {
		if t := cleanCardField(m[1]); t != "" {
			parts = append(parts, t)
		}
	}
	if m := xmlTagSummaryRe.FindStringSubmatch(s); len(m) > 1 {
		if d := cleanCardField(m[1]); d != "" {
			parts = append(parts, d)
		}
	}
	if m := xmlAttrURLRe.FindStringSubmatch(s); len(m) > 1 {
		if u := cleanCardField(m[1]); u != "" {
			parts = append(parts, "链接: "+u)
		}
	}
	if len(parts) > 0 {
		return "[XML卡片] " + strings.Join(parts, " | ")
	}
	if m := xmlAttrBriefRe.FindStringSubmatch(s); len(m) > 1 {
		if b := cleanCardField(m[1]); b != "" {
			return "[XML卡片] " + b
		}
	}
	return ""
}

func cleanCardField(s string) string {
	s = strings.TrimSpace(html.UnescapeString(s))
	s = strings.ReplaceAll(s, "\r", " ")
	s = strings.ReplaceAll(s, "\n", " ")
	if len([]rune(s)) > 200 {
		s = string([]rune(s)[:200]) + "…"
	}
	return s
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if v != "" {
			return v
		}
	}
	return ""
}

type textSpan struct {
	start int
	end   int
}

var pairedDelimClose = map[rune]rune{
	'(': ')',
	'（': '）',
	'[': ']',
	'【': '】',
	'{': '}',
	'「': '」',
	'『': '』',
	'《': '》',
	'〈': '〉',
	'“': '”',
	'‘': '’',
}

var closingDelimSet = map[rune]bool{
	')': true, '）': true,
	']': true, '】': true,
	'}': true,
	'」': true, '』': true,
	'》': true, '〉': true,
	'”': true, '’': true,
}

func isSentenceTerm(r rune) bool {
	switch r {
	case '。', '！', '？', '!', '?', '～':
		return true
	}
	return false
}

func isASCIIDigit(r rune) bool {
	return r >= '0' && r <= '9'
}

// isNumericRangeTilde reports whether runes[i] ('～') sits inside a numeric range
// such as "1300～1500" or "0～300" and should not be treated as a sentence ending.
func isNumericRangeTilde(runes []rune, i int) bool {
	if i <= 0 || i >= len(runes)-1 {
		return false
	}
	prev := runes[i-1]
	next := runes[i+1]
	return (isASCIIDigit(prev) || prev == '%') && isASCIIDigit(next)
}

func hasURLPrefix(runes []rune) bool {
	if len(runes) >= 7 && string(runes[:7]) == "http://" {
		return true
	}
	if len(runes) >= 8 && string(runes[:8]) == "https://" {
		return true
	}
	return false
}

func isURLTerminator(r rune) bool {
	if unicode.IsSpace(r) {
		return true
	}
	switch r {
	case '，', '。', '！', '？', '、', '；', '：', '（', '）', '「', '」', '『', '』', '《', '》', '【', '】', '“', '”':
		return true
	}
	return false
}

// computePairedDepthDeltas matches balanced bracket/quote pairs in runes and
// returns per-rune nesting depth deltas (+1 at matched openers, -1 at matched
// closers). Unmatched stray openers (e.g. playful trailing "喵（") are left at
// delta 0 so they never lock out sentence splitting for the rest of the reply.
func computePairedDepthDeltas(runes []rune) []int {
	deltas := make([]int, len(runes))
	type openEntry struct {
		closer rune
		idx    int
	}
	var stack []openEntry
	for i, r := range runes {
		if r == '"' {
			matched := -1
			for k := len(stack) - 1; k >= 0; k-- {
				if stack[k].closer == '"' {
					matched = k
					break
				}
			}
			if matched >= 0 {
				deltas[stack[matched].idx]++
				deltas[i]--
				stack = stack[:matched]
			} else {
				stack = append(stack, openEntry{closer: '"', idx: i})
			}
			continue
		}
		if closer, ok := pairedDelimClose[r]; ok {
			stack = append(stack, openEntry{closer: closer, idx: i})
			continue
		}
		if closingDelimSet[r] {
			for k := len(stack) - 1; k >= 0; k-- {
				if stack[k].closer == r {
					deltas[stack[k].idx]++
					deltas[i]--
					stack = stack[:k]
					break
				}
			}
		}
	}
	return deltas
}

// splitSentenceSpans partitions text into byte spans at top-level sentence
// endings and line breaks, without ever splitting inside matched brackets/quotes,
// numeric ranges ("1300～1500"), or URLs.
func splitSentenceSpans(text string) []textSpan {
	runes := []rune(text)
	if len(runes) == 0 {
		return nil
	}
	bytePos := make([]int, len(runes)+1)
	off := 0
	for i, r := range runes {
		bytePos[i] = off
		off += len(string(r))
	}
	bytePos[len(runes)] = len(text)

	deltas := computePairedDepthDeltas(runes)
	var spans []textSpan
	depth := 0
	segStart := 0
	segHasBody := false

	for i := 0; i < len(runes); {
		if deltas[i] != 0 {
			depth += deltas[i]
			segHasBody = true
			i++
			continue
		}
		if depth == 0 {
			if hasURLPrefix(runes[i:]) {
				for i < len(runes) && deltas[i] == 0 && !isURLTerminator(runes[i]) {
					i++
				}
				segHasBody = true
				continue
			}
			if runes[i] == '\n' || runes[i] == '\r' {
				if strings.TrimSpace(text[bytePos[segStart]:bytePos[i]]) != "" {
					spans = append(spans, textSpan{start: bytePos[segStart], end: bytePos[i]})
					segHasBody = false
				}
				for i < len(runes) && (runes[i] == '\n' || runes[i] == '\r') {
					i++
				}
				segStart = i
				continue
			}
			if isSentenceTerm(runes[i]) && !(runes[i] == '～' && isNumericRangeTilde(runes, i)) {
				if !segHasBody {
					i++
					continue
				}
				for i < len(runes) && deltas[i] == 0 && isSentenceTerm(runes[i]) && !(runes[i] == '～' && isNumericRangeTilde(runes, i)) {
					i++
				}
				for i < len(runes) && deltas[i] == 0 && closingDelimSet[runes[i]] {
					i++
				}
				spans = append(spans, textSpan{start: bytePos[segStart], end: bytePos[i]})
				segHasBody = false
				for i < len(runes) && (runes[i] == ' ' || runes[i] == '\t') {
					i++
				}
				segStart = i
				continue
			}
		}
		if !unicode.IsSpace(runes[i]) {
			segHasBody = true
		}
		i++
	}
	if segStart < len(runes) && strings.TrimSpace(text[bytePos[segStart]:]) != "" {
		spans = append(spans, textSpan{start: bytePos[segStart], end: len(text)})
	}
	return spans
}

// isStandaloneEmoticonFragment reports whether s is a pure kaomoji / emoji /
// short symbolic tail (no CJK prose and no multi-word text) that should stay
// glued to the preceding sentence instead of becoming a lonely bubble.
func isStandaloneEmoticonFragment(s string) bool {
	s = strings.TrimSpace(s)
	if s == "" {
		return false
	}
	runes := []rune(s)
	if len(runes) > 20 {
		return false
	}
	hasSymbolOrBracket := false
	hasKaomojiGlyph := false
	hasSpace := false
	asciiWordRun := 0
	maxASCIIWord := 0
	for _, r := range runes {
		if unicode.Is(unicode.Han, r) {
			return false
		}
		if unicode.IsSpace(r) {
			hasSpace = true
			asciiWordRun = 0
			continue
		}
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') {
			asciiWordRun++
			if asciiWordRun > maxASCIIWord {
				maxASCIIWord = asciiWordRun
			}
		} else {
			asciiWordRun = 0
		}
		if unicode.IsSymbol(r) || unicode.IsPunct(r) || r > 0x7f {
			hasSymbolOrBracket = true
		}
		if (unicode.IsSymbol(r) || r > 0x7f) && r != '（' && r != '）' {
			hasKaomojiGlyph = true
		}
	}
	if !hasSpace {
		if hasSymbolOrBracket {
			return true
		}
		// Short single-token ASCII emoticon/interjection like QAQ, OwO, hhh, www.
		return len(runes) <= 8
	}
	// Allow kaomoji with internal spaces like "( •̀ω•́ )" or "( ｡•̀ᴗ-)✧".
	if !hasKaomojiGlyph || maxASCIIWord > 1 {
		return false
	}
	closer, ok := pairedDelimClose[runes[0]]
	if !ok {
		return false
	}
	for _, r := range runes[1:] {
		if r == closer {
			return true
		}
	}
	return false
}

// splitForDelivery packs casual chat prose into at most 3 natural bubbles
// (packing short sentences together so replies don't fragment into too many messages),
// while keeping code blocks, structured Markdown lists/tables, matched brackets/quotes,
// numeric ranges, URLs, and trailing kaomoji intact.
func splitForDelivery(text string) []string {
	text = strings.TrimSpace(text)
	if text == "" {
		return nil
	}
	runes := []rune(text)
	if strings.Contains(text, "```") || strings.Contains(text, "\n- ") || strings.Contains(text, "\n1. ") || len(runes) > 320 || len(runes) <= 22 {
		return []string{text}
	}
	rawSpans := splitSentenceSpans(text)
	var parts []textSpan
	for _, sp := range rawSpans {
		part := strings.TrimSpace(text[sp.start:sp.end])
		if part == "" {
			continue
		}
		if len(parts) > 0 && isStandaloneEmoticonFragment(part) {
			parts[len(parts)-1].end = sp.end
			continue
		}
		parts = append(parts, sp)
	}
	var outSpans []textSpan
	const minChunkRunes = 20
	const maxBubbles = 3
	hasCur := false
	var cur textSpan
	for _, sp := range parts {
		if hasCur && len([]rune(strings.TrimSpace(text[cur.start:cur.end]))) >= minChunkRunes && len(outSpans) < maxBubbles-1 {
			outSpans = append(outSpans, cur)
			hasCur = false
		}
		if !hasCur {
			cur = sp
			hasCur = true
		} else {
			cur.end = sp.end
		}
	}
	if hasCur {
		outSpans = append(outSpans, cur)
	}
	// Avoid sending a tiny orphan tail bubble (e.g. a 3-8 char exclamation or leftover emoticon).
	if len(outSpans) >= 2 && len([]rune(strings.TrimSpace(text[outSpans[len(outSpans)-1].start:outSpans[len(outSpans)-1].end]))) <= 8 {
		outSpans[len(outSpans)-2].end = outSpans[len(outSpans)-1].end
		outSpans = outSpans[:len(outSpans)-1]
	}
	out := make([]string, 0, len(outSpans))
	for _, sp := range outSpans {
		if s := strings.TrimSpace(text[sp.start:sp.end]); s != "" {
			out = append(out, s)
		}
	}
	if len(out) == 0 {
		return []string{text}
	}
	return out
}

// typingDelayFor returns a natural human-like pause (~1.1s–2.6s) proportional to the next bubble's length.
func typingDelayFor(nextText string) time.Duration {
	n := len([]rune(strings.TrimSpace(nextText)))
	baseMs := 950 + n*45
	if baseMs > 2400 {
		baseMs = 2400
	}
	jitterMs := rand.Intn(350)
	return time.Duration(baseMs+jitterMs) * time.Millisecond
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}
