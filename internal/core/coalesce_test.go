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

func TestSplitBatchByMasterAndCoalesceTrustTier(t *testing.T) {
	mixed := []Event{
		{ID: "b1", Channel: "qq:group:100", Kind: "message", Actor: Actor{ID: "999", IsBot: true, IsMaster: false}},
		{ID: "m1", Channel: "qq:group:100", Kind: "message", Actor: Actor{ID: "10001", IsMaster: true}, Content: "月白去注册个账号"},
		{ID: "m2", Channel: "qq:group:100", Kind: "message", Actor: Actor{ID: "10001", IsMaster: true}, Content: "用小破站"},
		{ID: "u1", Channel: "qq:group:100", Kind: "message", Actor: Actor{ID: "20002", IsMaster: false}, Content: "哈哈"},
	}
	parts := splitBatchByMaster(mixed)
	if len(parts) != 3 {
		t.Fatalf("expected 3 homogeneous runs, got %d: %+v", len(parts), parts)
	}
	if len(parts[0]) != 1 || parts[0][0].ID != "b1" || batchAllMaster(parts[0]) {
		t.Fatalf("unexpected run 0: %+v", parts[0])
	}
	if len(parts[1]) != 2 || parts[1][0].ID != "m1" || parts[1][1].ID != "m2" || !batchAllMaster(parts[1]) {
		t.Fatalf("unexpected run 1: %+v", parts[1])
	}
	if len(parts[2]) != 1 || parts[2][0].ID != "u1" || batchAllMaster(parts[2]) {
		t.Fatalf("unexpected run 2: %+v", parts[2])
	}

	// Coalesce must NOT merge a non-master batch into a master batch!
	merged, kept := coalesceSameChannelMessages(parts[1], [][]Event{parts[0], parts[2]})
	if len(merged) != 2 || len(kept) != 2 {
		t.Fatalf("master batch must not absorb non-master batches: merged=%d kept=%d", len(merged), len(kept))
	}
}
