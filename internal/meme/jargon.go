package meme

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"regexp"
	"sort"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

type extractedJargonItem struct {
	Term  string `json:"term"`
	MsgID int    `json:"msg_id"`
}

type judgeJargonResult struct {
	Category   string `json:"category"` // inside_joke | slang | code_name | person_or_bot | common_word | bot_command | insufficient
	Confidence int    `json:"confidence"`
	Meaning    string `json:"meaning"`
	Vibe       string `json:"vibe"`
	Reason     string `json:"reason"`
}

var (
	reActorBotPrefix = regexp.MustCompile(`(?i)^(?:bot|bug)[\s_-]+`)
	reActorParenTail = regexp.MustCompile(`(?:\s*[（(][^()（）]*[）)])+$`)
	rePureDigits     = regexp.MustCompile(`^\d+$`)
)

// Common short ASCII / tech / generic words that should never be auto-hijacked by a single joke.
// Master can still explicitly teach & pin any term via manage_meme.
var genericAutoStopwords = map[string]bool{
	"ai": true, "go": true, "ok": true, "no": true, "yes": true, "hi": true,
	"id": true, "ip": true, "ui": true, "ux": true, "pr": true, "mr": true,
	"js": true, "ts": true, "py": true, "db": true, "os": true, "pc": true,
	"qq": true, "vs": true, "bg": true, "kb": true, "mb": true, "gb": true, "tb": true,
	"low": true, "high": true, "mid": true, "max": true, "min": true,
	"pro": true, "plus": true, "free": true, "bot": true, "llm": true,
	"api": true, "mcp": true, "gpu": true, "cpu": true, "ram": true,
	"ssh": true, "git": true, "sql": true, "log": true, "bug": true,
	"fix": true, "dev": true, "ops": true, "test": true, "demo": true,
	"beta": true, "alpha": true, "medium": true, "normal": true,
	"error": true, "true": true, "false": true, "null": true, "none": true, "auto": true,
	"codex": true, "clash": true, "skill": true, "linux": true, "docker": true, "python": true,
	"push": true, "clean": true, "room": true, "tool": true, "key": true, "drive": true,
	"boss": true, "windows": true, "studio": true, "callback": true, "facade": true,
	"transformer": true, "ultra": true, "flash": true, "meme": true, "9999": true,
	"200": true, "301": true, "302": true, "400": true, "401": true, "403": true,
	"404": true, "429": true, "500": true, "502": true, "503": true, "504": true,
}

// learnJargons scans a batch of new user messages for existing jargon sightings,
// extracts strict high-signal slang candidates via LLM, and runs single-call high-bar
// judging once a term crosses sighting + cross-speaker/cross-time diversity thresholds.
func (e *Engine) learnJargons(ctx context.Context, entries []memory.HistoryEntry) {
	if len(entries) == 0 || e.llm == nil {
		return
	}

	blocked := e.buildBlockedNames(entries)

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
		if strings.HasPrefix(trimmed, "/") || strings.HasPrefix(trimmed, "#") {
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

	// Step 1: Mechanical cache recall for existing non-disabled terms so seen_count & recency stay fresh.
	snapshotJargons, err := e.store.Snapshot()
	if err == nil && len(snapshotJargons) > 0 {
		for _, ln := range lines {
			for _, j := range snapshotJargons {
				if j.Status == JargonDisabled || j.Status == JargonRejected {
					continue
				}
				if j.Status != JargonPinned && !isValidJargonCandidate(j.Term, blocked) {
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

	// Step 2: Strict LLM candidate extraction (only genuinely opaque group slang / code names / inside jokes).
	var promptBuf strings.Builder
	for i, ln := range lines {
		who := strings.TrimSpace(ln.entry.ActorName)
		if who == "" {
			who = ln.entry.ActorID
		}
		promptBuf.WriteString(fmt.Sprintf(`<msg id="%d" user="%s">%s</msg>`+"\n", i+1, who, truncateRunes(ln.text, 160)))
	}

	excludeHint := e.blockedNamesPromptHint(blocked)
	sysPrompt := "你是高精准度群聊黑话与群梗提取器。宁缺毋滥，只输出严格 JSON 数组，不要输出任何额外解释或 Markdown。"
	userPrompt := fmt.Sprintf(
		"请从以下聊天记录中只提取**没进过本群的外人会完全看不懂或严重理解错**的群内黑话、私有梗、圈内代号或特殊谐音（最多 8 条，每条 2-10 字；没有明显群梗就返回 []）。\n"+
			"严禁提取：\n"+
			"1. 任何人名、群友/Bot 名字、昵称、叠字呼唤（如 %s）；\n"+
			"2. 常见中文词、普通网络热词、常见英文/编程/AI 通用词（如 go、ai、pro、plus、low、medium、codex、代理、挂了、抽象、仓库）；\n"+
			"3. @提及、纯数字/状态码、斜杠或井号指令、一次性外部小游戏机器人指令。\n"+
			"输出格式：[{\"term\":\"词条原文\",\"msg_id\":消息序号}]；没有则返回 []。\n\n%s",
		excludeHint, promptBuf.String(),
	)

	raw, cerr := e.chatWithMemeTask(ctx, sysPrompt, userPrompt)
	if cerr != nil {
		e.logger.Debug("jargon extraction failed", "err", cerr)
	} else if items, perr := ParseLLMJSON[[]extractedJargonItem](raw); perr == nil {
		if len(items) <= 20 {
			if len(items) > 8 {
				items = items[:8]
			}
			for _, it := range items {
				if it.MsgID < 1 || it.MsgID > len(lines) {
					continue
				}
				term := strings.TrimSpace(it.Term)
				if !isValidJargonCandidate(term, blocked) {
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

	// Step 3: Trigger single-call high-bar judging when crossing thresholds (and allow periodic re-review of settled terms).
	for _, j := range touched {
		if j.Status == JargonPinned || j.Status == JargonDisabled || j.Status == JargonRejected {
			continue
		}
		if !e.shouldInfer(j) {
			continue
		}
		e.inferJargon(ctx, j, blocked)
	}
}

func (e *Engine) buildBlockedNames(entries []memory.HistoryEntry) map[string]bool {
	blocked := make(map[string]bool)
	addName := func(raw string) {
		s := strings.TrimSpace(raw)
		if s == "" {
			return
		}
		norm := NormalizeTerm(s)
		if len([]rune(norm)) >= 2 {
			blocked[norm] = true
		}
		stripped := reActorBotPrefix.ReplaceAllString(s, "")
		stripped = strings.TrimSpace(reActorParenTail.ReplaceAllString(stripped, ""))
		if sn := NormalizeTerm(stripped); len([]rune(sn)) >= 2 {
			blocked[sn] = true
		}
		// Also handle "X_Y" portrait branch keys -> block base character name X.
		if idx := strings.IndexAny(stripped, "_－-"); idx > 0 {
			if base := NormalizeTerm(stripped[:idx]); len([]rune(base)) >= 2 {
				blocked[base] = true
			}
		}
	}

	for _, n := range e.allSelfNames() {
		addName(n)
	}
	e.mu.Lock()
	ws := e.ws
	e.mu.Unlock()
	if ws != nil {
		for k := range ws.ListPortraits() {
			addName(k)
		}
		for canon, als := range ws.PortraitAliases() {
			addName(canon)
			for _, al := range als {
				addName(al)
			}
		}
	}
	for _, h := range entries {
		addName(h.ActorName)
	}
	return blocked
}

func (e *Engine) blockedNamesPromptHint(blocked map[string]bool) string {
	names := make([]string, 0, 12)
	seen := make(map[string]bool)
	for _, n := range e.allSelfNames() {
		n = strings.TrimSpace(n)
		if n != "" && !seen[strings.ToLower(n)] {
			seen[strings.ToLower(n)] = true
			names = append(names, n)
		}
	}
	extra := make([]string, 0, len(blocked))
	for k := range blocked {
		if !seen[k] && !rePureDigits.MatchString(k) {
			extra = append(extra, k)
		}
	}
	sort.Strings(extra)
	for _, k := range extra {
		if len(names) >= 12 {
			break
		}
		names = append(names, k)
	}
	if len(names) == 0 {
		return "bot"
	}
	return strings.Join(names, "、")
}

// collapseRepeatedTail folds elongated nicknames like "幽夜夜夜夜" -> "幽夜" or "yukikikiki" -> "yuki".
func collapseRepeatedTail(norm string) string {
	runes := []rune(norm)
	if len(runes) < 3 {
		return norm
	}
	// 1. Fold trailing 1-rune repetition of length >= 2 (e.g. 幽夜夜夜夜 -> 幽夜).
	last := runes[len(runes)-1]
	cut := len(runes)
	for cut > 1 && runes[cut-2] == last {
		cut--
	}
	if cut < len(runes) {
		return string(runes[:cut])
	}
	// 2. Fold trailing 2-rune repetition (e.g. yukikikiki -> yuki).
	if len(runes) >= 4 {
		a, b := runes[len(runes)-2], runes[len(runes)-1]
		end := len(runes)
		for end >= 4 && runes[end-4] == a && runes[end-3] == b {
			end -= 2
		}
		if end < len(runes) {
			return string(runes[:end])
		}
	}
	return norm
}

func isValidJargonCandidate(term string, blocked map[string]bool) bool {
	trimmed := strings.TrimSpace(term)
	if trimmed == "" ||
		strings.HasPrefix(trimmed, "@") ||
		strings.HasPrefix(trimmed, "/") ||
		strings.HasPrefix(trimmed, "#") ||
		strings.Contains(trimmed, "[表情包") ||
		strings.Contains(trimmed, "[图片") ||
		strings.Contains(trimmed, "http") {
		return false
	}
	norm := NormalizeTerm(trimmed)
	runes := []rune(norm)
	if len(runes) < 2 || len(runes) > 12 {
		return false
	}
	if strings.EqualFold(norm, "self") || genericAutoStopwords[norm] {
		return false
	}
	if rePureDigits.MatchString(norm) && len(runes) >= 5 {
		return false
	}
	collapsed := collapseRepeatedTail(norm)
	if blocked[norm] || blocked[collapsed] {
		return false
	}
	// Reject 2-char reduplication of a blocked name's ending character (e.g. 白白 / 夜夜 / 前前 / 雪雪)
	// or possessive/affix forms like "yuki的" / "幽夜宝宝" / "小柚子" / "笨蛋幽夜".
	if len(runes) == 2 && runes[0] == runes[1] {
		ch := string(runes[0])
		for b := range blocked {
			br := []rune(b)
			if len(br) >= 2 && (string(br[0]) == ch || string(br[len(br)-1]) == ch) {
				return false
			}
		}
	}
	for b := range blocked {
		br := []rune(b)
		if len(br) < 2 {
			continue
		}
		if strings.HasPrefix(norm, b) {
			suffix := strings.TrimPrefix(norm, b)
			switch suffix {
			case "的", "酱", "宝宝", "大人", "哥哥", "姐姐", "猫", "猫猫", "这", "猜", "啊", "呀", "呢",
				"版", "版本", "开发", "帮", "摸摸", "挂了", "似了", "sensei":
				return false
			}
		}
		if strings.HasSuffix(norm, b) {
			prefix := strings.TrimSuffix(norm, b)
			switch prefix {
			case "小", "笨蛋", "蠢", "戳", "下":
				return false
			}
		}
	}
	return true
}

func (e *Engine) shouldInfer(j Jargon) bool {
	if j.Status == JargonSettled {
		// Allow periodic re-evaluation if usage continues heavily (no forever-frozen stale meanings).
		return j.SeenCount >= j.LastInferredCount+80
	}
	if j.Status != JargonCandidate && j.Status != JargonActive {
		return false
	}
	return e.crossedThreshold(j.SeenCount, j.LastInferredCount)
}

func (e *Engine) crossedThreshold(seenCount, lastInferred int) bool {
	thresholds := e.cfg.Meme.JargonThresholds
	if len(thresholds) == 0 {
		thresholds = []int{4, 12, 30, 80}
	}
	for _, th := range thresholds {
		if seenCount >= th && lastInferred < th {
			return true
		}
	}
	return false
}

func (e *Engine) maxThreshold() int {
	maxT := 80
	for _, th := range e.cfg.Meme.JargonThresholds {
		if th > maxT {
			maxT = th
		}
	}
	return maxT
}

type evidenceSummary struct {
	text           string
	distinctActors int
	timeSpan       time.Duration
	allPrivate     bool
}

func (e *Engine) collectEvidence(seqs []int64) evidenceSummary {
	if len(seqs) == 0 {
		return evidenceSummary{}
	}
	var picked []int64
	if len(seqs) <= 14 {
		picked = seqs
	} else {
		picked = append(picked, seqs[:4]...)
		picked = append(picked, seqs[len(seqs)-10:]...)
	}

	actors := make(map[string]bool)
	var minTS, maxTS time.Time
	allPrivate := true
	hasAnchor := false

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
			if h.Seq == seq {
				hasAnchor = true
				if !strings.Contains(h.Channel, ":private:") {
					allPrivate = false
				}
				if h.ActorID != "" && !e.isBotActor(h.ActorID) {
					actors[h.ActorID] = true
				}
				if !h.Timestamp.IsZero() {
					if minTS.IsZero() || h.Timestamp.Before(minTS) {
						minTS = h.Timestamp
					}
					if maxTS.IsZero() || h.Timestamp.After(maxTS) {
						maxTS = h.Timestamp
					}
				}
			}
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

	var span time.Duration
	if !minTS.IsZero() && !maxTS.IsZero() && maxTS.After(minTS) {
		span = maxTS.Sub(minTS)
	}
	return evidenceSummary{
		text:           strings.TrimSpace(buf.String()),
		distinctActors: len(actors),
		timeSpan:       span,
		allPrivate:     hasAnchor && allPrivate,
	}
}

func (e *Engine) inferJargon(ctx context.Context, j Jargon, blocked map[string]bool) {
	mu := e.termLock(j.TermNorm)
	mu.Lock()
	defer mu.Unlock()

	fresh, err := e.store.GetJargonByID(j.ID)
	if err != nil {
		return
	}
	if fresh.Status == JargonPinned || fresh.Status == JargonDisabled || fresh.Status == JargonRejected {
		return
	}
	if !e.shouldInfer(fresh) {
		return
	}
	if !isValidJargonCandidate(fresh.Term, blocked) {
		_ = e.store.UpdateJargonInference(fresh.ID, JargonRejected, fresh.Meaning, fresh.Vibe, fresh.SeenCount, time.Now().UTC())
		return
	}

	ev := e.collectEvidence(fresh.EvidenceSeqs)
	if ev.text == "" {
		return
	}

	// Cross-speaker & cross-time diversity gate for new candidates:
	// prevents a single 2-minute banter thread from hijacking a global term definition.
	if fresh.Status == JargonCandidate {
		minActors := e.cfg.Meme.MinEvidenceActors
		if minActors <= 0 {
			minActors = 2
		}
		minSpan := time.Duration(e.cfg.Meme.MinEvidenceSpanMinutes) * time.Minute
		if !ev.allPrivate && ev.distinctActors < minActors && fresh.SeenCount < 12 {
			return
		}
		if minSpan > 0 && ev.timeSpan < minSpan && fresh.SeenCount < 12 {
			return
		}
	}

	sysPrompt := "你是高标准群聊黑话语义审核裁判。宁缺毋滥，只输出严格 JSON，不要输出额外文本或 Markdown。"
	userPrompt := fmt.Sprintf(
		"请审阅候选词条「%s」在以下真实群聊片段中的用法。\n"+
			"核心标准：假设读者是一位**懂中文互联网、二次元与 AI 常识，但从未进过本群**的普通人——如果看到「%s」，他会不会**完全看不懂或按常规词义严重误解**？\n\n"+
			"请严格归类为以下之一：\n"+
			"- inside_joke：本群专属私有梗、群内典故、特定错别字梗（外人完全不懂）\n"+
			"- slang：圈内小众黑话、特殊缩写、特殊谐音或特定符号/表情暗语（外人容易误解）\n"+
			"- code_name：群内高频讨论的小众项目/模型/服务代号（非主流通用词）\n"+
			"- person_or_bot：群成员/Bot 的人名、昵称、叠字呼唤、@提及（必须拒收）\n"+
			"- common_word：普通中文词、通用网络词、常见编程/AI 词，或仅在单段玩笑里临时玩过一次的谐音（必须拒收）\n"+
			"- bot_command：外部小游戏/功能机器人的固定指令（如修仙、飞花令指令，必须拒收）\n"+
			"- insufficient：证据太少，暂时看不出稳定含义\n\n"+
			"输出严格 JSON：\n"+
			"{\"category\":\"...\",\"confidence\":1到5的整数,\"meaning\":\"若通过则写简明释义(<=60字)，否则留空\",\"vibe\":\"使用语境与情绪(<=30字)\",\"reason\":\"一句话理由\"}\n\n%s",
		fresh.Term, fresh.Term, ev.text,
	)

	raw, jerr := e.chatWithMemeTask(ctx, sysPrompt, userPrompt)
	if jerr != nil {
		return
	}
	res, perr := ParseLLMJSON[judgeJargonResult](raw)
	if perr != nil {
		return
	}

	cat := strings.ToLower(strings.TrimSpace(res.Category))
	now := time.Now().UTC()
	if cat == "insufficient" {
		// Wait for the next sighting threshold instead of permanently rejecting.
		_ = e.store.UpdateJargonInference(fresh.ID, JargonCandidate, fresh.Meaning, fresh.Vibe, fresh.SeenCount, now)
		return
	}

	accepted := (cat == "inside_joke" || cat == "slang" || cat == "code_name") &&
		res.Confidence >= 4 &&
		strings.TrimSpace(res.Meaning) != ""

	nextStatus := JargonRejected
	if accepted {
		if fresh.SeenCount >= e.maxThreshold() {
			nextStatus = JargonSettled
		} else {
			nextStatus = JargonActive
		}
	}

	meaning := truncateRunes(strings.TrimSpace(res.Meaning), 70)
	vibe := truncateRunes(strings.TrimSpace(res.Vibe), 40)
	if err := e.store.UpdateJargonInference(fresh.ID, nextStatus, meaning, vibe, fresh.SeenCount, now); err != nil {
		e.logger.Warn("update jargon inference failed", "term", fresh.Term, "err", err)
		return
	}
	_ = e.store.AppendInferenceLog(InferenceLog{
		JargonID:     fresh.ID,
		Term:         fresh.Term,
		WithCtxJSON:  raw,
		OnlyJSON:     "",
		CompareJSON:  strings.TrimSpace(res.Reason),
		ResultStatus: nextStatus,
		CreatedAt:    now,
	})
	if e.hist != nil && (e.cfg == nil || e.cfg.Audit.IsEnabled()) {
		_ = e.hist.AppendAuditEvent(memory.AuditEvent{
			Category: "meme",
			Action:   "jargon_infer",
			Target:   fresh.Term,
			Status:   "ok",
			Summary:  fmt.Sprintf("jargon #%d %q -> %s (cat=%s conf=%d seen=%d): %s", fresh.ID, fresh.Term, nextStatus, cat, res.Confidence, fresh.SeenCount, meaning),
			DetailJSON: memory.EncodeAuditJSON(map[string]any{
				"jargon_id":     fresh.ID,
				"term":          fresh.Term,
				"category":      cat,
				"confidence":    res.Confidence,
				"result_status": nextStatus,
				"seen_count":    fresh.SeenCount,
				"meaning":       meaning,
				"vibe":          vibe,
				"reason":        res.Reason,
			}, 2048, "{}"),
			Timestamp: now,
		})
	}
}

// MatchJargons finds confirmed/pinned jargons present in currentTexts (and optionally recentTexts)
// using boundary-safe matching, time-decay filtering for dormant unpinned terms, and strict budgets.
func (e *Engine) MatchJargons(currentTexts, recentTexts []string, maxCount, maxChars int) []MatchedJargon {
	if maxCount <= 0 {
		maxCount = 4
	}
	if maxChars <= 0 {
		maxChars = 360
	}
	jargons, err := e.store.Snapshot()
	if err != nil || len(jargons) == 0 {
		return nil
	}

	now := time.Now().UTC()
	const dormantCutoff = 45 * 24 * time.Hour

	var scored []MatchedJargon
	for _, j := range jargons {
		if j.Status != JargonActive && j.Status != JargonSettled && j.Status != JargonPinned {
			continue
		}
		if strings.TrimSpace(j.Meaning) == "" {
			continue
		}
		// Dormant non-pinned jargons unused for >45 days stop injecting until mentioned again.
		if j.Status != JargonPinned && !j.LastSeenAt.IsZero() && now.Sub(j.LastSeenAt) > dormantCutoff {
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
		if !j.LastSeenAt.IsZero() {
			age := now.Sub(j.LastSeenAt)
			switch {
			case age < 7*24*time.Hour:
				recencyBoost = 2.0
			case age < 30*24*time.Hour:
				recencyBoost = 0.5
			default:
				recencyBoost = -1.0
			}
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
