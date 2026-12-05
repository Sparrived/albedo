package main

import (
	"bufio"
	"context"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/channel/napcat"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/mcp"
	"github.com/Sparrived/albedo/internal/meme"
	"github.com/Sparrived/albedo/internal/memory"
	"github.com/Sparrived/albedo/internal/sensor"
	"github.com/Sparrived/albedo/internal/tools"
)

func main() {
	if len(os.Args) < 2 {
		printUsage()
		os.Exit(1)
	}
	switch os.Args[1] {
	case "run":
		runCmd(os.Args[2:])
	case "chat":
		chatCmd(os.Args[2:])
	case "meme":
		memeCmd(os.Args[2:])
	default:
		printUsage()
		os.Exit(1)
	}
}

func printUsage() {
	fmt.Fprintf(os.Stderr, "Albedo — minimal event-driven autonomous companion runtime\n\nUsage:\n  albedo run  -config data/yuebai/config.yaml   Start the being with configured channels, MCP, and sensors\n  albedo chat -config data/yuebai/config.yaml   Interactive local terminal chat (for testing without QQ)\n  albedo meme <subcommand> [flags]              Inspect/teach/disable learned jargons and expressions\n")
}

func bootBeing(ctx context.Context, cfgPath string, logger *slog.Logger) (*core.Being, *mcp.Manager, func(), error) {
	cfg, err := config.Load(cfgPath)
	if err != nil {
		return nil, nil, nil, err
	}
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		return nil, nil, nil, err
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		return nil, nil, nil, err
	}
	client := llm.NewClient(
		cfg.LLM.BaseURL,
		cfg.LLM.APIKey,
		cfg.LLM.Workspace,
		time.Duration(cfg.LLM.ChunkTimeoutSeconds*float64(time.Second)),
		time.Duration(cfg.LLM.ImageTimeoutSeconds*float64(time.Second)),
		cfg.LLM.MaxRetries,
	)

	if strings.TrimSpace(cfg.LLM.AdminAPIKey) != "" {
		syncCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
		syncRes, serr := llm.SyncAMKRTasks(syncCtx, cfg.LLM.BaseURL, cfg.LLM.AdminAPIKey, cfg.LLM.Workspace, cfg.LLM.TaskNames())
		cancel()
		if serr != nil {
			logger.Warn("amkr task sync failed, continuing startup", "workspace", cfg.LLM.Workspace, "err", serr)
		} else {
			logger.Info("amkr tasks synced", "workspace", cfg.LLM.Workspace, "created", syncRes.Created, "existing", syncRes.Existing, "failed", len(syncRes.Failed))
		}
	}

	being := core.NewBeing(cfg, client, ws, store, logger)
	tools.RegisterBuiltin(being)

	mcpMgr := mcp.NewManager(logger)
	if len(cfg.MCP) > 0 {
		mcpMgr.ConnectAll(ctx, cfg.MCP, being)
	}

	cleanup := func() {
		mcpMgr.Close()
		_ = store.Close()
	}
	return being, mcpMgr, cleanup, nil
}

func runCmd(args []string) {
	fs := flag.NewFlagSet("run", flag.ExitOnError)
	cfgPath := fs.String("config", "data/yuebai/config.yaml", "path to config.yaml")
	_ = fs.Parse(args)

	logger := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	being, _, cleanup, err := bootBeing(ctx, *cfgPath, logger)
	if err != nil {
		logger.Error("boot failed", "err", err)
		os.Exit(1)
	}
	defer cleanup()

	if being.Config.NapCat.Enabled {
		adapter := napcat.NewAdapter(being.Config.NapCat, being, logger)
		being.RegisterChannel(adapter)
		go func() {
			if err := adapter.Run(ctx); err != nil && ctx.Err() == nil {
				logger.Error("napcat adapter exited", "err", err)
			}
		}()
	}

	sensors := sensor.NewRunner(being.Config.Sensors, being, logger)
	sensors.Start(ctx)

	if err := being.Run(ctx); err != nil && ctx.Err() == nil {
		logger.Error("being loop exited", "err", err)
		os.Exit(1)
	}
	logger.Info("albedo shut down cleanly")
}

// cliChannel prints outgoing send_message calls straight to stdout for local interactive testing.
type cliChannel struct{}

func (c *cliChannel) Name() string { return "cli" }
func (c *cliChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	if msg.Text != "" {
		fmt.Printf("\n[月白] %s\n", msg.Text)
	}
	for _, img := range msg.ImagePaths {
		fmt.Printf("[月白 图片] %s\n", img)
	}
	for _, f := range msg.FilePaths {
		fmt.Printf("[月白 文件] %s\n", f)
	}
	return fmt.Sprintf("cli-%d", time.Now().UnixNano()), nil
}

func chatCmd(args []string) {
	fs := flag.NewFlagSet("chat", flag.ExitOnError)
	cfgPath := fs.String("config", "data/yuebai/config.yaml", "path to config.yaml")
	_ = fs.Parse(args)

	logger := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	being, _, cleanup, err := bootBeing(ctx, *cfgPath, logger)
	if err != nil {
		logger.Error("boot failed", "err", err)
		os.Exit(1)
	}
	defer cleanup()

	being.RegisterChannel(&cliChannel{})
	fmt.Printf("Albedo local chat ready (%s). Type a message and press Enter (Ctrl+C to quit).\n", being.Config.Name)

	sc := bufio.NewScanner(os.Stdin)
	for {
		fmt.Print("\n> ")
		if !sc.Scan() {
			break
		}
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		being.ProcessBatch(ctx, []core.Event{{
			ID:              fmt.Sprintf("cli-%d", time.Now().UnixNano()),
			Source:          "cli",
			Channel:         "cli:master",
			Actor:           core.Actor{ID: "master", Name: "临雀", IsMaster: true},
			Kind:            "message",
			Content:         line,
			AddressedToSelf: true,
			Timestamp:       time.Now().UTC(),
		}})
	}
}

func memeCmd(args []string) {
	if len(args) == 0 {
		fmt.Fprintln(os.Stderr, "Usage: albedo meme <list|inspect|disable|enable|pin|teach|stats> -config data/yuebai/config.yaml [flags]")
		os.Exit(1)
	}
	sub := args[0]
	fs := flag.NewFlagSet("meme "+sub, flag.ExitOnError)
	cfgPath := fs.String("config", "data/yuebai/config.yaml", "path to config.yaml")
	typ := fs.String("type", "all", "item type: jargon | expr | all")
	status := fs.String("status", "", "filter by status")
	query := fs.String("query", "", "keyword filter")
	id := fs.Int64("id", 0, "item id")
	limit := fs.Int("limit", 30, "max rows to list")
	term := fs.String("term", "", "jargon term (for teach)")
	meaning := fs.String("meaning", "", "jargon meaning (for teach)")
	vibe := fs.String("vibe", "", "jargon vibe/usage note (for teach)")
	matchMode := fs.String("match", "auto", "match mode: auto | exact_punct")
	_ = fs.Parse(args[1:])

	cfg, err := config.Load(*cfgPath)
	if err != nil {
		fmt.Fprintf(os.Stderr, "load config failed: %v\n", err)
		os.Exit(1)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		fmt.Fprintf(os.Stderr, "open store failed: %v\n", err)
		os.Exit(1)
	}
	defer store.Close()

	eng, err := meme.NewEngine(cfg, nil, store, nil)
	if err != nil {
		fmt.Fprintf(os.Stderr, "init meme store failed: %v\n", err)
		os.Exit(1)
	}
	st := eng.Store()

	switch sub {
	case "stats":
		s, err := st.Stats()
		if err != nil {
			fmt.Fprintf(os.Stderr, "stats failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("Jargons: total=%d active=%d pinned=%d candidate=%d rejected=%d disabled=%d\n",
			s.JargonTotal, s.JargonActive, s.JargonPinned, s.JargonCandidate, s.JargonRejected, s.JargonDisabled)
		fmt.Printf("Expressions: total=%d active=%d pinned=%d disabled=%d\n",
			s.ExprTotal, s.ExprActive, s.ExprPinned, s.ExprDisabled)
	case "list":
		if *typ == "all" || *typ == "jargon" {
			items, err := st.ListJargons(*status, *query, *limit)
			if err != nil {
				fmt.Fprintf(os.Stderr, "list jargons failed: %v\n", err)
				os.Exit(1)
			}
			fmt.Printf("=== Jargons (%d) ===\n", len(items))
			for _, j := range items {
				fmt.Printf("#%d [%s | x%d | %s] %s: %s (vibe=%s)\n", j.ID, j.Status, j.SeenCount, j.MatchMode, j.Term, j.Meaning, j.Vibe)
			}
		}
		if *typ == "all" || *typ == "expr" || *typ == "expression" {
			items, err := st.ListExpressions(*status, *query, *limit)
			if err != nil {
				fmt.Fprintf(os.Stderr, "list expressions failed: %v\n", err)
				os.Exit(1)
			}
			fmt.Printf("=== Expressions (%d) ===\n", len(items))
			for _, e := range items {
				fmt.Printf("#%d [%s/%s | x%d] %s | triggers=%v -> %s\n", e.ID, e.Status, e.Kind, e.SeenCount, e.Situation, e.Triggers, e.Style)
			}
		}
	case "inspect":
		if *id <= 0 {
			fmt.Fprintln(os.Stderr, "inspect requires -id <jargon_id>")
			os.Exit(1)
		}
		j, err := st.GetJargonByID(*id)
		if err != nil {
			fmt.Fprintf(os.Stderr, "get jargon failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("#%d %s [%s | seen=%d | last_inferred=%d]\nMeaning: %s\nVibe: %s\n",
			j.ID, j.Term, j.Status, j.SeenCount, j.LastInferredCount, j.Meaning, j.Vibe)
		fmt.Printf("Evidence:\n%s\n", eng.MarshalEvidencePreview(j.EvidenceSeqs, 4))
		logs, _ := st.GetInferenceLogs(j.ID, 5)
		for _, l := range logs {
			fmt.Printf("--- Inference Log #%d (%s) -> %s ---\n  with_ctx: %s\n  only: %s\n  compare: %s\n",
				l.ID, l.CreatedAt.Format(time.RFC3339), l.ResultStatus, l.WithCtxJSON, l.OnlyJSON, l.CompareJSON)
		}
	case "disable", "enable", "pin":
		if *id <= 0 && sub == "disable" && strings.TrimSpace(*query) != "" {
			n1, n2, err := st.DisableByQuery(*query)
			if err != nil {
				fmt.Fprintf(os.Stderr, "disable failed: %v\n", err)
				os.Exit(1)
			}
			fmt.Printf("Disabled %d jargon(s) and %d expression(s) matching %q\n", n1, n2, *query)
			return
		}
		if *id <= 0 {
			fmt.Fprintln(os.Stderr, "requires -id <id>")
			os.Exit(1)
		}
		if *typ == "expr" || *typ == "expression" {
			target := meme.ExprActive
			if sub == "disable" {
				target = meme.ExprDisabled
			} else if sub == "pin" {
				target = meme.ExprPinned
			}
			ok, err := st.SetExpressionStatus(*id, target)
			if err != nil || !ok {
				fmt.Fprintf(os.Stderr, "update expression #%d failed: ok=%v err=%v\n", *id, ok, err)
				os.Exit(1)
			}
			fmt.Printf("Expression #%d -> %s\n", *id, target)
			return
		}
		target := meme.JargonActive
		if sub == "disable" {
			target = meme.JargonDisabled
		} else if sub == "pin" {
			target = meme.JargonPinned
		}
		ok, err := st.SetJargonStatus(*id, target)
		if err != nil || !ok {
			fmt.Fprintf(os.Stderr, "update jargon #%d failed: ok=%v err=%v\n", *id, ok, err)
			os.Exit(1)
		}
		fmt.Printf("Jargon #%d -> %s\n", *id, target)
	case "teach":
		j, err := st.PinJargon(*term, *meaning, *vibe, *matchMode, time.Now().UTC())
		if err != nil {
			fmt.Fprintf(os.Stderr, "teach failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("Pinned jargon #%d: %s -> %s\n", j.ID, j.Term, j.Meaning)
	default:
		fmt.Fprintf(os.Stderr, "unknown meme subcommand: %s\n", sub)
		os.Exit(1)
	}
}
