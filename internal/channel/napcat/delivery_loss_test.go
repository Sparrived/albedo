package napcat

import (
	"strings"
	"testing"
	"unicode"
)

func TestDeliveryPreservesEveryNonWhitespaceRune(t *testing.T) {
	compact := func(s string) string {
		return strings.Map(func(r rune) rune {
			if unicode.IsSpace(r) {
				return -1
			}
			return r
		}, s)
	}
	cases := []string{
		"第一行很重要但没有句末标点，刚才还在说这件事\n不过第二行只是补充，不该单独出现喵",
		"第一句确认没问题！\n这里还有一行说明没有句号\r\n\n但是最后还要补充一句才完整。",
		"！？前导标点也不能丢失，接下来还有普通文本和多行说明\n最后一行～(๑•̀ㅂ•́)و✧",
		"一行普通文本，全部保留喵。第二句话其实也挺长的，可以继续正常分气泡！",
	}
	for _, text := range cases {
		chunks := splitForDelivery(text)
		if len(chunks) < 1 || len(chunks) > 3 || compact(strings.Join(chunks, "")) != compact(text) {
			t.Errorf("lost or changed text: input %q, chunks %q", text, chunks)
		}
	}
}
