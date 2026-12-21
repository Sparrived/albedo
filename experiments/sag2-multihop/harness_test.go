package main

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"
)

func mustDataset(t *testing.T, dir string) *Dataset {
	t.Helper()
	ds, err := loadDataset(dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := ds.validate(); err != nil {
		t.Fatalf("validate: %v", err)
	}
	return ds
}

// TestDatasetsAreValid 守住数据集本身的约束：题量、题型覆盖、标注自洽、检索词不泄漏答案。
func TestDatasetsAreValid(t *testing.T) {
	dev := mustDataset(t, "testdata")
	if len(dev.Questions) < 30 {
		t.Fatalf("dev set needs at least 30 questions, got %d", len(dev.Questions))
	}
	types := map[string]int{}
	control := 0
	for _, q := range dev.Questions {
		types[q.Type]++
		if len(q.ControlDelete) > 0 {
			control++
		}
	}
	for _, typ := range typeOrder {
		if types[typ] == 0 {
			t.Fatalf("dev set has no question of type %s", typ)
		}
	}
	if control == 0 {
		t.Fatal("dev set has no control questions")
	}

	holdout := mustDataset(t, "testdata/holdout")
	if len(holdout.Questions) < 10 {
		t.Fatalf("holdout set needs at least 10 questions, got %d", len(holdout.Questions))
	}

	// 对照快照必须真的删掉了后续结果，且这些题剩下的证据只有设定消息。
	msgs, qs := dev.snapshot("control")
	if len(msgs) >= len(dev.Corpus.Messages) {
		t.Fatal("control snapshot did not delete anything")
	}
	for _, q := range qs {
		rem := remainingEvidence(q)
		if len(rem) != len(q.Evidence)-len(q.ControlDelete) {
			t.Fatalf("%s: remaining evidence %v", q.ID, rem)
		}
	}
}

type tm struct{ ch, text string }

// testEnv 用几行文本建一个临时库。消息 ID 依次是 m00、m01、m02……，时间每条隔一分钟。
func testEnv(t *testing.T, rows []tm, budget int) *Env {
	t.Helper()
	base := time.Date(2026, 11, 3, 18, 0, 0, 0, time.FixedZone("CST", 8*3600))
	msgs := make([]Message, len(rows))
	for i, r := range rows {
		actor, aid := "临雀", "10001"
		if i%2 == 1 {
			actor, aid = "阿杰", "20003"
		}
		msgs[i] = Message{
			ID: fmt.Sprintf("m%02d", i), Channel: "qq:group:" + r.ch, Actor: actor, ActorID: aid,
			TS: base.Add(time.Duration(i) * time.Minute), Text: r.text,
			Role: "user", Source: "qq", Kind: "message",
		}
	}
	env, closeStore, err := buildEnv(t.TempDir(), "testdata", msgs, budget)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(closeStore)
	return env
}

func runGroup(t *testing.T, env *Env, name string, q Question) Evidence {
	t.Helper()
	ev, err := allGroups()[name].Run(context.Background(), env, q)
	if err != nil {
		t.Fatal(err)
	}
	if ev.finalize != nil {
		if err := ev.finalize(&ev); err != nil {
			t.Fatal(err)
		}
	}
	return ev
}

// TestGroupAIsTheRealTool 确认 A 组输出就是线上 search_history 的格式：没有消息 ID，空结果用固定文案。
func TestGroupAIsTheRealTool(t *testing.T) {
	env := testEnv(t, []tm{{"1", "今天去销宽带"}, {"1", "晚饭吃了面"}, {"1", "宽带今天终于销掉了"}}, 6000)

	ev := runGroup(t, env, "A", Question{Text: "宽带的事", Query: "宽带"})
	lines := strings.Split(ev.Text, "\n")
	if len(lines) != 2 {
		t.Fatalf("expected 2 lines, got %q", ev.Text)
	}
	if lines[0] != "[2026-11-03 18:02 | qq:group:1 | 临雀] 宽带今天终于销掉了" {
		t.Fatalf("unexpected first line %q", lines[0])
	}
	for _, id := range []string{"m00", "m02"} {
		if strings.Contains(ev.Text, " "+id+" |") {
			t.Fatalf("A output must not contain message id %s: %q", id, ev.Text)
		}
	}
	if strings.Join(ev.Visible, ",") != "m02,m00" {
		t.Fatalf("A visible should be newest-first hits, got %v", ev.Visible)
	}

	empty := runGroup(t, env, "A", Question{Text: "护照", Query: "护照"})
	if empty.Text != emptyNotice || len(empty.Visible) != 0 {
		t.Fatalf("unexpected empty result %q / %v", empty.Text, empty.Visible)
	}
}

// TestGroupBMergesWindows 确认相邻命中的窗口合并成一段、每条消息只出现一次，并标出被引用原文。
func TestGroupBMergesWindows(t *testing.T) {
	env := testEnv(t, []tm{
		{"1", "一"}, {"1", "二"}, {"1", "三 关键词"}, {"1", "四 关键词"}, {"1", "五"}, {"1", "六"},
	}, 6000)
	ev := runGroup(t, env, "B", Question{Text: "关键词", Query: "关键词"})

	if strings.Join(ev.Visible, "") != "m00m01m02m03m04m05" {
		t.Fatalf("merged segment should show m00..m05 once in order, got %v", ev.Visible)
	}
	if strings.Count(ev.Text, "★ ") != 2 {
		t.Fatalf("both hits must be marked as quoted originals:\n%s", ev.Text)
	}
	for i := 0; i < 6; i++ {
		if id := fmt.Sprintf("m%02d", i); strings.Count(ev.Text, " "+id+" | 2026-") != 1 {
			t.Fatalf("message %s should appear exactly once:\n%s", id, ev.Text)
		}
	}
	if ev.Truncated || ev.Runes > 6000 || ev.WindowCalls != 2 {
		t.Fatalf("unexpected cost: runes=%d truncated=%v windows=%d", ev.Runes, ev.Truncated, ev.WindowCalls)
	}
}

// TestGroupBTruncatesByBudget 确认预算不够时按命中名次截断，后面的片段不再展示并如实标记。
func TestGroupBTruncatesByBudget(t *testing.T) {
	rows := []tm{
		{"1", "一"}, {"1", "二"}, {"1", "三"}, {"1", "四"}, {"1", "五 关键词 " + strings.Repeat("长", 200)},
		{"2", "六"}, {"2", "七"}, {"2", "八"}, {"2", "九 关键词"}, {"2", "十"},
	}
	q := Question{Text: "关键词", Query: "关键词"}
	full := runGroup(t, testEnv(t, rows, 6000), "B", q)
	if full.Truncated || strings.Join(full.Visible, "") != "m06m07m08m09"+"m02m03m04" {
		t.Fatalf("full run should show both segments, got %v truncated=%v", full.Visible, full.Truncated)
	}

	ev := runGroup(t, testEnv(t, rows, full.Runes-100), "B", q)
	if !ev.Truncated {
		t.Fatalf("expected truncation, got runes=%d\n%s", ev.Runes, ev.Text)
	}
	if strings.Join(ev.Visible, "") != "m06m07m08m09" {
		t.Fatalf("only the newest hit's segment should remain, got %v", ev.Visible)
	}
	if ev.Runes > full.Runes-100 {
		t.Fatalf("output %d runes exceeds budget %d", ev.Runes, full.Runes-100)
	}
}

// TestCluesNeedNewMessages 确认线索只会指向首轮还没展示过的消息，且不会重复检索已检索词。
func TestCluesNeedNewMessages(t *testing.T) {
	hitText := "房东临时改约，害我白等了一下午，宽带也没销成"
	rows := []tm{{"1", hitText}, {"1", "改约也太突然了"}, {"1", "宽带今天终于销掉了"}}
	// 线索的词频上限是语料的 3%，语料太小时会把所有候选都卡掉，所以这里垫 70 条无关消息。
	for i := 0; i < 70; i++ {
		rows = append(rows, tm{"1", fmt.Sprintf("闲聊%d", i)})
	}
	env := testEnv(t, rows, 6000)
	question := "上次害我白等一下午的事，后来办成没？"

	// 邻居「改约也太突然了」已经可见时，它不能再当线索；只有「宽带」指向新消息。
	got := env.Stats.clues([]string{hitText}, question, []string{"白等"}, 2, map[int64]bool{1: true, 2: true})
	if len(got) != 1 || got[0] != "宽带" {
		t.Fatalf("expected [宽带], got %v", got)
	}

	// 邻居不可见时「改约」也有资格；已检索词「白等」不会成为候选。
	got = env.Stats.clues([]string{hitText}, question, []string{"白等"}, 2, map[int64]bool{1: true})
	if len(got) != 2 || got[0] != "改约" || got[1] != "宽带" {
		t.Fatalf("expected [改约 宽带], got %v", got)
	}

	// 没有任何候选指向新消息时返回空，C 组据此停止补搜。
	got = env.Stats.clues([]string{hitText}, question, []string{"白等"}, 2, map[int64]bool{1: true, 2: true, 3: true})
	if len(got) != 0 {
		t.Fatalf("expected no clues, got %v", got)
	}
}

// TestCJKSearchFallsBackToLike 记录当前实现的两个事实：中文子串匹配不到 FTS5，实际靠 LIKE 回退；
// 不传 limit 时实际默认返回 20 条（工具描述里写的是 15 条）。
func TestCJKSearchFallsBackToLike(t *testing.T) {
	rows := make([]tm, 25)
	for i := range rows {
		rows[i] = tm{"1", fmt.Sprintf("关键词%d", i)}
	}
	env := testEnv(t, rows, 6000)

	var n int
	if err := env.Store.DB().QueryRow(`SELECT COUNT(*) FROM events_fts WHERE events_fts MATCH ?`, `"关键词"`).Scan(&n); err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Fatalf("CJK substring must not match FTS5 unicode61 phrase, got %d", n)
	}
	hits, err := env.Store.SearchHistoryWithMedia("关键词", "", "", time.Time{}, false, 0)
	if err != nil {
		t.Fatal(err)
	}
	if len(hits) != 20 {
		t.Fatalf("default limit should be 20, got %d", len(hits))
	}
}
