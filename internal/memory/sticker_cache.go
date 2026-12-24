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

// StickerCaptionCache persists SHA-256 content hash -> Chinese caption mappings.
// In sqlite mode it stores them in <dataDir>/sticker_captions.json; in dual mode it
// mirrors to both PostgreSQL and JSON; in postgres mode it persists directly to PostgreSQL
// while keeping an in-memory map for zero-DB-hit reads.
type StickerCaptionCache struct {
	path      string
	store     *Store
	writeJSON bool
	mu        sync.RWMutex
	data      map[string]string
}

// NewStickerCaptionCache loads an existing sticker_captions.json if present (legacy SQLite/file-only constructor).
func NewStickerCaptionCache(dataDir string) *StickerCaptionCache {
	return NewStickerCaptionCacheWithStore(dataDir, nil)
}

// NewStickerCaptionCacheWithStore loads sticker captions from JSON and/or the PostgreSQL Store.
func NewStickerCaptionCacheWithStore(dataDir string, store *Store) *StickerCaptionCache {
	mode := "sqlite"
	if store != nil {
		mode = store.Backend()
	}
	c := &StickerCaptionCache{
		path:      filepath.Join(dataDir, "sticker_captions.json"),
		store:     store,
		writeJSON: mode != "postgres",
		data:      make(map[string]string),
	}
	// Load local JSON first (as baseline in sqlite/dual, or fallback if PG is empty on first boot).
	if mode != "postgres" {
		if raw, err := os.ReadFile(c.path); err == nil {
			var parsed map[string]string
			if err := json.Unmarshal(raw, &parsed); err == nil {
				for k, v := range parsed {
					k = strings.TrimSpace(k)
					v = strings.TrimSpace(v)
					if k != "" && v != "" {
						c.data[k] = v
					}
				}
			}
		}
	}
	// Merge DB-stored captions when PG is enabled (PG wins on conflict in postgres/dual read_backend=postgres).
	if store != nil && store.PGPool() != nil {
		if rows, err := store.LoadStickerCaptions(); err == nil {
			for k, v := range rows {
				if mode == "postgres" || store.ReadBackend() == "postgres" || c.data[k] == "" {
					c.data[k] = v
				}
			}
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

// Set stores a caption for hash and persists it to PG and/or sticker_captions.json.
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
	var payload []byte
	var err error
	if c.writeJSON && c.path != "" {
		payload, err = json.Marshal(c.data)
	}
	c.mu.Unlock()

	if c.store != nil && c.store.PGPool() != nil {
		_ = c.store.UpsertStickerCaption(hash, caption)
	}
	if !c.writeJSON || err != nil || c.path == "" {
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
