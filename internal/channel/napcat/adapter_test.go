package napcat

import (
	"testing"
	"time"
)

func TestSplitForDeliveryAndTypingDelay(t *testing.T) {
	// Short reply stays in a single bubble.
	short := splitForDelivery("在呢在呢！临雀怎么啦，大半夜找本猫？")
	if len(short) != 1 {
		t.Fatalf("expected 1 bubble for short text, got %d: %v", len(short), short)
	}

	// Medium multi-sentence reply splits cleanly and never exceeds 3 bubbles.
	med := splitForDelivery("第一句话其实不算太短，大概有二十几个字左右。第二句话继续接着往下说，补充一下刚刚的想法。第三句话也再多聊两句吧。第四句话收个尾好了！")
	if len(med) < 2 || len(med) > 3 {
		t.Fatalf("expected 2..3 bubbles for medium text, got %d: %v", len(med), med)
	}

	d := typingDelayFor("这句话大概十几个字吧")
	if d < 950*time.Millisecond || d > 2800*time.Millisecond {
		t.Fatalf("unexpected typing delay: %v", d)
	}
}
