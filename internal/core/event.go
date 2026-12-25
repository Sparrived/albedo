package core

import "time"

// Actor identifies who originated an Event.
type Actor struct {
	ID       string
	Name     string
	IsMaster bool
	IsBot    bool
}

// MediaAttachment represents a downloaded/local image, audio, video, or file attached to an Event.
type MediaAttachment struct {
	Kind       string `json:"kind"` // "image" | "file" | "sticker" | "audio" | "video"
	Path       string `json:"path"`
	Name       string `json:"name,omitempty"`
	Caption    string `json:"caption,omitempty"`
	MimeType   string `json:"mime_type,omitempty"`
	Frames     int    `json:"frames,omitempty"`
	DurationMs int    `json:"duration_ms,omitempty"`
}

// Event is the single unified input primitive for the Albedo Agent Loop.
type Event struct {
	ID              string
	Source          string // "qq" | "wake" | "job" | "sensor" | "cli" | "peer"
	Channel         string // e.g. "qq:group:123" | "qq:private:456" | "internal"
	Actor           Actor
	Kind            string // "message" | "poke" | "wake_due" | "job_done" | "world_change"
	Content         string
	Media           []MediaAttachment
	PlatformMsgID   string
	ReplyToSummary   string
	ReplyImages      []string // transient cached paths of quoted images (never persisted)
	AddressedToSelf  bool // true when explicitly @mentioned, private chat, or poked
	AddressedToOther bool // true when explicitly @mentioning someone else (and not self)
	DirectReply      bool // true when a background job_done or delivery retry is authorized to reply directly to Channel
	Timestamp        time.Time
	Meta             map[string]any
}
