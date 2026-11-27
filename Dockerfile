FROM golang:1.24-alpine AS builder
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/albedo ./cmd/albedo

# Runtime image keeps Python 3 so the being can freely run scripts / draw charts in $HOME.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Shanghai
WORKDIR /app
COPY --from=builder /out/albedo /usr/local/bin/albedo

ENTRYPOINT ["albedo"]
CMD ["run", "-config", "/app/data/yuebai/config.yaml"]
