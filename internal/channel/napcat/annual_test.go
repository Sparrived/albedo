package napcat

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func TestAnnualConfigFromEnv(t *testing.T) {
	ok := map[string]string{
		annualEnvGroup: "123",
		annualEnvURL:   "http://127.0.0.1:8765",
		annualEnvToken: strings.Repeat("t", 32),
	}
	with := func(k, v string) map[string]string {
		m := map[string]string{annualEnvGroup: ok[annualEnvGroup], annualEnvURL: ok[annualEnvURL], annualEnvToken: ok[annualEnvToken]}
		m[k] = v
		return m
	}
	cases := []struct {
		name    string
		env     map[string]string
		enabled bool
	}{
		{"默认关闭", map[string]string{}, false},
		{"只配群号", map[string]string{annualEnvGroup: "123"}, false},
		{"完整合规", ok, true},
		{"尾斜杠可用", with(annualEnvURL, "http://127.0.0.1:8765/"), true},
		{"非回环地址", with(annualEnvURL, "http://192.168.1.2:8765"), false},
		{"localhost 不算回环", with(annualEnvURL, "http://localhost:8765"), false},
		{"https 不接受", with(annualEnvURL, "https://127.0.0.1:8765"), false},
		{"缺端口", with(annualEnvURL, "http://127.0.0.1"), false},
		{"端口越界", with(annualEnvURL, "http://127.0.0.1:70000"), false},
		{"带路径", with(annualEnvURL, "http://127.0.0.1:8765/api"), false},
		{"带凭据", with(annualEnvURL, "http://u:p@127.0.0.1:8765"), false},
		{"群号非数字", with(annualEnvGroup, "12a"), false},
		{"令牌过短", with(annualEnvToken, strings.Repeat("t", 31)), false},
	}
	for _, tc := range cases {
		cfg, reason := annualConfigFromEnv(func(k string) string { return tc.env[k] })
		if cfg.enabled != tc.enabled {
			t.Fatalf("%s: enabled=%v, want %v (reason=%q)", tc.name, cfg.enabled, tc.enabled, reason)
		}
		if !tc.enabled && len(tc.env) > 0 && reason == "" {
			t.Fatalf("%s: 配置不合规却未给出原因", tc.name)
		}
		if tc.enabled && (cfg.group != "123" || cfg.baseURL != "http://127.0.0.1:8765") {
			t.Fatalf("%s: 解析结果异常 %+v", tc.name, cfg)
		}
	}
}

func TestAnnualIntercept(t *testing.T) {
	if got := stripAnnualTicket("https://example.invalid/2026/#ticket=" + strings.Repeat("x", 43)); got != "https://example.invalid/2026/[私人车票]" {
		t.Fatal("private grant retained in conversation")
	}
	a := &Adapter{
		annual:        annualConfig{enabled: true, group: "123", public: true},
		knownBots:     map[string]bool{"999": true},
		allowedGroups: map[string]bool{"123": true},
	}
	cases := []struct {
		msgType, group, user, text string
		want                       bool
	}{
		{"group", "123", "456", " /年度报告 ", true},
		{"group", "123", "456", "年度报告", false},
		{"group", "456", "456", "/年度报告", false},
		{"group", "123", "999", "/年度报告", true},
		{"private", "", "456", "/年度报告", true},
		{"private", "", "456", "在吗", false},
		{"private", "", "999", "/年度报告", true},
	}
	for _, tc := range cases {
		got := a.annualIntercept(tc.msgType, tc.group, tc.user, tc.text)
		if got != tc.want {
			t.Fatalf("%s %q: got %+v, want %+v", tc.msgType, tc.text, got, tc.want)
		}
	}
	if (&Adapter{}).annualIntercept("group", "123", "456", "/年度报告") {
		t.Fatalf("未启用时不应接管")
	}
}

type annualCall struct {
	method, path, auth string
	body               map[string]string
}

type fakeSent struct {
	action, target, group, text string
}

type annualEnv struct {
	adapter *Adapter
	logs    *bytes.Buffer
	mu      sync.Mutex
	sent    []fakeSent
	calls   []annualCall
}

func (e *annualEnv) snapshot() ([]fakeSent, []annualCall) {
	e.mu.Lock()
	defer e.mu.Unlock()
	return append([]fakeSent(nil), e.sent...), append([]annualCall(nil), e.calls...)
}

func (e *annualEnv) waitFor(t *testing.T, sent, calls int) ([]fakeSent, []annualCall) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		s, c := e.snapshot()
		if len(s) >= sent && len(c) >= calls {
			return s, c
		}
		time.Sleep(10 * time.Millisecond)
	}
	s, c := e.snapshot()
	t.Fatalf("等待超时: sent=%d calls=%d", len(s), len(c))
	return nil, nil
}

func annualJSON(status int, body string) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}
}

func firstSegmentText(v any) string {
	segs, ok := v.([]any)
	if !ok || len(segs) == 0 {
		return ""
	}
	seg, _ := segs[0].(map[string]any)
	data, _ := seg["data"].(map[string]any)
	text, _ := data["text"].(string)
	return text
}

// newAnnualEnv 搭一个假 OneBot（member 决定群成员核验结果）和一个假年度报告服务。
func newAnnualEnv(t *testing.T, member bool, handler http.HandlerFunc) *annualEnv {
	t.Helper()
	env := &annualEnv{logs: &bytes.Buffer{}}
	upgrader := websocket.Upgrader{}
	wsSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var req struct {
				Action string         `json:"action"`
				Params map[string]any `json:"params"`
				Echo   string         `json:"echo"`
			}
			if json.Unmarshal(data, &req) != nil {
				return
			}
			resp := map[string]any{"status": "ok", "retcode": 0, "echo": req.Echo, "data": map[string]any{}}
			switch req.Action {
			case "get_group_member_info":
				if !member {
					resp["status"], resp["retcode"] = "failed", 1404
				} else {
					resp["data"] = map[string]any{"group_id": req.Params["group_id"], "user_id": req.Params["user_id"]}
				}
			case "send_private_msg", "send_group_msg":
				target := idString(req.Params["user_id"])
				group := idString(req.Params["group_id"])
				if req.Action == "send_group_msg" {
					target = group
				}
				env.mu.Lock()
				env.sent = append(env.sent, fakeSent{req.Action, target, group, firstSegmentText(req.Params["message"])})
				env.mu.Unlock()
			}
			out, _ := json.Marshal(resp)
			_ = conn.WriteMessage(websocket.TextMessage, out)
		}
	}))
	t.Cleanup(wsSrv.Close)

	conn, _, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(wsSrv.URL, "http"), nil)
	if err != nil {
		t.Fatalf("dial fake napcat: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })

	annualSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		env.mu.Lock()
		env.calls = append(env.calls, annualCall{r.Method, r.URL.Path, r.Header.Get("Authorization"), body})
		env.mu.Unlock()
		handler(w, r)
	}))
	t.Cleanup(annualSrv.Close)

	a := &Adapter{
		logger:  slog.New(slog.NewTextHandler(env.logs, nil)),
		annual:  annualConfig{enabled: true, public: true, group: "123", baseURL: annualSrv.URL, token: strings.Repeat("t", 32)},
		conn:    conn,
		pending: make(map[string]chan onebotResp),
	}
	go func() {
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var resp onebotResp
			if json.Unmarshal(data, &resp) != nil || resp.Echo == "" {
				continue
			}
			a.pendMu.Lock()
			ch := a.pending[resp.Echo]
			delete(a.pending, resp.Echo)
			a.pendMu.Unlock()
			if ch != nil {
				ch <- resp
			}
		}
	}()
	env.adapter = a
	return env
}

func groupEvent(groupID, userID, text string) []byte {
	return []byte(fmt.Sprintf(`{"post_type":"message","message_type":"group","group_id":%s,"user_id":%s,"self_id":1,"message_id":7,"raw_message":%q,"message":[{"type":"text","data":{"text":%q}}]}`, groupID, userID, text, text))
}

func privateEvent(userID, text string) []byte {
	return []byte(fmt.Sprintf(`{"post_type":"message","message_type":"private","user_id":%s,"self_id":1,"message_id":8,"raw_message":%q,"message":[{"type":"text","data":{"text":%q}}]}`, userID, text, text))
}

func TestAnnualCommandEndToEnd(t *testing.T) {
	const secret = "车票 https://example.invalid/t/abc"
	okBody := `{"message":"` + secret + `"}`

	t.Run("内测仅主人私聊，群聊与其他用户均不打扰", func(t *testing.T) {
		env := newAnnualEnv(t, true, annualJSON(200, okBody))
		a := env.adapter
		a.cfg.MasterID = "456"
		a.annual.public = false
		for _, cmd := range []string{"/年度报告", "/我的车票", "/预约夜行线 AI", "/年度报告 确认删除", "/年度报告 状态", "/月白夜行线"} {
			if !a.annualMuted("group", "456", cmd) || !a.annualMuted("group", "456", "@1 "+cmd) || !a.annualMuted("private", "789", cmd) {
				t.Fatal("内测指令未静默")
			}
			a.handleMessageEvent(context.Background(), groupEvent("123", "456", cmd))
			a.handleMessageEvent(context.Background(), privateEvent("789", cmd))
		}
		if a.annualMuted("group", "456", "晚安") || a.annualMuted("private", "789", "晚安") {
			t.Fatal("误拦截普通消息")
		}
		a.handleMessageEvent(context.Background(), privateEvent("456", "/年度报告"))
		sent, calls := env.waitFor(t, 1, 1)
		if len(sent) != 1 || len(calls) != 1 || sent[0] != (fakeSent{"send_private_msg", "456", "123", secret}) {
			t.Fatal("内测发放范围不正确")
		}
	})

	t.Run("群内指令只回固定提示，内容私聊且不进日志", func(t *testing.T) {
		env := newAnnualEnv(t, true, annualJSON(200, okBody))
		env.adapter.handleMessageEvent(context.Background(), groupEvent("123", "456", "/年度报告"))
		sent, calls := env.waitFor(t, 2, 1)
		if calls[0].method != http.MethodPost || calls[0].path != "/internal/command" ||
			calls[0].auth != "Bearer "+strings.Repeat("t", 32) ||
			calls[0].body["group"] != "123" || calls[0].body["user"] != "456" || calls[0].body["action"] != "claim" {
			t.Fatalf("请求不符合约定: %+v", calls[0])
		}
		if sent[0] != (fakeSent{"send_private_msg", "456", "123", secret}) || sent[1] != (fakeSent{"send_group_msg", "123", "123", annualGroupOK}) {
			t.Fatalf("发送顺序或内容不对: %+v", sent)
		}
		if strings.Contains(env.logs.String(), secret) {
			t.Fatalf("私聊内容进了日志")
		}
	})

	t.Run("旧指令与参数不触发服务或模型", func(t *testing.T) {
		env := newAnnualEnv(t, true, annualJSON(200, okBody))
		for _, cmd := range []string{"/我的车票", "/月白夜行线", "/预约夜行线", "/预约夜行线 本地", "/预约夜行线 AI", "/年度报告 状态", "/年度报告 确认删除", "/年度报告 789"} {
			for _, kind := range []string{"group", "private"} {
				if !env.adapter.annualMuted(kind, "456", cmd) || env.adapter.annualIntercept(kind, "123", "456", cmd) {
					t.Fatal(cmd)
				}
			}
		}
	})

	t.Run("私聊严格指令不受现有私聊白名单限制", func(t *testing.T) {
		env := newAnnualEnv(t, true, annualJSON(200, okBody))
		env.adapter.handleMessageEvent(context.Background(), privateEvent("456", "/年度报告"))
		sent, calls := env.waitFor(t, 1, 1)
		if calls[0].body["action"] != "claim" || sent[0] != (fakeSent{"send_private_msg", "456", "123", secret}) {
			t.Fatalf("私聊预约异常: sent=%+v calls=%+v", sent, calls)
		}
	})

	t.Run("私聊非群成员被拒且不回退陌生人", func(t *testing.T) {
		env := newAnnualEnv(t, false, annualJSON(200, okBody))
		env.adapter.handleMessageEvent(context.Background(), privateEvent("456", "/年度报告"))
		sent, calls := env.waitFor(t, 1, 0)
		if len(calls) != 0 || sent[0] != (fakeSent{"send_private_msg", "456", "123", annualNotMember}) {
			t.Fatalf("非群成员应被拒绝: sent=%+v calls=%+v", sent, calls)
		}
	})

	t.Run("完成后只投递本人私聊", func(t *testing.T) {
		env := newAnnualEnv(t, true, annualJSON(200, `{"user":"456","message":"`+secret+`"}`))
		env.adapter.annual.public = false
		env.adapter.cfg.MasterID = "456"
		if err := env.adapter.deliverAnnual(context.Background()); err != nil {
			t.Fatal(err)
		}
		sent, calls := env.snapshot()
		if len(sent) != 1 || sent[0] != (fakeSent{"send_private_msg", "456", "123", secret}) || calls[0].path != "/internal/notification" || calls[0].body["preview"] != "456" {
			t.Fatal("私发路径异常")
		}
		env.adapter.cfg.MasterID = "789"
		if env.adapter.deliverAnnual(context.Background()) == nil {
			t.Fatal("内测接收人未核实")
		}
		if sent, _ := env.snapshot(); len(sent) != 1 {
			t.Fatal("误发")
		}
	})

	t.Run("服务失败只回固定文案，不回显响应正文", func(t *testing.T) {
		env := newAnnualEnv(t, true, annualJSON(500, okBody))
		env.adapter.handleMessageEvent(context.Background(), groupEvent("123", "456", "/年度报告"))
		sent, _ := env.waitFor(t, 1, 1)
		if len(sent) != 1 || sent[0] != (fakeSent{"send_group_msg", "123", "123", annualFailed}) {
			t.Fatalf("失败时应只回固定文案: %+v", sent)
		}
		if strings.Contains(env.logs.String(), secret) {
			t.Fatalf("响应正文进了日志")
		}
	})

	t.Run("不跟随重定向", func(t *testing.T) {
		hit := false
		redirected := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { hit = true }))
		defer redirected.Close()
		env := newAnnualEnv(t, true, func(w http.ResponseWriter, _ *http.Request) {
			w.Header().Set("Location", redirected.URL+"/internal/command")
			w.WriteHeader(http.StatusFound)
		})
		env.adapter.handleMessageEvent(context.Background(), groupEvent("123", "456", "/年度报告"))
		sent, _ := env.waitFor(t, 1, 1)
		if hit || sent[0] != (fakeSent{"send_group_msg", "123", "123", annualFailed}) {
			t.Fatalf("不应跟随重定向: hit=%v sent=%+v", hit, sent)
		}
	})
}
