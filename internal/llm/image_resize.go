package llm

import (
	"bytes"
	"image"
	"image/color"
	_ "image/gif"
	"image/jpeg"
	_ "image/png"
	"os"
)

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
