package llm

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestClientChatSSEAndToolCalls(t *testing.T) {
	var capturedBody map[string]any
	var capturedWorkspace string
	var capturedSession string
	var capturedAMKRSession string

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		capturedWorkspace = r.Header.Get("X-AMKR-Workspace")
		capturedSession = r.Header.Get("X-Session-Id")
		capturedAMKRSession = r.Header.Get("X-AMKR-Session")
		_ = json.NewDecoder(r.Body).Decode(&capturedBody)
		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)
		frames := []string{
			`{"choices":[{"delta":{"content":"思考一下"}}]}`,
			`{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"send_","arguments":"{\"text\":"}}]}}]}`,
			`{"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"message","arguments":"\"你好\"}"}}]}}]}`,
			`{"choices":[{"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}`,
		}
		for _, f := range frames {
			_, _ = fmt.Fprintf(w, "data: %s\n\n", f)
			if flusher != nil {
				flusher.Flush()
			}
		}
		_, _ = fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer srv.Close()

	// Create a tiny local PNG to test local image inlining.
	tmpImg := filepath.Join(t.TempDir(), "dot.png")
	_ = os.WriteFile(tmpImg, []byte{0x89, 'P', 'N', 'G', 0x0d, 0x0a, 0x1a, 0x0a}, 0o644)

	cli := NewClient(srv.URL, "amkr_ik_test", "albedo/yuebai", 5*time.Second, 5*time.Second, 0)
	res, err := cli.Chat(context.Background(), ChatRequest{
		Model:          "response_generate",
		SystemPrompt:   "你是月白",
		PromptCacheKey: "qq:group:1057020972#ep1",
		Messages: []Message{{
			Role: "user",
			Content: []ContentPart{
				{Type: "text", Text: "看图"},
				{Type: "image_url", ImageURL: &ImageURL{URL: tmpImg}},
			},
		}},
	})
	if err != nil {
		t.Fatalf("Chat failed: %v", err)
	}
	if capturedWorkspace != "albedo/yuebai" {
		t.Fatalf("unexpected workspace header: %q", capturedWorkspace)
	}
	if capturedSession != "qq:group:1057020972#ep1" || capturedAMKRSession != "qq:group:1057020972#ep1" {
		t.Fatalf("unexpected session headers: X-Session-Id=%q X-AMKR-Session=%q", capturedSession, capturedAMKRSession)
	}
	// Verify AMKR contract: no sampling parameters sent.
	for _, forbidden := range []string{"temperature", "top_p", "max_tokens"} {
		if _, exists := capturedBody[forbidden]; exists {
			t.Fatalf("forbidden sampling param %q sent to AMKR", forbidden)
		}
	}
	// Verify local image was inlined as data:image/png;base64,...
	rawBody, _ := json.Marshal(capturedBody)
	if !strings.Contains(string(rawBody), "data:image/png;base64,") {
		t.Fatalf("expected local image to be inlined, got: %s", string(rawBody))
	}
	if res.Content != "思考一下" {
		t.Fatalf("unexpected content: %q", res.Content)
	}
	if len(res.ToolCalls) != 1 || res.ToolCalls[0].Name != "send_message" || res.ToolCalls[0].Arguments != `{"text":"你好"}` {
		t.Fatalf("unexpected tool calls: %+v", res.ToolCalls)
	}
	if res.Usage.TotalTokens != 15 {
		t.Fatalf("unexpected usage: %+v", res.Usage)
	}
}

func TestClientContentPolicyBlock(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = fmt.Fprint(w, "data: {\"choices\":[{\"delta\":{\"content\":\"The prompt could not be submitted due to policy.\"}}]}\n\n")
		_, _ = fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer srv.Close()

	cli := NewClient(srv.URL, "k", "", 5*time.Second, 5*time.Second, 0)
	_, err := cli.Chat(context.Background(), ChatRequest{Model: "m", Messages: []Message{{Role: "user", Content: "hi"}}})
	if err == nil {
		t.Fatal("expected content policy error")
	}
	llmErr, ok := err.(*Error)
	if !ok || llmErr.Code != "CONTENT_FILTERED" {
		t.Fatalf("expected CONTENT_FILTERED, got %v", err)
	}
}

func TestClientInlinesAudioAndVideoAsImageURL(t *testing.T) {
	var capturedBody map[string]any
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&capturedBody)
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = fmt.Fprint(w, "data: {\"choices\":[{\"delta\":{\"content\":\"ok\"}}]}\n\ndata: [DONE]\n\n")
	}))
	defer srv.Close()

	dir := t.TempDir()
	wav := filepath.Join(dir, "voice.wav")
	_ = os.WriteFile(wav, []byte("RIFF\x00\x00\x00\x00WAVEfmt "), 0o644)
	mp4 := filepath.Join(dir, "clip.mp4")
	_ = os.WriteFile(mp4, []byte("\x00\x00\x00\x18ftypisom"), 0o644)

	cli := NewClient(srv.URL, "k", "", 5*time.Second, 5*time.Second, 0)
	if _, err := cli.Chat(context.Background(), ChatRequest{
		Model: "m",
		Messages: []Message{{
			Role: "user",
			Content: []ContentPart{
				{Type: "text", Text: "听听看看"},
				{Type: "input_audio", InputAudio: &InputAudio{Data: wav}},
				{Type: "input_video", InputVideo: &InputVideo{Data: mp4}},
			},
		}},
	}); err != nil {
		t.Fatalf("Chat failed: %v", err)
	}

	raw, _ := json.Marshal(capturedBody)
	for _, want := range []string{"data:audio/wav;base64,", "data:video/mp4;base64,"} {
		if !strings.Contains(string(raw), want) {
			t.Fatalf("expected wire body to contain %q, got: %s", want, raw)
		}
	}
	for _, unwanted := range []string{"input_audio", "input_video"} {
		if strings.Contains(string(raw), unwanted) {
			t.Fatalf("expected no %q part on the wire, got: %s", unwanted, raw)
		}
	}
}
