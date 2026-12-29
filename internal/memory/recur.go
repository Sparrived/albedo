package memory

import (
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"
)

// ValidateRecurRule checks whether a wake recurrence rule is syntactically valid.
// Supported formats (evaluated in the being's configured local timezone):
//   - "daily@HH:MM,HH:MM,..."  e.g. "daily@08:00,10:00,12:00,14:00,16:00,18:00"
//   - "every:<duration>"       e.g. "every:2h", "every:30m", "every:1d"
//   - 5-field cron             e.g. "0 8-18/2 * * *" (min hour dom month dow)
func ValidateRecurRule(rule string) error {
	_, err := parseRecurRule(rule)
	return err
}

// NextOccurrence returns the first timestamp strictly after `after` matching `rule`
// in the given timezone location (defaults to time.UTC if nil).
func NextOccurrence(rule string, after time.Time, loc *time.Location) (time.Time, error) {
	if loc == nil {
		loc = time.UTC
	}
	spec, err := parseRecurRule(rule)
	if err != nil {
		return time.Time{}, err
	}
	return spec.next(after.In(loc)), nil
}

// MinRecurGap estimates the shortest interval between consecutive occurrences of `rule`
// over a 7-day sample window starting from `start`, used to guard against accidental spam schedules.
func MinRecurGap(rule string, start time.Time, loc *time.Location) (time.Duration, error) {
	if loc == nil {
		loc = time.UTC
	}
	spec, err := parseRecurRule(rule)
	if err != nil {
		return 0, err
	}
	if spec.kind == recurEvery {
		return spec.every, nil
	}
	prev := spec.next(start.In(loc))
	if prev.IsZero() {
		return 0, fmt.Errorf("no upcoming occurrence for rule %q", rule)
	}
	limit := prev.Add(7 * 24 * time.Hour)
	minGap := 7 * 24 * time.Hour
	seen := 0
	for seen < 200 {
		cur := spec.next(prev)
		if cur.IsZero() || cur.After(limit) {
			break
		}
		if gap := cur.Sub(prev); gap < minGap {
			minGap = gap
		}
		prev = cur
		seen++
	}
	if seen == 0 {
		// Fires less than once a week; compute distance to the next occurrence directly.
		if next := spec.next(prev); !next.IsZero() {
			return next.Sub(prev), nil
		}
	}
	return minGap, nil
}

type recurKind int

const (
	recurDaily recurKind = iota + 1
	recurEvery
	recurCron
)

type dailySlot struct {
	hour   int
	minute int
}

type cronSpec struct {
	minutes    [60]bool
	hours      [24]bool
	dom        [32]bool
	months     [13]bool
	dow        [7]bool // 0 = Sunday .. 6 = Saturday
	domWild    bool
	dowWild    bool
}

type recurSpec struct {
	kind  recurKind
	slots []dailySlot
	every time.Duration
	cron  cronSpec
}

func parseRecurRule(raw string) (*recurSpec, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return nil, fmt.Errorf("recurrence rule is empty")
	}
	lower := strings.ToLower(s)
	if strings.HasPrefix(lower, "daily@") {
		body := strings.TrimSpace(s[len("daily@"):])
		if body == "" {
			return nil, fmt.Errorf("daily@ requires at least one HH:MM time")
		}
		parts := strings.Split(body, ",")
		seen := make(map[dailySlot]bool)
		var slots []dailySlot
		for _, p := range parts {
			p = strings.TrimSpace(p)
			if p == "" {
				continue
			}
			hm := strings.Split(p, ":")
			if len(hm) != 2 {
				return nil, fmt.Errorf("invalid daily@ time %q (expected HH:MM)", p)
			}
			h, err1 := strconv.Atoi(strings.TrimSpace(hm[0]))
			m, err2 := strconv.Atoi(strings.TrimSpace(hm[1]))
			if err1 != nil || err2 != nil || h < 0 || h > 23 || m < 0 || m > 59 {
				return nil, fmt.Errorf("invalid daily@ time %q (expected 00:00..23:59)", p)
			}
			slot := dailySlot{hour: h, minute: m}
			if !seen[slot] {
				seen[slot] = true
				slots = append(slots, slot)
			}
		}
		if len(slots) == 0 {
			return nil, fmt.Errorf("daily@ requires at least one valid HH:MM time")
		}
		sort.Slice(slots, func(i, j int) bool {
			if slots[i].hour != slots[j].hour {
				return slots[i].hour < slots[j].hour
			}
			return slots[i].minute < slots[j].minute
		})
		return &recurSpec{kind: recurDaily, slots: slots}, nil
	}

	if strings.HasPrefix(lower, "every:") {
		body := strings.TrimSpace(lower[len("every:"):])
		d, err := parseEveryDuration(body)
		if err != nil {
			return nil, err
		}
		if d < time.Minute {
			return nil, fmt.Errorf("every interval must be at least 1m")
		}
		return &recurSpec{kind: recurEvery, every: d}, nil
	}

	fields := strings.Fields(s)
	if len(fields) == 5 {
		cs, err := parseCron5(fields)
		if err != nil {
			return nil, err
		}
		return &recurSpec{kind: recurCron, cron: cs}, nil
	}

	return nil, fmt.Errorf("unsupported recurrence rule %q (use daily@HH:MM,..., every:2h, or 5-field cron like '0 8-18/2 * * *')", raw)
}

func parseEveryDuration(s string) (time.Duration, error) {
	if s == "" {
		return 0, fmt.Errorf("empty every: duration")
	}
	if strings.HasSuffix(s, "d") {
		n, err := strconv.Atoi(strings.TrimSuffix(s, "d"))
		if err != nil || n <= 0 {
			return 0, fmt.Errorf("invalid every duration %q", s)
		}
		return time.Duration(n) * 24 * time.Hour, nil
	}
	d, err := time.ParseDuration(s)
	if err != nil || d <= 0 {
		return 0, fmt.Errorf("invalid every duration %q (examples: every:30m, every:2h, every:1d)", s)
	}
	return d, nil
}

func parseCron5(fields []string) (cronSpec, error) {
	var cs cronSpec
	if err := fillCronField(fields[0], 0, 59, false, cs.minutes[:]); err != nil {
		return cs, fmt.Errorf("cron minute: %w", err)
	}
	if err := fillCronField(fields[1], 0, 23, false, cs.hours[:]); err != nil {
		return cs, fmt.Errorf("cron hour: %w", err)
	}
	cs.domWild = strings.TrimSpace(fields[2]) == "*"
	if err := fillCronField(fields[2], 1, 31, false, cs.dom[:]); err != nil {
		return cs, fmt.Errorf("cron day-of-month: %w", err)
	}
	if err := fillCronField(fields[3], 1, 12, false, cs.months[:]); err != nil {
		return cs, fmt.Errorf("cron month: %w", err)
	}
	cs.dowWild = strings.TrimSpace(fields[4]) == "*"
	if err := fillCronField(fields[4], 0, 7, true, cs.dow[:]); err != nil {
		return cs, fmt.Errorf("cron day-of-week: %w", err)
	}
	return cs, nil
}

func fillCronField(expr string, minVal, maxVal int, wrapSevenToZero bool, dst []bool) error {
	parts := strings.Split(strings.TrimSpace(expr), ",")
	anySet := false
	for _, part := range parts {
		part = strings.TrimSpace(part)
		if part == "" {
			return fmt.Errorf("empty token in %q", expr)
		}
		step := 1
		rangeExpr := part
		if idx := strings.IndexByte(part, '/'); idx >= 0 {
			rangeExpr = part[:idx]
			st, err := strconv.Atoi(part[idx+1:])
			if err != nil || st <= 0 {
				return fmt.Errorf("invalid step in %q", part)
			}
			step = st
		}
		var lo, hi int
		if rangeExpr == "*" || rangeExpr == "" {
			lo = minVal
			hi = maxVal
			if wrapSevenToZero && hi == 7 {
				hi = 6
			}
		} else if dash := strings.IndexByte(rangeExpr, '-'); dash >= 0 {
			a, err1 := strconv.Atoi(rangeExpr[:dash])
			b, err2 := strconv.Atoi(rangeExpr[dash+1:])
			if err1 != nil || err2 != nil || a < minVal || b > maxVal || a > b {
				return fmt.Errorf("invalid range %q (allowed %d..%d)", part, minVal, maxVal)
			}
			lo, hi = a, b
		} else {
			v, err := strconv.Atoi(rangeExpr)
			if err != nil || v < minVal || v > maxVal {
				return fmt.Errorf("invalid value %q (allowed %d..%d)", part, minVal, maxVal)
			}
			lo, hi = v, v
			if strings.Contains(part, "/") {
				hi = maxVal
				if wrapSevenToZero && hi == 7 {
					hi = 6
				}
			}
		}
		for v := lo; v <= hi; v += step {
			idx := v
			if wrapSevenToZero && idx == 7 {
				idx = 0
			}
			if idx >= 0 && idx < len(dst) {
				dst[idx] = true
				anySet = true
			}
		}
	}
	if !anySet {
		return fmt.Errorf("expression %q matches nothing", expr)
	}
	return nil
}

func (r *recurSpec) next(afterLocal time.Time) time.Time {
	loc := afterLocal.Location()
	switch r.kind {
	case recurEvery:
		return afterLocal.Add(r.every).UTC()

	case recurDaily:
		y, mo, d := afterLocal.Date()
		for dayOffset := 0; dayOffset <= 2; dayOffset++ {
			base := time.Date(y, mo, d+dayOffset, 0, 0, 0, 0, loc)
			for _, slot := range r.slots {
				cand := time.Date(base.Year(), base.Month(), base.Day(), slot.hour, slot.minute, 0, 0, loc)
				if cand.After(afterLocal) {
					return cand.UTC()
				}
			}
		}
		return time.Time{}

	case recurCron:
		// Start at the next whole minute strictly after afterLocal.
		t := afterLocal.Truncate(time.Minute).Add(time.Minute)
		limit := afterLocal.AddDate(5, 0, 0)
		for !t.After(limit) {
			if !r.cron.months[int(t.Month())] {
				t = time.Date(t.Year(), t.Month()+1, 1, 0, 0, 0, 0, loc)
				continue
			}
			if !r.cron.matchesDay(t) {
				t = time.Date(t.Year(), t.Month(), t.Day()+1, 0, 0, 0, 0, loc)
				continue
			}
			if !r.cron.hours[t.Hour()] {
				t = time.Date(t.Year(), t.Month(), t.Day(), t.Hour()+1, 0, 0, 0, loc)
				continue
			}
			if !r.cron.minutes[t.Minute()] {
				t = t.Add(time.Minute)
				continue
			}
			return t.UTC()
		}
		return time.Time{}
	}
	return time.Time{}
}

func (c cronSpec) matchesDay(t time.Time) bool {
	domOK := c.dom[t.Day()]
	dowOK := c.dow[int(t.Weekday())]
	if c.domWild && c.dowWild {
		return true
	}
	if c.domWild {
		return dowOK
	}
	if c.dowWild {
		return domOK
	}
	// Standard cron semantics: when both dom and dow are restricted, either match fires.
	return domOK || dowOK
}
