package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/sensor"
)

func fetchCmd(args []string) {
	if len(args) == 0 {
		fmt.Fprintln(os.Stderr, "Usage: albedo fetch qqnews [-channel tech] [-limit 12] [-dedupe keep_top|prefer_new|only_new] [-state path|none] [-format json|text] [-out file]")
		os.Exit(1)
	}
	sub := strings.ToLower(strings.TrimSpace(args[0]))
	switch sub {
	case "qqnews", "qq-news", "qq_news":
		fetchQQNewsCmd(args[1:])
	default:
		fmt.Fprintf(os.Stderr, "unknown fetch source: %s (supported: qqnews)\n", sub)
		os.Exit(1)
	}
}

func fetchQQNewsCmd(args []string) {
	fs := flag.NewFlagSet("fetch qqnews", flag.ExitOnError)
	ch := fs.String("channel", "tech", "Tencent News channel alias (tech/finance/game/world/auto/mil/sports/ent) or raw channel_id")
	limit := fs.Int("limit", 12, "number of items to return (1..20)")
	dedupe := fs.String("dedupe", "keep_top", "dedupe mode: keep_top | prefer_new | only_new")
	statePath := fs.String("state", "", "seen-IDs state file path (default ~/.cache/albedo_qqnews_<channel>.json; 'none' disables)")
	format := fs.String("format", "json", "output format: json | text")
	outPath := fs.String("out", "", "optional file path to write output instead of stdout")
	timeoutSec := fs.Int("timeout", 25, "overall timeout in seconds")
	_ = fs.Parse(args)

	if *timeoutSec <= 0 {
		*timeoutSec = 25
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(*timeoutSec)*time.Second)
	defer cancel()

	briefing, err := sensor.FetchQQNews(ctx, sensor.QQNewsOptions{
		Channel:    *ch,
		Limit:      *limit,
		DedupeMode: *dedupe,
		StatePath:  *statePath,
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "fetch qqnews failed: %v\n", err)
		os.Exit(1)
	}

	var output []byte
	switch strings.ToLower(strings.TrimSpace(*format)) {
	case "text":
		var sb strings.Builder
		fmt.Fprintf(&sb, "【%s】共 %d 条\n", briefing.Title, len(briefing.Items))
		for i, it := range briefing.Items {
			fmt.Fprintf(&sb, "%02d. %s", i+1, it.Title)
			if it.Source != "" {
				sb.WriteString(" — " + it.Source)
			}
			if it.Time != "" {
				sb.WriteString(" (" + it.Time + ")")
			}
			if it.URL != "" {
				sb.WriteString("\n    " + it.URL)
			}
			sb.WriteByte('\n')
		}
		output = []byte(sb.String())
	default:
		data, merr := json.Marshal(briefing)
		if merr != nil {
			fmt.Fprintf(os.Stderr, "marshal briefing failed: %v\n", merr)
			os.Exit(1)
		}
		output = append(data, '\n')
	}

	if p := strings.TrimSpace(*outPath); p != "" {
		if err := os.WriteFile(p, output, 0o644); err != nil {
			fmt.Fprintf(os.Stderr, "write %s failed: %v\n", p, err)
			os.Exit(1)
		}
		return
	}
	_, _ = os.Stdout.Write(output)
}
