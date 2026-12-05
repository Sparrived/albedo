package meme

import "time"

const (
	// Jargon lifecycle statuses.
	JargonCandidate = "candidate"
	JargonActive    = "active"
	JargonSettled   = "settled"
	JargonRejected  = "rejected"
	JargonDisabled  = "disabled"
	JargonPinned    = "pinned"

	// Expression lifecycle statuses.
	ExprCandidate = "candidate"
	ExprActive    = "active"
	ExprDisabled  = "disabled"
	ExprPinned    = "pinned"

	// Expression kinds.
	ExprKindRiff     = "riff"
	ExprKindPhrasing = "phrasing"

	// Term matching modes.
	MatchAuto       = "auto"
	MatchExactPunct = "exact_punct"

	// Learner cursor names.
	LearnerJargon     = "jargon"
	LearnerExpression = "expression"
)

// Jargon represents a learned group/chat slang term or inside joke in the unified global pool.
type Jargon struct {
	ID                int64     `json:"id"`
	Term              string    `json:"term"`
	TermNorm          string    `json:"term_norm"`
	MatchMode         string    `json:"match_mode"`
	Meaning           string    `json:"meaning"`
	Vibe              string    `json:"vibe"`
	Status            string    `json:"status"`
	SeenCount         int       `json:"seen_count"`
	LastInferredCount int       `json:"last_inferred_count"`
	EvidenceSeqs      []int64   `json:"evidence_seqs"`
	CreatedBy         string    `json:"created_by"`
	LastSeenAt        time.Time `json:"last_seen_at"`
	UpdatedAt         time.Time `json:"updated_at"`
}

// Expression represents a learned situational riff or natural phrasing habit in the unified global pool.
type Expression struct {
	ID         int64     `json:"id"`
	Kind       string    `json:"kind"`
	Situation  string    `json:"situation"`
	Triggers   []string  `json:"triggers"`
	Style      string    `json:"style"`
	StyleNorm  string    `json:"style_norm"`
	Status     string    `json:"status"`
	SeenCount  int       `json:"seen_count"`
	SourceSeq  int64     `json:"source_seq"`
	CreatedBy  string    `json:"created_by"`
	LastSeenAt time.Time `json:"last_seen_at"`
	LastUsedAt time.Time `json:"last_used_at"`
	UpdatedAt  time.Time `json:"updated_at"`
}

// InferenceLog records one three-stage self-consistency jargon inference run for inspection.
type InferenceLog struct {
	ID           int64     `json:"id"`
	JargonID     int64     `json:"jargon_id"`
	Term         string    `json:"term"`
	WithCtxJSON  string    `json:"with_ctx_json"`
	OnlyJSON     string    `json:"only_json"`
	CompareJSON  string    `json:"compare_json"`
	ResultStatus string    `json:"result_status"`
	CreatedAt    time.Time `json:"created_at"`
}

// Stats summarizes the global meme & expression library state.
type Stats struct {
	JargonTotal     int `json:"jargon_total"`
	JargonActive    int `json:"jargon_active"`
	JargonPinned    int `json:"jargon_pinned"`
	JargonCandidate int `json:"jargon_candidate"`
	JargonRejected  int `json:"jargon_rejected"`
	JargonDisabled  int `json:"jargon_disabled"`
	ExprTotal       int `json:"expr_total"`
	ExprActive      int `json:"expr_active"`
	ExprPinned      int `json:"expr_pinned"`
	ExprDisabled    int `json:"expr_disabled"`
}

// MatchedJargon is a scored jargon entry matched against the current conversation window.
type MatchedJargon struct {
	Jargon Jargon
	Score  float64
}

// SelectedExpression is a scored expression entry selected for the current turn.
type SelectedExpression struct {
	Expression Expression
	Score      float64
}

// TurnInput carries zero-LLM turn texts used to match jargons and select expressions.
type TurnInput struct {
	Channel              string
	CurrentTexts         []string
	RecentTexts          []string
	RecentAssistantTexts []string
}
