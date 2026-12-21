package llm

import (
	"context"
	"encoding/base64"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const (
	maxExpandedVideoAudioSec   = 180
	maxExpandedVideoAudioBytes = 4 << 20
	minExpandedVideoAudioBytes = 512
)

// expandVideoToParts turns a local video file into standard chat-completions
// multimodal parts (a JPEG keyframe storyboard + optional compressed MP3 audio)
// so models that do not accept raw video payloads (e.g. OpenAI Responses / GPT-6.3)
// can both watch and listen to chat videos without HTTP 400 errors.
func expandVideoToParts(videoPath string) ([]ContentPart, error) {
	st, err := os.Stat(videoPath)
	if err != nil {
		if os.IsNotExist(err) {
			return []ContentPart{{
				Type: "text",
				Text: fmt.Sprintf("（原视频文件已不存在：%s）", filepath.Base(videoPath)),
			}}, nil
		}
		return nil, fmt.Errorf("inline video %s: %w", videoPath, err)
	}
	if st.IsDir() {
		return nil, fmt.Errorf("inline video %s: is a directory", videoPath)
	}

	boardPath := videoPath + ".board.jpg"
	audioPath := videoPath + ".track.mp3"
	noAudioPath := videoPath + ".noaudio"
	srcMod := st.ModTime()

	ffmpegBin, ffErr := exec.LookPath("ffmpeg")
	if ffErr == nil {
		if !isFreshNonEmpty(boardPath, srcMod, 1) {
			dur := probeVideoDurationSec(videoPath)
			_ = extractVideoStoryboard(ffmpegBin, videoPath, boardPath, dur)
		}
		if !isFreshNonEmpty(audioPath, srcMod, minExpandedVideoAudioBytes) && !isFreshFile(noAudioPath, srcMod) {
			if err := extractVideoAudioMP3(ffmpegBin, videoPath, audioPath); err != nil {
				_ = os.Remove(audioPath)
				_ = os.WriteFile(noAudioPath, nil, 0o644)
			}
		}
	}

	var media []ContentPart
	hasBoard := false
	if isFreshNonEmpty(boardPath, srcMod, 1) {
		if dataURL, derr := fileToDataURL(boardPath); derr == nil {
			media = append(media, ContentPart{
				Type:     "image_url",
				ImageURL: &ImageURL{URL: dataURL},
			})
			hasBoard = true
		}
	}

	hasAudio := false
	if ast, aerr := os.Stat(audioPath); aerr == nil && !ast.ModTime().Before(srcMod) &&
		ast.Size() > minExpandedVideoAudioBytes && ast.Size() <= maxExpandedVideoAudioBytes {
		if b, rerr := os.ReadFile(audioPath); rerr == nil && len(b) > minExpandedVideoAudioBytes {
			media = append(media, ContentPart{
				Type: "input_audio",
				InputAudio: &InputAudio{
					Data:   base64.StdEncoding.EncodeToString(b),
					Format: "mp3",
				},
			})
			hasAudio = true
		}
	}

	name := filepath.Base(videoPath)
	if len(media) == 0 {
		return []ContentPart{{
			Type: "text",
			Text: fmt.Sprintf("（视频 %s 暂无法直接展开画面/音轨，可用 watch_video 工具观看）", name),
		}}, nil
	}

	var note string
	switch {
	case hasBoard && hasAudio:
		note = fmt.Sprintf("（视频 %s 已自动展开为关键帧故事板与原声音轨，如需精看某段可调 watch_video）", name)
	case hasBoard:
		note = fmt.Sprintf("（视频 %s 已自动展开为关键帧故事板，无有效音轨；如需精看可调 watch_video）", name)
	default:
		note = fmt.Sprintf("（视频 %s 已自动提取原声音轨）", name)
	}
	return append([]ContentPart{{Type: "text", Text: note}}, media...), nil
}

func isFreshFile(path string, srcMod time.Time) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir() && !st.ModTime().Before(srcMod)
}

func isFreshNonEmpty(path string, srcMod time.Time, minBytes int64) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir() && st.Size() >= minBytes && !st.ModTime().Before(srcMod)
}

func probeVideoDurationSec(videoPath string) float64 {
	ffprobeBin, err := exec.LookPath("ffprobe")
	if err != nil {
		return 15
	}
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, ffprobeBin,
		"-v", "error",
		"-show_entries", "format=duration",
		"-of", "default=noprint_wrappers=1:nokey=1",
		videoPath,
	).Output()
	if err != nil {
		return 15
	}
	v, err := strconv.ParseFloat(strings.TrimSpace(string(out)), 64)
	if err != nil || v <= 0 {
		return 15
	}
	return v
}

func extractVideoStoryboard(ffmpegBin, videoPath, dstPath string, dur float64) error {
	cols, rows := 4, 4
	switch {
	case dur <= 6:
		cols, rows = 3, 2
	case dur <= 20:
		cols, rows = 3, 3
	}
	frames := cols * rows
	fps := float64(frames) / math.Max(dur, 1.0)
	tmpPath := dstPath + ".tmp.jpg"
	defer os.Remove(tmpPath)

	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	vf := fmt.Sprintf("fps=%.5f,scale=320:-2,tile=%dx%d:padding=4:margin=4:color=black", fps, cols, rows)
	err := exec.CommandContext(ctx, ffmpegBin,
		"-y", "-v", "error",
		"-i", videoPath,
		"-vf", vf,
		"-frames:v", "1",
		"-q:v", "5",
		tmpPath,
	).Run()
	if err != nil || !nonEmptyFile(tmpPath, 1) {
		// Fallback to a single keyframe for very short or 1-frame clips where tile produces no frame.
		ctx2, cancel2 := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel2()
		if err2 := exec.CommandContext(ctx2, ffmpegBin,
			"-y", "-v", "error",
			"-i", videoPath,
			"-frames:v", "1",
			"-vf", "scale=640:-2",
			"-q:v", "5",
			tmpPath,
		).Run(); err2 != nil || !nonEmptyFile(tmpPath, 1) {
			if err != nil {
				return err
			}
			return fmt.Errorf("ffmpeg produced empty storyboard")
		}
	}
	return os.Rename(tmpPath, dstPath)
}

func extractVideoAudioMP3(ffmpegBin, videoPath, dstPath string) error {
	tmpPath := dstPath + ".tmp.mp3"
	defer os.Remove(tmpPath)

	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	err := exec.CommandContext(ctx, ffmpegBin,
		"-y", "-v", "error",
		"-i", videoPath,
		"-t", strconv.Itoa(maxExpandedVideoAudioSec),
		"-vn", "-ac", "1", "-ar", "16000",
		"-c:a", "libmp3lame", "-b:a", "24k",
		tmpPath,
	).Run()
	if err != nil {
		return err
	}
	st, serr := os.Stat(tmpPath)
	if serr != nil || st.Size() <= minExpandedVideoAudioBytes || st.Size() > maxExpandedVideoAudioBytes {
		return fmt.Errorf("extracted audio out of bounds")
	}
	return os.Rename(tmpPath, dstPath)
}

func nonEmptyFile(path string, minBytes int64) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir() && st.Size() >= minBytes
}
