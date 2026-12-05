package meme

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

type extractedExprItem struct {
	Kind      string   `json:"kind"`
	Situation string   `json:"situation"`
	Triggers  []string `json:"triggers"`
	Style     string   `json:"style"`
	MsgID     int      `json:"msg_id"`
}

type exprReviewResponse struct {
	Results []struct {
		Idx      int    `json:"idx"`
		Suitable bool   `json:"suitable"`
		Reason   string `json:"reason"`
	} `json:"results"`
}

// learnExpressions extracts situational riff & phrasing patterns from user messages,
// validates them with a single batch Fail-Closed AI review, and upserts them with Jaccard dedup.
func (e *Engine) learnExpressions(ctx context.Context, entries []memory.HistoryEntry) {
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
	if len(lines) < 4 {
		return
	}

	var promptBuf strings.Builder
	for i, ln := range lines {
		who := strings.TrimSpace(ln.entry.ActorName)
		if who == "" {
			who = ln.entry.ActorID
		}
		promptBuf.WriteString(fmt.Sprintf(`<msg id="%d" user="%s">%s</msg>`+"\n", i+1, who, truncateRunes(ln.text, 160)))
	}

	sysPrompt := "你是群聊接梗与表达习惯提炼器。只输出严格 JSON 数组，不要输出多余文字或 Markdown。"
	userPrompt := fmt.Sprintf(
		"请从下面聊天记录中提炼「自然接梗方式」或「地道吐槽/表达习惯」（最多 6 条，宁缺毋滥，没有就返回 []）。\n"+
			"类型：\n"+
			"- riff（接梗/起哄/互动反应）：当大家聊到某类有趣局面或某人立flag/翻车时，顺嘴怎么接。\n"+
			"- phrasing（地道语态/口吻）：特定情绪下生动自然的表达方式（不要纯语气词如'哈哈哈'/'啊这'）。\n"+
			"规则：\n"+
			"1. situation <= 25 字，style <= 28 字；triggers 为 3-6 个能触发该情境的短关键词。\n"+
			"2. 不要照抄特定真人姓名、不要含机器人名字（%s）、不要包含低俗攻击或隐私。\n"+
			"3. 输出 JSON 数组：[{\"kind\":\"riff或phrasing\",\"situation\":\"适用情境\",\"triggers\":[\"触发词1\",\"触发词2\"],\"style\":\"自然表达方式\",\"msg_id\":消息序号}]\n\n%s",
		e.botNamesHint(), promptBuf.String(),
	)

	raw, cerr := e.chatWithMemeTask(ctx, sysPrompt, userPrompt)
	if cerr != nil {
		e.logger.Debug("expression extraction failed", "err", cerr)
		return
	}
	items, perr := ParseLLMJSON[[]extractedExprItem](raw)
	if perr != nil || len(items) == 0 {
		return
	}
	// Quantity guard: discard bloated batches (>12 items).
	if len(items) > 12 {
		e.logger.Debug("expression extraction discarded due to quantity guard", "count", len(items))
		return
	}
	if len(items) > 6 {
		items = items[:6]
	}

	type filteredCand struct {
		item      extractedExprItem
		sourceSeq int64
	}
	var cands []filteredCand
	for _, it := range items {
		if it.MsgID < 1 || it.MsgID > len(lines) {
			continue
		}
		if !e.isValidExpressionCandidate(it) {
			continue
		}
		kind := ExprKindRiff
		if strings.EqualFold(strings.TrimSpace(it.Kind), ExprKindPhrasing) {
			kind = ExprKindPhrasing
		}
		it.Kind = kind
		it.Situation = strings.TrimSpace(it.Situation)
		it.Style = strings.TrimPrefix(strings.TrimSpace(it.Style), "使用")
		it.Triggers = cleanTriggers(it.Triggers)
		if len(it.Triggers) == 0 {
			continue
		}
		cands = append(cands, filteredCand{
			item:      it,
			sourceSeq: lines[it.MsgID-1].entry.Seq,
		})
	}
	if len(cands) == 0 {
		return
	}

	// Single batch Fail-Closed AI pre-review.
	approved := make([]filteredCand, 0, len(cands))
	if e.cfg.Meme.SelfReflectEnabled() {
		type reviewReqItem struct {
			Idx       int      `json:"idx"`
			Kind      string   `json:"kind"`
			Situation string   `json:"situation"`
			Triggers  []string `json:"triggers"`
			Style     string   `json:"style"`
		}
		reqItems := make([]reviewReqItem, 0, len(cands))
		for i, c := range cands {
			reqItems = append(reqItems, reviewReqItem{
				Idx:       i,
				Kind:      c.item.Kind,
				Situation: c.item.Situation,
				Triggers:  c.item.Triggers,
				Style:     c.item.Style,
			})
		}
		reqJSON, _ := json.Marshal(reqItems)
		revSys := "你是数字伙伴表达风格审核员。只输出严格 JSON，不要输出额外文本。"
		revUsr := fmt.Sprintf(
			"请逐条审核以下候选接梗/表达是否适合让「%s」在群聊/私聊中学习参考。\n"+
				"拒绝条件（suitable=false）：低俗脏话、人身攻击、生硬无意义、带特定真人姓名、仅一次性的无关专名、容易变成尴尬复读机。\n"+
				"通过条件（suitable=true）：自然、幽默、友善、能在类似语境下灵活化用。\n"+
				"输出格式：{\"results\":[{\"idx\":0,\"suitable\":true或false,\"reason\":\"简短理由\"}]}\n\n候选：%s",
			e.cfg.Name, string(reqJSON),
		)
		revRaw, rerr := e.chatWithMemeTask(ctx, revSys, revUsr)
		if rerr != nil {
			// Fail-closed: if AI review fails, drop the batch.
			e.logger.Debug("expression AI review failed (fail-closed)", "err", rerr)
			return
		}
		revRes, rperr := ParseLLMJSON[exprReviewResponse](revRaw)
		if rperr != nil {
			e.logger.Debug("expression AI review parse failed (fail-closed)", "err", rperr)
			return
		}
		suitableMap := make(map[int]bool, len(revRes.Results))
		for _, r := range revRes.Results {
			suitableMap[r.Idx] = r.Suitable
		}
		for i, c := range cands {
			if suitableMap[i] {
				approved = append(approved, c)
			}
		}
	} else {
		approved = cands
	}

	now := time.Now().UTC()
	for _, c := range approved {
		_, _, _ = e.store.UpsertExpression(
			c.item.Kind,
			c.item.Situation,
			c.item.Triggers,
			c.item.Style,
			ExprActive,
			"ai",
			c.sourceSeq,
			now,
		)
	}
}

func (e *Engine) isValidExpressionCandidate(it extractedExprItem) bool {
	sit := strings.TrimSpace(it.Situation)
	sty := strings.TrimSpace(it.Style)
	if sit == "" || sty == "" {
		return false
	}
	if len([]rune(sit)) > 35 || len([]rune(sty)) > 35 {
		return false
	}
	if len([]rune(NormalizeStyle(sty))) < 2 {
		return false
	}
	combined := strings.ToLower(sit + " " + sty)
	for _, bad := range []string{"[表情包", "[图片", "[文件", "http://", "https://", "self"} {
		if strings.Contains(combined, bad) {
			return false
		}
	}
	for _, bname := range e.allSelfNames() {
		if bname != "" && strings.Contains(combined, strings.ToLower(bname)) {
			return false
		}
	}
	return true
}

// SelectExpressions chooses up to maxCount relevant, non-repetitive expressions for the current turn.
// Zero relevance returns empty immediately (never falls back to top-count expressions).
func (e *Engine) SelectExpressions(
	currentTexts, recentTexts, recentAssistantTexts []string,
	maxCount int,
	cooldown time.Duration,
	maxChars int,
) []SelectedExpression {
	if maxCount <= 0 {
		maxCount = 2
	}
	if maxChars <= 0 {
		maxChars = 260
	}
	_, exprs, err := e.store.Snapshot()
	if err != nil || len(exprs) == 0 {
		return nil
	}

	curQuery := strings.Join(currentTexts, " ")
	recQuery := strings.Join(recentTexts, " ")
	combinedQuery := strings.TrimSpace(curQuery + " " + recQuery)
	if combinedQuery == "" {
		return nil
	}
	queryTokens := ExtractTokens(combinedQuery)

	// Precompute recent assistant message norms & bigrams for self-echo suppression.
	var assistantNorms []string
	var assistantBGs []map[string]struct{}
	for _, a := range recentAssistantTexts {
		n := NormalizeStyle(a)
		if n != "" {
			assistantNorms = append(assistantNorms, n)
			assistantBGs = append(assistantBGs, BigramSet(a))
		}
	}

	now := time.Now().UTC()
	var scored []SelectedExpression
	for _, ex := range exprs {
		if ex.Status != ExprActive && ex.Status != ExprPinned {
			continue
		}
		// Gate 1: Cooldown check.
		if cooldown > 0 && !ex.LastUsedAt.IsZero() && now.Sub(ex.LastUsedAt) < cooldown {
			continue
		}
		// Gate 2: Recent self-echo suppression.
		if isEchoedRecently(ex, assistantNorms, assistantBGs) {
			continue
		}

		// Gate 3: Hard relevance gate (explicit triggers + lexical token overlap).
		triggerHits := 0
		for _, trig := range ex.Triggers {
			if MatchesTerm(curQuery, trig, MatchAuto) {
				triggerHits += 2 // current message trigger counts stronger
			} else if MatchesTerm(recQuery, trig, MatchAuto) {
				triggerHits++
			}
		}
		sitTokens := ExtractTokens(ex.Situation)
		tokenOverlap := 0
		for tok := range sitTokens {
			if _, ok := queryTokens[tok]; ok {
				tokenOverlap++
			}
		}
		if triggerHits == 0 && tokenOverlap < 2 {
			continue
		}

		pinnedBonus := 0.0
		if ex.Status == ExprPinned {
			pinnedBonus = 4.0
		}
		recencyBoost := 0.0
		if !ex.LastSeenAt.IsZero() && now.Sub(ex.LastSeenAt) < 7*24*time.Hour {
			recencyBoost = 1.0
		}
		freqBonus := math.Min(math.Log2(1+float64(ex.SeenCount)), 4.0)
		score := float64(triggerHits)*10.0 + float64(tokenOverlap)*2.5 + freqBonus + recencyBoost + pinnedBonus
		scored = append(scored, SelectedExpression{Expression: ex, Score: score})
	}

	sort.Slice(scored, func(i, j int) bool {
		if scored[i].Score != scored[j].Score {
			return scored[i].Score > scored[j].Score
		}
		return scored[i].Expression.ID < scored[j].Expression.ID
	})

	// Gate 4: Intra-batch diversity + maxCount / maxChars budget.
	var picked []SelectedExpression
	var pickedBGs []map[string]struct{}
	var usedIDs []int64
	totalChars := 0
	for _, cand := range scored {
		if len(picked) >= maxCount {
			break
		}
		bg := BigramSet(cand.Expression.Style)
		tooSimilar := false
		for _, prev := range pickedBGs {
			if Jaccard(bg, prev) >= 0.50 {
				tooSimilar = true
				break
			}
		}
		if tooSimilar {
			continue
		}
		lineLen := len([]rune(cand.Expression.Situation)) + len([]rune(cand.Expression.Style)) + 20
		if len(picked) > 0 && totalChars+lineLen > maxChars {
			break
		}
		picked = append(picked, cand)
		pickedBGs = append(pickedBGs, bg)
		usedIDs = append(usedIDs, cand.Expression.ID)
		totalChars += lineLen
	}

	if len(usedIDs) > 0 {
		_ = e.store.MarkExpressionsUsed(usedIDs, now)
	}
	return picked
}

func isEchoedRecently(ex Expression, assistantNorms []string, assistantBGs []map[string]struct{}) bool {
	if ex.StyleNorm == "" {
		return false
	}
	styleRunes := []rune(ex.StyleNorm)
	exBG := BigramSet(ex.Style)
	for i, an := range assistantNorms {
		if len(styleRunes) >= 4 && strings.Contains(an, ex.StyleNorm) {
			return true
		}
		if len(exBG) >= 2 && Jaccard(exBG, assistantBGs[i]) >= 0.35 {
			return true
		}
	}
	return false
}
