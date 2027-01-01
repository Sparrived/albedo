package core

import (
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

// Standard 1900-2100 Chinese lunisolar calendar lookup table.
// Bit 0..3: leap month number (0 = none, 1..12).
// Bit 4..15: month 12..1 length (1 = 30 days, 0 = 29 days).
// Bit 16: leap month length (1 = 30 days, 0 = 29 days).
var lunarInfo = [...]uint32{
	0x04bd8, 0x04ae0, 0x0a570, 0x054d5, 0x0d260, 0x0d950, 0x16554, 0x056a0, 0x09ad0, 0x055d2, // 1900-1909
	0x04ae0, 0x0a5b6, 0x0a4d0, 0x0d250, 0x1d255, 0x0b540, 0x0d6a0, 0x0ada2, 0x095b0, 0x14977, // 1910-1919
	0x04970, 0x0a4b0, 0x0b4b5, 0x06a50, 0x06d40, 0x1ab54, 0x02b60, 0x09570, 0x052f2, 0x04970, // 1920-1929
	0x06566, 0x0d4a0, 0x0ea50, 0x06e95, 0x05ad0, 0x02b60, 0x186e3, 0x092e0, 0x1c8d7, 0x0c950, // 1930-1939
	0x0d4a0, 0x1d8a6, 0x0b550, 0x056a0, 0x1a5b4, 0x025d0, 0x092d0, 0x0d2b2, 0x0a950, 0x0b557, // 1940-1949
	0x06ca0, 0x0b550, 0x15355, 0x04da0, 0x0a5b0, 0x14573, 0x052b0, 0x0a9a8, 0x0e950, 0x06aa0, // 1950-1959
	0x0aea6, 0x0ab50, 0x04b60, 0x0aae4, 0x0a570, 0x05260, 0x0f263, 0x0d950, 0x05b57, 0x056a0, // 1960-1969
	0x096d0, 0x04dd5, 0x04ad0, 0x0a4d0, 0x0d4d4, 0x0d250, 0x0d558, 0x0b540, 0x0b6a0, 0x195a6, // 1970-1979
	0x095b0, 0x049b0, 0x0a974, 0x0a4b0, 0x0b27a, 0x06a50, 0x06d40, 0x0af46, 0x0ab60, 0x09570, // 1980-1989
	0x04af5, 0x04970, 0x064b0, 0x074a3, 0x0ea50, 0x06b58, 0x05ac0, 0x0ab60, 0x096d5, 0x092e0, // 1990-1999
	0x0c960, 0x0d954, 0x0d4a0, 0x0da50, 0x07552, 0x056a0, 0x0abb7, 0x025d0, 0x092d0, 0x0cab5, // 2000-2009
	0x0a950, 0x0b4a0, 0x0baa4, 0x0ad50, 0x055d9, 0x04ba0, 0x0a5b0, 0x15176, 0x052b0, 0x0a930, // 2010-2019
	0x07954, 0x06aa0, 0x0ad50, 0x05b52, 0x04b60, 0x0a6e6, 0x0a4e0, 0x0d260, 0x0ea65, 0x0d530, // 2020-2029
	0x05aa0, 0x076a3, 0x096d0, 0x04afb, 0x04ad0, 0x0a4d0, 0x1d0b6, 0x0d250, 0x0d520, 0x0dd45, // 2030-2039
	0x0b5a0, 0x056d0, 0x055b2, 0x049b0, 0x0a577, 0x0a4b0, 0x0aa50, 0x1b255, 0x06d20, 0x0ada0, // 2040-2049
	0x14b63, 0x09370, 0x049f8, 0x04970, 0x064b0, 0x168a6, 0x0ea50, 0x06b20, 0x1a6c4, 0x0aae0, // 2050-2059
	0x0a2e0, 0x0d2e3, 0x0c960, 0x0d557, 0x0d4a0, 0x0da50, 0x05d55, 0x056a0, 0x0a6d0, 0x055d4, // 2060-2069
	0x052d0, 0x0a9b8, 0x0a950, 0x0b4a0, 0x0b6a6, 0x0ad50, 0x055a0, 0x0aba4, 0x0a5b0, 0x052b0, // 2070-2079
	0x0b273, 0x06930, 0x07337, 0x06aa0, 0x0ad50, 0x14b55, 0x04b60, 0x0a570, 0x054e4, 0x0d160, // 2080-2089
	0x0e968, 0x0d520, 0x0daa0, 0x16aa6, 0x056d0, 0x04ae0, 0x0a9d4, 0x0a2d0, 0x0d150, 0x0f252, // 2090-2099
	0x0d520, // 2100
}

var (
	heavenlyStems  = [...]string{"甲", "乙", "丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"}
	earthlyBranches = [...]string{"子", "丑", "寅", "卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"}
	lunarMonths    = [...]string{"", "正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月"}
	lunarDayTen    = [...]string{"初", "十", "廿", "三"}
	lunarDayUnit   = [...]string{"十", "一", "二", "三", "四", "五", "六", "七", "八", "九"}
	zhWeekdays     = [...]string{"周日", "周一", "周二", "周三", "周四", "周五", "周六"}
)

// LunarDate represents one date in the traditional Chinese lunisolar calendar.
type LunarDate struct {
	Year   int
	Month  int
	Day    int
	IsLeap bool
}

// GanZhi returns the sexagenary cycle name for the lunar year (e.g. "丙午").
func (l LunarDate) GanZhi() string {
	idx := (l.Year - 4) % 60
	if idx < 0 {
		idx += 60
	}
	return heavenlyStems[idx%10] + earthlyBranches[idx%12]
}

// MonthDayString returns the concise Chinese month-day string (e.g. "冬月廿三", "闰六月初一").
func (l LunarDate) MonthDayString() string {
	if l.Month < 1 || l.Month > 12 || l.Day < 1 || l.Day > 30 {
		return ""
	}
	prefix := ""
	if l.IsLeap {
		prefix = "闰"
	}
	return prefix + lunarMonths[l.Month] + formatLunarDay(l.Day)
}

// FullString returns "丙午年冬月廿三".
func (l LunarDate) FullString() string {
	return l.GanZhi() + "年" + l.MonthDayString()
}

func formatLunarDay(d int) string {
	switch d {
	case 10:
		return "初十"
	case 20:
		return "二十"
	case 30:
		return "三十"
	default:
		return lunarDayTen[d/10] + lunarDayUnit[d%10]
	}
}

func lunarYearDays(year int) int {
	info := lunarInfo[year-1900]
	total := 348
	for mask := uint32(0x8000); mask > 0x8; mask >>= 1 {
		if info&mask != 0 {
			total++
		}
	}
	if leap := int(info & 0xf); leap > 0 {
		if info&0x10000 != 0 {
			total += 30
		} else {
			total += 29
		}
	}
	return total
}

// SolarToLunar converts a Gregorian civil date (1900-01-31 .. 2100-12-31) to its Chinese LunarDate.
func SolarToLunar(year, month, day int) (LunarDate, bool) {
	base := time.Date(1900, 1, 31, 0, 0, 0, 0, time.UTC)
	target := time.Date(year, time.Month(month), day, 0, 0, 0, 0, time.UTC)
	offset := int(target.Sub(base).Hours() / 24)
	if offset < 0 || year > 2100 {
		return LunarDate{}, false
	}

	ly := 1900
	for ly < 2100 {
		yd := lunarYearDays(ly)
		if offset < yd {
			break
		}
		offset -= yd
		ly++
	}
	if ly < 1900 || ly > 2100 {
		return LunarDate{}, false
	}

	info := lunarInfo[ly-1900]
	leap := int(info & 0xf)
	isLeap := false
	lm := 1
	for lm <= 12 {
		var days int
		if isLeap {
			if info&0x10000 != 0 {
				days = 30
			} else {
				days = 29
			}
		} else {
			if info&(0x10000>>uint(lm)) != 0 {
				days = 30
			} else {
				days = 29
			}
		}
		if offset < days {
			break
		}
		offset -= days
		if leap > 0 && lm == leap && !isLeap {
			isLeap = true
		} else {
			if isLeap {
				isLeap = false
			}
			lm++
		}
	}
	if lm > 12 {
		return LunarDate{}, false
	}
	return LunarDate{
		Year:   ly,
		Month:  lm,
		Day:    offset + 1,
		IsLeap: isLeap,
	}, true
}

func daysInGregorianYear(year int) int {
	if (year%4 == 0 && year%100 != 0) || year%400 == 0 {
		return 366
	}
	return 365
}

// FormatTemporalHorizon renders an objective, holiday-script-free calendar horizon
// (local civil date, weekday, lunar date, day-of-year, and the next 7 calendar days)
// so the being naturally perceives the passage of time without hardcoded event triggers.
func FormatTemporalHorizon(now time.Time) string {
	wd := zhWeekdays[now.Weekday()]
	doy := now.YearDay()
	totalDays := daysInGregorianYear(now.Year())

	var detail []string
	if l, ok := SolarToLunar(now.Year(), int(now.Month()), now.Day()); ok {
		detail = append(detail, "农历"+l.FullString())
	}
	detail = append(detail, fmt.Sprintf("今年第 %d/%d 天", doy, totalDays))

	var upcoming []string
	for i := 1; i <= 7; i++ {
		d := now.AddDate(0, 0, i)
		entry := fmt.Sprintf("%s %s", d.Format("01-02"), zhWeekdays[d.Weekday()])
		if l, ok := SolarToLunar(d.Year(), int(d.Month()), d.Day()); ok {
			entry += "(" + l.MonthDayString() + ")"
		}
		upcoming = append(upcoming, entry)
	}

	var sb strings.Builder
	sb.WriteString("[时间地平线]\n")
	fmt.Fprintf(&sb, "此刻：%s %s %s（%s）\n", now.Format("2006-01-02"), wd, now.Format("15:04"), strings.Join(detail, " · "))
	sb.WriteString("未来 7 天：" + strings.Join(upcoming, "、"))
	return sb.String()
}

// isSlashCommandNoise reports whether a history entry is a user slash command invocation
// (e.g. /抽卡, /图鉴) that should be skipped from ambient social summaries.
func (b *Being) isSlashCommandNoise(h memory.HistoryEntry) bool {
	if h.Kind == "briefing" || h.Kind == "slash" || strings.HasPrefix(h.ID, "slash-") {
		return true
	}
	if h.Role == "user" {
		if _, ok := b.matchSlashRoute(h.Content); ok {
			return true
		}
	}
	return false
}

// BuildSocialWarmthSnapshot builds a compact, zero-LLM cross-channel ambient view of recent
// conversations so internal quiet-moment turns are not socially blind.
func (b *Being) BuildSocialWarmthSnapshot(now time.Time) string {
	if b.Store == nil {
		return ""
	}
	loc := now.Location()
	if loc == nil {
		loc = time.Local
	}
	since := now.UTC().Add(-18 * time.Hour)
	masterCh := b.Config.MasterChannel()

	active, err := b.Store.ActiveChatChannelsSince(since)
	if err != nil {
		return ""
	}

	seen := make(map[string]bool, len(active)+1)
	var ordered []string
	if masterCh != "" {
		seen[masterCh] = true
		ordered = append(ordered, masterCh)
	}
	for _, ch := range active {
		if ch == "" || ch == "internal" || seen[ch] {
			continue
		}
		seen[ch] = true
		ordered = append(ordered, ch)
	}
	if len(ordered) == 0 {
		return ""
	}

	type chSample struct {
		channel  string
		isMaster bool
		latestTS time.Time
		entries  []memory.HistoryEntry
	}
	var samples []chSample
	for _, ch := range ordered {
		chSince := since
		fetchLimit := 30
		if ch == masterCh {
			chSince = now.UTC().Add(-24 * time.Hour)
			fetchLimit = 20
		}
		raw, rerr := b.Store.RecentChannelChatSince(ch, chSince, fetchLimit)
		if rerr != nil || len(raw) == 0 {
			continue
		}
		var cleaned []memory.HistoryEntry
		for _, h := range raw {
			if b.isSlashCommandNoise(h) {
				continue
			}
			txt := formatWarmthBody(h)
			if txt == "" {
				continue
			}
			cleaned = append(cleaned, h)
		}
		if len(cleaned) == 0 {
			continue
		}
		samples = append(samples, chSample{
			channel:  ch,
			isMaster: ch == masterCh,
			latestTS: cleaned[len(cleaned)-1].Timestamp,
			entries:  cleaned,
		})
	}
	if len(samples) == 0 {
		return ""
	}

	sort.SliceStable(samples, func(i, j int) bool {
		if samples[i].isMaster != samples[j].isMaster {
			return samples[i].isMaster
		}
		return samples[i].latestTS.After(samples[j].latestTS)
	})
	if len(samples) > 4 {
		samples = samples[:4]
	}

	const maxTotalRunes = 2800
	var sb strings.Builder
	sb.WriteString("[各处近期余温]\n")
	usedRunes := len([]rune(sb.String()))
	wroteAny := false

	for idx, s := range samples {
		keep := 6
		if s.isMaster {
			keep = 8
		} else if idx == 0 || (idx == 1 && samples[0].isMaster) {
			keep = 12
		}
		tail := s.entries
		if len(tail) > keep {
			tail = tail[len(tail)-keep:]
		}
		header := fmt.Sprintf("--- %s ---\n", s.channel)
		if s.isMaster {
			header = fmt.Sprintf("--- 临雀私聊 (%s) ---\n", s.channel)
		}
		var block strings.Builder
		block.WriteString(header)
		for _, h := range tail {
			ts := h.Timestamp.In(loc).Format("15:04")
			who := h.ActorName
			if h.Role == "assistant" {
				who = b.Config.Name + "(你)"
			} else if who == "" {
				who = h.ActorID
			}
			body := truncate(formatWarmthBody(h), 100)
			if body == "" {
				continue
			}
			fmt.Fprintf(&block, "[%s] %s: %s\n", ts, who, body)
		}
		blockStr := block.String()
		blockRunes := len([]rune(blockStr))
		if wroteAny && usedRunes+blockRunes > maxTotalRunes {
			break
		}
		sb.WriteString(blockStr)
		usedRunes += blockRunes
		wroteAny = true
	}
	if !wroteAny {
		return ""
	}
	return strings.TrimSpace(sb.String())
}

func formatWarmthBody(h memory.HistoryEntry) string {
	body := strings.ReplaceAll(strings.TrimSpace(h.Content), "\n", " ")
	if mediaNote := formatHistoryMedia(h.MediaJSON); mediaNote != "" {
		if body != "" {
			body += " " + mediaNote
		} else {
			body = mediaNote
		}
	}
	return strings.TrimSpace(body)
}

// BuildConsolidationDigest collects a per-channel sampled 24h chat digest so busy late-night
// group chatter never crowds out Master private messages or earlier daytime conversations.
func (b *Being) BuildConsolidationDigest(nowUTC time.Time, loc *time.Location) (string, int) {
	if b.Store == nil {
		return "", 0
	}
	if loc == nil {
		loc = time.Local
	}
	since := nowUTC.Add(-24 * time.Hour)
	masterCh := b.Config.MasterChannel()
	masterID := strings.TrimSpace(b.Config.NapCat.MasterID)

	active, err := b.Store.ActiveChatChannelsSince(since)
	if err != nil {
		return "", 0
	}
	seen := make(map[string]bool, len(active)+1)
	var channels []string
	if masterCh != "" {
		seen[masterCh] = true
		channels = append(channels, masterCh)
	}
	for _, ch := range active {
		if ch == "" || ch == "internal" || seen[ch] {
			continue
		}
		seen[ch] = true
		channels = append(channels, ch)
	}
	if len(channels) == 0 {
		return "", 0
	}

	type chDigest struct {
		channel  string
		isMaster bool
		total    int
		picked   []memory.HistoryEntry
	}
	var sections []chDigest
	totalRaw := 0

	for _, ch := range channels {
		raw, rerr := b.Store.RecentChannelChatSince(ch, since, 240)
		if rerr != nil || len(raw) == 0 {
			continue
		}
		var cleaned []memory.HistoryEntry
		for _, h := range raw {
			if b.isSlashCommandNoise(h) {
				continue
			}
			if formatWarmthBody(h) == "" {
				continue
			}
			cleaned = append(cleaned, h)
		}
		if len(cleaned) == 0 {
			continue
		}
		totalRaw += len(cleaned)
		budget := 45
		if ch == masterCh {
			budget = 55
		}
		picked := sampleChannelMessages(cleaned, budget, masterID)
		sections = append(sections, chDigest{
			channel:  ch,
			isMaster: ch == masterCh,
			total:    len(cleaned),
			picked:   picked,
		})
	}
	if len(sections) == 0 || totalRaw < 4 {
		return "", totalRaw
	}

	// Keep Master private chat first, then channels with more real conversation.
	sort.SliceStable(sections, func(i, j int) bool {
		if sections[i].isMaster != sections[j].isMaster {
			return sections[i].isMaster
		}
		return sections[i].total > sections[j].total
	})
	if len(sections) > 6 {
		sections = sections[:6]
	}

	const maxDigestRunes = 11000
	var sb strings.Builder
	usedRunes := 0
	emitted := 0
	for _, sec := range sections {
		title := fmt.Sprintf("### %s（过去 24h 共 %d 条，摘选 %d 条）\n", sec.channel, sec.total, len(sec.picked))
		if sec.isMaster {
			title = fmt.Sprintf("### 临雀私聊 %s（过去 24h 共 %d 条，摘选 %d 条）\n", sec.channel, sec.total, len(sec.picked))
		}
		var block strings.Builder
		block.WriteString(title)
		for _, h := range sec.picked {
			ts := h.Timestamp.In(loc).Format("15:04")
			who := h.ActorName
			if h.Role == "assistant" {
				who = b.Config.Name + "(你)"
			} else if who == "" {
				who = h.ActorID
			}
			body := truncate(formatWarmthBody(h), 150)
			if body == "" {
				continue
			}
			fmt.Fprintf(&block, "[%s] %s: %s\n", ts, who, body)
		}
		block.WriteString("\n")
		blockStr := block.String()
		r := len([]rune(blockStr))
		if emitted > 0 && usedRunes+r > maxDigestRunes {
			break
		}
		sb.WriteString(blockStr)
		usedRunes += r
		emitted += len(sec.picked)
	}
	return strings.TrimSpace(sb.String()), totalRaw
}

// sampleChannelMessages selects up to budget messages evenly across the full chronological span,
// prioritizing turns involving the being or Master (plus their immediately preceding context).
func sampleChannelMessages(items []memory.HistoryEntry, budget int, masterID string) []memory.HistoryEntry {
	n := len(items)
	if n <= budget {
		return items
	}
	if budget <= 0 {
		return nil
	}

	priority := make([]bool, n)
	for i, h := range items {
		isSelf := h.Role == "assistant"
		isMaster := masterID != "" && h.ActorID == masterID
		if isSelf || isMaster {
			priority[i] = true
			if i > 0 {
				priority[i-1] = true
			}
		}
	}

	var priIdx []int
	for i, ok := range priority {
		if ok {
			priIdx = append(priIdx, i)
		}
	}

	chosen := make(map[int]bool, budget)
	if len(priIdx) >= budget {
		for _, idx := range strideSelect(priIdx, budget) {
			chosen[idx] = true
		}
	} else {
		for _, idx := range priIdx {
			chosen[idx] = true
		}
		var rest []int
		for i := 0; i < n; i++ {
			if !chosen[i] {
				rest = append(rest, i)
			}
		}
		for _, idx := range strideSelect(rest, budget-len(chosen)) {
			chosen[idx] = true
		}
	}

	out := make([]memory.HistoryEntry, 0, len(chosen))
	for i := 0; i < n; i++ {
		if chosen[i] {
			out = append(out, items[i])
		}
	}
	return out
}

func strideSelect(indices []int, k int) []int {
	if k <= 0 || len(indices) == 0 {
		return nil
	}
	if len(indices) <= k {
		return indices
	}
	if k == 1 {
		return []int{indices[len(indices)-1]}
	}
	out := make([]int, 0, k)
	step := float64(len(indices)-1) / float64(k-1)
	last := -1
	for i := 0; i < k; i++ {
		pos := int(float64(i)*step + 0.5)
		if pos >= len(indices) {
			pos = len(indices) - 1
		}
		if pos == last {
			continue
		}
		last = pos
		out = append(out, indices[pos])
	}
	return out
}

// shouldTriggerWander evaluates the organic quiet-moment rhythm:
// instead of starving whenever chats are active (old `now - lastAnyReply >= 3h`),
// it ensures the being gets periodic private breathing room whenever:
//  1. local time is within waking hours and no one-shot wake is imminent,
//  2. no group currently has an active banter window,
//  3. at least WanderQuietMinutes (default 15m) have elapsed since her last real chat reply, AND
//  4. at least wanderCooldown has elapsed since her previous quiet moment (or initial activity).
func (b *Being) shouldTriggerWander(nowUTC time.Time, pending []memory.Wake, wanderCooldown time.Duration) (ok bool, quietMinutes int, sinceWanderMinutes int) {
	if wanderCooldown <= 0 || b.Store == nil {
		return false, 0, 0
	}
	if !b.isAwakeLocalHour(nowUTC) {
		return false, 0, 0
	}
	if hasImminentOneShotWake(pending, nowUTC, 30*time.Minute) {
		return false, 0, 0
	}
	if b.Guard != nil && b.Guard.HasAnyActiveWindow(nowUTC) {
		return false, 0, 0
	}

	quietGap := time.Duration(b.Config.Loop.WanderQuietMinutes) * time.Minute
	if quietGap <= 0 {
		quietGap = 15 * time.Minute
	}
	lastChat, _ := b.Store.LastChatReplyTime()
	if !lastChat.IsZero() && nowUTC.Sub(lastChat) < quietGap {
		return false, 0, 0
	}
	if !lastChat.IsZero() {
		quietMinutes = int(nowUTC.Sub(lastChat).Minutes())
	}

	var lastWander time.Time
	if raw, err := b.Store.GetMeta("last_wander_at"); err == nil && strings.TrimSpace(raw) != "" {
		if parsed, perr := time.Parse(time.RFC3339Nano, strings.TrimSpace(raw)); perr == nil {
			lastWander = parsed.UTC()
		} else if parsed, perr := time.Parse(time.RFC3339, strings.TrimSpace(raw)); perr == nil {
			lastWander = parsed.UTC()
		}
	}
	if evTS, err := b.Store.LastWanderTime(); err == nil && evTS.After(lastWander) {
		lastWander = evTS.UTC()
	}

	if lastWander.IsZero() {
		// First quiet moment on a fresh store: wait until there has been real activity
		// and wanderCooldown has elapsed since then, preserving cold-start calm.
		lastAct, lerr := b.Store.LastActivityTime()
		if lerr != nil || lastAct.IsZero() {
			return false, 0, 0
		}
		if nowUTC.Sub(lastAct) < wanderCooldown {
			return false, 0, 0
		}
		return true, quietMinutes, int(nowUTC.Sub(lastAct).Minutes())
	}

	if nowUTC.Sub(lastWander) < wanderCooldown {
		return false, 0, 0
	}
	return true, quietMinutes, int(nowUTC.Sub(lastWander).Minutes())
}
