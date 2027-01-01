package config

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

// Config defines a single Being's runtime configuration.
type Config struct {
	Name     string   `yaml:"name"`
	Aliases  []string `yaml:"aliases"` // optional nicknames (e.g. 月宝, Sirius) that also count as addressing this being
	DataDir  string   `yaml:"data_dir"`
	HomeDir  string   `yaml:"home_dir"`
	Timezone string   `yaml:"timezone"`

	LLM      LLMConfig      `yaml:"llm"`
	Loop     LoopConfig     `yaml:"loop"`
	Guard    GuardConfig    `yaml:"guard"`
	NapCat   NapCatConfig   `yaml:"napcat"`
	MCP      []MCPServer    `yaml:"mcp"`
	Sensors  SensorsConfig  `yaml:"sensors"`
	Meme     MemeConfig     `yaml:"meme"`
	Storage  StorageConfig  `yaml:"storage"`
	Audit    AuditConfig    `yaml:"audit"`
}

// AuditConfig controls structured audit & traceability persistence for turns, tool calls, and subsystem events.
type AuditConfig struct {
	Enabled        *bool `yaml:"enabled"`          // default true
	RetentionDays  int   `yaml:"retention_days"`   // default 90; 0 disables automatic pruning
	MaxArgBytes    int   `yaml:"max_arg_bytes"`    // default 16384
	MaxOutputBytes int   `yaml:"max_output_bytes"` // default 16384
	MaxDetailBytes int   `yaml:"max_detail_bytes"` // default 8192
}

// IsEnabled reports whether audit persistence is enabled (defaults to true).
func (a AuditConfig) IsEnabled() bool {
	return a.Enabled == nil || *a.Enabled
}

// StorageConfig controls passive memory & runtime state persistence (events, wakes, jobs, feeds, kv, meme, sticker captions).
// Active/curated Markdown memories (SOUL.md, MEMORY.md, memory/*, skills/*) always remain local files.
type StorageConfig struct {
	Backend     string                `yaml:"backend"`      // "sqlite" (default) | "dual" | "postgres"
	ReadBackend string                `yaml:"read_backend"` // in "dual" mode: "sqlite" (default) | "postgres"
	Postgres    PostgresStorageConfig `yaml:"postgres"`
}

// PostgresStorageConfig configures the PostgreSQL connection pool.
type PostgresStorageConfig struct {
	DSN               string `yaml:"dsn"`
	MaxConns          int32  `yaml:"max_conns"`
	ConnectTimeoutSec int    `yaml:"connect_timeout_seconds"`
	QueryTimeoutSec   int    `yaml:"query_timeout_seconds"`
}

// LLMConfig holds AMKR connection settings.
// Sampling parameters are deliberately absent: AMKR task definitions own them.
type LLMConfig struct {
	BaseURL             string  `yaml:"base_url"`
	APIKey              string  `yaml:"api_key"`
	AdminAPIKey         string  `yaml:"admin_api_key"` // optional AMKR workspace panel/admin key for create-only task auto-sync
	Workspace           string  `yaml:"workspace"`
	ChatTask            string  `yaml:"chat_task"`
	WorkerTask          string  `yaml:"worker_task"`  // optional fast tool-use model for async spawn_task workers; falls back to ChatTask
	GlanceTask          string  `yaml:"glance_task"`  // optional fast/cheap task for ambient group glance; falls back to ChatTask
	MemeTask            string  `yaml:"meme_task"`    // optional fast/cheap task for background meme/expression learning; falls back to GlanceTask -> ChatTask
	CaptionTask         string  `yaml:"caption_task"` // vision task for one-time sticker captioning; falls back to ChatTask
	ImageTask           string  `yaml:"image_task"`
	ChunkTimeoutSeconds float64 `yaml:"chunk_timeout_seconds"`
	ImageTimeoutSeconds float64 `yaml:"image_timeout_seconds"`
	MaxRetries          int     `yaml:"max_retries"`
}

// TaskNames returns the deduplicated non-empty AMKR task names used by this being.
func (c LLMConfig) TaskNames() []string {
	seen := make(map[string]bool)
	var out []string
	for _, name := range []string{c.ChatTask, c.WorkerTask, c.GlanceTask, c.MemeTask, c.CaptionTask, c.ImageTask} {
		name = strings.TrimSpace(name)
		if name != "" && !seen[name] {
			seen[name] = true
			out = append(out, name)
		}
	}
	return out
}

// LoopConfig controls event debouncing, attention windows, and turn execution.
type LoopConfig struct {
	GroupDebounceMs       int     `yaml:"group_debounce_ms"`
	PrivateDebounceMs     int     `yaml:"private_debounce_ms"`
	HistoryMessages       int     `yaml:"history_messages"`
	MaxMemoryChars        int     `yaml:"max_memory_chars"`
	ActiveWindowSeconds   int     `yaml:"active_window_seconds"`   // sliding window after addressed/speaking where follow-ups need no @
	GlanceMinMessages     int     `yaml:"glance_min_messages"`     // ambient group messages accumulated before a cheap glance
	GlanceCooldownSeconds int     `yaml:"glance_cooldown_seconds"` // min gap between ambient glances; 0 disables ambient glance
	IdleWanderHours       float64 `yaml:"idle_wander_hours"`       // organic quiet-moment rhythm (with jitter, skips deep night); 0 disables
	WanderQuietMinutes    int     `yaml:"wander_quiet_minutes"`    // minimum minutes of quiet after last chat reply before a quiet moment fires (default 15)
	ConsolidateHour       int     `yaml:"consolidate_hour"`        // local hour (0-23) for daily silent memory consolidation; <0 disables
}

// GuardConfig enforces minimal physical guardrails without scripting personality.
type GuardConfig struct {
	MaxToolSteps                int `yaml:"max_tool_steps"`
	MaxDailyWakes               int `yaml:"max_daily_wakes"`
	GroupProactivePerHour       int `yaml:"group_proactive_per_hour"`
	GroupProactiveMinGapSeconds int `yaml:"group_proactive_min_gap_seconds"`
	GroupHushMinutes            int `yaml:"group_hush_minutes"`
	MaxUnaddressedReplies       int `yaml:"max_unaddressed_replies"`    // max consecutive unaddressed follow-ups in Active Window before returning to lurk
	MaxBotChain                 int `yaml:"max_bot_chain"`              // max consecutive bot-only exchanges before pausing for a human
	BotChainCooldownSeconds     int `yaml:"bot_chain_cooldown_seconds"` // cooldown after hitting MaxBotChain without human input
	BashTimeoutSeconds          int `yaml:"bash_timeout_seconds"`
	MaxConcurrentBackground     int `yaml:"max_concurrent_background"`
}

// NapCatConfig configures the OneBot v11 / NapCat adapter.
type NapCatConfig struct {
	Enabled         bool     `yaml:"enabled"`
	WSURL           string   `yaml:"ws_url"`
	AccessToken     string   `yaml:"access_token"`
	SelfID          string   `yaml:"self_id"`
	MasterID        string   `yaml:"master_id"`
	KnownBotIDs     []string `yaml:"known_bot_ids"`
	CommandPrefixes []string `yaml:"command_prefixes"` // optional slash/command prefixes (e.g. /抽卡, /图鉴) that wake the being in groups without @
	AllowedGroups   []string `yaml:"allowed_groups"`
	AllowedPrivate  []string `yaml:"allowed_private"`
	AllowAllPrivate bool     `yaml:"allow_all_private"`
}

// MCPServer configures an external Model Context Protocol server.
type MCPServer struct {
	Name          string            `yaml:"name"`
	Command       string            `yaml:"command"`
	Args          []string          `yaml:"args"`
	Env           map[string]string `yaml:"env"`
	URL           string            `yaml:"url"`
	SlashURL      string            `yaml:"slash_url"`      // optional zero-LLM direct HTTP fast-path for slash commands
	SlashPrefixes []string          `yaml:"slash_prefixes"` // slash prefixes routed directly to SlashURL
	Headers       map[string]string `yaml:"headers"`
	Allow         []string          `yaml:"allow"`
	Deny          []string          `yaml:"deny"`
	Eager         bool              `yaml:"eager"` // false (default): register as lazy deferred group via load_tools; true: always include in every turn
}

// SensorsConfig configures lightweight external world event inputs and web search.
type SensorsConfig struct {
	WebhookListen  string       `yaml:"webhook_listen"`
	WebhookSecret  string       `yaml:"webhook_secret"`
	TavilyViaAMKR  bool         `yaml:"tavily_via_amkr"` // use the configured LLM gateway and inference key
	TavilyAPIKey   string       `yaml:"tavily_api_key"`  // primary web_search backend (Tavily API)
	SearchEndpoint string       `yaml:"search_endpoint"` // optional SearXNG fallback; otherwise DuckDuckGo HTML
	Polls          []PollSensor `yaml:"polls"`
}

// PollSensor periodically checks an HTTP URL and emits a world_change Event on diff.
type PollSensor struct {
	Name            string            `yaml:"name"`
	URL             string            `yaml:"url"`
	Headers         map[string]string `yaml:"headers"`
	IntervalSeconds int               `yaml:"interval_seconds"`
	Description     string            `yaml:"description"`
}

// MemeConfig controls background jargon learning and zero-LLM turn injection.
type MemeConfig struct {
	Enabled                *bool    `yaml:"enabled"`
	DisabledChannels       []string `yaml:"disabled_channels"`
	MinMessagesPerBatch    int      `yaml:"min_messages_per_batch"`
	IdleFlushMinMessages   int      `yaml:"idle_flush_min_messages"`
	IdleFlushMinutes       int      `yaml:"idle_flush_minutes"`
	LearnCooldownSeconds   int      `yaml:"learn_cooldown_seconds"`
	JargonThresholds       []int    `yaml:"jargon_thresholds"`
	MinEvidenceActors      int      `yaml:"min_evidence_actors"`
	MinEvidenceSpanMinutes int      `yaml:"min_evidence_span_minutes"`
	JargonMaxInject        int      `yaml:"jargon_max_inject"`
	MaxInjectChars         int      `yaml:"max_inject_chars"`
}

func boolPtr(v bool) *bool { return &v }

// IsEnabled reports whether the meme jargon module is enabled (defaults to true).
func (m MemeConfig) IsEnabled() bool {
	return m.Enabled == nil || *m.Enabled
}

// IsChannelDisabled reports whether learning/injection is explicitly disabled for channel.
func (m MemeConfig) IsChannelDisabled(channel string) bool {
	channel = strings.TrimSpace(channel)
	for _, d := range m.DisabledChannels {
		if strings.TrimSpace(d) == channel {
			return true
		}
	}
	return false
}

var envVarPattern = regexp.MustCompile(`\$\{([A-Za-z_][A-Za-z0-9_]*)\}`)

// Load reads and validates a YAML configuration file, expanding ${ENV_VAR} placeholders.
func Load(path string) (*Config, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read config %s: %w", path, err)
	}
	expanded := envVarPattern.ReplaceAllStringFunc(string(raw), func(match string) string {
		key := match[2 : len(match)-1]
		return os.Getenv(key)
	})

	cfg := Default()
	if err := yaml.Unmarshal([]byte(expanded), cfg); err != nil {
		return nil, fmt.Errorf("parse config %s: %w", path, err)
	}

	baseDir := filepath.Dir(path)
	if cfg.DataDir == "" {
		cfg.DataDir = baseDir
	} else if !filepath.IsAbs(cfg.DataDir) {
		cfg.DataDir = filepath.Join(baseDir, cfg.DataDir)
	}
	if cfg.HomeDir == "" {
		cfg.HomeDir = filepath.Join(cfg.DataDir, "home")
	} else if !filepath.IsAbs(cfg.HomeDir) {
		cfg.HomeDir = filepath.Join(cfg.DataDir, cfg.HomeDir)
	}
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return cfg, nil
}

// Default returns a minimal, sane default configuration.
func Default() *Config {
	return &Config{
		Name:     "月白",
		Timezone: "Asia/Shanghai",
		LLM: LLMConfig{
			BaseURL:             "http://127.0.0.1:8000",
			ChatTask:            "response_generate",
			GlanceTask:          "group_glance",
			MemeTask:            "meme_learn",
			CaptionTask:         "image_caption",
			ImageTask:           "image_generate",
			ChunkTimeoutSeconds: 90,
			ImageTimeoutSeconds: 180,
			MaxRetries:          2,
		},
		Loop: LoopConfig{
			GroupDebounceMs:       3500,
			PrivateDebounceMs:     1200,
			HistoryMessages:       30,
			MaxMemoryChars:        12000,
			ActiveWindowSeconds:   45,
			GlanceMinMessages:     5,
			GlanceCooldownSeconds: 180,
			IdleWanderHours:       3,
			WanderQuietMinutes:    15,
			ConsolidateHour:       3,
		},
		Guard: GuardConfig{
			MaxToolSteps:                25,
			MaxDailyWakes:               36,
			GroupProactivePerHour:       4,
			GroupProactiveMinGapSeconds: 300,
			GroupHushMinutes:            120,
			MaxUnaddressedReplies:       1,
			MaxBotChain:                 2,
			BotChainCooldownSeconds:     600,
			BashTimeoutSeconds:          60,
			MaxConcurrentBackground:     4,
		},
		Meme: MemeConfig{
			Enabled:                boolPtr(true),
			MinMessagesPerBatch:    45,
			IdleFlushMinMessages:   15,
			IdleFlushMinutes:       15,
			LearnCooldownSeconds:   1800,
			JargonThresholds:       []int{4, 12, 30, 80},
			MinEvidenceActors:      2,
			MinEvidenceSpanMinutes: 15,
			JargonMaxInject:        4,
			MaxInjectChars:         360,
		},
		Storage: StorageConfig{
			Backend: "sqlite",
			Postgres: PostgresStorageConfig{
				MaxConns:          6,
				ConnectTimeoutSec: 5,
				QueryTimeoutSec:   5,
			},
		},
		Audit: AuditConfig{
			Enabled:        boolPtr(true),
			RetentionDays:  90,
			MaxArgBytes:    16384,
			MaxOutputBytes: 16384,
			MaxDetailBytes: 8192,
		},
	}
}

// Validate checks minimal invariants and fills missing defaults.
func (c *Config) Validate() error {
	if strings.TrimSpace(c.Name) == "" {
		return fmt.Errorf("config: name is required")
	}
	if strings.TrimSpace(c.LLM.BaseURL) == "" {
		return fmt.Errorf("config: llm.base_url is required")
	}
	if strings.TrimSpace(c.LLM.ChatTask) == "" {
		c.LLM.ChatTask = "response_generate"
	}
	if c.LLM.ChunkTimeoutSeconds <= 0 {
		c.LLM.ChunkTimeoutSeconds = 90
	}
	if c.LLM.ImageTimeoutSeconds <= 0 {
		c.LLM.ImageTimeoutSeconds = 180
	}
	if c.Loop.HistoryMessages <= 0 {
		c.Loop.HistoryMessages = 30
	}
	if c.Guard.MaxToolSteps <= 0 {
		c.Guard.MaxToolSteps = 25
	}
	if c.Guard.BashTimeoutSeconds <= 0 {
		c.Guard.BashTimeoutSeconds = 60
	}
	if c.Guard.MaxConcurrentBackground <= 0 {
		c.Guard.MaxConcurrentBackground = 4
	}
	if c.Meme.Enabled == nil {
		c.Meme.Enabled = boolPtr(true)
	}
	if c.Meme.MinMessagesPerBatch <= 0 {
		c.Meme.MinMessagesPerBatch = 45
	}
	if c.Meme.IdleFlushMinMessages <= 0 {
		c.Meme.IdleFlushMinMessages = 15
	}
	if c.Meme.IdleFlushMinutes <= 0 {
		c.Meme.IdleFlushMinutes = 15
	}
	if c.Meme.LearnCooldownSeconds <= 0 {
		c.Meme.LearnCooldownSeconds = 1800
	}
	if len(c.Meme.JargonThresholds) == 0 {
		c.Meme.JargonThresholds = []int{4, 12, 30, 80}
	}
	if c.Meme.MinEvidenceActors <= 0 {
		c.Meme.MinEvidenceActors = 2
	}
	if c.Meme.MinEvidenceSpanMinutes < 0 {
		c.Meme.MinEvidenceSpanMinutes = 0
	}
	if c.Meme.JargonMaxInject <= 0 {
		c.Meme.JargonMaxInject = 4
	}
	if c.Meme.MaxInjectChars <= 0 {
		c.Meme.MaxInjectChars = 360
	}
	c.Storage.Backend = strings.ToLower(strings.TrimSpace(c.Storage.Backend))
	if c.Storage.Backend == "" {
		c.Storage.Backend = "sqlite"
	}
	switch c.Storage.Backend {
	case "sqlite", "dual", "postgres":
	default:
		return fmt.Errorf("config: invalid storage.backend %q (must be sqlite, dual, or postgres)", c.Storage.Backend)
	}
	c.Storage.ReadBackend = strings.ToLower(strings.TrimSpace(c.Storage.ReadBackend))
	if c.Storage.ReadBackend == "" {
		if c.Storage.Backend == "postgres" {
			c.Storage.ReadBackend = "postgres"
		} else {
			c.Storage.ReadBackend = "sqlite"
		}
	}
	switch c.Storage.ReadBackend {
	case "sqlite", "postgres":
	default:
		return fmt.Errorf("config: invalid storage.read_backend %q (must be sqlite or postgres)", c.Storage.ReadBackend)
	}
	if c.Storage.Backend == "sqlite" && c.Storage.ReadBackend != "sqlite" {
		return fmt.Errorf("config: storage.read_backend=%q requires storage.backend dual or postgres", c.Storage.ReadBackend)
	}
	if c.Storage.Backend == "postgres" && c.Storage.ReadBackend != "postgres" {
		return fmt.Errorf("config: storage.read_backend=%q is incompatible with storage.backend=postgres", c.Storage.ReadBackend)
	}
	if (c.Storage.Backend == "dual" || c.Storage.Backend == "postgres") && strings.TrimSpace(c.Storage.Postgres.DSN) == "" {
		return fmt.Errorf("config: storage.postgres.dsn is required when storage.backend is %q", c.Storage.Backend)
	}
	if c.Storage.Postgres.MaxConns <= 0 {
		c.Storage.Postgres.MaxConns = 6
	}
	if c.Storage.Postgres.ConnectTimeoutSec <= 0 {
		c.Storage.Postgres.ConnectTimeoutSec = 5
	}
	if c.Storage.Postgres.QueryTimeoutSec <= 0 {
		c.Storage.Postgres.QueryTimeoutSec = 5
	}
	if c.Audit.Enabled == nil {
		c.Audit.Enabled = boolPtr(true)
	}
	if c.Audit.RetentionDays < 0 {
		c.Audit.RetentionDays = 90
	}
	if c.Audit.MaxArgBytes <= 0 {
		c.Audit.MaxArgBytes = 16384
	}
	if c.Audit.MaxOutputBytes <= 0 {
		c.Audit.MaxOutputBytes = 16384
	}
	if c.Audit.MaxDetailBytes <= 0 {
		c.Audit.MaxDetailBytes = 8192
	}
	return nil
}

// Location resolves the configured timezone, falling back to UTC+8.
func (c *Config) Location() *time.Location {
	if c.Timezone != "" {
		if loc, err := time.LoadLocation(c.Timezone); err == nil {
			return loc
		}
	}
	return time.FixedZone("CST", 8*3600)
}

// MasterChannel returns the canonical private channel ID for the configured master, if any.
func (c *Config) MasterChannel() string {
	id := strings.TrimSpace(c.NapCat.MasterID)
	if id == "" {
		return ""
	}
	return "qq:private:" + id
}
