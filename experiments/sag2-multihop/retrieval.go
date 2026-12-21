package main

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
)

// emptyNotice 与 search_history 工具在无结果时的返回文案保持一致。
const emptyNotice = "没有找到相关历史记录。"

// windowRadius 是 B/C 组在同会话（同一 channel）里向命中前后各取的消息条数。
const windowRadius = 2

// minHopRunes 是 C 组补搜可用的最小剩余预算；不足就不补搜。
const minHopRunes = 200

// Env 是三组共用的运行上下文：同一个数据快照、同一套工具、同一个预算。
type Env struct {
	Being  *core.Being
	Store  *memory.Store
	TC     *core.TurnContext
	Stats  *clueStats
	Loc    *time.Location
	Budget int
}

// Evidence 是一次检索交给模型的全部内容及其代价。
type Evidence struct {
	Text        string
	Visible     []string // 文本里可见的消息 ID（按出现顺序）
	VisibleSeqs []int64
	Hits        []memory.HistoryEntry // 被引用原文（检索直接命中的消息）
	SearchCalls int
	WindowCalls int
	Truncated   bool
	Runes       int
	Duration    time.Duration // 只含检索、窗口查询和拼文本的时间，不含模型

	Hop      bool
	HopClues []string
	HopStop  string
	HopNew   []string // 补搜新增可见的消息 ID

	// finalize 在计时结束后补齐评分需要的信息（例如 A 组的消息 ID），不参与检索。
	finalize func(*Evidence) error
}

type segment struct {
	channel string
	rows    []segRow
	rank    int
	first   int64
}

type segRow struct {
	e   memory.HistoryEntry
	hit bool
}

// runA 是当前实现：直接执行线上 search_history 工具（单轮）。
// 工具调用本身计入耗时；用同一参数再查一次 Store 只为拿到消息 ID 做评分，
// 放在 finalize 里由调用方在计时结束后执行，不计入检索耗时。
func runA(_ context.Context, env *Env, q Question) (Evidence, error) {
	args, err := json.Marshal(map[string]any{"query": q.Query})
	if err != nil {
		return Evidence{}, err
	}
	start := time.Now()
	res := env.Being.Tools.Execute(context.Background(), env.TC, "search_history", string(args))
	dur := time.Since(start)
	if res.IsError {
		return Evidence{}, fmt.Errorf("search_history failed: %s", res.Output)
	}

	// 线上工具本身不截断输出；这里只为了「三组同一预算」把 A 也限制在预算内（默认预算下不会触发）。
	text := res.Output
	truncated := false
	if len([]rune(text)) > env.Budget {
		var kept []string
		used := 0
		for _, line := range strings.Split(text, "\n") {
			n := len([]rune(line))
			if used+n > env.Budget {
				truncated = true
				break
			}
			kept = append(kept, line)
			used += n + 1
		}
		text = strings.Join(kept, "\n")
	}

	ev := Evidence{Text: text, SearchCalls: 1, Duration: dur, Runes: len([]rune(text)), Truncated: truncated}
	ev.finalize = func(ev *Evidence) error {
		hits, err := env.Store.SearchHistoryWithMedia(q.Query, "", "", time.Time{}, false, 0)
		if err != nil {
			return err
		}
		if len(hits) == 0 {
			if ev.Text != emptyNotice {
				return fmt.Errorf("A: no hits but tool output %q", ev.Text)
			}
			return nil
		}
		lines := strings.Split(strings.TrimSpace(ev.Text), "\n")
		if len(lines) > len(hits) {
			return fmt.Errorf("A: tool returned %d lines for %d hits", len(lines), len(hits))
		}
		// 工具按最新在前输出，截断时保留的正是前 len(lines) 条命中。
		ev.Hits = hits[:len(lines)]
		for _, h := range ev.Hits {
			ev.Visible = append(ev.Visible, h.ID)
			ev.VisibleSeqs = append(ev.VisibleSeqs, h.Seq)
		}
		return nil
	}
	return ev, nil
}

// runB 在 A 的命中之上附带被引用原文和同会话前后各 2 条消息，合并重叠片段。
func runB(_ context.Context, env *Env, q Question) (Evidence, error) {
	start := time.Now()
	hits, err := env.Store.SearchHistoryWithMedia(q.Query, "", "", time.Time{}, false, 0)
	if err != nil {
		return Evidence{}, err
	}
	ev, err := env.expand("search_history 命中", fmt.Sprintf("关键词「%s」", q.Query), hits, env.Budget, nil, nil)
	if err != nil {
		return ev, err
	}
	ev.SearchCalls = 1
	ev.Duration += time.Since(start)
	return ev, nil
}

type triggerFunc func(q Question, ev Evidence) bool

// alwaysTrigger 是 C 组在无模型环境下的触发上界：首轮之后总是补搜 1 轮。
func alwaysTrigger(_ Question, _ Evidence) bool { return true }

// oracleTrigger 只在首轮没有找齐必要证据时补搜。它用到了标注，只用于诊断，
// 表示「如果触发判断是完美的」这一上界，不是可上线的策略。
func oracleTrigger(q Question, ev Evidence) bool {
	if len(q.Evidence) == 0 {
		return false
	}
	return !allVisible(q.Evidence, ev.Visible)
}

// clueVersion 选择线索提取的启发式版本（见 clues.go）。
type clueVersion int

const (
	clueV1 clueVersion = iota
	clueV2
)

// runC 在 B 的基础上最多补搜 1 轮：新线索来自首轮命中的原文，检索仍用现有 search_history。
// 停止条件：没有新线索（no_new_terms）、补搜结果都已见过（duplicate）、剩余预算不足（budget）。
func runC(_ context.Context, env *Env, q Question, trigger triggerFunc, k int, ver clueVersion) (Evidence, error) {
	ev, err := runB(context.Background(), env, q)
	if err != nil {
		return ev, err
	}
	ev.HopStop = "not_triggered"
	if !trigger(q, ev) {
		return ev, nil
	}
	ev.Hop = true

	seen := make(map[int64]bool, len(ev.VisibleSeqs))
	for _, s := range ev.VisibleSeqs {
		seen[s] = true
	}
	hitTexts := make([]string, 0, len(ev.Hits))
	for _, h := range ev.Hits {
		hitTexts = append(hitTexts, h.Content)
	}
	var clues []string
	switch ver {
	case clueV1:
		clues = env.Stats.cluesV1(hitTexts, q.Text, strings.Fields(q.Query), k)
	default:
		clues = env.Stats.clues(hitTexts, q.Text, strings.Fields(q.Query), k, seen)
	}
	ev.HopClues = clues
	if len(clues) == 0 {
		ev.HopStop = "no_new_terms"
		return ev, nil
	}
	remaining := env.Budget - ev.Runes
	if remaining < minHopRunes {
		ev.HopStop = "budget"
		return ev, nil
	}

	round1Hits := make(map[int64]bool, len(ev.Hits))
	hitSeen := make(map[int64]bool, len(ev.Hits))
	for _, h := range ev.Hits {
		round1Hits[h.Seq] = true
		hitSeen[h.Seq] = true
	}

	start := time.Now()
	var newHits []memory.HistoryEntry
	for _, c := range clues {
		hits, err := env.Store.SearchHistoryWithMedia(c, "", "", time.Time{}, false, 0)
		if err != nil {
			return ev, err
		}
		ev.SearchCalls++
		for _, h := range hits {
			if seen[h.Seq] || hitSeen[h.Seq] {
				continue
			}
			hitSeen[h.Seq] = true
			newHits = append(newHits, h)
		}
	}
	ev.Duration += time.Since(start)
	if len(newHits) == 0 {
		ev.HopStop = "duplicate"
		return ev, nil
	}

	ev2, err := env.expand("补搜命中", "线索「"+strings.Join(clues, " / ")+"」", newHits, remaining, seen, round1Hits)
	if err != nil {
		return ev, err
	}
	ev.Text += "\n\n" + ev2.Text
	ev.Runes += 2 + ev2.Runes
	ev.Visible = append(ev.Visible, ev2.Visible...)
	ev.VisibleSeqs = append(ev.VisibleSeqs, ev2.VisibleSeqs...)
	ev.Hits = append(ev.Hits, ev2.Hits...)
	ev.WindowCalls += ev2.WindowCalls
	ev.Truncated = ev.Truncated || ev2.Truncated
	ev.Duration += ev2.Duration
	ev.HopNew = ev2.Visible
	ev.HopStop = "done"
	return ev, nil
}

// expand 把一批命中扩展成「命中原文 + 同会话前后各 windowRadius 条」的片段，合并重叠，
// 并在 budget 字符预算内按命中名次输出。seen 里的消息（上一轮已可见）不再重复；hitSeen 里的命中不再处理。
func (env *Env) expand(title, keyword string, hits []memory.HistoryEntry, budget int, seen, hitSeen map[int64]bool) (Evidence, error) {
	ev := Evidence{}
	var fresh []memory.HistoryEntry
	for _, h := range hits {
		if !hitSeen[h.Seq] {
			fresh = append(fresh, h)
		}
	}
	if len(fresh) == 0 {
		ev.Text = emptyNotice
		ev.Runes = len([]rune(emptyNotice))
		return ev, nil
	}

	start := time.Now()
	rows := map[int64]segRow{}
	wins := map[int64][]memory.HistoryEntry{}
	var order []int64
	add := func(e memory.HistoryEntry, hit bool) {
		if r, ok := rows[e.Seq]; ok {
			if hit && !r.hit {
				r.hit = true
				rows[e.Seq] = r
			}
			return
		}
		rows[e.Seq] = segRow{e: e, hit: hit}
		order = append(order, e.Seq)
	}
	for _, h := range fresh {
		add(h, true)
		win, err := env.Store.EventWindowAroundSeq(h.Seq, windowRadius)
		if err != nil {
			return ev, err
		}
		ev.WindowCalls++
		wins[h.Seq] = win
		for _, w := range win {
			if seen[w.Seq] {
				continue
			}
			add(w, false)
		}
	}

	byCh := map[string][]segRow{}
	for _, seq := range order {
		r := rows[seq]
		byCh[r.e.Channel] = append(byCh[r.e.Channel], r)
	}
	var segs []*segment
	segOf := map[int64]*segment{}
	for ch, rs := range byCh {
		sort.Slice(rs, func(i, j int) bool { return rs[i].e.Seq < rs[j].e.Seq })
		cur := &segment{channel: ch, rank: len(fresh) + 1, first: rs[0].e.Seq}
		for i, r := range rs {
			if i > 0 && r.e.Seq-rs[i-1].e.Seq > 1 {
				n, err := env.sameChannelRowsBetween(ch, rs[i-1].e.Seq, r.e.Seq)
				if err != nil {
					return ev, err
				}
				if n > 0 {
					segs = append(segs, cur)
					cur = &segment{channel: ch, rank: len(fresh) + 1, first: r.e.Seq}
				}
			}
			cur.rows = append(cur.rows, r)
		}
		segs = append(segs, cur)
	}
	for _, s := range segs {
		for _, r := range s.rows {
			segOf[r.e.Seq] = s
		}
	}
	for i, h := range fresh {
		for _, e := range append([]memory.HistoryEntry{h}, wins[h.Seq]...) {
			if s := segOf[e.Seq]; s != nil && i < s.rank {
				s.rank = i
			}
		}
	}
	sort.Slice(segs, func(i, j int) bool {
		if segs[i].rank != segs[j].rank {
			return segs[i].rank < segs[j].rank
		}
		return segs[i].first > segs[j].first
	})

	header := fmt.Sprintf("[%s | %s | %d 条]", title, keyword, len(fresh))
	var b strings.Builder
	b.WriteString(header)
	used := len([]rune(header))
	for _, s := range segs {
		text, shown := env.renderSegment(s, false)
		if used+1+len([]rune(text)) > budget {
			text, shown = env.renderSegment(s, true)
			if text == "" || used+1+len([]rune(text)) > budget {
				ev.Truncated = true
				break
			}
		}
		b.WriteString("\n" + text)
		used += 1 + len([]rune(text))
		for _, r := range shown {
			ev.Visible = append(ev.Visible, r.e.ID)
			ev.VisibleSeqs = append(ev.VisibleSeqs, r.e.Seq)
		}
	}
	ev.Text = b.String()
	ev.Runes = used
	ev.Hits = fresh
	ev.Duration = time.Since(start)
	return ev, nil
}

// renderSegment 渲染一个片段。hitsOnly 为 true 时只保留被引用原文（预算不够时的退路）。
func (env *Env) renderSegment(s *segment, hitsOnly bool) (string, []segRow) {
	rows := s.rows
	if hitsOnly {
		rows = nil
		for _, r := range s.rows {
			if r.hit {
				rows = append(rows, r)
			}
		}
		if len(rows) == 0 {
			return "", nil
		}
	}
	nHit := 0
	for _, r := range rows {
		if r.hit {
			nHit++
		}
	}
	var b strings.Builder
	fmt.Fprintf(&b, "[会话 %s | %s ~ %s | %d 条 | 其中被引用原文 %d 条]",
		s.channel,
		rows[0].e.Timestamp.In(env.Loc).Format("2006-01-02 15:04"),
		rows[len(rows)-1].e.Timestamp.In(env.Loc).Format("2006-01-02 15:04"),
		len(rows), nHit)
	for _, r := range rows {
		mark := "  "
		if r.hit {
			mark = "★ "
		}
		who := r.e.ActorName
		if who == "" {
			who = r.e.ActorID
		}
		fmt.Fprintf(&b, "\n%s%s | %s | %s: %s", mark, r.e.ID,
			r.e.Timestamp.In(env.Loc).Format("2006-01-02 15:04"), who, strings.TrimSpace(r.e.Content))
	}
	return b.String(), rows
}

// sameChannelRowsBetween 统计同一通道里夹在两条消息之间的 user/assistant 消息数，
// 用来判断两个片段在会话里是否真的相邻（中间没有没展示的消息）。
func (env *Env) sameChannelRowsBetween(channel string, lo, hi int64) (int, error) {
	var n int
	err := env.Store.DB().QueryRow(
		`SELECT COUNT(*) FROM events WHERE channel = ? AND seq > ? AND seq < ? AND role IN ('user', 'assistant')`,
		channel, lo, hi).Scan(&n)
	return n, err
}

func allVisible(want, visible []string) bool {
	set := make(map[string]bool, len(visible))
	for _, id := range visible {
		set[id] = true
	}
	for _, id := range want {
		if !set[id] {
			return false
		}
	}
	return true
}
