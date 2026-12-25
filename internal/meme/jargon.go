package meme

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

type extractedJargonItem struct {
	Term  string `json:"term"`
	MsgID int    `json:"msg_id"`
}

type withContextResult struct {
	Meaning string `json:"meaning"`
	Vibe    string `json:"vibe"`
	NoInfo  bool   `json:"no_info"`
}

type contentOnlyResult struct {
	Meaning string `json:"meaning"`
}

type compareInferenceResult struct {
	IsSimilar bool   `json:"is_similar"`
	Reason    string `json:"reason"`
}

// learnJargons scans a batch of new user messages for existing jargon sightings,
// extracts new slang candidates via LLM, and triggers 3-stage self-consistency inference
// when any term's sighting count crosses a configured threshold.
func (e *Engine) learnJargons(ctx context.Context, entries []memory.HistoryEntry) {
	if len(entries) == 0 || e.llm == nil {
		return
	}

	type cleanLine struct {
		entry memory.HistoryEntry
		text  string
	}
	var lines []cleanLine
	for _, h := range entries {
		if e.isBotActor(h.ActorID) {
			continue
		}
		trimmed := strings.TrimSpace(h.Content)
		if strings.HasPrefix(trimmed, "/") {
			continue
		}
		cleaned := CleanMessageForLearning(trimmed)
		if cleaned == "" {
			continue
		}
		lines = append(lines, cleanLine{entry: h, text: cleaned})
	}
	if len(lines) < 3 {
		return
	}

	now := time.Now().UTC()
	touched := make(map[string]Jargon)
	countedPairs := make(map[string]bool)

	// Step 1: Mechanical cache recall for existing terms so seen_count reflects real usage frequency.
	snapshotJargons, err := e.store.Snapshot()
	if err == nil && len(snapshotJargons) > 0 {
		for _, ln := range lines {
			for _, j := range snapshotJargons {
				if j.Status == JargonDisabled {
					continue
				}
				if MatchesTerm(ln.text, j.Term, j.MatchMode) {
					pairKey := fmt.Sprintf("%s:%d", j.TermNorm, ln.entry.Seq)
					if countedPairs[pairKey] {
						continue
					}
					countedPairs[pairKey] = true
					if updated, rerr := e.store.RecordJargonSighting(j.Term, ln.entry.Seq, now); rerr == nil {
						touched[updated.TermNorm] = updated
					}
				}
			}
		}
	}

	// Step 2: LLM candidate extraction.
	var promptBuf strings.Builder
	for i, ln := range lines {
		who := strings.TrimSpace(ln.entry.ActorName)
		if who == "" {
			who = ln.entry.ActorID
		}
		promptBuf.WriteString(fmt.Sprintf(`<msg id="%d" user="%s">%s</msg>`+"\n", i+1, who, truncateRunes(ln.text, 160)))
	}

	sysPrompt := "你是聊天语料黑话与群梗提取器。只输出严格 JSON 数组，不要输出任何额外解释或 Markdown。"
	userPrompt := fmt.Sprintf(
		"请从以下聊天记录中提取可能的黑话、群梗、圈内缩写、特定谐音或需要语境才能懂的短词（最多 15 条，每条 2-10 字）。\n"+
			"规则：\n"+
			"1. 优先关注：拼音首字母缩写、英文/数字缩写、谐音梗、圈内专用名词或群里反复使用的黑话。\n"+
			"2. 不要提取日常通用词、普通感叹词、标点符号、人名、以及机器人自己的名字（%s）。\n"+
			"3. 输出格式：[{\"term\":\"词条原文\",\"msg_id\":消息序号}]；没有则返回 []。\n\n%s",
		e.botNamesHint(), promptBuf.String(),
	)

	raw, cerr := e.chatWithMemeTask(ctx, sysPrompt, userPrompt)
	if cerr != nil {
		e.logger.Debug("jargon extraction failed", "err", cerr)
	} else if items, perr := ParseLLMJSON[[]extractedJargonItem](raw); perr == nil {
		// Quantity guard: discard abnormally bloated batches (>25 items).
		if len(items) <= 25 {
			if len(items) > 15 {
				items = items[:15]
			}
			for _, it := range items {
				if it.MsgID < 1 || it.MsgID > len(lines) {
					continue
				}
				term := strings.TrimSpace(it.Term)
				if !e.isValidJargonCandidate(term) {
					continue
				}
				srcEntry := lines[it.MsgID-1].entry
				pairKey := fmt.Sprintf("%s:%d", NormalizeTerm(term), srcEntry.Seq)
				if !countedPairs[pairKey] {
					countedPairs[pairKey] = true
					if updated, rerr := e.store.RecordJargonSighting(term, srcEntry.Seq, now); rerr == nil {
						touched[updated.TermNorm] = updated
					}
				}
				// Also count any other lines in the same batch that match this newly extracted term.
				for _, ln := range lines {
					if !MatchesTerm(ln.text, term, MatchAuto) {
						continue
					}
					pk := fmt.Sprintf("%s:%d", NormalizeTerm(term), ln.entry.Seq)
					if countedPairs[pk] {
						continue
					}
					countedPairs[pk] = true
					if updated, rerr := e.store.RecordJargonSighting(term, ln.entry.Seq, now); rerr == nil {
						touched[updated.TermNorm] = updated
					}
				}
			}
		} else {
			e.logger.Debug("jargon extraction discarded due to quantity guard", "count", len(items))
		}
	}

	// Step 3: Trigger 3-stage self-consistency inference for terms crossing a threshold.
	for _, j := range touched {
		if j.Status != JargonCandidate && j.Status != JargonActive {
			continue
		}
		if !e.crossedThreshold(j.SeenCount, j.LastInferredCount) {
			continue
		}
		e.inferJargon(ctx, j)
	}
}

func (e *Engine) isValidJargonCandidate(term string) bool {
	if term == "" || strings.Contains(term, "[表情包") || strings.Contains(term, "[图片") || strings.Contains(term, "http") {
		return false
	}
	norm := NormalizeTerm(term)
	runes := []rune(norm)
	if len(runes) < 2 || len(runes) > 12 {
		return false
	}
	if strings.EqualFold(norm, "self") {
		return false
	}
	for _, bname := range e.allSelfNames() {
		if bname != "" && strings.Contains(norm, strings.ToLower(bname)) {
			return false
		}
	}
	return true
}

func (e *Engine) crossedThreshold(seenCount, lastInferred int) bool {
	for _, th := range e.cfg.Meme.JargonThresholds {
		if seenCount >= th && lastInferred < th {
			return true
		}
	}
	return false
}

func (e *Engine) maxThreshold() int {
	maxT := 60
	for _, th := range e.cfg.Meme.JargonThresholds {
		if th > maxT {
			maxT = th
		}
	}
	return maxT
}

func (e *Engine) inferJargon(ctx context.Context, j Jargon) {
	mu := e.termLock(j.TermNorm)
	mu.Lock()
	defer mu.Unlock()

	fresh, err := e.store.GetJargonByID(j.ID)
	if err != nil {
		return
	}
	if fresh.Status != JargonCandidate && fresh.Status != JargonActive {
		return
	}
	if !e.crossedThreshold(fresh.SeenCount, fresh.LastInferredCount) {
		return
	}

	evidenceText := e.buildEvidenceText(fresh.EvidenceSeqs)
	if evidenceText == "" {
		return
	}

	// Run Stage 1 (with_context) and Stage 2 (content_only) concurrently.
	var (
		wg         sync.WaitGroup
		ctxRes     withContextResult
		ctxRaw     string
		ctxErr     error
		onlyRes    contentOnlyResult
		onlyRaw    string
		onlyErr    error
	)
	wg.Add(2)
	go func() {
		defer wg.Done()
		sys := "你是群聊黑话语义分析师。只输出严格 JSON，不要输出额外文本。"
		usr := fmt.Sprintf(
			"请结合下面真实聊天上下文片段，推断词条「%s」在聊天语境里的含义与情绪用法。\n"+
				"如果上下文完全不足以判断含义，请设 no_info=true。\n"+
				"输出 JSON：{\"meaning\":\"简明释义(<=60字)\",\"vibe\":\"使用语境与情绪(<=30字，如调侃起哄/自嘲，非字面攻击)\",\"no_info\":false}\n\n%s",
			fresh.Term, evidenceText,
		)
		ctxRaw, ctxErr = e.chatWithMemeTask(ctx, sys, usr)
		if ctxErr == nil {
			ctxRes, ctxErr = ParseLLMJSON[withContextResult](ctxRaw)
		}
	}()
	go func() {
		defer wg.Done()
		sys := "你是中文词义分析师。只输出严格 JSON，不要输出额外文本。"
		usr := fmt.Sprintf(
			"不提供任何上下文，仅凭词条「%s」本身，它通常指什么意思？\n"+
				"输出 JSON：{\"meaning\":\"常见释义(<=60字)，若脱离语境完全看不懂就简述字面印象\"}",
			fresh.Term,
		)
		onlyRaw, onlyErr = e.chatWithMemeTask(ctx, sys, usr)
		if onlyErr == nil {
			onlyRes, onlyErr = ParseLLMJSON[contentOnlyResult](onlyRaw)
		}
	}()
	wg.Wait()

	if ctxErr != nil || onlyErr != nil || ctxRes.NoInfo || strings.TrimSpace(ctxRes.Meaning) == "" {
		return
	}

	// Stage 3: Compare both inferences for self-consistency.
	cmpSys := "你是语义对比裁判。只输出严格 JSON，不要输出额外文本。"
	cmpUsr := fmt.Sprintf(
		"词条：%s\n"+
			"1) 结合群聊上下文的推断：%s\n"+
			"2) 脱离上下文仅看词本身的推断：%s\n\n"+
			"请判断两者的核心含义是否基本一致：\n"+
			"- 如果一致（说明它是大家本来就懂的普通通用词），is_similar=true。\n"+
			"- 如果有明显差异、有群内特定指代/玩梗语境（脱离上下文会理解错或看不懂），is_similar=false。\n"+
			"输出 JSON：{\"is_similar\":true或false,\"reason\":\"一句话理由\"}",
		fresh.Term, ctxRes.Meaning, onlyRes.Meaning,
	)
	cmpRaw, cmpErr := e.chatWithMemeTask(ctx, cmpSys, cmpUsr)
	if cmpErr != nil {
		return
	}
	cmpRes, perr := ParseLLMJSON[compareInferenceResult](cmpRaw)
	if perr != nil {
		return
	}

	nextStatus := JargonRejected
	if !cmpRes.IsSimilar {
		if fresh.SeenCount >= e.maxThreshold() {
			nextStatus = JargonSettled
		} else {
			nextStatus = JargonActive
		}
	}

	meaning := truncateRunes(strings.TrimSpace(ctxRes.Meaning), 70)
	vibe := truncateRunes(strings.TrimSpace(ctxRes.Vibe), 40)
	now := time.Now().UTC()
	if err := e.store.UpdateJargonInference(fresh.ID, nextStatus, meaning, vibe, fresh.SeenCount, now); err != nil {
		e.logger.Warn("update jargon inference failed", "term", fresh.Term, "err", err)
		return
	}
	_ = e.store.AppendInferenceLog(InferenceLog{
		JargonID:     fresh.ID,
		Term:         fresh.Term,
		WithCtxJSON:  ctxRaw,
		OnlyJSON:     onlyRaw,
		CompareJSON:  cmpRaw,
		ResultStatus: nextStatus,
		CreatedAt:    now,
	})
	if e.hist != nil && (e.cfg == nil || e.cfg.Audit.IsEnabled()) {
		_ = e.hist.AppendAuditEvent(memory.AuditEvent{
			Category: "meme",
			Action:   "jargon_infer",
			Target:   fresh.Term,
			Status:   "ok",
			Summary:  fmt.Sprintf("jargon #%d %q -> %s (seen=%d): %s", fresh.ID, fresh.Term, nextStatus, fresh.SeenCount, meaning),
			DetailJSON: memory.EncodeAuditJSON(map[string]any{
				"jargon_id":     fresh.ID,
				"term":          fresh.Term,
				"result_status": nextStatus,
				"seen_count":    fresh.SeenCount,
				"meaning":       meaning,
				"vibe":          vibe,
			}, 2048, "{}"),
			Timestamp: now,
		})
	}
}

func (e *Engine) buildEvidenceText(seqs []int64) string {
	if len(seqs) == 0 {
		return ""
	}
	// Sample earliest 4 + latest 10 evidence anchors to balance origin and recent drift.
	var picked []int64
	if len(seqs) <= 14 {
		picked = seqs
	} else {
		picked = append(picked, seqs[:4]...)
		picked = append(picked, seqs[len(seqs)-10:]...)
	}

	var buf strings.Builder
	for idx, seq := range picked {
		win, err := e.hist.EventWindowAroundSeq(seq, 3)
		if err != nil || len(win) == 0 {
			continue
		}
		var block strings.Builder
		block.WriteString(fmt.Sprintf("--- 片段 %d ---\n", idx+1))
		hasLines := false
		for _, h := range win {
			line := FormatEvidenceLine(h, e.cfg.Name)
			if line == "" {
				continue
			}
			block.WriteString(line)
			block.WriteByte('\n')
			hasLines = true
		}
		if !hasLines {
			continue
		}
		if buf.Len()+block.Len() > 4500 {
			break
		}
		buf.WriteString(block.String())
	}
	return strings.TrimSpace(buf.String())
}

// MatchJargons finds confirmed/pinned jargons present in currentTexts (and optionally recentTexts)
// using boundary-safe matching and enforces maxCount and maxChars budgets.
func (e *Engine) MatchJargons(currentTexts, recentTexts []string, maxCount, maxChars int) []MatchedJargon {
	if maxCount <= 0 {
		maxCount = 6
	}
	if maxChars <= 0 {
		maxChars = 400
	}
	jargons, err := e.store.Snapshot()
	if err != nil || len(jargons) == 0 {
		return nil
	}

	now := time.Now().UTC()
	var scored []MatchedJargon
	for _, j := range jargons {
		if j.Status != JargonActive && j.Status != JargonSettled && j.Status != JargonPinned {
			continue
		}
		if strings.TrimSpace(j.Meaning) == "" {
			continue
		}
		weight := 0.0
		for _, txt := range currentTexts {
			if MatchesTerm(txt, j.Term, j.MatchMode) {
				weight = 1.0
				break
			}
		}
		if weight == 0 {
			for _, txt := range recentTexts {
				if MatchesTerm(txt, j.Term, j.MatchMode) {
					weight = 0.7
					break
				}
			}
		}
		if weight == 0 {
			continue
		}

		runeLen := len([]rune(j.TermNorm))
		if runeLen > 6 {
			runeLen = 6
		}
		pinnedBonus := 0.0
		if j.Status == JargonPinned {
			pinnedBonus = 6.0
		}
		recencyBoost := 0.0
		if !j.LastSeenAt.IsZero() && now.Sub(j.LastSeenAt) < 7*24*time.Hour {
			recencyBoost = 1.5
		}
		score := weight * (pinnedBonus + float64(runeLen)*1.5 + math.Log2(1+float64(j.SeenCount))*2.0 + recencyBoost)
		scored = append(scored, MatchedJargon{Jargon: j, Score: score})
	}

	sort.Slice(scored, func(i, j int) bool {
		if scored[i].Score != scored[j].Score {
			return scored[i].Score > scored[j].Score
		}
		return scored[i].Jargon.ID < scored[j].Jargon.ID
	})

	var out []MatchedJargon
	totalChars := 0
	for _, m := range scored {
		if len(out) >= maxCount {
			break
		}
		entryLen := len([]rune(m.Jargon.Term)) + len([]rune(m.Jargon.Meaning)) + len([]rune(m.Jargon.Vibe)) + 16
		if len(out) > 0 && totalChars+entryLen > maxChars {
			break
		}
		out = append(out, m)
		totalChars += entryLen
	}
	return out
}

// MarshalEvidencePreview formats stored evidence seqs for CLI inspection.
func (e *Engine) MarshalEvidencePreview(seqs []int64, maxSnippets int) string {
	if maxSnippets <= 0 {
		maxSnippets = 3
	}
	var out []string
	for i, seq := range seqs {
		if i >= maxSnippets {
			break
		}
		win, err := e.hist.EventWindowAroundSeq(seq, 2)
		if err != nil || len(win) == 0 {
			continue
		}
		var b strings.Builder
		b.WriteString(fmt.Sprintf("[seq=%d]\n", seq))
		for _, h := range win {
			if ln := FormatEvidenceLine(h, e.cfg.Name); ln != "" {
				b.WriteString("  " + ln + "\n")
			}
		}
		out = append(out, strings.TrimSpace(b.String()))
	}
	if len(out) == 0 {
		return "（暂无可用原文窗口）"
	}
	b, _ := json.MarshalIndent(out, "", "  ")
	return string(b)
}
