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
		filepath.Join(dataDir, "assets", "portraits"),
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

// ReadMindOnly returns memory/mind.md (truncated cleanly to maxChars runes) if present and non-empty.
// Does not fall back to legacy memory/ongoing.md so casual chat turns stay lean until mind.md is authored.
func (w *Workspace) ReadMindOnly(maxChars int) string {
	b, err := os.ReadFile(filepath.Join(w.DataDir, "memory", "mind.md"))
	if err != nil {
		return ""
	}
	text := strings.TrimSpace(string(b))
	if text == "" {
		return ""
	}
	if maxChars > 0 {
		runes := []rune(text)
		if len(runes) > maxChars {
			text = string(runes[:maxChars]) + "\n...（惦记本较长已截断，建议划掉已完成或不再挂念的条目保持精简）"
		}
	}
	return text
}

// ReadMind returns the being's lightweight self-authored intentions/working-mind note
// (memory/mind.md, falling back to legacy memory/ongoing.md if mind.md does not exist yet),
// truncated cleanly to maxChars runes. Returns ("", "") when neither has content.
func (w *Workspace) ReadMind(maxChars int) (content string, source string) {
	candidates := []string{"memory/mind.md", "memory/ongoing.md"}
	for _, rel := range candidates {
		b, err := os.ReadFile(filepath.Join(w.DataDir, filepath.FromSlash(rel)))
		if err != nil {
			continue
		}
		text := strings.TrimSpace(string(b))
		if text == "" {
			continue
		}
		if maxChars > 0 {
			runes := []rune(text)
			if len(runes) > maxChars {
				text = string(runes[:maxChars]) + "\n...（惦记本较长已截断，建议划掉已完成或不再挂念的条目保持精简）"
			}
		}
		return text, rel
	}
	return "", ""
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

// ListPortraits returns character_name -> sorted local portrait reference paths.
// Scans assets/portraits/<character>/*, assets/portraits/<name>.<ext>, and
// legacy top-level assets/yuebai_*.<ext> (grouped under "月白").
func (w *Workspace) ListPortraits() map[string][]string {
	out := make(map[string][]string)
	isImg := func(name string) bool {
		switch strings.ToLower(filepath.Ext(name)) {
		case ".png", ".jpg", ".jpeg", ".webp":
			return true
		default:
			return false
		}
	}

	// 1. Structured portraits directory: assets/portraits/<character>/* or assets/portraits/<name>.png
	pDir := filepath.Join(w.DataDir, "assets", "portraits")
	if entries, err := os.ReadDir(pDir); err == nil {
		for _, e := range entries {
			if strings.HasPrefix(e.Name(), ".") {
				continue
			}
			full := filepath.Join(pDir, e.Name())
			if e.IsDir() {
				if sub, serr := os.ReadDir(full); serr == nil {
					for _, f := range sub {
						if !f.IsDir() && isImg(f.Name()) {
							out[e.Name()] = append(out[e.Name()], filepath.Join(full, f.Name()))
						}
					}
				}
			} else if isImg(e.Name()) {
				stem := strings.TrimSuffix(e.Name(), filepath.Ext(e.Name()))
				out[stem] = append(out[stem], full)
			}
		}
	}

	// 2. Legacy top-level yuebai turnaround sheets under assets/
	aDir := filepath.Join(w.DataDir, "assets")
	if entries, err := os.ReadDir(aDir); err == nil {
		for _, e := range entries {
			if e.IsDir() || !isImg(e.Name()) {
				continue
			}
			lower := strings.ToLower(e.Name())
			if strings.HasPrefix(lower, "yuebai_") || strings.HasPrefix(lower, "sirius_") {
				out["月白"] = append(out["月白"], filepath.Join(aDir, e.Name()))
			}
		}
	}

	for k := range out {
		sort.Strings(out[k])
	}
	return out
}

// SavePortrait copies an existing local image into assets/portraits/<character>/ for future generation consistency.
func (w *Workspace) SavePortrait(character, srcPath string) (string, error) {
	char := strings.TrimSpace(character)
	if char == "" || strings.ContainsAny(char, `/\..`) {
		return "", fmt.Errorf("无效的人物名: %q", character)
	}
	raw, err := os.ReadFile(srcPath)
	if err != nil {
		return "", err
	}
	ext := strings.ToLower(filepath.Ext(srcPath))
	if ext == "" {
		ext = ".png"
	}
	dir := filepath.Join(w.DataDir, "assets", "portraits", char)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	name := fmt.Sprintf("ref_%s%s", time.Now().Format("20060102_150405"), ext)
	dst := filepath.Join(dir, name)
	if err := os.WriteFile(dst, raw, 0o644); err != nil {
		return "", err
	}
	return dst, nil
}

type portraitAliasesFile struct {
	Aliases map[string][]string `yaml:"aliases"`
}

var (
	portraitParenRe   = regexp.MustCompile(`(?:\s*[（(][^()（）]*[）)])+$`)
	portraitBotPfxRe  = regexp.MustCompile(`(?i)^bot[\s_-]+`)
	portraitCompactRe = regexp.MustCompile(`[\s_\-·・.]+`)
)

func normalizePortraitAliasKey(s string) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return ""
	}
	s = portraitBotPfxRe.ReplaceAllString(s, "")
	if stripped := strings.TrimSpace(portraitParenRe.ReplaceAllString(s, "")); stripped != "" {
		s = stripped
	}
	return strings.ToLower(strings.TrimSpace(s))
}

func compactPortraitKey(s string) string {
	return portraitCompactRe.ReplaceAllString(normalizePortraitAliasKey(s), "")
}

// PortraitAliases loads assets/portraits/aliases.yaml (hot-reloaded) and returns
// canonical_character -> deduplicated list of aliases whose canonical key exists in ListPortraits().
// Supports either:
//
//	aliases:
//	  遇健_女版: ["轩宝", "2364852749"]
//
// or a flat YAML map of alias -> canonical_key.
func (w *Workspace) PortraitAliases() map[string][]string {
	catalog := w.ListPortraits()
	if len(catalog) == 0 {
		return nil
	}
	return w.portraitAliasesForCatalog(catalog)
}

func (w *Workspace) portraitAliasesForCatalog(catalog map[string][]string) map[string][]string {
	path := filepath.Join(w.DataDir, "assets", "portraits", "aliases.yaml")
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	canonicalLower := make(map[string]string, len(catalog))
	for k := range catalog {
		canonicalLower[strings.ToLower(k)] = k
	}
	resolveCanon := func(rawCanon string) (string, bool) {
		c := strings.TrimSpace(rawCanon)
		if c == "" {
			return "", false
		}
		if _, ok := catalog[c]; ok {
			return c, true
		}
		if exact, ok := canonicalLower[strings.ToLower(c)]; ok {
			return exact, true
		}
		return "", false
	}

	out := make(map[string][]string)
	seen := make(map[string]map[string]bool)
	add := func(canon, alias string) {
		alias = strings.TrimSpace(alias)
		if alias == "" || strings.EqualFold(alias, canon) {
			return
		}
		if seen[canon] == nil {
			seen[canon] = make(map[string]bool)
		}
		lk := strings.ToLower(alias)
		if seen[canon][lk] {
			return
		}
		seen[canon][lk] = true
		out[canon] = append(out[canon], alias)
	}

	var structured portraitAliasesFile
	if err := yaml.Unmarshal(raw, &structured); err == nil && len(structured.Aliases) > 0 {
		for rawCanon, list := range structured.Aliases {
			canon, ok := resolveCanon(rawCanon)
			if !ok {
				continue
			}
			for _, al := range list {
				add(canon, al)
			}
		}
		return out
	}

	var flat map[string]string
	if err := yaml.Unmarshal(raw, &flat); err == nil && len(flat) > 0 {
		for al, rawCanon := range flat {
			canon, ok := resolveCanon(rawCanon)
			if !ok {
				continue
			}
			add(canon, al)
		}
	}
	return out
}

// ResolvePortrait resolves a character name, nickname, QQ ID, or group card
// (e.g. "轩宝", "狐狐", "BOT yuki（池宇健开发）") to its canonical portrait key and paths.
func (w *Workspace) ResolvePortrait(query string) (canonical string, paths []string, viaAlias bool, ok bool) {
	q := strings.TrimSpace(query)
	if q == "" {
		return "", nil, false, false
	}
	catalog := w.ListPortraits()
	if len(catalog) == 0 {
		return "", nil, false, false
	}
	if p := catalog[q]; len(p) > 0 {
		return q, p, false, true
	}
	for k, p := range catalog {
		if strings.EqualFold(k, q) {
			return k, p, false, true
		}
	}

	qNorm := normalizePortraitAliasKey(q)
	qCompact := compactPortraitKey(q)
	aliases := w.portraitAliasesForCatalog(catalog)

	// Exact / case-insensitive alias match first, then normalized alias match.
	aliasMatch := func(normOnly bool) (string, []string, bool) {
		canons := make([]string, 0, len(aliases))
		for k := range aliases {
			canons = append(canons, k)
		}
		sort.Strings(canons)
		for _, canon := range canons {
			for _, al := range aliases[canon] {
				if !normOnly {
					if strings.EqualFold(al, q) {
						return canon, catalog[canon], true
					}
				} else {
					alNorm := normalizePortraitAliasKey(al)
					if (qNorm != "" && alNorm == qNorm) || (qCompact != "" && compactPortraitKey(al) == qCompact) {
						return canon, catalog[canon], true
					}
				}
			}
		}
		return "", nil, false
	}
	if canon, p, found := aliasMatch(false); found {
		return canon, p, true, true
	}
	if canon, p, found := aliasMatch(true); found {
		return canon, p, true, true
	}

	// Finally, normalized match against canonical keys (handles "BOT yuki（池宇健开发）" or "遇健女版").
	keys := make([]string, 0, len(catalog))
	for k := range catalog {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		if qNorm != "" && normalizePortraitAliasKey(k) == qNorm {
			return k, catalog[k], !strings.EqualFold(k, q), true
		}
	}
	for _, k := range keys {
		if qCompact != "" && compactPortraitKey(k) == qCompact {
			return k, catalog[k], !strings.EqualFold(k, q), true
		}
	}
	return "", nil, false, false
}

// FormatPortraitIndex returns a compact one-line portrait catalog with top alias hints
// so prompts stay short while letting the model pass either canonical keys or aliases directly.
func (w *Workspace) FormatPortraitIndex() string {
	catalog := w.ListPortraits()
	if len(catalog) == 0 {
		return ""
	}
	aliases := w.portraitAliasesForCatalog(catalog)
	keys := make([]string, 0, len(catalog))
	for k := range catalog {
		keys = append(keys, k)
	}
	sort.Strings(keys)

	parts := make([]string, 0, len(keys))
	for _, k := range keys {
		als := aliases[k]
		if len(als) == 0 {
			parts = append(parts, k)
			continue
		}
		var shown []string
		for _, a := range als {
			if isAllDigits(a) {
				continue
			}
			shown = append(shown, a)
			if len(shown) >= 2 {
				break
			}
		}
		if len(shown) > 0 {
			parts = append(parts, fmt.Sprintf("%s(%s)", k, strings.Join(shown, "/")))
		} else {
			parts = append(parts, k)
		}
	}
	return strings.Join(parts, "、")
}

func isAllDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

// SavePortraitAlias appends an alias -> canonical portrait mapping into assets/portraits/aliases.yaml.
func (w *Workspace) SavePortraitAlias(alias, canonical string) error {
	al := strings.TrimSpace(alias)
	canon := strings.TrimSpace(canonical)
	if al == "" || canon == "" {
		return fmt.Errorf("alias 和 character 不能为空")
	}
	catalog := w.ListPortraits()
	resolvedCanon := ""
	if _, ok := catalog[canon]; ok {
		resolvedCanon = canon
	} else {
		for k := range catalog {
			if strings.EqualFold(k, canon) {
				resolvedCanon = k
				break
			}
		}
	}
	if resolvedCanon == "" {
		return fmt.Errorf("立绘库中不存在标准键 %q", canonical)
	}
	all := w.portraitAliasesForCatalog(catalog)
	if all == nil {
		all = make(map[string][]string)
	}
	for _, existing := range all[resolvedCanon] {
		if strings.EqualFold(existing, al) {
			return nil
		}
	}
	all[resolvedCanon] = append(all[resolvedCanon], al)
	dir := filepath.Join(w.DataDir, "assets", "portraits")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	raw, err := yaml.Marshal(portraitAliasesFile{Aliases: all})
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(dir, "aliases.yaml"), raw, 0o644)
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
