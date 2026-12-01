package napcat

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/config"
)

func TestSplitForDeliveryAndTypingDelay(t *testing.T) {
	short := splitForDelivery("在呢在呢！找本猫干嘛？")
	if len(short) != 1 {
		t.Fatalf("expected 1 bubble for short text, got %d: %v", len(short), short)
	}

	med := splitForDelivery("第一句话其实不算太短，大概有二十几个字左右。第二句话继续接着往下说，补充一下刚刚的想法。第三句话也再多聊两句吧。第四句话收个尾好了！")
	if len(med) < 2 || len(med) > 3 {
		t.Fatalf("expected 2..3 bubbles for medium text, got %d: %v", len(med), med)
	}

	// Trailing kaomoji after `～` / `！` / `？` must stay glued to the preceding sentence.
	kaomojiSingle := splitForDelivery("人家 Yuki 都替你开好买一送一的打包价了，你这属于连人带机一块清仓甩卖嘛喵～(￣∀￣)")
	if len(kaomojiSingle) != 1 || !strings.HasSuffix(kaomojiSingle[0], "喵～(￣∀￣)") {
		t.Fatalf("expected kaomoji to stay attached in 1 bubble, got %d: %v", len(kaomojiSingle), kaomojiSingle)
	}

	kaomojiMulti := splitForDelivery("哟哟哟，刚才不是还自己认领了七千四嘛，这么快就涨成无价宝啦？再说了，一万只本猫早就把屋顶都掀翻啦，哪有半个 Yuki 什么事喵～(๑•̀ㅂ•́)و✧")
	if len(kaomojiMulti) != 2 || !strings.HasSuffix(kaomojiMulti[1], "喵～(๑•̀ㅂ•́)و✧") {
		t.Fatalf("expected 2 bubbles with trailing kaomoji glued to bubble 2, got %d: %v", len(kaomojiMulti), kaomojiMulti)
	}

	d := typingDelayFor("这句话大概十几个字吧")
	if d < 950*time.Millisecond || d > 2800*time.Millisecond {
		t.Fatalf("unexpected typing delay: %v", d)
	}
}

func TestParseJSONAndXMLCards(t *testing.T) {
	// 1. Bilibili mini-program JSON card (detail_1)
	biliJSON := `{"app":"com.tencent.miniapp_01","desc":"哔哩哔哩","prompt":"[QQ小程序]哔哩哔哩","meta":{"detail_1":{"title":"哔哩哔哩","desc":"猫猫为什么这么可爱","qqdocurl":"https://b23.tv/abc123?share_source=copy_web","host":{"nick":"临雀"}}}}`
	got := parseJSONCard(biliJSON)
	if !strings.Contains(got, "哔哩哔哩") || !strings.Contains(got, "猫猫为什么这么可爱") || !strings.Contains(got, "https://b23.tv/abc123") {
		t.Fatalf("unexpected bilibili card summary: %q", got)
	}

	// 2. News / link share card (structmsg news) with HTML-escaped entities
	newsJSON := `{&quot;app&quot;:&quot;com.tencent.structmsg&quot;,&quot;prompt&quot;:&quot;[分享]Albedo&quot;,&quot;meta&quot;:{&quot;news&quot;:{&quot;tag&quot;:&quot;GitHub&quot;,&quot;title&quot;:&quot;Sparrived/albedo&quot;,&quot;desc&quot;:&quot;Autonomous companion runtime&quot;,&quot;jumpUrl&quot;:&quot;https://github.com/Sparrived/albedo&quot;}}}`
	gotNews := parseJSONCard(newsJSON)
	if !strings.Contains(gotNews, "GitHub") || !strings.Contains(gotNews, "Sparrived/albedo") || !strings.Contains(gotNews, "https://github.com/Sparrived/albedo") {
		t.Fatalf("unexpected news card summary: %q", gotNews)
	}

	// 3. Music card
	musicJSON := `{"app":"com.tencent.structmsg","meta":{"music":{"tag":"网易云音乐","title":"星茶会","desc":"灰澈","jumpUrl":"https://music.163.com/song?id=12345"}}}`
	gotMusic := parseJSONCard(musicJSON)
	if !strings.Contains(gotMusic, "网易云音乐") || !strings.Contains(gotMusic, "星茶会") || !strings.Contains(gotMusic, "灰澈") {
		t.Fatalf("unexpected music card summary: %q", gotMusic)
	}

	// 4. Plain message extraction (used in reply quotes) preserves parsed JSON card
	rawSegs, _ := json.Marshal([]map[string]any{
		{"type": "json", "data": map[string]any{"data": biliJSON}},
	})
	plain := extractPlainMessageText(rawSegs, "")
	if !strings.Contains(plain, "猫猫为什么这么可爱") || !strings.Contains(plain, "https://b23.tv/abc123") {
		t.Fatalf("expected extractPlainMessageText to parse json card, got %q", plain)
	}

	// 5. XML card
	xmlCard := `<?xml version='1.0' encoding='UTF-8'?><msg brief="[分享]测试" url="https://example.com/a"><item><title>测试标题</title><summary>测试简介</summary></item></msg>`
	gotXML := parseXMLCard(xmlCard)
	if !strings.Contains(gotXML, "测试标题") || !strings.Contains(gotXML, "https://example.com/a") {
		t.Fatalf("unexpected xml card summary: %q", gotXML)
	}
}

func TestAlbedoMarkdownCardDetectionAndHTML(t *testing.T) {
	if ShouldRenderAsCard("在呢在呢，刚写完代码！") {
		t.Fatal("casual short text should not trigger card rendering")
	}
	md := "# 新架构速览\n\n> 映照真实世界，不做精密木偶。\n\n- 事件驱动\n- 透明记忆\n\n```go\nfmt.Println(\"hello albedo\")\n```\n\n| 模块 | 说明 |\n| :--- | ---: |\n| core | 统一循环 |\n"
	if !ShouldRenderAsCard(md) {
		t.Fatal("structured markdown should trigger card rendering")
	}
	longText := strings.Repeat("这是一段非常长的说明文字用来测试超长消息自动转卡片投递。", 12)
	if !ShouldRenderAsCard(longText) {
		t.Fatal("long message should trigger card rendering")
	}

	rendered := RenderAlbedoCardHTML("月白", md, time.Date(2026, 11, 28, 0, 45, 0, 0, time.UTC))
	for _, want := range []string{
		`id="albedo-card"`,
		"ALBEDO",
		"月白",
		"<h2>新架构速览</h2>",
		"<blockquote>映照真实世界，不做精密木偶。</blockquote>",
		`<figure class="code-block">`,
		`<span class="code-lang">go</span>`,
		`color:#86efac`, // highlighted string token in Albedo Observatory palette
		"<table><thead><tr>",
		"albedo · reflected from live space",
	} {
		if !strings.Contains(rendered, want) {
			t.Fatalf("expected HTML to contain %q", want)
		}
	}

	nodes := SplitForwardNodes(strings.Repeat("一行很长的日志内容用于分片测试。\n", 80), 200)
	if len(nodes) < 2 {
		t.Fatalf("expected multiple forward nodes, got %d", len(nodes))
	}
	for _, n := range nodes {
		if len([]rune(n)) > 200 {
			t.Fatalf("node exceeded max runes: %d", len([]rune(n)))
		}
	}
}

func TestNestedForwardInlineExpansion(t *testing.T) {
	a := &Adapter{}
	nested := []forwardMsgNode{
		{
			Message: json.RawMessage(`[{"type":"forward","data":{"id":"lvl2","content":[{"sender":{"nickname":"临雀"},"message":[{"type":"text","data":{"text":"第二层里的真正内容！"}}]}]}}]`),
		},
	}
	nested[0].Sender.Nickname = "群友A"
	out := a.formatForwardNodes(context.Background(), "lvl1", nested, 0, 4)
	if !strings.Contains(out, "第二层里的真正内容！") || !strings.Contains(out, "临雀") {
		t.Fatalf("expected level-2 nested forward to expand, got:\n%s", out)
	}
}

func TestMatchesCommandPrefix(t *testing.T) {
	a := &Adapter{
		cfg: config.NapCatConfig{
			CommandPrefixes: []string{"/抽卡", "/图鉴", "/卡", "/送卡"},
		},
	}
	for _, yes := range []string{"/抽卡", " /抽卡 帮助 ", "/图鉴", "/卡 3", "/送卡 @临雀 2"} {
		if !a.matchesCommandPrefix(yes) {
			t.Fatalf("expected %q to match command prefix", yes)
		}
	}
	for _, no := range []string{"/卡片是什么", "今天想抽卡", "", "/未知指令"} {
		if a.matchesCommandPrefix(no) {
			t.Fatalf("expected %q NOT to match command prefix", no)
		}
	}
}
