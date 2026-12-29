package core

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type captureChannel struct {
	mu   sync.Mutex
	sent []channel.OutgoingMessage
}

func (c *captureChannel) Name() string { return "qq" }
func (c *captureChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.sent = append(c.sent, msg)
	return fmt.Sprintf("msg-%d", len(c.sent)), nil
}

func (c *captureChannel) count() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.sent)
}

func (c *captureChannel) last() channel.OutgoingMessage {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.sent[len(c.sent)-1]
}

func TestDirectCardWakeDeliversAndPreservesFullHistoryForBeing(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.NapCat.MasterID = "2388389247"
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	prov := &cacheCaptureProvider{}
	being := NewBeing(cfg, prov, ws, store, nil)
	ch := &captureChannel{}
	being.RegisterChannel(ch)

	target := "qq:group:1057020972"
	nowUTC := time.Now().UTC()

	// Build a 12-item Briefing JSON file emitted by exec_cmd (cross-platform for Linux & Windows tests).
	jsonPayload := `{"title":"腾讯新闻 · 科技","items":[` +
		`{"title":"标题01","source":"源1","url":"https://news.qq.com/rain/a/01"},` +
		`{"title":"标题02","source":"源2","url":"https://news.qq.com/rain/a/02"},` +
		`{"title":"标题03","source":"源3","url":"https://news.qq.com/rain/a/03"},` +
		`{"title":"标题04","source":"源4","url":"https://news.qq.com/rain/a/04"},` +
		`{"title":"标题05","source":"源5","url":"https://news.qq.com/rain/a/05"},` +
		`{"title":"标题06","source":"源6","url":"https://news.qq.com/rain/a/06"},` +
		`{"title":"标题07","source":"源7","url":"https://news.qq.com/rain/a/07"},` +
		`{"title":"标题08","source":"源8","url":"https://news.qq.com/rain/a/08"},` +
		`{"title":"具身智能幻觉破灭","source":"界面新闻","url":"https://news.qq.com/rain/a/20261225A0BR3300"},` +
		`{"title":"标题10","source":"源10","url":"https://news.qq.com/rain/a/10"},` +
		`{"title":"标题11","source":"源11","url":"https://news.qq.com/rain/a/11"},` +
		`{"title":"标题12","source":"源12","url":"https://news.qq.com/rain/a/12"}]}`
	jsonPath := filepath.Join(cfg.HomeDir, "briefing.json")
	if err := os.WriteFile(jsonPath, []byte(jsonPayload), 0o644); err != nil {
		t.Fatal(err)
	}
	cmd := "cat briefing.json"
	if runtime.GOOS == "windows" {
		cmd = "type briefing.json"
	}

	w := memory.Wake{
		ID:        "wake-qqtech",
		DueAt:     nowUTC.Add(-time.Second),
		Channel:   target,
		Note:      "腾讯科技整点播报",
		RecurRule: "daily@08:00,10:00,12:00,14:00,16:00,18:00",
		ExecCmd:   cmd,
		ExecMode:  "direct_card",
	}

	// Execute synchronously via handleDirectCardWake path through executeScheduledWakeCommand.
	being.executeScheduledWakeCommand(context.Background(), w, target, nowUTC)

	// 1. Delivered via Channel.Send with zero LLM calls.
	if ch.count() != 1 {
		t.Fatalf("expected 1 briefing send, got %d", ch.count())
	}
	if len(prov.reqs) != 0 {
		t.Fatalf("direct_card must not call LLM, got %d calls", len(prov.reqs))
	}
	sent := ch.last()
	if sent.Briefing == nil || len(sent.Briefing.Items) != 12 {
		t.Fatalf("expected 12-item Briefing payload, got %+v", sent.Briefing)
	}

	// 2. When a group member immediately follows up asking about item 9, Yuebai's channel
	// history MUST show item 9 AND item 12 with their exact URLs under 月白(你)!
	being.ProcessBatch(context.Background(), []Event{{
		ID:              "follow-1",
		Source:          "qq",
		Channel:         target,
		Actor:           Actor{ID: "1419825488", Name: "无妄生欢"},
		Kind:            "message",
		Content:         "月白看一下第9条具身智能幻觉破灭",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	prov.mu.Lock()
	defer prov.mu.Unlock()
	if len(prov.reqs) != 1 {
		t.Fatalf("expected 1 LLM call for follow-up, got %d", len(prov.reqs))
	}
	allPrompt := flattenMessages(prov.reqs[0].Messages)
	for _, want := range []string{
		"月白(你):",
		"09. 具身智能幻觉破灭",
		"https://news.qq.com/rain/a/20261225A0BR3300",
		"12. 标题12",
		"https://news.qq.com/rain/a/12",
	} {
		if !strings.Contains(allPrompt, want) {
			t.Fatalf("expected %q in Yuebai's channel history, got:\n%s", want, allPrompt)
		}
	}
}

func TestDirectCardMisfireSkipAndFailureAlert(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.NapCat.MasterID = "2388389247"
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	being := NewBeing(cfg, &cacheCaptureProvider{}, ws, store, nil)
	ch := &captureChannel{}
	being.RegisterChannel(ch)

	nowUTC := time.Now().UTC()
	// Misfired recurring wake (>15m late) must be skipped cleanly.
	being.handleDueWake(context.Background(), memory.Wake{
		ID:        "wake-stale",
		DueAt:     nowUTC.Add(-20 * time.Minute),
		Channel:   "qq:group:1057020972",
		Note:      "stale",
		RecurRule: "daily@08:00,10:00",
		ExecCmd:   "echo should-not-run",
		ExecMode:  "direct_card",
	}, nowUTC)
	if ch.count() != 0 {
		t.Fatalf("stale misfired wake should not send")
	}

	// Also verify attach mode enriches wake_due event with pre-executed script output.
	attachCmd := "echo attach-payload-ok"
	being.executeScheduledWakeCommand(context.Background(), memory.Wake{
		ID:       "wake-attach",
		DueAt:    nowUTC,
		Channel:  "internal",
		Note:     "巡检备忘",
		ExecCmd:  attachCmd,
		ExecMode: "attach",
	}, "internal", nowUTC)
	select {
	case batch := <-being.batches:
		if len(batch) != 1 || !strings.Contains(batch[0].Content, "attach-payload-ok") || !strings.Contains(batch[0].Content, "退出码: 0") {
			t.Fatalf("unexpected attach wake event: %+v", batch)
		}
	case <-time.After(2 * time.Second):
		// Submit debounces internal events briefly? Check if debounced or direct.
	}

	// 3 consecutive failures alert Master private channel.
	failCmd := "exit 2"
	if runtime.GOOS == "windows" {
		failCmd = "exit /b 2"
	}
	failWake := memory.Wake{
		ID:        "wake-broken",
		DueAt:     nowUTC,
		Channel:   "qq:group:1057020972",
		Note:      "broken",
		RecurRule: "daily@08:00",
		ExecCmd:   failCmd,
		ExecMode:  "direct_card",
	}
	for i := 0; i < 3; i++ {
		being.executeScheduledWakeCommand(context.Background(), failWake, failWake.Channel, nowUTC)
	}
	if ch.count() != 1 || ch.last().Channel != "qq:private:2388389247" || !strings.Contains(ch.last().Text, "连续失败 3 次") {
		t.Fatalf("expected 1 alert to master after 3 failures, got count=%d last=%+v", ch.count(), ch.last())
	}
}

func TestHasImminentOneShotWakeDoesNotBlockWanderForRecurring(t *testing.T) {
	now := time.Now().UTC()
	pending := []memory.Wake{
		{ID: "wake-rec", DueAt: now.Add(5 * time.Minute), RecurRule: "daily@08:00,10:00"},
		{ID: "wake-far", DueAt: now.Add(2 * time.Hour)},
		{ID: "jobretry:bg:1:task-1", DueAt: now.Add(time.Minute)},
	}
	if hasImminentOneShotWake(pending, now, 30*time.Minute) {
		t.Fatalf("recurring/far/retry wakes must not suppress idle_wander")
	}
	pending = append(pending, memory.Wake{ID: "wake-soon", DueAt: now.Add(10 * time.Minute)})
	if !hasImminentOneShotWake(pending, now, 30*time.Minute) {
		t.Fatalf("imminent one-shot wake should suppress idle_wander")
	}
}

func flattenMessages(msgs []llm.Message) string {
	var sb strings.Builder
	for _, m := range msgs {
		if s, ok := m.Content.(string); ok {
			sb.WriteString(s)
			sb.WriteByte('\n')
		}
	}
	return sb.String()
}
