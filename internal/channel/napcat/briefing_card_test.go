package napcat

import (
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
)

func TestBriefingCardHTMLAndForwardNodes(t *testing.T) {
	now := time.Date(2026, 12, 26, 18, 0, 0, 0, time.FixedZone("CST", 8*3600))
	b := channel.Briefing{
		Title: "腾讯新闻 · 科技",
		Items: []channel.BriefingItem{
			{
				Title:   "具身智能幻觉破灭 <script>alert(1)</script>",
				URL:     "https://news.qq.com/rain/a/20261225A0BR3300",
				Source:  "界面新闻",
				Time:    "12-25 23:27",
				Summary: "通用模型加速，具身大脑如何重新定位？",
				IsNew:   true,
			},
			{
				Title:   "机器人在俄罗斯街头铲雪跑了",
				URL:     "https://news.qq.com/rain/a/20261225V0CSMU00",
				Source:  "热点视频",
				Time:    "12-25 20:10",
				Summary: "机器人在俄罗斯街头铲雪跑了",
				Badge:   "视频",
			},
		},
	}

	cardHTML := RenderBriefingCardHTML("月白", b, now)
	if !strings.Contains(cardHTML, "腾讯新闻 · 科技") || !strings.Contains(cardHTML, "2 条") {
		t.Fatalf("missing masthead info in briefing card HTML")
	}
	if strings.Contains(cardHTML, "<script>") {
		t.Fatalf("unescaped script tag in card HTML")
	}
	if strings.Contains(cardHTML, "https://news.qq.com/rain/a/20261225A0BR3300") {
		t.Fatalf("briefing card should stay clean without raw article URLs")
	}
	if !strings.Contains(cardHTML, "chip-new") || !strings.Contains(cardHTML, "视频") {
		t.Fatalf("expected NEW and badge chips in card HTML")
	}

	nodes := BuildBriefingForwardNodes(b, now)
	if len(nodes) != 3 {
		t.Fatalf("expected 1 header + 2 item nodes, got %d", len(nodes))
	}
	if !strings.Contains(nodes[0], "腾讯新闻 · 科技") || !strings.Contains(nodes[0], "共 2 条") {
		t.Fatalf("unexpected header node: %q", nodes[0])
	}
	if !strings.Contains(nodes[1], "01. 具身智能幻觉破灭") || !strings.Contains(nodes[1], "https://news.qq.com/rain/a/20261225A0BR3300") || !strings.Contains(nodes[1], "导语：通用模型加速") {
		t.Fatalf("unexpected node[1]: %q", nodes[1])
	}
	// Item 2 has summary identical to title -> should omit redundant 导语 line.
	if strings.Contains(nodes[2], "导语：") || !strings.Contains(nodes[2], "https://news.qq.com/rain/a/20261225V0CSMU00") {
		t.Fatalf("unexpected node[2]: %q", nodes[2])
	}
}
