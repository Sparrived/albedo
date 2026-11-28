package tools

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/draw"
	"image/jpeg"
	_ "image/png"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
)

const (
	videoCacheKeep       = 6
	maxDirectAudioSec    = 600.0 // up to 10 minutes mono 16kbps MP3 (~1.2 MB)
	maxSubtitleChars     = 4000
	defaultWatchFrames   = 16
	maxWatchFrames       = 24
)

var (
	bvIDRe         = regexp.MustCompile(`^BV[0-9A-Za-z]{8,14}$`)
	vttTimestampRe = regexp.MustCompile(`^\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s*-->`)
	subHTMLTagRe   = regexp.MustCompile(`<[^>]+>`)
)

type watchVideoTool struct{}

func (t *watchVideoTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name: "watch_video",
			Description: "快速看完一整个视频（支持 B 站 BV 号、b23.tv、B站/YouTube/抖音/小红书链接，或家目录 ~/...mp4 本地视频）：" +
				"自动下载低清流并缓存，提取元信息与字幕，均匀抽取 16~24 帧拼成 4x4/4x6 带时间戳故事板图，并附带完整压缩原声音频（10 分钟内全片直听，含台词、语气、笑声与 BGM）。" +
				"看长视频全片用它只需几秒，远比手机一段段录快；想精看某一段可传 start_sec + duration_sec。",
			Parameters: schema(map[string]any{
				"source":       map[string]any{"type": "string", "description": "视频链接（如 https://b23.tv/...）、B 站 BV 号（如 BV1xx...），或本地视频路径（如 ~/v.mp4）"},
				"start_sec":    map[string]any{"type": "number", "description": "可选：起始秒数（默认 0，从头看）"},
				"duration_sec": map[string]any{"type": "number", "description": "可选：只看指定长度的秒数（默认 0 表示看全片）"},
				"frames":       map[string]any{"type": "integer", "description": "故事板抽帧数，4~24（默认 16，即 4x4；长视频可传 24 拼 4x6）"},
				"include_audio": map[string]any{"type": "boolean", "description": "是否附带同步压缩原声音频直接聆听（默认 true）"},
			}, "source"),
		},
	}
}

func (t *watchVideoTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Source       string  `json:"source"`
		StartSec     float64 `json:"start_sec"`
		DurationSec  float64 `json:"duration_sec"`
		Frames       int     `json:"frames"`
		IncludeAudio *bool   `json:"include_audio"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Source) == "" {
		return core.ToolResult{Output: "source 不能为空（可传视频链接、BV 号或 ~/ 本地视频路径）", IsError: true}
	}

	ffmpegBin, err := exec.LookPath("ffmpeg")
	if err != nil {
		return core.ToolResult{Output: "当前环境未安装 ffmpeg，无法解析视频", IsError: true}
	}
	ffprobeBin, _ := exec.LookPath("ffprobe")

	frames := args.Frames
	if frames <= 0 {
		frames = defaultWatchFrames
	}
	if frames < 4 {
		frames = 4
	}
	if frames > maxWatchFrames {
		frames = maxWatchFrames
	}
	includeAudio := true
	if args.IncludeAudio != nil {
		includeAudio = *args.IncludeAudio
	}

	videoPath, meta, subText, err := resolveOrDownloadVideo(ctx, tc.Being.Config.HomeDir, args.Source)
	if err != nil {
		return core.ToolResult{Output: "获取视频失败: " + err.Error(), IsError: true}
	}

	totalDur := meta.Duration
	if totalDur <= 0 && ffprobeBin != "" {
		totalDur = probeVideoDuration(ctx, ffprobeBin, videoPath)
	}
	if totalDur <= 0 {
		totalDur = 60
	}

	start := args.StartSec
	if start < 0 {
		start = 0
	}
	if start >= totalDur {
		start = maxFloat(0, totalDur-5)
	}
	segDur := args.DurationSec
	if segDur <= 0 || start+segDur > totalDur {
		segDur = totalDur - start
	}
	if segDur < 1 {
		segDur = 1
	}

	outDir := filepath.Join(tc.Being.Config.HomeDir, "mcp_media")
	_ = os.MkdirAll(outDir, 0o755)
	ts := time.Now().UnixMilli()

	// 1. Extract evenly-spaced frames & stitch into one JPEG contact sheet.
	tmpDir, err := os.MkdirTemp("", "albedo_vframes_*")
	if err != nil {
		return core.ToolResult{Output: "创建临时目录失败: " + err.Error(), IsError: true}
	}
	defer os.RemoveAll(tmpDir)

	fps := float64(frames) / maxFloat(1.0, segDur)
	ffCtx, cancel := context.WithTimeout(ctx, 60*time.Second)
	defer cancel()
	framePattern := filepath.Join(tmpDir, "f_%03d.png")
	fCmd := exec.CommandContext(ffCtx, ffmpegBin,
		"-y", "-v", "error",
		"-ss", fmt.Sprintf("%.2f", start),
		"-t", fmt.Sprintf("%.2f", segDur),
		"-i", videoPath,
		"-vf", fmt.Sprintf("fps=%.5f,scale=320:-2", fps),
		"-vframes", strconv.Itoa(frames),
		framePattern,
	)
	var ffErr bytes.Buffer
	fCmd.Stderr = &ffErr
	if err := fCmd.Run(); err != nil {
		return core.ToolResult{Output: fmt.Sprintf("抽帧失败: %v (%s)", err, strings.TrimSpace(ffErr.String())), IsError: true}
	}

	matches, _ := filepath.Glob(filepath.Join(tmpDir, "f_*.png"))
	sort.Strings(matches)
	if len(matches) == 0 {
		return core.ToolResult{Output: "未能从视频中抽取到画面帧", IsError: true}
	}

	var tileImgs []timestampedFrame
	for i, p := range matches {
		f, oerr := os.Open(p)
		if oerr != nil {
			continue
		}
		img, _, derr := image.Decode(f)
		_ = f.Close()
		if derr != nil {
			continue
		}
		tSec := start + segDur*(float64(i)/maxFloat(1, float64(len(matches)-1)))
		if len(matches) == 1 {
			tSec = start
		}
		tileImgs = append(tileImgs, timestampedFrame{sec: tSec, img: img})
	}
	if len(tileImgs) == 0 {
		return core.ToolResult{Output: "视频帧解码失败", IsError: true}
	}

	boardBytes, cols, rows, err := stitchStoryboardJPEG(tileImgs, 78)
	if err != nil {
		return core.ToolResult{Output: "拼接故事板失败: " + err.Error(), IsError: true}
	}
	// Keep the multi-frame storyboard internal (for LLM vision only) so it is never accidentally sent to QQ,
	// while saving one crisp single frame under ~/mcp_media/ for clean sharing.
	boardDir := filepath.Join(os.TempDir(), "albedo_video_boards")
	_ = os.MkdirAll(boardDir, 0o755)
	boardName := fmt.Sprintf("video_%d.jpg", ts)
	boardPath := filepath.Join(boardDir, boardName)
	if err := os.WriteFile(boardPath, boardBytes, 0o644); err != nil {
		return core.ToolResult{Output: "保存故事板失败: " + err.Error(), IsError: true}
	}
	pruneVideoCache(boardDir, 20)

	var snapRel string
	var snapBuf bytes.Buffer
	if err := jpeg.Encode(&snapBuf, tileImgs[len(tileImgs)/2].img, &jpeg.Options{Quality: 85}); err == nil {
		snapName := fmt.Sprintf("video_snap_%d.jpg", ts)
		if werr := os.WriteFile(filepath.Join(outDir, snapName), snapBuf.Bytes(), 0o644); werr == nil {
			snapRel = "~/mcp_media/" + snapName
		}
	}

	// 2. Extract synchronized compressed MP3 audio (up to 10 minutes direct listening).
	var audioPaths []string
	var audioNote string
	if includeAudio {
		audioDur := segDur
		truncatedAudio := false
		if audioDur > maxDirectAudioSec {
			audioDur = maxDirectAudioSec
			truncatedAudio = true
		}
		bitrate := "24k"
		if audioDur > 180 {
			bitrate = "16k"
		}
		audioName := fmt.Sprintf("video_%d.mp3", ts)
		audioPath := filepath.Join(outDir, audioName)
		aCtx, aCancel := context.WithTimeout(ctx, 60*time.Second)
		defer aCancel()
		aCmd := exec.CommandContext(aCtx, ffmpegBin,
			"-y", "-v", "error",
			"-ss", fmt.Sprintf("%.2f", start),
			"-t", fmt.Sprintf("%.2f", audioDur),
			"-i", videoPath,
			"-vn", "-ac", "1", "-ar", "16000", "-b:a", bitrate,
			audioPath,
		)
		if err := aCmd.Run(); err == nil {
			if st, serr := os.Stat(audioPath); serr == nil && st.Size() > 1024 && st.Size() <= 4*1024*1024 {
				audioPaths = append(audioPaths, audioPath)
				audioNote = fmt.Sprintf("已附带同步原声音频 ~/mcp_media/%s（%d KB MP3，覆盖 %s~%s，可直接聆听台词/语气/BGM）",
					audioName, st.Size()/1024, fmtClock(start), fmtClock(start+audioDur))
				if truncatedAudio {
					audioNote += fmt.Sprintf("；视频超过 10 分钟，后续片段可传 start_sec=%.0f 继续听", start+audioDur)
				}
			} else {
				_ = os.Remove(audioPath)
			}
		}
	}

	var sb strings.Builder
	sb.WriteString(fmt.Sprintf("已解析视频（片段 %s ~ %s / 全长 %s | 故事板 %dx%d 共 %d 帧，每格左上角标有时间点）\n",
		fmtClock(start), fmtClock(start+segDur), fmtClock(totalDur), cols, rows, len(tileImgs)))
	if meta.Title != "" {
		sb.WriteString("标题: " + meta.Title + "\n")
	}
	if meta.Uploader != "" {
		sb.WriteString("作者/UP主: " + meta.Uploader + "\n")
	}
	if meta.Description != "" {
		sb.WriteString("简介: " + meta.Description + "\n")
	}
	if snapRel != "" {
		sb.WriteString(fmt.Sprintf("[视频单帧清晰截图（发群分享用这张）: %s]\n", snapRel))
	}
	if audioNote != "" {
		sb.WriteString(audioNote + "\n")
	} else if includeAudio {
		sb.WriteString("（未提取到有效音轨，视频可能无声）\n")
	}
	if subText != "" {
		sb.WriteString("\n[视频字幕摘录]\n" + subText + "\n")
	}

	return core.ToolResult{
		Output:     strings.TrimSpace(sb.String()),
		ImagePaths: []string{boardPath},
		AudioPaths: audioPaths,
	}
}

type videoMeta struct {
	Title       string
	Uploader    string
	Description string
	Duration    float64
}

func normalizeVideoSource(raw string) (string, bool) {
	s := strings.TrimSpace(raw)
	if bvIDRe.MatchString(s) {
		return "https://www.bilibili.com/video/" + s, true
	}
	lower := strings.ToLower(s)
	if strings.HasPrefix(lower, "http://") || strings.HasPrefix(lower, "https://") {
		return s, true
	}
	return s, false
}

func resolveOrDownloadVideo(ctx context.Context, homeDir, rawSource string) (string, videoMeta, string, error) {
	norm, isURL := normalizeVideoSource(rawSource)
	if !isURL {
		localPath, err := resolveHomePath(homeDir, norm)
		if err != nil {
			return "", videoMeta{}, "", err
		}
		if st, serr := os.Stat(localPath); serr != nil || st.IsDir() {
			return "", videoMeta{}, "", fmt.Errorf("本地视频不存在: %s", norm)
		}
		return localPath, videoMeta{Title: filepath.Base(localPath)}, "", nil
	}

	ytdlpBin, err := exec.LookPath("yt-dlp")
	if err != nil {
		return "", videoMeta{}, "", fmt.Errorf("当前环境未安装 yt-dlp，无法在线下载视频")
	}

	cacheDir := filepath.Join(os.TempDir(), "albedo_video_cache")
	_ = os.MkdirAll(cacheDir, 0o755)
	sum := sha256.Sum256([]byte(norm))
	key := hex.EncodeToString(sum[:8])
	prefix := filepath.Join(cacheDir, key)

	findCachedVideo := func() string {
		for _, ext := range []string{".mp4", ".mkv", ".webm", ".flv"} {
			cand := prefix + ext
			if st, serr := os.Stat(cand); serr == nil && st.Size() > 4096 {
				return cand
			}
		}
		return ""
	}

	videoPath := findCachedVideo()
	if videoPath == "" {
		dlCtx, cancel := context.WithTimeout(ctx, 120*time.Second)
		defer cancel()
		cmd := exec.CommandContext(dlCtx, ytdlpBin,
			"--no-playlist",
			"--no-warnings",
			"-f", "worstvideo[height>=360]+worstaudio/best[height<=480]/best",
			"--merge-output-format", "mp4",
			"--write-info-json",
			"--write-subs",
			"--write-auto-subs",
			"--sub-langs", "zh-Hans,zh-CN,zh,ai-zh,en",
			"--max-filesize", "120M",
			"-o", prefix+".%(ext)s",
			norm,
		)
		var outBuf bytes.Buffer
		cmd.Stdout = &outBuf
		cmd.Stderr = &outBuf
		if rerr := cmd.Run(); rerr != nil {
			// Still check if video file succeeded despite subtitle warning.
			if cand := findCachedVideo(); cand != "" {
				videoPath = cand
			} else {
				return "", videoMeta{}, "", fmt.Errorf("yt-dlp 下载失败: %v (%s)", rerr, truncateStr(strings.TrimSpace(outBuf.String()), 400))
			}
		} else {
			videoPath = findCachedVideo()
		}
		if videoPath == "" {
			return "", videoMeta{}, "", fmt.Errorf("未找到下载后的视频文件")
		}
		pruneVideoCache(cacheDir, videoCacheKeep)
	}

	meta := readInfoJSON(prefix + ".info.json")
	subText := readSubtitleFiles(cacheDir, key)
	return videoPath, meta, subText, nil
}

func readInfoJSON(path string) videoMeta {
	raw, err := os.ReadFile(path)
	if err != nil {
		return videoMeta{}
	}
	var doc struct {
		Title       string  `json:"title"`
		Uploader    string  `json:"uploader"`
		Channel     string  `json:"channel"`
		Description string  `json:"description"`
		Duration    float64 `json:"duration"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return videoMeta{}
	}
	up := strings.TrimSpace(doc.Uploader)
	if up == "" {
		up = strings.TrimSpace(doc.Channel)
	}
	desc := strings.ReplaceAll(strings.TrimSpace(doc.Description), "\n", " ")
	return videoMeta{
		Title:       truncateStr(strings.TrimSpace(doc.Title), 140),
		Uploader:    truncateStr(up, 60),
		Description: truncateStr(desc, 260),
		Duration:    doc.Duration,
	}
}

func readSubtitleFiles(cacheDir, key string) string {
	matches, _ := filepath.Glob(filepath.Join(cacheDir, key+".*"))
	sort.Strings(matches)
	for _, p := range matches {
		ext := strings.ToLower(filepath.Ext(p))
		if ext != ".vtt" && ext != ".srt" {
			continue
		}
		raw, err := os.ReadFile(p)
		if err != nil {
			continue
		}
		cleaned := cleanSubtitleText(string(raw))
		if cleaned != "" {
			return cleaned
		}
	}
	return ""
}

func cleanSubtitleText(raw string) string {
	var lines []string
	last := ""
	for _, line := range strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "\n") {
		s := strings.TrimSpace(line)
		if s == "" || s == "WEBVTT" || strings.HasPrefix(s, "Kind:") || strings.HasPrefix(s, "Language:") || strings.HasPrefix(s, "NOTE") {
			continue
		}
		if _, err := strconv.Atoi(s); err == nil {
			continue
		}
		if vttTimestampRe.MatchString(s) {
			continue
		}
		s = strings.TrimSpace(subHTMLTagRe.ReplaceAllString(s, ""))
		if s == "" || s == last {
			continue
		}
		last = s
		lines = append(lines, s)
	}
	return truncateStr(strings.Join(lines, "\n"), maxSubtitleChars)
}

func probeVideoDuration(ctx context.Context, ffprobeBin, videoPath string) float64 {
	pCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	out, err := exec.CommandContext(pCtx, ffprobeBin,
		"-v", "error",
		"-show_entries", "format=duration",
		"-of", "default=noprint_wrappers=1:nokey=1",
		videoPath,
	).Output()
	if err != nil {
		return 0
	}
	v, err := strconv.ParseFloat(strings.TrimSpace(string(out)), 64)
	if err != nil || v <= 0 {
		return 0
	}
	return v
}

func pruneVideoCache(dir string, keep int) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	type item struct {
		prefix string
		mod    time.Time
	}
	byPrefix := make(map[string]time.Time)
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		name := e.Name()
		dot := strings.IndexByte(name, '.')
		if dot <= 0 {
			continue
		}
		pfx := name[:dot]
		if info, ierr := e.Info(); ierr == nil {
			if prev, ok := byPrefix[pfx]; !ok || info.ModTime().After(prev) {
				byPrefix[pfx] = info.ModTime()
			}
		}
	}
	if len(byPrefix) <= keep {
		return
	}
	list := make([]item, 0, len(byPrefix))
	for pfx, mod := range byPrefix {
		list = append(list, item{prefix: pfx, mod: mod})
	}
	sort.Slice(list, func(i, j int) bool { return list[i].mod.After(list[j].mod) })
	for _, old := range list[keep:] {
		oldFiles, _ := filepath.Glob(filepath.Join(dir, old.prefix+".*"))
		for _, f := range oldFiles {
			_ = os.Remove(f)
		}
	}
}

type timestampedFrame struct {
	sec float64
	img image.Image
}

func pickVideoGrid(n int, isPortrait bool) (int, int) {
	switch {
	case n >= 20:
		if isPortrait {
			return 4, 6
		}
		return 6, 4
	case n >= 13:
		return 4, 4
	case n >= 10:
		if isPortrait {
			return 3, 4
		}
		return 4, 3
	case n >= 7:
		return 3, 3
	case n >= 5:
		if isPortrait {
			return 3, 2
		}
		return 2, 3
	case n >= 3:
		return 2, 2
	default:
		return maxInt(1, n), 1
	}
}

func stitchStoryboardJPEG(frames []timestampedFrame, quality int) ([]byte, int, int, error) {
	if len(frames) == 0 {
		return nil, 0, 0, fmt.Errorf("empty frames")
	}
	b0 := frames[0].img.Bounds()
	tileW, tileH := b0.Dx(), b0.Dy()
	if tileW <= 0 || tileH <= 0 {
		return nil, 0, 0, fmt.Errorf("invalid frame size")
	}
	cols, rows := pickVideoGrid(len(frames), tileH > tileW)
	pad := 4
	canvasW := cols*tileW + (cols+1)*pad
	canvasH := rows*tileH + (rows+1)*pad
	canvas := image.NewRGBA(image.Rect(0, 0, canvasW, canvasH))
	draw.Draw(canvas, canvas.Bounds(), &image.Uniform{color.RGBA{18, 18, 22, 255}}, image.Point{}, draw.Src)

	for idx, fr := range frames {
		if idx >= cols*rows {
			break
		}
		r := idx / cols
		c := idx % cols
		x0 := pad + c*(tileW+pad)
		y0 := pad + r*(tileH+pad)
		dst := image.Rect(x0, y0, x0+tileW, y0+tileH)
		draw.Draw(canvas, dst, fr.img, fr.img.Bounds().Min, draw.Src)
		drawTimestampBadge(canvas, x0+4, y0+4, fmt.Sprintf("#%02d %s", idx+1, fmtClock(fr.sec)))
	}

	var buf bytes.Buffer
	if err := jpeg.Encode(&buf, canvas, &jpeg.Options{Quality: quality}); err != nil {
		return nil, 0, 0, err
	}
	return buf.Bytes(), cols, rows, nil
}

// Tiny 5x7 bitmap glyphs for crisp timestamp badges ("#01 02:35") with zero external font files.
var tinyGlyphs = map[rune][7]uint8{
	'0': {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E},
	'1': {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E},
	'2': {0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F},
	'3': {0x0E, 0x11, 0x01, 0x06, 0x01, 0x11, 0x0E},
	'4': {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02},
	'5': {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E},
	'6': {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E},
	'7': {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08},
	'8': {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E},
	'9': {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C},
	':': {0x00, 0x04, 0x04, 0x00, 0x04, 0x04, 0x00},
	'#': {0x0A, 0x0A, 0x1F, 0x0A, 0x1F, 0x0A, 0x0A},
	' ': {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00},
}

func drawTimestampBadge(img *image.RGBA, x, y int, label string) {
	scale := 2
	charW := 6 * scale
	charH := 7 * scale
	padX, padY := 5, 4
	bw := len(label)*charW + padX*2
	bh := charH + padY*2
	bg := color.RGBA{0, 0, 0, 220}
	fg := color.RGBA{255, 255, 255, 255}
	draw.Draw(img, image.Rect(x, y, x+bw, y+bh), &image.Uniform{bg}, image.Point{}, draw.Src)
	for i, ch := range label {
		g, ok := tinyGlyphs[ch]
		if !ok {
			continue
		}
		gx := x + padX + i*charW
		gy := y + padY
		for row := 0; row < 7; row++ {
			bits := g[row]
			for col := 0; col < 5; col++ {
				if (bits>>(4-col))&1 == 1 {
					for sy := 0; sy < scale; sy++ {
						for sx := 0; sx < scale; sx++ {
							img.SetRGBA(gx+col*scale+sx, gy+row*scale+sy, fg)
						}
					}
				}
			}
		}
	}
}

func fmtClock(sec float64) string {
	total := int(sec + 0.5)
	if total < 0 {
		total = 0
	}
	return fmt.Sprintf("%02d:%02d", total/60, total%60)
}

func maxFloat(a, b float64) float64 {
	if a > b {
		return a
	}
	return b
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

func truncateStr(s string, maxRunes int) string {
	r := []rune(s)
	if len(r) <= maxRunes {
		return s
	}
	return string(r[:maxRunes]) + "…"
}
