package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// SelfName 是被测智能体的名字（合成语料里助手消息的发言人）。
const SelfName = "月白"

// 题型。
const (
	TypeDirect   = "direct"    // 直接查找
	TypeAlias    = "alias"     // 别名或指代
	TypeCross    = "crosstime" // 跨时间追踪
	TypeSameName = "samename"  // 同名干扰
	TypeNoAnswer = "noanswer"  // 没有答案
)

// Message 是合成语料里的一条消息。角色、来源和类型由加载时推导。
type Message struct {
	ID      string `json:"id"`
	Channel string `json:"ch"`
	Actor   string `json:"actor"`
	ActorID string `json:"aid"`
	Time    string `json:"t"`
	Text    string `json:"text"`

	Role   string    `json:"-"`
	Source string    `json:"-"`
	Kind   string    `json:"-"`
	TS     time.Time `json:"-"`
	Seq    int64     `json:"-"`
}

// Corpus 是一份聊天快照。Channels 把短键映射成真实通道 ID。
type Corpus struct {
	Channels map[string]string `json:"channels"`
	Messages []Message         `json:"messages"`
}

// Question 是一道评测题。answer / answer_keys / evidence / distractors / control_* 都是标注，
// 只用于评分与校验，不会传给检索器；检索器只看到 q 和 query。
type Question struct {
	ID               string   `json:"id"`
	Type             string   `json:"type"`
	Text             string   `json:"q"`
	Query            string   `json:"query"`
	Answer           string   `json:"answer"`
	AnswerKeys       []string `json:"answer_keys"`
	Evidence         []string `json:"evidence"`
	Distractors      []string `json:"distractors"`
	ControlDelete    []string `json:"control_delete"`
	ControlForbidden []string `json:"control_forbidden"`
}

// Dataset 是语料和题目的集合。
type Dataset struct {
	Corpus    Corpus
	Questions []Question
	Dir       string
}

func readJSON(path string, v any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return json.Unmarshal(raw, v)
}

// loadDataset 读取 testdata 下的语料和题目，并推导角色、排序时间。
func loadDataset(dir string) (*Dataset, error) {
	var c Corpus
	if err := readJSON(filepath.Join(dir, "corpus.json"), &c); err != nil {
		return nil, fmt.Errorf("corpus.json: %w", err)
	}
	var qs []Question
	if err := readJSON(filepath.Join(dir, "questions.json"), &qs); err != nil {
		return nil, fmt.Errorf("questions.json: %w", err)
	}
	for i := range c.Messages {
		m := &c.Messages[i]
		ch, ok := c.Channels[m.Channel]
		if !ok {
			return nil, fmt.Errorf("message %s: unknown channel key %q", m.ID, m.Channel)
		}
		m.Channel = ch
		ts, err := time.Parse(time.RFC3339, m.Time)
		if err != nil {
			return nil, fmt.Errorf("message %s: bad time: %w", m.ID, err)
		}
		m.TS = ts
		switch {
		case m.Channel == "internal":
			m.Role, m.Source, m.Kind = "event", "memory", "consolidate"
		case m.Actor == SelfName:
			m.Role, m.Source, m.Kind, m.ActorID = "assistant", "qq", "message", "self"
		default:
			m.Role, m.Source, m.Kind = "user", "qq", "message"
		}
	}
	sort.SliceStable(c.Messages, func(i, j int) bool {
		return c.Messages[i].TS.Before(c.Messages[j].TS)
	})
	return &Dataset{Corpus: c, Questions: qs, Dir: dir}, nil
}

// validate 检查标注是否自洽，重点是防止把答案侧的信息漏进检索输入。
func (d *Dataset) validate() error {
	byID := make(map[string]Message, len(d.Corpus.Messages))
	for _, m := range d.Corpus.Messages {
		if _, dup := byID[m.ID]; dup {
			return fmt.Errorf("duplicate message id %q", m.ID)
		}
		byID[m.ID] = m
	}
	seenQ := make(map[string]bool, len(d.Questions))
	for _, q := range d.Questions {
		if seenQ[q.ID] {
			return fmt.Errorf("duplicate question id %q", q.ID)
		}
		seenQ[q.ID] = true
		if strings.TrimSpace(q.Query) == "" {
			return fmt.Errorf("%s: empty query", q.ID)
		}
		// 首轮检索词必须来自题面，不能包含答案侧才出现的词。
		for _, tok := range strings.Fields(q.Query) {
			if !strings.Contains(q.Text, tok) {
				return fmt.Errorf("%s: query token %q is not in the question text", q.ID, tok)
			}
		}
		evSet := make(map[string]bool, len(q.Evidence))
		for _, id := range q.Evidence {
			if _, ok := byID[id]; !ok {
				return fmt.Errorf("%s: evidence %q not in corpus", q.ID, id)
			}
			evSet[id] = true
		}
		for _, id := range q.Distractors {
			if _, ok := byID[id]; !ok {
				return fmt.Errorf("%s: distractor %q not in corpus", q.ID, id)
			}
			if evSet[id] {
				return fmt.Errorf("%s: %q is both evidence and distractor", q.ID, id)
			}
		}
		if q.Type == TypeNoAnswer {
			if len(q.Evidence) != 0 {
				return fmt.Errorf("%s: no-answer question must not have evidence", q.ID)
			}
			for _, key := range q.AnswerKeys {
				for _, m := range d.Corpus.Messages {
					if strings.Contains(m.Text, key) {
						return fmt.Errorf("%s: answer key %q appears in message %s", q.ID, key, m.ID)
					}
				}
			}
		} else {
			if len(q.Evidence) == 0 {
				return fmt.Errorf("%s: question without evidence must be type noanswer", q.ID)
			}
			for _, key := range q.AnswerKeys {
				found := false
				for _, id := range q.Evidence {
					if strings.Contains(byID[id].Text, key) {
						found = true
						break
					}
				}
				if !found {
					return fmt.Errorf("%s: answer key %q not found in evidence messages", q.ID, key)
				}
			}
		}
		for _, id := range q.ControlDelete {
			if !evSet[id] {
				return fmt.Errorf("%s: control_delete %q is not part of the evidence", q.ID, id)
			}
		}
		for _, id := range q.ControlForbidden {
			if _, ok := byID[id]; !ok {
				return fmt.Errorf("%s: control_forbidden %q not in corpus", q.ID, id)
			}
			if evSet[id] {
				return fmt.Errorf("%s: control_forbidden %q is evidence", q.ID, id)
			}
		}
	}
	return nil
}

// snapshot 返回一份数据快照：main 是完整语料；control 删掉所有带后续结果的题目的结果消息，
// 这些题在对照快照里的正确答案变成「未知」。
func (d *Dataset) snapshot(name string) ([]Message, []Question) {
	if name != "control" {
		return d.Corpus.Messages, d.Questions
	}
	del := map[string]bool{}
	var qs []Question
	for _, q := range d.Questions {
		if len(q.ControlDelete) == 0 {
			continue
		}
		qs = append(qs, q)
		for _, id := range q.ControlDelete {
			del[id] = true
		}
	}
	var msgs []Message
	for _, m := range d.Corpus.Messages {
		if !del[m.ID] {
			msgs = append(msgs, m)
		}
	}
	return msgs, qs
}

// remainingEvidence 返回对照快照里仍然存在的证据（设定消息）。
func remainingEvidence(q Question) []string {
	del := make(map[string]bool, len(q.ControlDelete))
	for _, id := range q.ControlDelete {
		del[id] = true
	}
	var out []string
	for _, id := range q.Evidence {
		if !del[id] {
			out = append(out, id)
		}
	}
	return out
}
