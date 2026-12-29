package llm

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"mime/multipart"
	"net"
	"net/http"
	"net/textproto"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const (
	chatCompletionsPath  = "/v1/chat/completions"
	imageGenerationsPath = "/v1/images/generations"
	imageEditsPath       = "/v1/images/edits"
	maxErrorBodyBytes    = 1 << 20
	imageUserAgent       = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)

// Client is a native Go AMKR client with SSE chunk-silence watchdog, local image
// inlining, and image generation/editing support.
type Client struct {
	BaseURL      string
	APIKey       string
	Workspace    string
	ChunkTimeout time.Duration
	ImageTimeout time.Duration
	MaxRetries   int
	HTTPClient   *http.Client
	Logger       *slog.Logger
}

// NewClient creates an AMKR client. HTTPClient.Timeout is intentionally 0 so
// streaming calls use per-chunk silence timeouts instead of total timeouts.
func NewClient(baseURL, apiKey, workspace string, chunkTimeout, imageTimeout time.Duration, maxRetries int) *Client {
	if chunkTimeout <= 0 {
		chunkTimeout = 90 * time.Second
	}
	if imageTimeout <= 0 {
		imageTimeout = 180 * time.Second
	}
	if maxRetries < 0 {
		maxRetries = 0
	}
	return &Client{
		BaseURL:      strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		APIKey:       strings.TrimSpace(apiKey),
		Workspace:    strings.TrimSpace(workspace),
		ChunkTimeout: chunkTimeout,
		ImageTimeout: imageTimeout,
		MaxRetries:   maxRetries,
		HTTPClient:   &http.Client{Transport: newPreferIPv4Transport()},
	}
}

// newPreferIPv4Transport clones http.DefaultTransport with shorter TCP keepalives (15s)
// and IPv4-first dialing (falling back to IPv6 automatically for IPv6-only hosts or
// explicit IPv6 literals). This avoids severe cross-border IPv6 packet loss / TCP resets
// on dual-stack hosts while preserving full IPv6 compatibility.
func newPreferIPv4Transport() *http.Transport {
	base, ok := http.DefaultTransport.(*http.Transport)
	var tr *http.Transport
	if ok {
		tr = base.Clone()
	} else {
		tr = &http.Transport{
			Proxy:                 http.ProxyFromEnvironment,
			ForceAttemptHTTP2:     true,
			MaxIdleConns:          100,
			IdleConnTimeout:       90 * time.Second,
			TLSHandshakeTimeout:   10 * time.Second,
			ExpectContinueTimeout: 1 * time.Second,
		}
	}
	dialer := &net.Dialer{
		Timeout:   20 * time.Second,
		KeepAlive: 15 * time.Second,
	}
	tr.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
		if network == "tcp" || network == "" {
			host, _, err := net.SplitHostPort(addr)
			if err == nil {
				if ip := net.ParseIP(host); ip != nil && ip.To4() == nil {
					return dialer.DialContext(ctx, "tcp6", addr)
				}
			}
			conn, err := dialer.DialContext(ctx, "tcp4", addr)
			if err == nil {
				return conn, nil
			}
			return dialer.DialContext(ctx, "tcp6", addr)
		}
		return dialer.DialContext(ctx, network, addr)
	}
	return tr
}

// Chat sends one streaming chat completion request to AMKR with retries on transient errors.
func (c *Client) Chat(ctx context.Context, req ChatRequest) (*ChatResult, error) {
	var lastErr error
	for attempt := 0; attempt <= c.MaxRetries; attempt++ {
		if attempt > 0 {
			if c.Logger != nil {
				c.Logger.Warn("llm chat retrying", "model", req.Model, "attempt", attempt, "err", lastErr)
			}
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-time.After(time.Duration(attempt) * 800 * time.Millisecond):
			}
		}
		res, err := c.chatOnce(ctx, req)
		if err == nil {
			return res, nil
		}
		lastErr = err
		var llmErr *Error
		if !errors.As(err, &llmErr) || !llmErr.Retryable {
			return nil, err
		}
	}
	return nil, lastErr
}

func (c *Client) chatOnce(ctx context.Context, req ChatRequest) (*ChatResult, error) {
	payload, err := buildChatPayload(req)
	if err != nil {
		return nil, &Error{Code: "REQUEST_BUILD", Message: err.Error()}
	}

	reqCtx, cancel := context.WithCancel(ctx)
	defer cancel()

	httpReq, err := http.NewRequestWithContext(reqCtx, http.MethodPost, c.BaseURL+chatCompletionsPath, bytes.NewReader(payload))
	if err != nil {
		return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
	}
	httpReq.Header.Set("Content-Type", "application/json")
	if c.APIKey != "" {
		httpReq.Header.Set("Authorization", "Bearer "+c.APIKey)
	}
	if c.Workspace != "" {
		httpReq.Header.Set("X-AMKR-Workspace", c.Workspace)
	}
	if key := strings.TrimSpace(req.PromptCacheKey); key != "" {
		httpReq.Header.Set("X-AMKR-Session", key)
		httpReq.Header.Set("X-Session-Id", key)
	}

	wd := newWatchdog(c.ChunkTimeout, cancel)
	defer wd.stop()
	started := time.Now()

	resp, err := c.HTTPClient.Do(httpReq)
	if err != nil {
		if wd.fired() {
			return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("stream silent for %s", c.ChunkTimeout), Retryable: true}
		}
		return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
	}
	defer resp.Body.Close()

	body := &idleReader{ReadCloser: resp.Body, wd: wd}
	if resp.StatusCode >= 400 {
		raw, _ := io.ReadAll(io.LimitReader(body, maxErrorBodyBytes))
		return nil, statusToError(resp.StatusCode, string(raw))
	}

	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	var res *ChatResult
	if strings.Contains(ct, "text/event-stream") {
		res, err = aggregateSSE(body, req.OnDelta)
		if err != nil {
			if wd.fired() {
				return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("stream silent for %s", c.ChunkTimeout), Retryable: true}
			}
			var llmErr *Error
			if errors.As(err, &llmErr) {
				return nil, llmErr
			}
			return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
		}
	} else {
		raw, readErr := io.ReadAll(body)
		if readErr != nil {
			if wd.fired() {
				return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("read silent for %s", c.ChunkTimeout), Retryable: true}
			}
			return nil, &Error{Code: "CONNECTION", Message: readErr.Error(), Retryable: true}
		}
		res, err = parseJSONCompletion(raw, resp.StatusCode)
		if err != nil {
			return nil, err
		}
	}
	res.UpstreamMs = float64(time.Since(started).Milliseconds())
	return res, nil
}

// buildChatPayload builds an AMKR-compliant request body: stream=true, include_usage=true,
// no sampling parameters, and local image paths converted to base64 data URLs.
func buildChatPayload(req ChatRequest) ([]byte, error) {
	msgs := make([]Message, 0, len(req.Messages)+1)
	if strings.TrimSpace(req.SystemPrompt) != "" {
		msgs = append(msgs, Message{Role: "system", Content: req.SystemPrompt})
	}
	for _, m := range req.Messages {
		inlined, err := inlineLocalImages(m)
		if err != nil {
			return nil, err
		}
		msgs = append(msgs, inlined)
	}
	payload := map[string]any{
		"model":          req.Model,
		"messages":       msgs,
		"stream":         true,
		"stream_options": map[string]any{"include_usage": true},
	}
	if len(req.Tools) > 0 {
		payload["tools"] = req.Tools
	}
	if req.ToolChoice != nil {
		payload["tool_choice"] = req.ToolChoice
	}
	return json.Marshal(payload)
}

func inlineLocalImages(m Message) (Message, error) {
	parts, ok := m.Content.([]ContentPart)
	if !ok || len(parts) == 0 {
		return m, nil
	}
	copied := make([]ContentPart, 0, len(parts))
	for _, part := range parts {
		if part.Type == "image_url" && part.ImageURL != nil {
			u := strings.TrimSpace(part.ImageURL.URL)
			if u != "" && !strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://") && !strings.HasPrefix(u, "data:") {
				dataURL, err := fileToDataURL(u)
				if err != nil {
					if os.IsNotExist(err) {
						copied = append(copied, ContentPart{Type: "text", Text: fmt.Sprintf("（原图片文件已不存在：%s）", filepath.Base(u))})
						continue
					}
					return m, fmt.Errorf("inline image %s: %w", u, err)
				}
				part.ImageURL = &ImageURL{URL: dataURL}
			}
			copied = append(copied, part)
		} else if part.Type == "input_audio" && part.InputAudio != nil {
			raw := strings.TrimSpace(part.InputAudio.Data)
			if raw == "" {
				continue
			}
			var b64 string
			fmtName := normalizeAudioFormat(part.InputAudio.Format)
			if st, err := os.Stat(raw); err == nil && !st.IsDir() {
				b, rerr := os.ReadFile(raw)
				if rerr != nil {
					return m, fmt.Errorf("inline audio %s: %w", raw, rerr)
				}
				if fmtName == "" {
					fmtName = detectAudioFormat(b, raw)
				}
				b64 = base64.StdEncoding.EncodeToString(b)
			} else if os.IsNotExist(err) && looksLikeAudioPath(raw) {
				copied = append(copied, ContentPart{Type: "text", Text: fmt.Sprintf("（原音频文件已不存在：%s）", filepath.Base(raw))})
				continue
			} else {
				if fmtName == "" {
					fmtName = "wav"
				}
				b64 = raw
			}
			copied = append(copied, ContentPart{
				Type: "input_audio",
				InputAudio: &InputAudio{
					Data:   b64,
					Format: fmtName,
				},
			})
		} else if part.Type == "input_video" && part.InputVideo != nil {
			raw := strings.TrimSpace(part.InputVideo.Data)
			if raw == "" {
				continue
			}
			expanded, err := expandVideoToParts(raw)
			if err != nil {
				return m, err
			}
			copied = append(copied, expanded...)
		} else {
			copied = append(copied, part)
		}
	}
	m.Content = copied
	return m, nil
}

func normalizeAudioFormat(format string) string {
	switch strings.ToLower(strings.TrimSpace(format)) {
	case "":
		return ""
	case "mp3", "mpeg", "audio/mpeg", "audio/mp3":
		return "mp3"
	case "wav", "wave", "audio/wav", "audio/x-wav", "audio/wave":
		return "wav"
	default:
		return strings.ToLower(strings.TrimSpace(format))
	}
}

func looksLikeAudioPath(raw string) bool {
	if len(raw) == 0 || len(raw) > 512 || strings.ContainsAny(raw, "\r\n") {
		return false
	}
	switch strings.ToLower(filepath.Ext(raw)) {
	case ".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".amr", ".opus", ".silk", ".wma":
		return true
	default:
		return false
	}
}

func detectAudioFormat(data []byte, path string) string {
	if len(data) >= 12 && bytes.HasPrefix(data, []byte("RIFF")) && bytes.Equal(data[8:12], []byte("WAVE")) {
		return "wav"
	}
	if len(data) >= 3 && (bytes.HasPrefix(data, []byte("ID3")) || (data[0] == 0xFF && (data[1]&0xE0) == 0xE0)) {
		return "mp3"
	}
	switch strings.ToLower(filepath.Ext(path)) {
	case ".mp3":
		return "mp3"
	default:
		return "wav"
	}
}

func fileToDataURL(path string) (string, error) {
	data, mime, err := CompressImageForAPI(path, 1280, 512*1024, 85)
	if err != nil {
		return "", err
	}
	return "data:" + mime + ";base64," + base64.StdEncoding.EncodeToString(data), nil
}

func detectImageMIME(data []byte, path string) string {
	if len(data) >= 4 {
		if bytes.HasPrefix(data, []byte{0x89, 'P', 'N', 'G'}) {
			return "image/png"
		}
		if bytes.HasPrefix(data, []byte{0xFF, 0xD8, 0xFF}) {
			return "image/jpeg"
		}
		if bytes.HasPrefix(data, []byte("GIF8")) {
			return "image/gif"
		}
		if len(data) >= 12 && bytes.HasPrefix(data, []byte("RIFF")) && bytes.Equal(data[8:12], []byte("WEBP")) {
			return "image/webp"
		}
	}
	switch strings.ToLower(filepath.Ext(path)) {
	case ".jpg", ".jpeg":
		return "image/jpeg"
	case ".gif":
		return "image/gif"
	case ".webp":
		return "image/webp"
	default:
		return "image/png"
	}
}

// GenerateImage calls AMKR /v1/images/generations or /v1/images/edits (with JSON fallback).
// If optional Size/Quality parameters are rejected by the upstream backend (HTTP 400/422),
// it automatically retries once with default parameters and sets ParamsFallback=true.
func (c *Client) GenerateImage(ctx context.Context, req ImageRequest) (*ImageResult, error) {
	req.Size = strings.TrimSpace(req.Size)
	req.Quality = strings.TrimSpace(req.Quality)

	res, err := c.generateImageOnce(ctx, req)
	if err == nil {
		return res, nil
	}
	if req.Size != "" || req.Quality != "" {
		var llmErr *Error
		if errors.As(err, &llmErr) && (llmErr.StatusCode == http.StatusBadRequest || llmErr.StatusCode == http.StatusUnprocessableEntity) {
			fallbackReq := req
			fallbackReq.Size = ""
			fallbackReq.Quality = ""
			if fres, ferr := c.generateImageOnce(ctx, fallbackReq); ferr == nil {
				fres.ParamsFallback = true
				return fres, nil
			}
		}
	}
	return nil, err
}

func (c *Client) imageBodyIdleTimeout() time.Duration {
	const defaultIdle = 45 * time.Second
	if c.ImageTimeout > 0 && c.ImageTimeout < defaultIdle {
		return c.ImageTimeout
	}
	return defaultIdle
}

func (c *Client) generateImageOnce(ctx context.Context, req ImageRequest) (*ImageResult, error) {
	// Two-phase timeout:
	// 1) Waiting for upstream generation & HTTP response headers uses c.ImageTimeout.
	// 2) Once headers arrive, reading the (potentially multi-MB b64_json) response body
	//    or downloading item.URL switches to an active per-chunk idle watchdog so a slow
	//    cross-border download that is actively receiving bytes is never killed at 99%.
	reqCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	wd := newWatchdog(c.ImageTimeout, cancel)
	defer wd.stop()
	started := time.Now()

	var resp *http.Response
	var endpoint string
	var err error

	if len(req.ReferencePaths) == 0 {
		payload := map[string]string{"model": req.Model, "prompt": req.Prompt}
		if req.Size != "" {
			payload["size"] = req.Size
		}
		if req.Quality != "" {
			payload["quality"] = req.Quality
		}
		body, _ := json.Marshal(payload)
		resp, err = c.postImage(reqCtx, c.BaseURL+imageGenerationsPath, bytes.NewReader(body), "application/json")
		endpoint = "generations"
	} else {
		form, ct, ferr := buildEditMultipart(req)
		if ferr != nil {
			return nil, ferr
		}
		resp, err = c.postImage(reqCtx, c.BaseURL+imageEditsPath, form, ct)
		endpoint = "edits"
		if err == nil && resp.StatusCode >= 400 && resp.StatusCode < 500 &&
			resp.StatusCode != http.StatusUnauthorized && resp.StatusCode != http.StatusForbidden &&
			resp.StatusCode != http.StatusRequestTimeout && resp.StatusCode != http.StatusTooManyRequests {
			resp.Body.Close()
			jbody, jerr := buildEditJSON(req)
			if jerr != nil {
				return nil, jerr
			}
			wd.reset()
			resp, err = c.postImage(reqCtx, c.BaseURL+imageEditsPath, bytes.NewReader(jbody), "application/json")
			endpoint = "edits_json"
		}
	}
	if err != nil {
		if wd.fired() {
			return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("image generation timed out waiting for response headers after %s", c.ImageTimeout), Retryable: true}
		}
		return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
	}
	defer resp.Body.Close()

	bodyIdle := c.imageBodyIdleTimeout()
	wd.setTimeout(bodyIdle)
	raw, err := io.ReadAll(&idleReader{ReadCloser: resp.Body, wd: wd})
	if err != nil {
		if wd.fired() {
			return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("image response body stalled for %s", bodyIdle), Retryable: true}
		}
		return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
	}
	if resp.StatusCode >= 400 {
		return nil, statusToError(resp.StatusCode, string(raw))
	}

	var parsed struct {
		Data []struct {
			B64JSON string `json:"b64_json"`
			URL     string `json:"url"`
		} `json:"data"`
	}
	if err := json.Unmarshal(raw, &parsed); err != nil || len(parsed.Data) == 0 {
		return nil, &Error{Code: "INVALID_RESPONSE", Message: "invalid image response"}
	}
	item := parsed.Data[0]
	var imgBytes []byte
	if item.B64JSON != "" {
		imgBytes, err = base64.StdEncoding.DecodeString(item.B64JSON)
		if err != nil {
			return nil, &Error{Code: "INVALID_RESPONSE", Message: err.Error()}
		}
	} else if item.URL != "" {
		wd.setTimeout(bodyIdle)
		dlReq, err := http.NewRequestWithContext(reqCtx, http.MethodGet, item.URL, nil)
		if err != nil {
			return nil, err
		}
		dlReq.Header.Set("User-Agent", imageUserAgent)
		dlResp, err := c.HTTPClient.Do(dlReq)
		if err != nil {
			if wd.fired() {
				return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("image download timed out after %s", bodyIdle), Retryable: true}
			}
			return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
		}
		defer dlResp.Body.Close()
		wd.setTimeout(bodyIdle)
		imgBytes, err = io.ReadAll(&idleReader{ReadCloser: dlResp.Body, wd: wd})
		if err != nil {
			if wd.fired() {
				return nil, &Error{Code: "TIMEOUT", Message: fmt.Sprintf("image download stalled for %s", bodyIdle), Retryable: true}
			}
			return nil, &Error{Code: "CONNECTION", Message: err.Error(), Retryable: true}
		}
	} else {
		return nil, &Error{Code: "INVALID_RESPONSE", Message: "image response has neither b64_json nor url"}
	}

	return &ImageResult{
		Bytes:      imgBytes,
		MimeType:   detectImageMIME(imgBytes, item.URL),
		Endpoint:   endpoint,
		UpstreamMs: float64(time.Since(started).Milliseconds()),
	}, nil
}

func (c *Client) postImage(ctx context.Context, url string, body io.Reader, contentType string) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", contentType)
	req.Header.Set("User-Agent", imageUserAgent)
	if c.APIKey != "" {
		req.Header.Set("Authorization", "Bearer "+c.APIKey)
	}
	if c.Workspace != "" {
		req.Header.Set("X-AMKR-Workspace", c.Workspace)
	}
	return c.HTTPClient.Do(req)
}

func buildEditMultipart(req ImageRequest) (*bytes.Buffer, string, error) {
	buf := &bytes.Buffer{}
	w := multipart.NewWriter(buf)
	_ = w.WriteField("model", req.Model)
	_ = w.WriteField("prompt", req.Prompt)
	if req.Size != "" {
		_ = w.WriteField("size", req.Size)
	}
	if req.Quality != "" {
		_ = w.WriteField("quality", req.Quality)
	}
	for _, p := range req.ReferencePaths {
		data, mime, err := PrepareReferenceImageForEdit(p, 1280, 512*1024, 88)
		if err != nil {
			return nil, "", fmt.Errorf("read reference image %s: %w", p, err)
		}
		filename := filenameForImageMIME(filepath.Base(p), mime)
		hdr := make(textproto.MIMEHeader)
		hdr.Set("Content-Disposition", fmt.Sprintf("form-data; name=%q; filename=%q", "image", filename))
		hdr.Set("Content-Type", mime)
		part, err := w.CreatePart(hdr)
		if err != nil {
			return nil, "", err
		}
		if _, err := part.Write(data); err != nil {
			return nil, "", err
		}
	}
	if err := w.Close(); err != nil {
		return nil, "", err
	}
	return buf, w.FormDataContentType(), nil
}

func filenameForImageMIME(base, mime string) string {
	stem := strings.TrimSuffix(base, filepath.Ext(base))
	if stem == "" {
		stem = "image"
	}
	switch mime {
	case "image/jpeg":
		return stem + ".jpg"
	case "image/png":
		return stem + ".png"
	case "image/webp":
		return stem + ".webp"
	default:
		return base
	}
}

func buildEditJSON(req ImageRequest) ([]byte, error) {
	images := make([]map[string]string, 0, len(req.ReferencePaths))
	for _, p := range req.ReferencePaths {
		data, mime, err := PrepareReferenceImageForEdit(p, 1280, 512*1024, 88)
		if err != nil {
			return nil, err
		}
		durl := "data:" + mime + ";base64," + base64.StdEncoding.EncodeToString(data)
		images = append(images, map[string]string{"image_url": durl})
	}
	payload := map[string]any{
		"model":  req.Model,
		"prompt": req.Prompt,
		"images": images,
	}
	if req.Size != "" {
		payload["size"] = req.Size
	}
	if req.Quality != "" {
		payload["quality"] = req.Quality
	}
	return json.Marshal(payload)
}

func statusToError(status int, body string) error {
	retryable := status == http.StatusTooManyRequests || status == http.StatusRequestTimeout || status >= 500
	lowerBody := strings.ToLower(body)
	// Local AMKR quota holds / empty healthy pools explicitly warn that immediate retries keep failing.
	if (status == http.StatusTooManyRequests && strings.Contains(lowerBody, "model_limit_hold")) ||
		(status == http.StatusServiceUnavailable && strings.Contains(lowerBody, "no_healthy_account")) {
		retryable = false
	}
	code := "UPSTREAM_ERROR"
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		code = "AUTH_ERROR"
	} else if status == http.StatusTooManyRequests {
		code = "RATE_LIMITED"
	}
	if len(body) > 400 {
		body = body[:400]
	}
	return &Error{Code: code, Message: strings.TrimSpace(body), StatusCode: status, Retryable: retryable}
}

type watchdog struct {
	mu      sync.Mutex
	timeout time.Duration
	timer   *time.Timer
	tripped atomic.Bool
}

func newWatchdog(timeout time.Duration, cancel context.CancelFunc) *watchdog {
	w := &watchdog{timeout: timeout}
	w.timer = time.AfterFunc(timeout, func() {
		w.tripped.Store(true)
		cancel()
	})
	return w
}

func (w *watchdog) reset() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if !w.tripped.Load() {
		w.timer.Reset(w.timeout)
	}
}

func (w *watchdog) setTimeout(d time.Duration) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.timeout = d
	if !w.tripped.Load() {
		w.timer.Reset(d)
	}
}

func (w *watchdog) stop() {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.timer.Stop()
}

func (w *watchdog) fired() bool {
	return w.tripped.Load()
}

type idleReader struct {
	io.ReadCloser
	wd *watchdog
}

func (r *idleReader) Read(p []byte) (int, error) {
	n, err := r.ReadCloser.Read(p)
	if n > 0 {
		r.wd.reset()
	}
	return n, err
}
