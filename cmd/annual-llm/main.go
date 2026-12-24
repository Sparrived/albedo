// annual-llm performs one private editorial request without starting the bot.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
)

func extractJSON(raw string) (string, bool) {
	s := strings.TrimSpace(raw)
	if strings.HasPrefix(s, "```") {
		if nl := strings.IndexByte(s, '\n'); nl >= 0 {
			s = strings.TrimSpace(s[nl+1:])
		}
		if end := strings.LastIndex(s, "```"); end >= 0 {
			s = strings.TrimSpace(s[:end])
		}
	}
	if len(s) == 0 || len(s) > 65536 || !json.Valid([]byte(s)) {
		return "", false
	}
	return s, true
}

func main() {
	path := flag.String("config", "", "Albedo configuration")
	flag.Parse()
	var in struct {
		Prompt string
		Data   json.RawMessage
	}
	const limit = 128 << 10
	raw, err := io.ReadAll(io.LimitReader(os.Stdin, limit+1))
	if err != nil || len(raw) > limit || json.Unmarshal(raw, &in) != nil || in.Prompt == "" || len(in.Data) == 0 {
		os.Exit(2)
	}
	cfg, err := config.Load(*path)
	if err != nil {
		os.Exit(2)
	}
	c := cfg.LLM
	client := llm.NewClient(c.BaseURL, c.APIKey, c.Workspace, time.Duration(c.ChunkTimeoutSeconds*float64(time.Second)), 0, 2)
	client.HTTPClient.Transport.(*http.Transport).Proxy = nil
	client.HTTPClient.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrNotSupported }
	exitCode := 10
	for attempt := 0; attempt < 2; attempt++ {
		if attempt > 0 {
			time.Sleep(time.Second)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 140*time.Second)
		result, err := client.Chat(ctx, llm.ChatRequest{
			Model: c.ChatTask, SystemPrompt: in.Prompt,
			Messages: []llm.Message{{Role: "user", Content: string(in.Data)}},
		})
		cancel()
		// Never print provider errors, reasoning, tool calls or configuration.
		if err != nil {
			exitCode = 10
			continue
		}
		if len(result.ToolCalls) > 0 {
			exitCode = 11
			continue
		}
		if len(result.Content) > 65536 {
			exitCode = 12
			continue
		}
		cleaned, ok := extractJSON(result.Content)
		if !ok {
			exitCode = 13
			continue
		}
		io.WriteString(os.Stdout, cleaned)
		return
	}
	os.Exit(exitCode)
}
