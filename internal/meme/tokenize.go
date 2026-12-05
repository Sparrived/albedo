package meme

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/Sparrived/albedo/internal/memory"
)

var (
	reCodeFence  = regexp.MustCompile("(?s)```.*?```")
	reURL        = regexp.MustCompile(`https?://\S+`)
	reMediaTag   = regexp.MustCompile(`\[(?:表情包|图片|文件|语音|视频)(?::[^\]]*)?\]`)
	reWhitespace = regexp.MustCompile(`\s+`)
)

var zhStopwords = map[string]bool{
	"什么": true, "怎么": true, "为什么": true, "这个": true, "那个": true, "这些": true, "那些": true,
	"我们": true, "你们": true, "他们": true, "自己": true, "可以": true, "不是": true, "没有": true,
	"就是": true, "还是": true, "或者": true, "因为": true, "所以": true, "但是": true, "如果": true,
	"已经": true, "现在": true, "时候": true, "大家": true, "一下": true, "真的": true, "感觉": true,
	"觉得": true, "知道": true, "应该": true, "可能": true, "这么": true, "那么": true, "东西": true,
	"说话": true, "群友": true, "别人": true, "有人": true, "然后": true,
}

// NormalizeTerm trims whitespace, lowercases, and collapses internal whitespace for jargon keys.
func NormalizeTerm(s string) string {
	return strings.ToLower(strings.TrimSpace(reWhitespace.ReplaceAllString(s, " ")))
}

// NormalizeStyle strips punctuation, symbols, and whitespace and lowercases text for dedup/echo checks.
func NormalizeStyle(s string) string {
	var b strings.Builder
	for _, r := range strings.ToLower(strings.TrimSpace(s)) {
		if unicode.IsSpace(r) || unicode.IsPunct(r) || unicode.IsSymbol(r) {
			continue
		}
		b.WriteRune(r)
	}
	return b.String()
}

func isASCIIAlnum(r rune) bool {
	return (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '_'
}

func isCJK(r rune) bool {
	return unicode.Is(unicode.Han, r)
}

func isBoundarySep(r rune) bool {
	return unicode.IsSpace(r) || unicode.IsPunct(r) || unicode.IsSymbol(r)
}

func hasOnlyASCII(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r > unicode.MaxASCII {
			return false
		}
	}
	return true
}

func hasOnlyCJK(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if !isCJK(r) {
			return false
		}
	}
	return true
}

// MatchesTerm performs boundary-safe matching of a jargon or trigger term in text.
//   - ASCII-only terms (e.g. "gg", "6") require non-alphanumeric boundaries on both ends.
//   - 1-rune CJK terms or exact_punct terms require start/space/punct boundaries on both ends.
//   - CJK >= 2 or mixed terms allow substring matching while preserving ASCII edge boundaries.
func MatchesTerm(text, term, matchMode string) bool {
	normText := strings.ToLower(strings.TrimSpace(text))
	normTerm := NormalizeTerm(term)
	if normText == "" || normTerm == "" {
		return false
	}

	termRunes := []rune(normTerm)
	firstRune := termRunes[0]
	lastRune := termRunes[len(termRunes)-1]
	singleCJK := hasOnlyCJK(normTerm) && len(termRunes) == 1
	exactPunct := matchMode == MatchExactPunct || singleCJK
	pureASCII := hasOnlyASCII(normTerm)

	start := 0
	for {
		idx := strings.Index(normText[start:], normTerm)
		if idx < 0 {
			return false
		}
		pos := start + idx
		end := pos + len(normTerm)

		prevRune, prevW := utf8.DecodeLastRuneInString(normText[:pos])
		nextRune, nextW := utf8.DecodeRuneInString(normText[end:])
		hasPrev := prevW > 0
		hasNext := nextW > 0

		ok := true
		if exactPunct {
			if (hasPrev && !isBoundarySep(prevRune)) || (hasNext && !isBoundarySep(nextRune)) {
				ok = false
			}
		} else if pureASCII {
			if (hasPrev && isASCIIAlnum(prevRune)) || (hasNext && isASCIIAlnum(nextRune)) {
				ok = false
			}
		} else {
			if isASCIIAlnum(firstRune) && hasPrev && isASCIIAlnum(prevRune) {
				ok = false
			}
			if isASCIIAlnum(lastRune) && hasNext && isASCIIAlnum(nextRune) {
				ok = false
			}
		}
		if ok {
			return true
		}
		// Advance by one rune past pos to inspect subsequent occurrences.
		_, w := utf8.DecodeRuneInString(normText[pos:])
		if w <= 0 {
			w = 1
		}
		start = pos + w
		if start >= len(normText) {
			return false
		}
	}
}

// ExtractTokens extracts lightweight pure-Go lexical tokens (ASCII words len>=2 + CJK 2/3-grams)
// without requiring external tokenizers like jieba.
func ExtractTokens(text string) map[string]struct{} {
	tokens := make(map[string]struct{})
	lower := strings.ToLower(text)

	var asciiBuf strings.Builder
	var cjkRunes []rune

	flushASCII := func() {
		if asciiBuf.Len() >= 2 {
			tokens[asciiBuf.String()] = struct{}{}
		}
		asciiBuf.Reset()
	}
	flushCJK := func() {
		n := len(cjkRunes)
		if n >= 2 {
			for i := 0; i <= n-2; i++ {
				bg := string(cjkRunes[i : i+2])
				if !zhStopwords[bg] {
					tokens[bg] = struct{}{}
				}
			}
			for i := 0; i <= n-3; i++ {
				tg := string(cjkRunes[i : i+3])
				if !zhStopwords[tg] {
					tokens[tg] = struct{}{}
				}
			}
		}
		cjkRunes = cjkRunes[:0]
	}

	for _, r := range lower {
		switch {
		case isASCIIAlnum(r):
			flushCJK()
			asciiBuf.WriteRune(r)
		case isCJK(r):
			flushASCII()
			cjkRunes = append(cjkRunes, r)
		default:
			flushASCII()
			flushCJK()
		}
	}
	flushASCII()
	flushCJK()
	return tokens
}

// BigramSet builds character 2-grams over the punctuation-stripped normalized text.
func BigramSet(text string) map[string]struct{} {
	norm := NormalizeStyle(text)
	runes := []rune(norm)
	out := make(map[string]struct{})
	if len(runes) == 0 {
		return out
	}
	if len(runes) == 1 {
		out[string(runes)] = struct{}{}
		return out
	}
	for i := 0; i < len(runes)-1; i++ {
		out[string(runes[i:i+2])] = struct{}{}
	}
	return out
}

// Jaccard computes |A ∩ B| / |A ∪ B|, returning 0 when both sets are empty.
func Jaccard(a, b map[string]struct{}) float64 {
	if len(a) == 0 && len(b) == 0 {
		return 0
	}
	inter := 0
	for k := range a {
		if _, ok := b[k]; ok {
			inter++
		}
	}
	union := len(a) + len(b) - inter
	if union == 0 {
		return 0
	}
	return float64(inter) / float64(union)
}

// CleanMessageForLearning strips URLs, fenced code blocks, and inline media placeholders.
func CleanMessageForLearning(raw string) string {
	s := reCodeFence.ReplaceAllString(raw, " ")
	s = reURL.ReplaceAllString(s, " ")
	s = reMediaTag.ReplaceAllString(s, " ")
	return strings.TrimSpace(reWhitespace.ReplaceAllString(s, " "))
}

// FormatEvidenceLine renders one history entry for inference context, preserving sticker captions
// so the inference LLM can read tone/reaction cues alongside text.
func FormatEvidenceLine(h memory.HistoryEntry, botName string) string {
	who := strings.TrimSpace(h.ActorName)
	if h.Role == "assistant" {
		if botName != "" {
			who = botName
		} else {
			who = "bot"
		}
	} else if who == "" {
		who = h.ActorID
	}
	body := CleanMessageForLearning(h.Content)
	if sticker := extractStickerNote(h.MediaJSON); sticker != "" {
		if body != "" {
			body += " " + sticker
		} else {
			body = sticker
		}
	}
	body = truncateRunes(body, 140)
	if body == "" {
		return ""
	}
	return fmt.Sprintf("%s: %s", who, body)
}

func extractStickerNote(mediaJSON string) string {
	trimmed := strings.TrimSpace(mediaJSON)
	if trimmed == "" || trimmed == "[]" || trimmed == "null" {
		return ""
	}
	var items []struct {
		Kind    string `json:"kind"`
		Caption string `json:"caption"`
	}
	if err := json.Unmarshal([]byte(trimmed), &items); err != nil {
		return ""
	}
	var parts []string
	for _, it := range items {
		if it.Kind == "sticker" && strings.TrimSpace(it.Caption) != "" {
			parts = append(parts, fmt.Sprintf("[表情包:%s]", truncateRunes(strings.TrimSpace(it.Caption), 36)))
		}
	}
	return strings.Join(parts, " ")
}

func truncateRunes(s string, maxRunes int) string {
	r := []rune(s)
	if len(r) <= maxRunes {
		return s
	}
	return string(r[:maxRunes]) + "..."
}

// ParseLLMJSON strips markdown fences, locates the outermost JSON value, and repairs smart quotes if needed.
func ParseLLMJSON[T any](raw string) (T, error) {
	var zero T
	s := strings.TrimSpace(raw)
	s = strings.TrimPrefix(s, "```json")
	s = strings.TrimPrefix(s, "```JSON")
	s = strings.TrimPrefix(s, "```")
	s = strings.TrimSuffix(s, "```")
	s = strings.TrimSpace(s)

	if err := json.Unmarshal([]byte(s), &zero); err == nil {
		return zero, nil
	}

	if sub := extractJSONSegment(s); sub != "" {
		if err := json.Unmarshal([]byte(sub), &zero); err == nil {
			return zero, nil
		}
		repaired := strings.NewReplacer("“", `"`, "”", `"`, "，", ",", "：", ":").Replace(sub)
		if err := json.Unmarshal([]byte(repaired), &zero); err == nil {
			return zero, nil
		}
	}
	var fallback T
	err := json.Unmarshal([]byte(s), &fallback)
	return fallback, err
}

func extractJSONSegment(s string) string {
	objStart := strings.IndexByte(s, '{')
	arrStart := strings.IndexByte(s, '[')
	start := -1
	var openCh, closeCh byte
	if objStart >= 0 && (arrStart < 0 || objStart < arrStart) {
		start = objStart
		openCh, closeCh = '{', '}'
	} else if arrStart >= 0 {
		start = arrStart
		openCh, closeCh = '[', ']'
	}
	if start < 0 {
		return ""
	}
	depth := 0
	inStr := false
	escaped := false
	for i := start; i < len(s); i++ {
		c := s[i]
		if escaped {
			escaped = false
			continue
		}
		if c == '\\' && inStr {
			escaped = true
			continue
		}
		if c == '"' {
			inStr = !inStr
			continue
		}
		if inStr {
			continue
		}
		if c == openCh {
			depth++
		} else if c == closeCh {
			depth--
			if depth == 0 {
				return s[start : i+1]
			}
		}
	}
	return ""
}
