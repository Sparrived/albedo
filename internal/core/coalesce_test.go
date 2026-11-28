package core

import "testing"

func TestCoalesceSameChannelMessages(t *testing.T) {
	cur := []Event{{ID: "1", Channel: "qq:group:100", Kind: "message", Content: "a"}}
	backlog := [][]Event{
		{{ID: "2", Channel: "qq:group:100", Kind: "message", Content: "b"}},
		{{ID: "w1", Channel: "internal", Kind: "wake_due", Content: "wake"}},
		{{ID: "3", Channel: "qq:group:100", Kind: "message", Content: "c"}},
		{{ID: "p1", Channel: "qq:private:1", Kind: "message", Content: "dm"}},
	}
	merged, kept := coalesceSameChannelMessages(cur, backlog)
	if len(merged) != 3 || merged[0].ID != "1" || merged[1].ID != "2" || merged[2].ID != "3" {
		t.Fatalf("unexpected merged batch: %+v", merged)
	}
	if len(kept) != 2 || kept[0][0].ID != "w1" || kept[1][0].ID != "p1" {
		t.Fatalf("unexpected remaining backlog: %+v", kept)
	}
}
