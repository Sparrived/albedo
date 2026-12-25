FROM golang:1.24-alpine AS builder
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/albedo ./cmd/albedo

# Runtime image keeps Python 3 and common CLI/media/document packages so the being can freely run scripts in $HOME.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl ffmpeg file git imagemagick jq libcairo2 libgl1 libglib2.0-0 librsvg2-bin poppler-utils ripgrep tzdata unzip wget zip \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir \
        beautifulsoup4 cairosvg imageio lxml matplotlib numpy opencv-python-headless openpyxl pillow pillow-heif pypdf python-docx python-pptx pyyaml requests scipy yt-dlp

ENV TZ=Asia/Shanghai
WORKDIR /app
COPY --from=builder /out/albedo /usr/local/bin/albedo

ENTRYPOINT ["albedo"]
CMD ["run", "-config", "/app/data/yuebai/config.yaml"]
