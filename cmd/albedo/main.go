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
	default:
		printUsage()
		os.Exit(1)
	}
}

func printUsage() {
	fmt.Fprintf(os.Stderr, "Albedo — minimal event-driven autonomous companion runtime\n\nUsage:\n  albedo run  -config data/yuebai/config.yaml   Start the being with configured channels, MCP, and sensors\n  albedo chat -config data/yuebai/config.yaml   Interactive local terminal chat (for testing without QQ)\n")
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
