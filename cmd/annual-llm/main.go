// annual-llm performs one private editorial request without starting the bot.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"io"
	"net/http"
	"os"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
)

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
	client := llm.NewClient(c.BaseURL, c.APIKey, c.Workspace, time.Duration(c.ChunkTimeoutSeconds*float64(time.Second)), 0, 0)
	client.HTTPClient.Transport.(*http.Transport).Proxy = nil
	client.HTTPClient.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrNotSupported }
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	result, err := client.Chat(ctx, llm.ChatRequest{
		Model: c.ChatTask, SystemPrompt: in.Prompt,
		Messages: []llm.Message{{Role: "user", Content: string(in.Data)}},
	})
	// Never print provider errors, reasoning, tool calls or configuration.
	if err != nil || len(result.ToolCalls) > 0 || len(result.Content) > 65536 || !json.Valid([]byte(result.Content)) {
		os.Exit(1)
	}
	io.WriteString(os.Stdout, result.Content)
}
