package channel

import "context"

// OutgoingMessage is a platform-agnostic message sent by the agent via send_message.
type OutgoingMessage struct {
	Channel       string   // canonical channel ID, e.g. "qq:group:123" or "qq:private:456"
	Text          string   // plain text body
	ImagePaths    []string // local image paths to send
	FilePaths     []string // local file paths to send
	StickerPaths  []string // resolved local sticker image paths
	ReplyToID     string   // optional platform message ID to quote/reply
	MentionIDs    []string // optional platform user IDs to @mention
	PokeUserID    string   // optional platform user ID to poke
	NoSplit       bool     // true for work/structured replies: send intact without casual chat bubble splitting
}

// Channel is the minimal contract every external platform adapter implements.
type Channel interface {
	// Name returns the adapter prefix (e.g. "qq", "cli").
	Name() string
	// Send delivers an outgoing message and returns a platform message ID if available.
	Send(ctx context.Context, msg OutgoingMessage) (string, error)
}

// ActionExecutor is an optional capability implemented by platform adapters (e.g. NapCat)
// to expose safe native platform queries & actions without coupling core to platform details.
type ActionExecutor interface {
	ExecuteAction(ctx context.Context, action string, params map[string]any) (string, error)
}
