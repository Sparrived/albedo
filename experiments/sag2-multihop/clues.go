package main

import (
	"math"
	"sort"
	"strings"
	"unicode"
)

// stopChars 是虚词和功能字。包含它们的 n-gram 不作为线索候选。
const stopChars = "的着了过吗呢吧啊呀哦嗯嘛哈啦是也在有没不都就很还又和跟与把被给让说我你他她它们这那哪谁什怎要会能可得应该必须别未非无为以于之其且但而或若因所则即却并每各某此太更最再才先已曾正愿您请啥咋呗喽哇嘿咦诶哎唉唔喔噢哟"

// stopWords 是通用高频词（时间、客套、泛指名词等），不作为线索候选。
// 这是手写的通用表，不是从本数据集的答案里反推出来的。
const stopWords = `今天 明天 昨天 前天 后天 现在 刚才 刚刚 已经 曾经 正在 一直 一起 一下 一点 一些 一样 一般 一边 一次 一会 一会儿 半天 一天 两天 三天 几天 时候 时间 地方 东西 事情 问题 情况 感觉 觉得 知道 明白 看到 听到 出来 起来 下来 上去 过来 过去 回来 回去 进去 因为 所以 但是 不过 而且 或者 还是 如果 要是 就是 然后 接着 后来 最后 结果 终于 居然 竟然 好像 似乎 大概 也许 可能 应该 需要 必须 一定 肯定 当然 其实 反正 到底 究竟 真的 确实 好的 行吧 算了 收到 谢谢 感谢 抱歉 不好意思 没事 没关系 辛苦 麻烦 请问 帮我 给你 给我 帮你 大家 各位 这个 那个 这些 那些 这里 那里 什么 怎么 怎样 为什么 多少 几个 我们 你们 他们 自己 别人 临时 周末 上周 下周 本周 这周 周一 周二 周三 周四 周五 周六 周日 上午 下午 晚上 早上 中午 半夜 凌晨 马上 立刻 回头 当时 以后 以前 之后 之前 那位 这位 哪位 看看 想想 说说 估计 差不多 特别 非常 比较 有点 有些 稍微 原来 本来 打算 准备 决定 认为 以为 发现 记得 忘记 理解 同意 参加 报名 安排 通知 提醒 建议 不要 不用 不会 不能 不行 不如 就算 即使 哪怕 虽然 尽管 无论 不管 只要 只有 除非 否则 的话 之类 等等 各种 各个 每个 任何 所有 全部 其他 另外 此外 其中 之间 之内 之外 以上 以下 左右 前后 上下 到处 天天 每天 经常 常常 偶尔 有时 平时 那天 这天 今日 昨日 明日 本月 上月 下月 今年 去年 明年 这边 那边 哪边 这样 那样 这么 那么 多么 如此 怎么样 好不好 行不行 是不是 有没有 能不能 可以的 没问题的 嗯嗯 哈哈 嘿嘿 呵呵 嘻嘻 哦哦 啊啊 真是 总之 何况 况且 会议 站会 开会 上班 下班 加班 请假 周报 总结 文档 材料 报告 消息 电话 微信 邮件 外卖 午饭 晚饭 早饭 早餐 午餐 晚餐 咖啡 奶茶 天气 降温 下雨 感冒 头疼 发烧 医院 药店 超市 商场 地铁 公交 打车 回家 出门 起床 睡觉 洗澡 洗衣 做饭 洗碗 打扫 整理 收拾 搬家 租房 房租 水电 邻居 室友 同事 朋友 同学 老板 领导 客户 楼下 群里 公司 开始 这次 那次 上次 下次 每次 第一次 第二次`

var stopWordSet = func() map[string]bool {
	set := map[string]bool{}
	for _, w := range strings.Fields(stopWords) {
		set[w] = true
	}
	return set
}()

// maxClueDFRatio 限制线索词在语料中的文档频率上限，过滤「今天」这类泛词。
const maxClueDFRatio = 0.03

// runs 把文本切成连续的字母/数字片段（中文、英文、数字都算，标点和空格是分隔符）。
func runs(text string) [][]rune {
	var out [][]rune
	var cur []rune
	for _, r := range text {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			cur = append(cur, r)
			continue
		}
		if len(cur) > 0 {
			out = append(out, cur)
			cur = nil
		}
	}
	if len(cur) > 0 {
		out = append(out, cur)
	}
	return out
}

// ngrams 返回一个片段里全部 2~4 字 n-gram。
func ngrams(run []rune) []string {
	var out []string
	for i := 0; i < len(run); i++ {
		for n := 2; n <= 4 && i+n <= len(run); n++ {
			out = append(out, string(run[i:i+n]))
		}
	}
	return out
}

// clueStats 是线索提取用的语料统计：每个 n-gram 出现在哪些消息里。
// 它只统计当前快照的消息内容，不建新索引，也不调用模型。
type clueStats struct {
	postings map[string][]int64 // n-gram -> 出现过的消息 seq
	n        int
}

func newClueStats(msgs []Message) *clueStats {
	s := &clueStats{postings: make(map[string][]int64), n: len(msgs)}
	for _, m := range msgs {
		seen := make(map[string]struct{})
		for _, run := range runs(m.Text) {
			for _, ng := range ngrams(run) {
				seen[ng] = struct{}{}
			}
		}
		for ng := range seen {
			s.postings[ng] = append(s.postings[ng], m.Seq)
		}
	}
	return s
}

func (s *clueStats) df(ng string) int { return len(s.postings[ng]) }

// dfNew 是包含该 n-gram、且首轮还没展示给模型的消息数。线索只有能指向新消息才有用。
func (s *clueStats) dfNew(ng string, visible map[int64]bool) int {
	n := 0
	for _, seq := range s.postings[ng] {
		if !visible[seq] {
			n++
		}
	}
	return n
}

type clueCand struct {
	text  string
	score float64
	df    int
	hit   int
	pos   int
}

func betterClue(a, b clueCand) bool {
	if a.score != b.score {
		return a.score > b.score
	}
	if a.df != b.df {
		return a.df < b.df
	}
	if a.hit != b.hit {
		return a.hit < b.hit
	}
	return a.pos < b.pos
}

func (s *clueStats) maxDF() int { return int(math.Ceil(float64(s.n) * maxClueDFRatio)) }

// basic 是不随版本变化的基础过滤：词频范围、虚词、通用词。
// strictSub 为 true 时（初版），已检索词的子串也不能当候选；为 false 时只排除「包含已检索词」或与它相等的候选，
// 因为已检索词的一个更短的子串是更宽的查询，可能命中首轮没拿到的消息。
func (s *clueStats) basic(ng string, exclude []string, strictSub bool) (int, bool) {
	df := s.df(ng)
	if df < 2 || df > s.maxDF() {
		return 0, false
	}
	for _, r := range ng {
		if strings.ContainsRune(stopChars, r) {
			return 0, false
		}
	}
	if stopWordSet[ng] {
		return 0, false
	}
	for _, ex := range exclude {
		if strings.Contains(ng, ex) || (strictSub && strings.Contains(ex, ng)) {
			return 0, false
		}
	}
	return df, true
}

// cluesV1 是线索提取的初版：按「长度 × IDF」打分，排除题面里已经出现的词和已检索词的子串。
// 它在首轮结果上暴露过三个问题（见 README），这里保留下来作为对照。
func (s *clueStats) cluesV1(hitTexts []string, question string, exclude []string, k int) []string {
	return s.cluesWith(hitTexts, question, exclude, k, true, func(ng string, df int) (float64, bool) {
		if strings.Contains(question, ng) {
			return 0, false
		}
		return float64(len([]rune(ng))) * math.Log(float64(s.n)/float64(df)), true
	})
}

// clues 是当前的线索提取：从首轮命中的原文里提取最多 k 个新线索，作为无模型环境下的替身。
//  1. 候选是命中原文里的 2~4 字 n-gram，要求在语料里至少出现在 2 条消息中；
//  2. 排除虚词、通用高频词，以及包含已检索词的候选；
//  3. 只保留能指向「首轮还没展示过的消息」的候选，并按「IDF × (1 + ln 新消息数)」打分；
//  4. 优先取与题面重合度最高的那条命中（焦点命中）上的候选。
//
// 返回的线索只用于第二轮现有检索，不会写回任何存储。
func (s *clueStats) clues(hitTexts []string, question string, exclude []string, k int, visible map[int64]bool) []string {
	return s.cluesWith(hitTexts, question, exclude, k, false, func(ng string, df int) (float64, bool) {
		fresh := s.dfNew(ng, visible)
		if fresh < 1 {
			return 0, false
		}
		return math.Log(float64(s.n)/float64(df)) * (1 + math.Log(float64(fresh))), true
	})
}

// cluesWith 是两版共用的流程：逐条命中算候选、按焦点命中分组、排序去重后取前 k 个。
func (s *clueStats) cluesWith(hitTexts []string, question string, exclude []string, k int, strictSub bool, score func(ng string, df int) (float64, bool)) []string {
	if s.n == 0 || k <= 0 || len(hitTexts) == 0 {
		return nil
	}
	overlap := questionOverlap(hitTexts, question)
	bestOverlap := 0
	for _, v := range overlap {
		if v > bestOverlap {
			bestOverlap = v
		}
	}

	perHit := make([][]clueCand, len(hitTexts))
	for hi, text := range hitTexts {
		seen := map[string]bool{}
		pos := 0
		for _, run := range runs(text) {
			for _, ng := range ngrams(run) {
				pos++
				if seen[ng] {
					continue
				}
				seen[ng] = true
				df, ok := s.basic(ng, exclude, strictSub)
				if !ok {
					continue
				}
				sc, ok := score(ng, df)
				if !ok {
					continue
				}
				perHit[hi] = append(perHit[hi], clueCand{text: ng, score: sc, df: df, hit: hi, pos: pos})
			}
		}
		sort.SliceStable(perHit[hi], func(i, j int) bool { return betterClue(perHit[hi][i], perHit[hi][j]) })
	}

	var focus, others []clueCand
	for hi := range hitTexts {
		isFocus := overlap[hi] == bestOverlap
		limit := 1
		if isFocus {
			limit = 2
		}
		cands := perHit[hi]
		if len(cands) > limit {
			cands = cands[:limit]
		}
		if isFocus {
			focus = append(focus, cands...)
		} else {
			others = append(others, cands...)
		}
	}
	sort.SliceStable(focus, func(i, j int) bool { return betterClue(focus[i], focus[j]) })
	sort.SliceStable(others, func(i, j int) bool { return betterClue(others[i], others[j]) })

	var out []string
	for _, c := range append(focus, others...) {
		if len(out) >= k {
			break
		}
		dup := false
		for _, chosen := range out {
			if strings.Contains(c.text, chosen) || strings.Contains(chosen, c.text) {
				dup = true
				break
			}
		}
		if !dup {
			out = append(out, c.text)
		}
	}
	return out
}

// questionOverlap 统计每条命中的原文里出现了多少个不同的题面 n-gram。
func questionOverlap(hitTexts []string, question string) []int {
	qTerms := map[string]bool{}
	for _, run := range runs(question) {
		for _, ng := range ngrams(run) {
			qTerms[ng] = true
		}
	}
	out := make([]int, len(hitTexts))
	for hi, text := range hitTexts {
		seen := map[string]bool{}
		for _, run := range runs(text) {
			for _, ng := range ngrams(run) {
				if qTerms[ng] && !seen[ng] {
					seen[ng] = true
					out[hi]++
				}
			}
		}
	}
	return out
}
