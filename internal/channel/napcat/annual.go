package napcat

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/memory"
)

// 年度报告专门入口：默认关闭，只有三个环境变量齐备且合规时才启用。
// 命中严格指令即由本入口接管，不进入 Being 事件流；服务端返回的 message 只私聊发送，不写日志。
type annualConfig struct {
	enabled bool
	public  bool
	group   string
	baseURL string
	token   string
}

const (
	annualEnvGroup  = "ALBEDO_ANNUAL_GROUP"
	annualEnvURL    = "ALBEDO_ANNUAL_INTERNAL_URL"
	annualEnvToken  = "ALBEDO_ANNUAL_TOKEN"
	annualEnvPublic = "ALBEDO_ANNUAL_PUBLIC"

	annualMinTokenLen = 32
	annualTimeout     = 8 * time.Second
)

var annualTicket = regexp.MustCompile(`(?i)#ticket=[a-z0-9_-]{43}`)

func stripAnnualTicket(text string) string {
	return annualTicket.ReplaceAllString(text, "[私人车票]")
}

// AnnualQueries exposes only read-only tools. No slash route, ticket or user arguments.
func AnnualQueries(getenv func(string) string) (config.MCPServer, bool) {
	cfg, _ := annualConfigFromEnv(getenv)
	if !cfg.enabled {
		return config.MCPServer{}, false
	}
	return config.MCPServer{Name: "nightline", URL: cfg.baseURL + "/internal/mcp",
		Headers: map[string]string{"Authorization": "Bearer " + cfg.token},
		Allow:   []string{"annual_info", "annual_status", "annual_guide"}}, true
}

// 群内只回固定文案；私聊才会收到服务端返回的内容。
const (
	annualGroupOK   = "年报申请已受理，请留意私聊。"
	annualFailed    = "暂时无法送达，请私聊月白发送 /年度报告 或稍后再试。"
	annualNotMember = "无法确认你在年度报告群中的成员身份，本次未受理。"
)

// annualClient 不跟随重定向，也不读系统代理。
var annualClient = &http.Client{
	Transport:     &http.Transport{Proxy: nil},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	Timeout:       annualTimeout,
}

// annualConfigFromEnv 解析年度报告入口配置；任一项缺失或不合规即整体关闭，reason 不含令牌。
func annualConfigFromEnv(getenv func(string) string) (annualConfig, string) {
	group := strings.TrimSpace(getenv(annualEnvGroup))
	rawURL := strings.TrimSpace(getenv(annualEnvURL))
	token := strings.TrimSpace(getenv(annualEnvToken))
	if group == "" && rawURL == "" && token == "" {
		return annualConfig{}, ""
	}
	if !isDigits(group) {
		return annualConfig{}, annualEnvGroup + " 必须是唯一数字群号"
	}
	base, err := annualBaseURL(rawURL)
	if err != nil {
		return annualConfig{}, err.Error()
	}
	if len(token) < annualMinTokenLen {
		return annualConfig{}, annualEnvToken + " 至少 32 字符"
	}
	return annualConfig{enabled: true, public: getenv(annualEnvPublic) == "1", group: group, baseURL: base, token: token}, ""
}

// annualBaseURL 只接受 http://127.0.0.1:端口，避免把令牌发到别处。
func annualBaseURL(raw string) (string, error) {
	bad := fmt.Errorf("%s 只能是 http://127.0.0.1:端口", annualEnvURL)
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "http" || u.Hostname() != "127.0.0.1" || u.User != nil ||
		u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
		return "", bad
	}
	port, err := strconv.Atoi(u.Port())
	if err != nil || port < 1 || port > 65535 {
		return "", bad
	}
	return "http://127.0.0.1:" + u.Port(), nil
}

func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

// Retired commands must not reach the conversation model, especially deletion requests.
func (a *Adapter) annualMuted(messageType, userID, raw string) bool {
	if !a.annual.enabled {
		return false
	}
	fields := strings.Fields(raw)
	for len(fields) > 0 && strings.HasPrefix(fields[0], "@") {
		fields = fields[1:]
	}
	if len(fields) == 0 {
		return false
	}
	switch fields[0] {
	case "/预约夜行线", "/月白夜行线", "/我的车票":
		return true
	case "/年度报告":
		return strings.TrimSpace(raw) != "/年度报告" ||
			(!a.annual.public && (messageType != "private" || userID != strings.TrimSpace(a.cfg.MasterID)))
	}
	return false
}

func (a *Adapter) annualIntercept(messageType, groupID, userID, raw string) bool {
	return a.annual.enabled && strings.TrimSpace(raw) == "/年度报告" && !a.annualMuted(messageType, userID, raw) &&
		(len(a.allowedGroups) == 0 || a.allowedGroups[a.annual.group]) &&
		(messageType == "private" || messageType == "group" && groupID == a.annual.group)
}

// handleAnnualCommand 在独立协程里处理年度报告指令，长耗时不会阻塞 WebSocket 读循环。
func (a *Adapter) handleAnnualCommand(ctx context.Context, isGroup bool, groupID, userID string) {
	started := time.Now()
	ch := "qq:private:" + userID
	if isGroup {
		ch = "qq:group:" + groupID
	}
	record := func(status, summary string) {
		if a.being == nil {
			return
		}
		a.being.RecordAuditEventDetail(memory.AuditEvent{
			Category:   "channel",
			Action:     "annual_command",
			Channel:    ch,
			ActorID:    userID,
			Target:     "/年度报告",
			Status:     status,
			DurationMs: time.Since(started).Milliseconds(),
			Summary:    summary,
		}, map[string]any{"is_group": isGroup, "group_id": groupID})
	}
	if !isGroup && !a.isAnnualGroupMember(ctx, userID) {
		record("denied", "annual command denied: non-member")
		a.sendAnnualText(ctx, false, "", userID, annualNotMember)
		return
	}
	result, err := a.callAnnual(ctx, "command", map[string]string{"group": a.annual.group, "user": userID, "action": "claim"})
	if err != nil || result.Message == "" {
		a.logger.Warn("annual command failed")
		record("error", "annual service call failed")
		a.sendAnnualText(ctx, isGroup, groupID, userID, annualFailed)
		return
	}
	msg := result.Message
	if !isGroup {
		if a.sendAnnualText(ctx, false, "", userID, msg) != nil {
			record("error", "annual private delivery failed")
			return
		}
		record("ok", "annual private delivery succeeded")
		return
	}
	// 群里只回固定提示；私聊送达失败时群里也只说失败。
	if a.sendAnnualText(ctx, false, "", userID, msg) != nil {
		record("error", "annual group-triggered private delivery failed")
		a.sendAnnualText(ctx, true, groupID, userID, annualFailed)
		return
	}
	record("ok", "annual group-triggered private delivery succeeded")
	a.sendAnnualText(ctx, true, groupID, userID, annualGroupOK)
}

// isAnnualGroupMember 用群成员接口核验身份；接口失败或查不到一律拒绝，不回退到陌生人信息。
func (a *Adapter) isAnnualGroupMember(ctx context.Context, userID string) bool {
	reqCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	resp, err := a.callAPI(reqCtx, "get_group_member_info", map[string]any{
		"group_id": toIntOrString(a.annual.group),
		"user_id":  toIntOrString(userID),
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
	gid := idString(member.GroupID)
	return idString(member.UserID) == userID && gid == a.annual.group
}

type annualResponse struct {
	User    string `json:"user"`
	Message string `json:"message"`
}

func (a *Adapter) callAnnual(ctx context.Context, endpoint string, payload map[string]string) (annualResponse, error) {
	var out annualResponse
	reqCtx, cancel := context.WithTimeout(ctx, annualTimeout)
	defer cancel()
	body, err := json.Marshal(payload)
	if err != nil {
		return out, err
	}
	req, err := http.NewRequestWithContext(reqCtx, http.MethodPost, a.annual.baseURL+"/internal/"+endpoint, bytes.NewReader(body))
	if err != nil {
		return out, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+a.annual.token)
	resp, err := annualClient.Do(req)
	if err != nil {
		return out, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return out, fmt.Errorf("annual http %d", resp.StatusCode)
	}
	err = json.NewDecoder(io.LimitReader(resp.Body, 1<<16)).Decode(&out)
	return out, err
}

func (a *Adapter) pollAnnual(ctx context.Context) {
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := a.deliverAnnual(ctx); err != nil && ctx.Err() == nil {
				a.logger.Warn("annual notification unavailable or not delivered")
			}
		}
	}
}

func (a *Adapter) deliverAnnual(ctx context.Context) error {
	preview := ""
	if !a.annual.public {
		preview = strings.TrimSpace(a.cfg.MasterID)
		if !isDigits(preview) {
			return fmt.Errorf("missing preview identity")
		}
	}
	result, err := a.callAnnual(ctx, "notification", map[string]string{"group": a.annual.group, "preview": preview})
	if err != nil || result.User == "" {
		return err
	}
	if !isDigits(result.User) || result.Message == "" || !a.annualIntercept("private", "", result.User, "/年度报告") || !a.isAnnualGroupMember(ctx, result.User) {
		if a.being != nil {
			a.being.RecordAuditEventDetail(memory.AuditEvent{
				Category: "channel",
				Action:   "annual_deliver",
				ActorID:  result.User,
				Target:   "annual_notification",
				Status:   "denied",
				Summary:  "annual notification recipient verification failed",
			}, nil)
		}
		return fmt.Errorf("annual recipient not verified")
	}
	err = a.sendAnnualText(ctx, false, "", result.User, result.Message)
	if a.being != nil {
		status := "ok"
		summary := "annual notification delivered"
		if err != nil {
			status = "error"
			summary = "annual notification delivery failed"
		}
		a.being.RecordAuditEventDetail(memory.AuditEvent{
			Category: "channel",
			Action:   "annual_deliver",
			Channel:  "qq:private:" + result.User,
			ActorID:  result.User,
			Target:   "annual_notification",
			Status:   status,
			Summary:  summary,
		}, nil)
	}
	return err
}

// sendAnnualText 直接走 OneBot 发送固定文案或私聊内容，不经过 Being。
// 私聊附带活动群 group_id：好友仍走普通私聊，非好友由 NapCat 自动建立群临时会话送达。
func (a *Adapter) sendAnnualText(ctx context.Context, isGroup bool, groupID, userID, text string) error {
	reqCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	params := map[string]any{
		"message": []map[string]any{{"type": "text", "data": map[string]any{"text": text}}},
	}
	action := "send_private_msg"
	if isGroup {
		action = "send_group_msg"
		params["group_id"] = toIntOrString(groupID)
	} else {
		params["user_id"] = toIntOrString(userID)
		if a.annual.group != "" {
			params["group_id"] = toIntOrString(a.annual.group)
		}
	}
	resp, err := a.callAPI(reqCtx, action, params)
	if err != nil || resp.Status != "ok" || resp.RetCode != 0 {
		return fmt.Errorf("annual delivery failed")
	}
	return nil
}
