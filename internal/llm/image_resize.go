package llm

import (
	"bytes"
	"context"
	"fmt"
	"image"
	"image/color"
	"image/gif"
	"image/jpeg"
	"image/png"
	"io"
	"os"
	"os/exec"
	"strings"
	"time"
)

// ImageMeta summarizes sniffed format and GIF animation metadata for a local image file.
type ImageMeta struct {
	MIME       string
	Width      int
	Height     int
	Frames     int
	DurationMs int
	Animated   bool
}

// SniffImageExtension returns the canonical file extension matching raw image magic bytes,
// falling back to fallbackExt when unrecognized.
func SniffImageExtension(data []byte, fallbackExt string) string {
	switch detectImageMIME(data, "") {
	case "image/gif":
		return ".gif"
	case "image/jpeg":
		return ".jpg"
	case "image/webp":
		return ".webp"
	case "image/png":
		return ".png"
	default:
		return fallbackExt
	}
}

// InspectImageFile checks the real magic bytes of path and, for GIFs (even if saved with
// a misleading .png extension), reads frame count, canvas dimensions, and total duration.
// For non-GIF files it only reads the 12-byte header so normal PNG/JPEG turns stay near-zero cost.
func InspectImageFile(path string) ImageMeta {
	f, err := os.Open(path)
	if err != nil {
		return ImageMeta{}
	}
	defer f.Close()

	var hdr [12]byte
	n, err := io.ReadFull(f, hdr[:])
	if err != nil && err != io.ErrUnexpectedEOF {
		return ImageMeta{}
	}
	mime := detectImageMIME(hdr[:n], path)
	meta := ImageMeta{MIME: mime, Frames: 1}
	if mime != "image/gif" {
		return meta
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return meta
	}
	g, err := gif.DecodeAll(f)
	if err != nil {
		// Fall back to header dimensions if a truncated/malformed GIF fails full decode.
		if _, serr := f.Seek(0, io.SeekStart); serr == nil {
			if cfg, cerr := gif.DecodeConfig(f); cerr == nil {
				meta.Width = cfg.Width
				meta.Height = cfg.Height
			}
		}
		return meta
	}
	meta.Width = g.Config.Width
	meta.Height = g.Config.Height
	if len(g.Image) > 0 {
		meta.Frames = len(g.Image)
	}
	meta.Animated = meta.Frames > 1
	if meta.Animated {
		totalMs := 0
		for _, d := range g.Delay {
			if d <= 0 {
				totalMs += 100
			} else {
				totalMs += d * 10
			}
		}
		meta.DurationMs = totalMs
	}
	return meta
}

// FormatGIFSummary formats a concise human/model-readable GIF detail tag such as "20帧, 约1.6s".
func FormatGIFSummary(frames, durationMs, width, height int) string {
	var parts []string
	if frames > 1 {
		parts = append(parts, fmt.Sprintf("%d帧", frames))
	} else {
		parts = append(parts, "1帧静态")
	}
	if width > 0 && height > 0 {
		parts = append(parts, fmt.Sprintf("%dx%d", width, height))
	}
	if frames > 1 && durationMs > 0 {
		parts = append(parts, fmt.Sprintf("约%.1fs", float64(durationMs)/1000.0))
	}
	return strings.Join(parts, ", ")
}

// CompressImageForAPI reads a local image and downscales/re-encodes oversized images
// to JPEG so reference uploads and multimodal vision payloads stay fast and lean,
// while leaving the original full-resolution file untouched on disk.
func CompressImageForAPI(path string, maxDim, maxBytes, quality int) ([]byte, string, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, "", err
	}
	origMIME := detectImageMIME(raw, path)
	if maxDim <= 0 {
		maxDim = 1280
	}
	if maxBytes <= 0 {
		maxBytes = 512 * 1024
	}
	if quality <= 0 || quality > 100 {
		quality = 86
	}

	// Fast path: already small enough and within maxDim (or non-decodable like animated GIF/WebP).
	if origMIME == "image/gif" {
		return raw, origMIME, nil
	}
	if len(raw) <= maxBytes {
		if cfg, _, cerr := image.DecodeConfig(bytes.NewReader(raw)); cerr == nil && cfg.Width <= maxDim && cfg.Height <= maxDim {
			return raw, origMIME, nil
		}
	}

	src, _, derr := image.Decode(bytes.NewReader(raw))
	if derr != nil {
		// Unsupported codec (e.g. WebP) or malformed header: send original bytes untouched.
		return raw, origMIME, nil
	}

	bounds := src.Bounds()
	sw, sh := bounds.Dx(), bounds.Dy()
	if sw <= 0 || sh <= 0 {
		return raw, origMIME, nil
	}

	nw, nh := sw, sh
	if sw > maxDim || sh > maxDim {
		if sw >= sh {
			nw = maxDim
			nh = max(1, (sh*maxDim+sw/2)/sw)
		} else {
			nh = maxDim
			nw = max(1, (sw*maxDim+sh/2)/sh)
		}
	}

	// Composite onto white background and bilinear-resample to (nw, nh).
	dst := resampleToWhiteRGBA(src, nw, nh)

	var out bytes.Buffer
	if err := jpeg.Encode(&out, dst, &jpeg.Options{Quality: quality}); err != nil {
		return raw, origMIME, nil
	}
	encoded := out.Bytes()
	if nw == sw && nh == sh && len(encoded) >= len(raw) {
		return raw, origMIME, nil
	}
	return encoded, "image/jpeg", nil
}

// PrepareReferenceImageForEdit normalizes a local reference image for /v1/images/edits.
// Unlike CompressImageForAPI, it never passes raw GIF (including animated GIFs saved
// with a .png extension) or unsupported codecs through untouched: it extracts the first
// frame (falling back to ffmpeg for WebP/AVIF/etc.) and encodes a clean static PNG or JPEG.
func PrepareReferenceImageForEdit(path string, maxDim, maxBytes, quality int) ([]byte, string, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, "", err
	}
	origMIME := detectImageMIME(raw, path)
	if maxDim <= 0 {
		maxDim = 1280
	}
	if maxBytes <= 0 {
		maxBytes = 512 * 1024
	}
	if quality <= 0 || quality > 100 {
		quality = 88
	}

	// Fast path: genuine PNG or JPEG already within bounds.
	if (origMIME == "image/png" || origMIME == "image/jpeg") && len(raw) <= maxBytes {
		if cfg, _, cerr := image.DecodeConfig(bytes.NewReader(raw)); cerr == nil && cfg.Width > 0 && cfg.Height > 0 && cfg.Width <= maxDim && cfg.Height <= maxDim {
			return raw, origMIME, nil
		}
	}

	src, _, derr := image.Decode(bytes.NewReader(raw))
	if derr != nil {
		ffSrc, fferr := decodeFirstFrameViaFFmpeg(path)
		if fferr != nil {
			if origMIME == "image/png" || origMIME == "image/jpeg" || origMIME == "image/webp" {
				return raw, origMIME, nil
			}
			return nil, "", fmt.Errorf("无法解析参考图片 %s (%s): %w", path, origMIME, derr)
		}
		src = ffSrc
	}

	bounds := src.Bounds()
	sw, sh := bounds.Dx(), bounds.Dy()
	if sw <= 0 || sh <= 0 {
		return nil, "", fmt.Errorf("无效参考图片尺寸: %s", path)
	}

	nw, nh := sw, sh
	if sw > maxDim || sh > maxDim {
		if sw >= sh {
			nw = maxDim
			nh = max(1, (sh*maxDim+sw/2)/sw)
		} else {
			nh = maxDim
			nw = max(1, (sw*maxDim+sh/2)/sh)
		}
	}

	// Prefer lossless PNG for converted GIFs/stickers/non-JPEG frames when compact,
	// so sharp line art and transparency don't degrade; fall back to JPEG when large.
	if origMIME != "image/jpeg" {
		var pngImg image.Image = src
		if nw != sw || nh != sh {
			pngImg = resampleToWhiteRGBA(src, nw, nh)
		}
		var pngBuf bytes.Buffer
		if err := png.Encode(&pngBuf, pngImg); err == nil && pngBuf.Len() <= maxBytes {
			return pngBuf.Bytes(), "image/png", nil
		}
	}

	dst := resampleToWhiteRGBA(src, nw, nh)
	var jpgBuf bytes.Buffer
	if err := jpeg.Encode(&jpgBuf, dst, &jpeg.Options{Quality: quality}); err != nil {
		return nil, "", fmt.Errorf("参考图片转码 JPEG 失败: %w", err)
	}
	return jpgBuf.Bytes(), "image/jpeg", nil
}

func decodeFirstFrameViaFFmpeg(path string) (image.Image, error) {
	ffmpegBin, err := exec.LookPath("ffmpeg")
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, ffmpegBin, "-v", "error", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-")
	out, err := cmd.Output()
	if err != nil || len(out) == 0 {
		return nil, fmt.Errorf("ffmpeg decode failed: %w", err)
	}
	img, _, err := image.Decode(bytes.NewReader(out))
	return img, err
}

func resampleToWhiteRGBA(src image.Image, nw, nh int) *image.RGBA {
	b := src.Bounds()
	sw, sh := b.Dx(), b.Dy()
	dst := image.NewRGBA(image.Rect(0, 0, nw, nh))
	if sw == nw && sh == nh {
		for y := 0; y < nh; y++ {
			for x := 0; x < nw; x++ {
				dst.SetRGBA(x, y, blendOverWhite(src.At(b.Min.X+x, b.Min.Y+y)))
			}
		}
		return dst
	}

	scaleX := float64(sw) / float64(nw)
	scaleY := float64(sh) / float64(nh)
	for y := 0; y < nh; y++ {
		sy := (float64(y)+0.5)*scaleY - 0.5
		if sy < 0 {
			sy = 0
		}
		y0 := int(sy)
		y1 := y0 + 1
		if y1 >= sh {
			y1 = sh - 1
		}
		fy := sy - float64(y0)
		for x := 0; x < nw; x++ {
			sx := (float64(x)+0.5)*scaleX - 0.5
			if sx < 0 {
				sx = 0
			}
			x0 := int(sx)
			x1 := x0 + 1
			if x1 >= sw {
				x1 = sw - 1
			}
			fx := sx - float64(x0)

			c00 := blendOverWhite(src.At(b.Min.X+x0, b.Min.Y+y0))
			c10 := blendOverWhite(src.At(b.Min.X+x1, b.Min.Y+y0))
			c01 := blendOverWhite(src.At(b.Min.X+x0, b.Min.Y+y1))
			c11 := blendOverWhite(src.At(b.Min.X+x1, b.Min.Y+y1))

			w00 := (1 - fx) * (1 - fy)
			w10 := fx * (1 - fy)
			w01 := (1 - fx) * fy
			w11 := fx * fy

			r := uint8(float64(c00.R)*w00 + float64(c10.R)*w10 + float64(c01.R)*w01 + float64(c11.R)*w11 + 0.5)
			g := uint8(float64(c00.G)*w00 + float64(c10.G)*w10 + float64(c01.G)*w01 + float64(c11.G)*w11 + 0.5)
			bl := uint8(float64(c00.B)*w00 + float64(c10.B)*w10 + float64(c01.B)*w01 + float64(c11.B)*w11 + 0.5)
			dst.SetRGBA(x, y, color.RGBA{R: r, G: g, B: bl, A: 255})
		}
	}
	return dst
}

func blendOverWhite(c color.Color) color.RGBA {
	r, g, b, a := c.RGBA()
	if a == 0xffff {
		return color.RGBA{R: uint8(r >> 8), G: uint8(g >> 8), B: uint8(b >> 8), A: 255}
	}
	invA := 0xffff - a
	rr := (r + invA) >> 8
	gg := (g + invA) >> 8
	bb := (b + invA) >> 8
	if rr > 255 {
		rr = 255
	}
	if gg > 255 {
		gg = 255
	}
	if bb > 255 {
		bb = 255
	}
	return color.RGBA{R: uint8(rr), G: uint8(gg), B: uint8(bb), A: 255}
}
