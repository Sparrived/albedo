package napcat

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"math/rand"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/gorilla/websocket"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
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

	connMu   sync.Mutex
	conn     *websocket.Conn
	writeMu  sync.Mutex
	pending  map[string]chan onebotResp
	pendMu   sync.Mutex
	echoSeq  atomic.Uint64
	selfID   atomic.Value // string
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
	a := &Adapter{
		cfg:            cfg,
		being:          being,
		cacheDir:       filepath.Join(being.Config.DataDir, "media_cache"),
		logger:         logger,
		allowedGroups:  ag,
		allowedPrivate: ap,
		knownBots:      kb,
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
	a.being.Submit(core.Event{
		ID:              fmt.Sprintf("qq:poke:%s:%d", senderID, time.Now().UnixNano()),
		Source:          "qq",
		Channel:         chID,
		Actor:           core.Actor{ID: senderID, Name: senderID, IsMaster: senderID == strings.TrimSpace(a.cfg.MasterID)},
		Kind:            "poke",
		Content:         "戳了你一下",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	})
}

func (a *Adapter) handleMessageEvent(ctx context.Context, raw []byte) {
	var ev struct {
		MessageType string          `json:"message_type"`
		MessageID   any             `json:"message_id"`
		UserID      any             `json:"user_id"`
		GroupID     any             `json:"group_id"`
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

	var chID string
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
		chID = "qq:group:" + gid
	case "private":
		if !a.cfg.AllowAllPrivate && !a.allowedPrivate[uid] {
			return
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
	if speaker == "" {
		speaker = uid
	}

	content, media, segAddressed, mentionedOther, replyID := a.parseSegments(ctx, ev.Message, ev.RawMessage, self)
	if segAddressed || a.mentionsSelfName(content) {
		addressed = true
	}

	replySummary := ""
	if replyID != "" {
		summary, repliedToSelf := a.fetchReplySummary(ctx, replyID, self)
		replySummary = summary
		if repliedToSelf {
			addressed = true
		}
	}
	if strings.TrimSpace(content) == "" && len(media) == 0 {
		return
	}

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
			localPath := a.downloadMedia(ctx, u, ".png")
			kind := "image"
			if strVal(seg.Data["sub_type"]) == "1" || strVal(seg.Data["subType"]) == "1" {
				kind = "sticker"
			}
			if localPath != "" {
				media = append(media, core.MediaAttachment{Kind: kind, Path: localPath})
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
				localPath = a.downloadMedia(ctx, u, ".png")
			}
			if localPath != "" || summary != "" {
				media = append(media, core.MediaAttachment{Kind: "sticker", Path: localPath, Caption: summary})
			}
		case "file":
			name := strVal(seg.Data["file"])
			u := strVal(seg.Data["url"])
			localPath := ""
			if strings.HasPrefix(u, "http://") || strings.HasPrefix(u, "https://") {
				ext := filepath.Ext(name)
				if ext == "" {
					ext = ".bin"
				}
				localPath = a.downloadMedia(ctx, u, ext)
			}
			if localPath != "" {
				media = append(media, core.MediaAttachment{Kind: "file", Path: localPath, Name: name})
			} else if name != "" {
				text.WriteString(fmt.Sprintf("[文件: %s]", name))
			}
		case "forward":
			text.WriteString("[合并转发消息]")
		}
	}
	return text.String(), media, addressed, mentionedOther, replyID
}

func (a *Adapter) fetchReplySummary(ctx context.Context, msgID, selfID string) (string, bool) {
	reqCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	resp, err := a.callAPI(reqCtx, "get_msg", map[string]any{"message_id": toIntOrString(msgID)})
	if err != nil || len(resp.Data) == 0 {
		return "", false
	}
	var payload struct {
		RawMessage string `json:"raw_message"`
		UserID     any    `json:"user_id"`
		Sender     struct {
			UserID   any    `json:"user_id"`
			Nickname string `json:"nickname"`
			Card     string `json:"card"`
		} `json:"sender"`
	}
	if err := json.Unmarshal(resp.Data, &payload); err != nil {
		return "", false
	}
	senderID := idString(payload.Sender.UserID)
	if senderID == "" {
		senderID = idString(payload.UserID)
	}
	repliedToSelf := selfID != "" && senderID == selfID
	who := payload.Sender.Card
	if who == "" {
		who = payload.Sender.Nickname
	}
	raw := strings.TrimSpace(payload.RawMessage)
	if len([]rune(raw)) > 120 {
		raw = string([]rune(raw)[:120]) + "..."
	}
	if who != "" {
		return fmt.Sprintf("%s: %s", who, raw), repliedToSelf
	}
	return raw, repliedToSelf
}

func (a *Adapter) downloadMedia(ctx context.Context, url, defaultExt string) string {
	if !strings.HasPrefix(url, "http://") && !strings.HasPrefix(url, "https://") {
		if _, err := os.Stat(url); err == nil {
			return url
		}
		return ""
	}
	sum := sha256.Sum256([]byte(url))
	name := hex.EncodeToString(sum[:12]) + defaultExt
	dst := filepath.Join(a.cacheDir, name)
	if _, err := os.Stat(dst); err == nil {
		return dst
	}
	dlCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(dlCtx, http.MethodGet, url, nil)
	if err != nil {
		return ""
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return ""
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 400 {
		return ""
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, 20*1024*1024))
	if err != nil || len(data) == 0 {
		return ""
	}
	if err := os.WriteFile(dst, data, 0o644); err != nil {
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
	uin := a.resolveSelfID(nil)
	if uin == "" {
		uin = "10000"
	}
	nickname := strings.TrimSpace(a.being.Config.Name)
	if nickname == "" {
		nickname = "月白"
	}
	parts := SplitForwardNodes(text, forwardNodeMaxRunes)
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
	return err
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

var sentenceSplitRe = regexp.MustCompile(`([^。！？!?～\n]+(?:[。！？!?～]+|$))`)

// splitForDelivery packs casual chat prose into at most 3 natural bubbles
// (packing short sentences together so replies don't fragment into too many messages),
// while keeping code blocks and structured Markdown lists/tables as a single message.
func splitForDelivery(text string) []string {
	text = strings.TrimSpace(text)
	if text == "" {
		return nil
	}
	runes := []rune(text)
	if strings.Contains(text, "```") || strings.Contains(text, "\n- ") || strings.Contains(text, "\n1. ") || len(runes) > 320 || len(runes) <= 22 {
		return []string{text}
	}
	matches := sentenceSplitRe.FindAllString(text, -1)
	var out []string
	var cur strings.Builder
	const minChunkRunes = 20
	const maxBubbles = 3
	for _, m := range matches {
		part := strings.TrimSpace(m)
		if part == "" {
			continue
		}
		if cur.Len() > 0 && len([]rune(cur.String())) >= minChunkRunes && len(out) < maxBubbles-1 {
			out = append(out, cur.String())
			cur.Reset()
		}
		if cur.Len() > 0 {
			cur.WriteString(" ")
		}
		cur.WriteString(part)
	}
	if cur.Len() > 0 {
		out = append(out, cur.String())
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
