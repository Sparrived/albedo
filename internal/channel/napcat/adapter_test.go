package napcat

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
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

func TestSplitForDeliveryPreservesBracketsQuotesRangesAndURLs(t *testing.T) {
	// 1. Corner quotes with internal question/exclamation must never be split or gain spaces before closing quote.
	q1 := splitForDelivery("这回真点到我啦！接柚子那个开场，面试官问「剧本呢？」几小只齐刷刷掏出手机，开始往上翻群聊喵 (ฅ˙꒳˙ฅ)")
	if len(q1) != 1 || q1[0] != "这回真点到我啦！接柚子那个开场，面试官问「剧本呢？」几小只齐刷刷掏出手机，开始往上翻群聊喵 (ฅ˙꒳˙ฅ)" {
		t.Fatalf("corner quote split unexpectedly: %q", q1)
	}

	// 2. Multi-line dialogue with corner quotes preserves newline and never injects space before 」.
	q2 := splitForDelivery("面试官：「那下一句呢？」\n我在镜头外小声提醒柚子：「快记，他又写了一句。」")
	if len(q2) != 1 || strings.Contains(q2[0], "？ 」") || !strings.Contains(q2[0], "「那下一句呢？」\n我在") {
		t.Fatalf("multi-line corner quote mangled: %q", q2)
	}

	// 3. Two long lines with corner quotes split cleanly at the newline without breaking either quote.
	q3 := splitForDelivery("我猜五天前是「你是语言模型，能不能好好说人话！」\n现在是「你都能建模剪视频了，应该……还记得怎么说人话吧？」喵 (・ω・)")
	if len(q3) != 2 || q3[0] != "我猜五天前是「你是语言模型，能不能好好说人话！」" || !strings.HasPrefix(q3[1], "现在是「") {
		t.Fatalf("expected clean newline split around quotes, got %q", q3)
	}

	// 4. Book titles containing ! or ? stay intact with no space before 》.
	book1 := splitForDelivery("辣妹姐姐和妹妹……我想到《别当欧尼酱了！》里的穗月枫和红叶了！但哥哥叫真寻啊，你说的那对姐妹是她俩吗喵？")
	if len(book1) != 2 || book1[0] != "辣妹姐姐和妹妹……我想到《别当欧尼酱了！》里的穗月枫和红叶了！" || book1[1] != "但哥哥叫真寻啊，你说的那对姐妹是她俩吗喵？" {
		t.Fatalf("book title split unexpectedly: %q", book1)
	}
	book2 := splitForDelivery("我押《Angel Beats!》的由依！岩泽消失后接任 Girls Dead Monster 主唱，背后还有条小恶魔尾巴，是她吗喵？")
	if len(book2) != 2 || book2[0] != "我押《Angel Beats!》的由依！" {
		t.Fatalf("ASCII ! in book title mangled: %q", book2)
	}

	// 5. Parentheses, square/lenticular/double quotes, and ASCII double quotes all stay intact.
	for _, tc := range []string{
		"今天先休息一下（其实我早就想躺平了！）明天再继续写代码喵。",
		"【注意！】今晚八点群里准时开播，大家别忘了带小板凳过来。",
		"『真的假的？！』她惊呼道，然后掏出手机疯狂翻聊天记录。",
		"改好啦，狐狐版“我吗？”来咯喵，快来看看喜不喜欢呀！",
		`She said "Wait, really?!" and laughed before walking away.`,
		"刚才问了客服(这单能直接全额退吗?)然后那边秒回说马上处理。",
	} {
		chunks := splitForDelivery(tc)
		for _, ch := range chunks {
			if strings.Contains(ch, "！ ）") || strings.Contains(ch, "！ 】") || strings.Contains(ch, "！ 』") || strings.Contains(ch, "？ ”") || strings.Contains(ch, "? )") {
				t.Fatalf("spurious space before closer in %q -> %q", tc, chunks)
			}
		}
		joined := strings.Join(chunks, "")
		for _, needle := range []string{"（其实我早就想躺平了！）", "【注意！】", "『真的假的？！』", "“我吗？”", `"Wait, really?!"`, "(这单能直接全额退吗?)"} {
			if strings.Contains(tc, needle) && !containsChunk(chunks, needle) {
				t.Fatalf("bracketed span %q was split across bubbles in %q (joined=%q)", needle, chunks, joined)
			}
		}
	}

	// 6. Unmatched playful opener ("喵（") must not disable splitting for later sentences.
	playful := splitForDelivery("吃！……临雀，刚才上家打的啥来着喵（\n算了不问了，下一局本猫自己摸个大四喜回来！顺便再赢走你两袋小鱼干。")
	if len(playful) < 2 {
		t.Fatalf("unmatched opener locked out splitting: %q", playful)
	}

	// 7. Numeric range tildes (1300～1500, 0～300) must not split mid-range.
	rng := splitForDelivery("拿十来万的家用车、每月跑 1000 公里来算，不含车贷和折旧，油车每月留 1300～1500 元，有家充的纯电车留 800～1000 元，差不多喵。比如油车百公里 7 个油，按 8 块一升算，油费 560。")
	if !containsChunk(rng, "1300～1500") || !containsChunk(rng, "800～1000") {
		t.Fatalf("numeric range tilde was split: %q", rng)
	}

	// 8. Query string '?' inside URLs must not split or corrupt the URL.
	urlMsg := splitForDelivery("你要是有西部数码账号，可以登录后看看这页：https://sales.west.cn/view?domain=sparrived.top 我这边没登录看不到具体报价，你看完告诉我一声喵。")
	if !containsChunk(urlMsg, "https://sales.west.cn/view?domain=sparrived.top") {
		t.Fatalf("URL query string was split: %q", urlMsg)
	}

	// 9. Kaomoji with internal punctuation or spaces stays glued to its sentence.
	kaoSpaced := splitForDelivery("这回真没冤枉你，咱俩应聘交的确实是同一份简历啊喵！ ( •̀ω•́ )")
	if len(kaoSpaced) != 1 || !strings.HasSuffix(kaoSpaced[0], "( •̀ω•́ )") {
		t.Fatalf("spaced kaomoji detached: %q", kaoSpaced)
	}
	kaoPunct := splitForDelivery("你歇着，我替你转两圈加载图标喵，顺便给你泡杯热茶 (～￣▽￣)～")
	if len(kaoPunct) != 1 || !strings.HasSuffix(kaoPunct[0], "(～￣▽￣)～") {
		t.Fatalf("kaomoji with internal tilde detached: %q", kaoPunct)
	}

	// 10. Punctuation-only first line followed by newline must never be dropped.
	leadPunctLine := splitForDelivery("？\n今日被临雀戳戳次数：NaN，看来你今晚真的很想撸猫喵")
	if len(leadPunctLine) != 1 || !strings.HasPrefix(leadPunctLine[0], "？\n") {
		t.Fatalf("punctuation-only first line dropped: %q", leadPunctLine)
	}
}

func containsChunk(chunks []string, sub string) bool {
	for _, c := range chunks {
		if strings.Contains(c, sub) {
			return true
		}
	}
	return false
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

// newFakeNapCat returns an Adapter wired to a fake OneBot WS that answers get_record with convertedFile.
func newFakeNapCat(t *testing.T, convertedFile string) *Adapter {
	t.Helper()
	upgrader := websocket.Upgrader{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var req struct {
				Action string            `json:"action"`
				Params map[string]string `json:"params"`
				Echo   string            `json:"echo"`
			}
			_ = json.Unmarshal(data, &req)
			if req.Action != "get_record" || req.Params["out_format"] != "mp3" {
				return
			}
			resp, _ := json.Marshal(map[string]any{
				"status": "ok", "retcode": 0, "echo": req.Echo,
				"data": map[string]any{"file": convertedFile},
			})
			_ = conn.WriteMessage(websocket.TextMessage, resp)
		}
	}))
	t.Cleanup(srv.Close)

	conn, _, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(srv.URL, "http"), nil)
	if err != nil {
		t.Fatalf("dial fake napcat: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })

	a := &Adapter{
		cacheDir: t.TempDir(),
		logger:   slog.Default(),
		conn:     conn,
		pending:  make(map[string]chan onebotResp),
	}
	go func() {
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var resp onebotResp
			if json.Unmarshal(data, &resp) != nil || resp.Echo == "" {
				continue
			}
			a.pendMu.Lock()
			ch := a.pending[resp.Echo]
			delete(a.pending, resp.Echo)
			a.pendMu.Unlock()
			if ch != nil {
				ch <- resp
			}
		}
	}()
	return a
}

func TestParseSegmentsRecordViaGetRecord(t *testing.T) {
	converted := filepath.Join(t.TempDir(), "voice.mp3")
	if err := os.WriteFile(converted, []byte("ID3fake"), 0o644); err != nil {
		t.Fatal(err)
	}
	a := newFakeNapCat(t, converted)

	text, media, _, _, _ := a.parseSegments(context.Background(), json.RawMessage(`[{"type":"record","data":{"file":"/napcat/temp/x.silk"}}]`), "", "1")
	if text != "" || len(media) != 1 || media[0].Kind != "audio" {
		t.Fatalf("expected one native audio attachment, got text=%q media=%+v", text, media)
	}
	b, err := os.ReadFile(media[0].Path)
	if err != nil || string(b) != "ID3fake" {
		t.Fatalf("expected converted mp3 copied into cache, got %q err=%v", b, err)
	}
}

func TestParseSegmentsRecordFallsBackWhenFileUnreadable(t *testing.T) {
	a := newFakeNapCat(t, filepath.Join(t.TempDir(), "missing.mp3"))

	text, media, _, _, _ := a.parseSegments(context.Background(), json.RawMessage(`[{"type":"record","data":{"file":"/napcat/temp/x.silk"}}]`), "", "1")
	if text != "[语音消息]" || len(media) != 0 {
		t.Fatalf("expected text placeholder, got text=%q media=%+v", text, media)
	}
}

func TestParseSegmentsRecordFallsBackToBase64WhenFileUnreadable(t *testing.T) {
	upgrader := websocket.Upgrader{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var req struct {
				Echo string `json:"echo"`
			}
			_ = json.Unmarshal(data, &req)
			resp, _ := json.Marshal(map[string]any{
				"status": "ok", "retcode": 0, "echo": req.Echo,
				"data": map[string]any{
					"file":   "/nonexistent/napcat/temp/voice.mp3",
					"base64": "SUQzZmFrZQ==", // "ID3fake"
				},
			})
			_ = conn.WriteMessage(websocket.TextMessage, resp)
		}
	}))
	defer srv.Close()

	conn, _, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(srv.URL, "http"), nil)
	if err != nil {
		t.Fatalf("dial fake napcat: %v", err)
	}
	defer conn.Close()

	a := &Adapter{
		cacheDir: t.TempDir(),
		logger:   slog.Default(),
		conn:     conn,
		pending:  make(map[string]chan onebotResp),
	}
	go func() {
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var resp onebotResp
			if json.Unmarshal(data, &resp) != nil || resp.Echo == "" {
				continue
			}
			a.pendMu.Lock()
			ch := a.pending[resp.Echo]
			delete(a.pending, resp.Echo)
			a.pendMu.Unlock()
			if ch != nil {
				ch <- resp
			}
		}
	}()

	text, media, _, _, _ := a.parseSegments(context.Background(), json.RawMessage(`[{"type":"record","data":{"file":"/napcat/temp/x.silk"}}]`), "", "1")
	if text != "" || len(media) != 1 || media[0].Kind != "audio" {
		t.Fatalf("expected audio attachment from base64 fallback, got text=%q media=%+v", text, media)
	}
	b, err := os.ReadFile(media[0].Path)
	if err != nil || string(b) != "ID3fake" {
		t.Fatalf("expected decoded mp3 bytes, got %q err=%v", b, err)
	}
}

func TestParseSegmentsVideoNativeAndOversizeFallback(t *testing.T) {
	small := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("fake-mp4"))
	}))
	defer small.Close()
	a := &Adapter{cacheDir: t.TempDir(), logger: slog.Default()}

	text, media, _, _, _ := a.parseSegments(context.Background(), json.RawMessage(`[{"type":"video","data":{"url":"`+small.URL+`/clip.mp4"}}]`), "", "1")
	if text != "" || len(media) != 1 || media[0].Kind != "video" {
		t.Fatalf("expected one native video attachment, got text=%q media=%+v", text, media)
	}

	// Oversize and not a decodable video: shrinking fails, so it degrades to the text placeholder.
	big := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write(bytes.Repeat([]byte("x"), maxInlineMediaBytes+1))
	}))
	defer big.Close()

	text, media, _, _, _ = a.parseSegments(context.Background(), json.RawMessage(`[{"type":"video","data":{"url":"`+big.URL+`/big.mp4"}}]`), "", "1")
	if text != "[视频]" || len(media) != 0 {
		t.Fatalf("expected text placeholder for oversize video, got text=%q media=%+v", text, media)
	}
}

func TestParseSegmentsFileAudioAndVideo(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("fake-bytes"))
	}))
	defer srv.Close()
	a := &Adapter{cacheDir: t.TempDir(), logger: slog.Default()}

	for _, tc := range []struct{ name, wantKind string }{
		{"song.mp3", "audio"},
		{"clip.mp4", "video"},
		{"notes.txt", "file"},
	} {
		raw := json.RawMessage(`[{"type":"file","data":{"file":"` + tc.name + `","url":"` + srv.URL + `/` + tc.name + `"}}]`)
		text, media, _, _, _ := a.parseSegments(context.Background(), raw, "", "1")
		if text != "" || len(media) != 1 || media[0].Kind != tc.wantKind || media[0].Name != tc.name {
			t.Fatalf("%s: expected kind %q, got text=%q media=%+v", tc.name, tc.wantKind, text, media)
		}
	}

	// Needs transcoding and is not decodable audio: falls back to the plain file placeholder.
	raw := json.RawMessage(`[{"type":"file","data":{"file":"voice.m4a","url":"` + srv.URL + `/voice.m4a"}}]`)
	text, media, _, _, _ := a.parseSegments(context.Background(), raw, "", "1")
	if text != "[文件: voice.m4a]" || len(media) != 0 {
		t.Fatalf("expected file placeholder for undecodable audio, got text=%q media=%+v", text, media)
	}
}

func newScriptedNapCat(t *testing.T, handler func(action string, params map[string]any) map[string]any) *Adapter {
	t.Helper()
	upgrader := websocket.Upgrader{}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var req struct {
				Action string         `json:"action"`
				Params map[string]any `json:"params"`
				Echo   string         `json:"echo"`
			}
			if json.Unmarshal(data, &req) != nil {
				continue
			}
			resp := handler(req.Action, req.Params)
			if resp == nil {
				resp = map[string]any{"status": "ok", "retcode": 0, "data": map[string]any{}}
			}
			resp["echo"] = req.Echo
			out, _ := json.Marshal(resp)
			_ = conn.WriteMessage(websocket.TextMessage, out)
		}
	}))
	t.Cleanup(srv.Close)

	conn, _, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(srv.URL, "http"), nil)
	if err != nil {
		t.Fatalf("dial scripted napcat: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })

	a := &Adapter{
		cacheDir: t.TempDir(),
		logger:   slog.Default(),
		conn:     conn,
		pending:  make(map[string]chan onebotResp),
	}
	go func() {
		for {
			_, data, err := conn.ReadMessage()
			if err != nil {
				return
			}
			var resp onebotResp
			if json.Unmarshal(data, &resp) != nil || resp.Echo == "" {
				continue
			}
			a.pendMu.Lock()
			ch := a.pending[resp.Echo]
			delete(a.pending, resp.Echo)
			a.pendMu.Unlock()
			if ch != nil {
				ch <- resp
			}
		}
	}()
	return a
}

func TestTempPrivateMessageResolvesRealSpeakerAndRespectsConfig(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Loop.PrivateDebounceMs = 0
	cfg.NapCat.SelfID = "3385516316"
	cfg.NapCat.MasterID = "2388389247"
	cfg.NapCat.AllowedGroups = []string{"1057020972"}
	cfg.NapCat.AllowAllPrivate = true

	store, err := memory.OpenStore(dir)
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatalf("new workspace: %v", err)
	}
	being := core.NewBeing(cfg, nil, ws, store, slog.Default())

	a := newScriptedNapCat(t, func(action string, params map[string]any) map[string]any {
		switch action {
		case "get_group_member_info":
			if idString(params["group_id"]) == "1057020972" && idString(params["user_id"]) == "2364852749" {
				return map[string]any{
					"status":  "ok",
					"retcode": 0,
					"data": map[string]any{
						"group_id": 1057020972,
						"user_id":  2364852749,
						"card":     "L.轩宝-遇健",
						"nickname": "轩宝",
					},
				}
			}
		case "get_stranger_info":
			if idString(params["user_id"]) == "777001" {
				return map[string]any{
					"status":  "ok",
					"retcode": 0,
					"data":    map[string]any{"user_id": 777001, "nickname": "路人甲"},
				}
			}
		}
		return map[string]any{"status": "failed", "retcode": 1200, "message": "not found"}
	})
	a.cfg = cfg.NapCat
	a.being = being
	a.allowedGroups = map[string]bool{"1057020972": true}
	a.allowedPrivate = map[string]bool{"2388389247": true}
	a.selfID.Store(cfg.NapCat.SelfID)

	// 1. Real temp private message with NapCat's placeholder nickname="临时会话".
	rawTemp := []byte(`{
		"post_type":"message","message_type":"private","sub_type":"group","temp_source":0,
		"group_id":1057020972,"user_id":2364852749,"self_id":3385516316,"message_id":901,
		"sender":{"user_id":2364852749,"nickname":"临时会话","card":""},
		"raw_message":"月白 抱歉哈，我先发初版",
		"message":[{"type":"text","data":{"text":"月白 抱歉哈，我先发初版"}}]
	}`)
	a.handleMessageEvent(context.Background(), rawTemp)

	if got := a.cachedUserGroup("2364852749"); got != "1057020972" {
		t.Fatalf("expected temp group 1057020972 cached, got %q", got)
	}
	if got := a.cachedUserName("2364852749"); got != "L.轩宝-遇健" {
		t.Fatalf("expected resolved group card L.轩宝-遇健, got %q", got)
	}

	// 2. NapCat fallback dummy group_id=284840486 must NOT be cached as a real group,
	//    and speaker name should fall back cleanly to get_stranger_info.
	rawFallback := []byte(`{
		"post_type":"message","message_type":"private","sub_type":"group","temp_source":0,
		"group_id":284840486,"user_id":777001,"self_id":3385516316,"message_id":902,
		"sender":{"user_id":777001,"nickname":"临时会话","card":""},
		"raw_message":"你好月白",
		"message":[{"type":"text","data":{"text":"你好月白"}}]
	}`)
	a.handleMessageEvent(context.Background(), rawFallback)

	if got := a.cachedUserGroup("777001"); got != "" {
		t.Fatalf("NapCat placeholder group 284840486 must not be cached, got %q", got)
	}
	if got := a.cachedUserName("777001"); got != "路人甲" {
		t.Fatalf("expected stranger nickname 路人甲, got %q", got)
	}

	// 3. When AllowAllPrivate is false, non-whitelisted strangers stay blocked.
	a.cfg.AllowAllPrivate = false
	rawBlocked := []byte(`{
		"post_type":"message","message_type":"private","sub_type":"group","temp_source":0,
		"group_id":1057020972,"user_id":888002,"self_id":3385516316,"message_id":903,
		"sender":{"user_id":888002,"nickname":"陌生人"},
		"raw_message":"能收到吗",
		"message":[{"type":"text","data":{"text":"能收到吗"}}]
	}`)
	a.handleMessageEvent(context.Background(), rawBlocked)
	if got := a.cachedUserGroup("888002"); got != "" {
		t.Fatalf("blocked stranger must not populate temp group cache, got %q", got)
	}
}

func TestSendPrivateRetriesWithVerifiedTempGroupAndNeverLeaksUnverified(t *testing.T) {
	type callRec struct {
		action  string
		userID  string
		groupID string
	}
	var mu sync.Mutex
	var calls []callRec

	a := newScriptedNapCat(t, func(action string, params map[string]any) map[string]any {
		uid := idString(params["user_id"])
		gid := idString(params["group_id"])
		mu.Lock()
		calls = append(calls, callRec{action: action, userID: uid, groupID: gid})
		mu.Unlock()

		switch action {
		case "send_private_msg", "send_private_forward_msg":
			if gid == "" {
				return map[string]any{
					"status":  "failed",
					"retcode": 1200,
					"message": `EventChecker Failed: {"result":16,"errMsg":"发送失败，请先添加对方为好友"}`,
				}
			}
			return map[string]any{"status": "ok", "retcode": 0, "data": map[string]any{"message_id": 42}}
		case "get_group_member_info":
			if gid == "1057020972" && uid == "2364852749" {
				return map[string]any{"status": "ok", "retcode": 0, "data": map[string]any{"group_id": 1057020972, "user_id": 2364852749}}
			}
			return map[string]any{"status": "failed", "retcode": 1200, "message": "not member"}
		}
		return map[string]any{"status": "ok", "retcode": 0}
	})
	a.cfg.AllowedGroups = []string{"1057020972"}
	a.allowedGroups = map[string]bool{"1057020972": true}
	a.being = &core.Being{Config: config.Default()}

	// Verified group member: retries with verified group_id and succeeds.
	mid, err := a.sendSegments(context.Background(), false, "2364852749", []map[string]any{{"type": "text", "data": map[string]any{"text": "收到啦"}}})
	if err != nil || mid != "42" {
		t.Fatalf("expected temp-session retry to succeed with msg_id=42, got mid=%q err=%v", mid, err)
	}
	if err := a.sendForwardText(context.Background(), false, "2364852749", "长正文"); err != nil {
		t.Fatalf("expected forward temp-session retry to succeed, got %v", err)
	}

	// Non-member / hallucinated user_id: MUST NOT retry with group_id (avoids NapCat public-group fallback).
	mu.Lock()
	before := len(calls)
	mu.Unlock()
	if _, err := a.sendSegments(context.Background(), false, "999999999", []map[string]any{{"type": "text", "data": map[string]any{"text": "hi"}}}); err == nil {
		t.Fatalf("expected error for non-member stranger")
	}
	mu.Lock()
	afterCalls := append([]callRec(nil), calls[before:]...)
	mu.Unlock()
	for _, c := range afterCalls {
		if c.action == "send_private_msg" && c.groupID != "" {
			t.Fatalf("must never attach group_id for unverified user: %+v", afterCalls)
		}
	}
}

func TestReplyFromGetMsgTempPrivateIsolation(t *testing.T) {
	a := &Adapter{cacheDir: t.TempDir()}
	a.rememberUserName("2364852749", "L.轩宝-遇健")

	// Temp private message carries message_type="private" AND non-zero source group_id.
	tempPayload := json.RawMessage(`{
		"message_type": "private",
		"sub_type": "group",
		"group_id": 1057020972,
		"user_id": 2364852749,
		"sender": {"user_id": 2364852749, "nickname": "临时会话"},
		"message": [{"type": "text", "data": {"text": "这是初版作文"}}]
	}`)

	summary, _, self := a.replyFromGetMsg(context.Background(), tempPayload, "3385516316", "qq:private:2364852749")
	if self || summary != "L.轩宝-遇健: 这是初版作文" {
		t.Fatalf("temp private quote should resolve in its own DM, got summary=%q self=%v", summary, self)
	}

	// Same temp DM payload must NEVER leak into its source group channel.
	if s, imgs, rep := a.replyFromGetMsg(context.Background(), tempPayload, "3385516316", "qq:group:1057020972"); s != "" || imgs != nil || rep {
		t.Fatalf("temp private quote leaked into group: s=%q imgs=%v rep=%v", s, imgs, rep)
	}

	// Bot's own private reply to user 111 must not be quotable inside user 222's private chat.
	botDM := json.RawMessage(`{
		"message_type": "private",
		"user_id": 3385516316,
		"target_id": 111,
		"sender": {"user_id": 3385516316, "nickname": "月白"},
		"message": [{"type": "text", "data": {"text": "只给111看的话"}}]
	}`)
	if s, _, rep := a.replyFromGetMsg(context.Background(), botDM, "3385516316", "qq:private:111"); !rep || !strings.Contains(s, "只给111看的话") {
		t.Fatalf("expected bot reply to be quotable in target user's DM, got s=%q rep=%v", s, rep)
	}
	if s, _, rep := a.replyFromGetMsg(context.Background(), botDM, "3385516316", "qq:private:222"); s != "" || rep {
		t.Fatalf("bot DM to 111 leaked into 222's DM: s=%q rep=%v", s, rep)
	}
}
