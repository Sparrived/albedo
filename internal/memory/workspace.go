package memory

import (
	"fmt"
	"io/fs"
	"math/rand"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

// Subscription defines one RSS/Atom/GitHub feed the being follows on her own.
type Subscription struct {
	Name string   `yaml:"name"`
	URL  string   `yaml:"url"`
	Tags []string `yaml:"tags,omitempty"`
}

type subscriptionsFile struct {
	Subscriptions []Subscription `yaml:"subscriptions"`
}

// LoadSubscriptions reads memory/subscriptions.yaml (returns empty slice if absent).
func (w *Workspace) LoadSubscriptions() ([]Subscription, error) {
	path := filepath.Join(w.DataDir, "memory", "subscriptions.yaml")
	raw, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var doc subscriptionsFile
	if err := yaml.Unmarshal(raw, &doc); err != nil {
		return nil, err
	}
	return doc.Subscriptions, nil
}

// SaveSubscriptions atomically persists memory/subscriptions.yaml.
func (w *Workspace) SaveSubscriptions(subs []Subscription) error {
	raw, err := yaml.Marshal(subscriptionsFile{Subscriptions: subs})
	if err != nil {
		return err
	}
	return w.WriteNote("memory/subscriptions.yaml", string(raw), false)
}

// Workspace manages a Being's transparent Markdown memory files and home overview.
type Workspace struct {
	DataDir string
	HomeDir string
}

// NewWorkspace ensures required directories exist and returns a Workspace.
func NewWorkspace(dataDir, homeDir string) (*Workspace, error) {
	for _, dir := range []string{
		dataDir,
		filepath.Join(dataDir, "memory"),
		filepath.Join(dataDir, "memory", "people"),
		filepath.Join(dataDir, "skills"),
		filepath.Join(dataDir, "assets", "stickers"),
		filepath.Join(dataDir, "media_cache"),
		homeDir,
	} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			return nil, fmt.Errorf("create dir %s: %w", dir, err)
		}
	}
	return &Workspace{DataDir: dataDir, HomeDir: homeDir}, nil
}

// ReadSoul returns the contents of SOUL.md.
func (w *Workspace) ReadSoul() string {
	b, err := os.ReadFile(filepath.Join(w.DataDir, "SOUL.md"))
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

// ReadCoreMemory returns MEMORY.md truncated safely to maxChars runes if needed.
func (w *Workspace) ReadCoreMemory(maxChars int) string {
	b, err := os.ReadFile(filepath.Join(w.DataDir, "MEMORY.md"))
	if err != nil {
		return ""
	}
	text := strings.TrimSpace(string(b))
	if maxChars > 0 {
		runes := []rune(text)
		if len(runes) > maxChars {
			text = string(runes[:maxChars]) + "\n...(MEMORY.md 过长已截断，建议整理精简)"
		}
	}
	return text
}

// ResolveMemoryPath validates a relative path inside MEMORY.md, memory/, or skills/.
func (w *Workspace) ResolveMemoryPath(rel string) (string, error) {
	cleaned := filepath.Clean(strings.TrimSpace(rel))
	if cleaned == "" || cleaned == "." || filepath.IsAbs(cleaned) || strings.HasPrefix(cleaned, "..") {
		return "", fmt.Errorf("invalid memory path %q", rel)
	}
	slash := filepath.ToSlash(cleaned)
	allowed := slash == "MEMORY.md" ||
		strings.HasPrefix(slash, "memory/") ||
		strings.HasPrefix(slash, "skills/")
	if !allowed {
		return "", fmt.Errorf("path %q must be MEMORY.md, memory/*, or skills/*", rel)
	}
	full := filepath.Join(w.DataDir, cleaned)
	absData, _ := filepath.Abs(w.DataDir)
	absFull, _ := filepath.Abs(full)
	if !strings.HasPrefix(absFull, absData+string(filepath.Separator)) {
		return "", fmt.Errorf("path escapes workspace: %q", rel)
	}
	return full, nil
}

// ReadNote reads MEMORY.md, memory/*, or skills/*.
func (w *Workspace) ReadNote(rel string) (string, error) {
	full, err := w.ResolveMemoryPath(rel)
	if err != nil {
		return "", err
	}
	b, err := os.ReadFile(full)
	if err != nil {
		return "", err
	}
	return string(b), nil
}

// WriteNote writes or appends atomically to MEMORY.md, memory/*, or skills/*.
func (w *Workspace) WriteNote(rel, content string, appendMode bool) error {
	full, err := w.ResolveMemoryPath(rel)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		return err
	}
	final := content
	if appendMode {
		if existing, err := os.ReadFile(full); err == nil && len(existing) > 0 {
			sep := "\n"
			if strings.HasSuffix(string(existing), "\n") {
				sep = ""
			}
			final = string(existing) + sep + content
		}
	}
	tmp := full + ".tmp"
	if err := os.WriteFile(tmp, []byte(final), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, full)
}

// ListNotes lists all Markdown/text files under MEMORY.md, memory/, and skills/.
func (w *Workspace) ListNotes() []string {
	var items []string
	if info, err := os.Stat(filepath.Join(w.DataDir, "MEMORY.md")); err == nil && !info.IsDir() {
		items = append(items, fmt.Sprintf("MEMORY.md (%dB)", info.Size()))
	}
	for _, sub := range []string{"memory", "skills"} {
		root := filepath.Join(w.DataDir, sub)
		_ = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() {
				return nil
			}
			rel, rerr := filepath.Rel(w.DataDir, path)
			if rerr != nil {
				return nil
			}
			size := int64(0)
			if info, ierr := d.Info(); ierr == nil {
				size = info.Size()
			}
			items = append(items, fmt.Sprintf("%s (%dB)", filepath.ToSlash(rel), size))
			return nil
		})
	}
	sort.Strings(items)
	return items
}

var stickerVariantSuffixRe = regexp.MustCompile(`__\d+$`)

// ListStickers groups sticker image files by emotion name (e.g. 开心__1.png & 开心__2.png -> "开心").
func (w *Workspace) ListStickers() map[string][]string {
	dir := filepath.Join(w.DataDir, "assets", "stickers")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	out := make(map[string][]string)
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		ext := strings.ToLower(filepath.Ext(e.Name()))
		switch ext {
		case ".png", ".jpg", ".jpeg", ".gif", ".webp":
			stem := strings.TrimSuffix(e.Name(), filepath.Ext(e.Name()))
			group := stickerVariantSuffixRe.ReplaceAllString(stem, "")
			if group == "" {
				group = stem
			}
			out[group] = append(out[group], filepath.Join(dir, e.Name()))
		}
	}
	for k := range out {
		sort.Strings(out[k])
	}
	return out
}

// PickSticker resolves a sticker name (grouped emotion name or exact variant stem) to one local path,
// picking randomly among variants when multiple exist.
func (w *Workspace) PickSticker(name string) (string, bool) {
	key := strings.TrimSpace(name)
	if key == "" {
		return "", false
	}
	catalog := w.ListStickers()
	if paths := catalog[key]; len(paths) > 0 {
		return paths[rand.Intn(len(paths))], true
	}
	// Fallback: exact stem or stripping variant suffix.
	normalized := stickerVariantSuffixRe.ReplaceAllString(key, "")
	if paths := catalog[normalized]; len(paths) > 0 {
		for _, p := range paths {
			stem := strings.TrimSuffix(filepath.Base(p), filepath.Ext(p))
			if stem == key {
				return p, true
			}
		}
		return paths[rand.Intn(len(paths))], true
	}
	return "", false
}

var skippedHomeDirs = map[string]bool{
	"node_modules":  true,
	"__pycache__":   true,
	"site-packages": true,
	"venv":          true,
	".venv":         true,
	"maid_venv":     true,
}

// HomeOverview returns a compact glance of recently touched files in $HOME.
func (w *Workspace) HomeOverview(now time.Time) string {
	entries, err := os.ReadDir(w.HomeDir)
	if err != nil || len(entries) == 0 {
		return ""
	}
	type fileRec struct {
		rel   string
		mtime time.Time
	}
	var recent []fileRec
	var dirs []string
	scanned := 0
	const maxScan = 5000

	for _, e := range entries {
		name := e.Name()
		if strings.HasPrefix(name, ".") || skippedHomeDirs[name] {
			continue
		}
		if e.IsDir() {
			dirs = append(dirs, name+"/")
		}
		full := filepath.Join(w.HomeDir, name)
		_ = filepath.WalkDir(full, func(path string, d fs.DirEntry, werr error) error {
			if werr != nil || scanned >= maxScan {
				return filepath.SkipAll
			}
			if d.IsDir() {
				if d.Name() != name && (strings.HasPrefix(d.Name(), ".") || skippedHomeDirs[d.Name()]) {
					return filepath.SkipDir
				}
				return nil
			}
			scanned++
			if info, ierr := d.Info(); ierr == nil {
				rel, _ := filepath.Rel(w.HomeDir, path)
				recent = append(recent, fileRec{rel: filepath.ToSlash(rel), mtime: info.ModTime()})
			}
			return nil
		})
	}
	sort.Slice(recent, func(i, j int) bool { return recent[i].mtime.After(recent[j].mtime) })
	if len(recent) > 8 {
		recent = recent[:8]
	}
	sort.Strings(dirs)
	if len(dirs) > 12 {
		dirs = dirs[:12]
	}
	var b strings.Builder
	if len(dirs) > 0 {
		b.WriteString("目录: " + strings.Join(dirs, ", "))
	}
	if len(recent) > 0 {
		if b.Len() > 0 {
			b.WriteString("\n")
		}
		b.WriteString("最近改动:")
		for _, r := range recent {
			b.WriteString(fmt.Sprintf("\n- ~/%s (%s)", r.rel, r.mtime.In(now.Location()).Format("01-02 15:04")))
		}
	}
	return b.String()
}
