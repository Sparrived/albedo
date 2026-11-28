package memory

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

// StickerCaptionCache persists SHA-256 content hash -> Chinese caption mappings in
// <dataDir>/sticker_captions.json (format-compatible with SiriusPulse's cache).
type StickerCaptionCache struct {
	path string
	mu   sync.RWMutex
	data map[string]string
}

// NewStickerCaptionCache loads an existing sticker_captions.json if present.
func NewStickerCaptionCache(dataDir string) *StickerCaptionCache {
	c := &StickerCaptionCache{
		path: filepath.Join(dataDir, "sticker_captions.json"),
		data: make(map[string]string),
	}
	raw, err := os.ReadFile(c.path)
	if err != nil {
		return c
	}
	var parsed map[string]string
	if err := json.Unmarshal(raw, &parsed); err != nil {
		return c
	}
	for k, v := range parsed {
		k = strings.TrimSpace(k)
		v = strings.TrimSpace(v)
		if k != "" && v != "" {
			c.data[k] = v
		}
	}
	return c
}

// Get returns the cached caption for a content hash, or "".
func (c *StickerCaptionCache) Get(hash string) string {
	if c == nil || hash == "" {
		return ""
	}
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.data[hash]
}

// Set stores a caption for hash and atomically flushes sticker_captions.json.
func (c *StickerCaptionCache) Set(hash, caption string) {
	if c == nil {
		return
	}
	hash = strings.TrimSpace(hash)
	caption = strings.TrimSpace(caption)
	if hash == "" || caption == "" {
		return
	}
	c.mu.Lock()
	c.data[hash] = caption
	payload, err := json.Marshal(c.data)
	c.mu.Unlock()
	if err != nil || c.path == "" {
		return
	}
	_ = os.MkdirAll(filepath.Dir(c.path), 0o755)
	tmp := c.path + ".tmp"
	if err := os.WriteFile(tmp, payload, 0o644); err == nil {
		_ = os.Rename(tmp, c.path)
	}
}

// HashFileSHA256 returns the lowercase hex SHA-256 digest of a local file's contents.
func HashFileSHA256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
