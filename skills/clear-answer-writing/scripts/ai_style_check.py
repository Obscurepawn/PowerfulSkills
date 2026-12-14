#!/usr/bin/env python3
"""检查中文、英文及混排文稿里值得复核的表达，报告行号，不修改文件。

输入为 UTF-8 文本或 Markdown。用 - 读取标准输入，--json 保留全部证据和统计。
退出码：0 无提示，1 有提示，2 输入错误。
"""

import argparse
import math
import json
import re
import statistics
import sys
from pathlib import Path

# ---- 模式 ----------------------------------------------------------------

NEGATION_CAVEAT = re.compile(
    r"(?<!能)不能(?!不)|不代表|不等于|不意味着|并不|未必|不必然|不自动|不一定|无法据此|不足以|"
    r"不证明|不应据此|不宜"
)
HEDGE = re.compile(r"可能|通常|往往|一般来说|一般会|某些|在一定程度上|某种程度上|视情况")
DIRECTIVE = re.compile(r"应当|应该|(?<![对反适响供相])应(?![用答对该当])|必须|需要|要先|务必")
DISCLAIMER = re.compile(
    r"(示例|假设|示意|演示|说明用|举例)[^。；\n]{0,30}?(不是|并非|不代表|而非|不属于)[^。；\n]{0,20}?"
    r"(实测|测量|测得|目标|结果|基准|硬件)|"
    r"(不是|并非)[^。；\n]{0,12}(实测|测量结果|性能目标)|尚未[^。；\n]{0,10}(实机|实测|验证)"
)
DISTINGUISH = (
    r"区分(?!大小写|一下|开来)|"
    r"(?:先|要|需要|有必要|值得)(?:把.{1,12})?(?:分清|区分开来|区分一下|分开看)|"
    r"(?:这|那|它们)(?:其实|本来)?是(?:两个|几个|三个)(?:不同的|独立的)?问题"
)
META = (
    r"(?<![\u4e00-\u9fff])(?:本文|本章|本节|上文|前文)(?:将|会|已|中|主要|介绍|讨论|提到|说明|回顾)|"
    r"前面已经|接下来(?:我们|将|先|再|来)|下面(?:先|再|来)?(?:介绍|讲|看|说明)|"
    r"回到开头|现在可以回到|\bin this (?:article|section|chapter)\b"
)
NOT_A_BUT_B = (
    r"不是[^。；，\n]{1,25}，?而是|不仅[^。；\n]{1,25}(?:更|还|也)|"
    r"\bnot (?:only |just )?[^.!?\n]{1,65}\bbut\b"
)
SUMMARY_TAIL = re.compile(
    r"^(因此|所以|总之|总的来说|综上|这样|也就是说|换句话说|可见|由此)|"
    r"就不会|才(能|有|足以)|取决于[^。]*不取决于|这也解释了"
)
FIRST_PERSON = re.compile(r"我(?!们)")
WE = re.compile(r"我们")
HEADING = re.compile(r"^(#{2,4})\s+(.*)$")
HEADING_CONCLUSION = re.compile(r"不等于|不必然|无法|并不|未必|决定了|还要|需要|要先|^先|是两个问题")
HEADING_QUESTION = re.compile(r"为什么|如何|怎么|怎样|什么|哪|？|\?")


HEADING_OPENER = re.compile(
    r"^(如何|怎么|怎样|为什么|为何|什么是|什么|何时|哪里|哪些|要不要|能不能|是否|不要|避免|"
    r"[A-Za-z0-9_+-]+|[先再从用在把让以按对将由当靠借随不别少多只每])"
)
LIST_MARKER = re.compile(r"^(?:[-*+]|\d+[.)])\s+")


def is_conclusion_heading(title):
    """纯问句标题不算结论式；其余逗号断开的长标题或含结论词的标题算结论式。"""
    if title.rstrip().endswith(("？", "?")):
        return False
    if "，" in title:
        return True
    return not HEADING_QUESTION.search(title) and bool(HEADING_CONCLUSION.search(title))


def heading_prefix_key(title):
    m = HEADING_OPENER.match(title)
    if m:
        tok = m.group(1)
        return tok.lower() if tok.isascii() else tok
    return title[:2]


HEADING_NUM_PREFIX = re.compile(r"^[\d.]+\s*")

SENT_SPLIT = re.compile(r"(?<=[。！？；])")

# 明确的措辞才给提示。情态、第一人称、标题密度和段落等数据仅作对照。
# 格式为（提示名称、建议、匹配模式、仅计数而不提示的次数）。
RULES = {
    "jargon_count": (
        "抽象说法", "原文里有具体的动作或结果吗？",
        r"赋能|抓手|拉通|形成闭环|打造闭环|底层逻辑|降本增效|全链路打通|价值闭环|"
        r"(?<![a-z])(?:leverage synergies|drive alignment|move the needle|"
        r"unlock (?:the )?(?:full )?potential|best[- ]in[- ]class|game[- ]chang(?:er|ing)|"
        r"seamless(?:ly)? integrat(?:e|es|ion)|actionable insights)(?![a-z])", 0),
    "padding_count": (
        "冗长表达", "用更短的说法能保留原意吗？",
        r"(?:进行|开展)(?:了|一次|进一步的)?(?:相应的|相关的|必要的)?"
        r"(?:分析|调整|优化|检查|排查|测试|配置|重试|评估|验证|处理|修改|确认|讨论)(?:操作|工作)?|"
        r"(?<![a-z])(?:in order to|due to the fact that|for the purpose of|"
        r"at this point in time|(?:perform(?:s|ed)?|conduct(?:s|ed)?|carr(?:y|ies|ied) out) (?:an? |the )?"
        r"(?:analysis|evaluation|assessment|review|investigation|retry) of|make (?:a |the )?decision to)(?![a-z])", 0),
    "boilerplate_count": (
        "固定开场或过渡", "省去这句铺垫，读者还能跟上吗？",
        r"这是一个(?:非常|很)?好的问题|值得(?:一提|注意|强调)的是|需要(?:特别)?指出的是|"
        r"在当今.{0,12}(?:时代|世界)|让我们(?:一起|来)?(?:深入|一探)|"
        r"(?<![a-z])(?:great question[!.]|let['’]s (?:dive|delve) (?:into|in)|"
        r"it(?:['’]s| is) (?:important to (?:note|remember)|worth (?:noting|mentioning)) that|"
        r"in today['’]s (?:fast[- ]paced|rapidly (?:changing|evolving))|"
        r"without further ado|as an ai language model|hope this helps[!.])(?![a-z])", 0),
    "blanket_caveat_count": (
        "笼统的限定", "能否说明哪些条件会改变判断？",
        r"仅供参考|不能一概而论|具体.{0,6}以实际情况为准|因人而异|视具体情况而定|"
        r"(?<![a-z])(?:your mileage may vary|results may vary|"
        r"it depends on (?:the |your )?(?:specific |individual )?(?:situation|circumstances)|"
        r"there is no one[- ]size[- ]fits[- ]all (?:answer|solution))(?![a-z])", 0),
    "repeated_caveat_count": (
        "重复限定", "这些限制适用的范围相同吗？相同就考虑合并。",
        r"(?:但|不过|然而)?这(?:也|并|当然|却){0,2}(?:不代表|不意味着|不能说明|不等于)|"
        r"(?<![a-z])this (?:does not|doesn['’]t) (?:necessarily )?(?:mean|imply|guarantee)(?![a-z])", 1),
    "stacked_hedge_count": (
        "重复表达不确定性", "保留一个词能表达原来的把握程度吗？",
        r"(?:似乎|或许|也许|大概)(?:还|也)?可能|可能(?:大概|也许|或许)|"
        r"(?<![a-z])(?:(?:may|might|could) (?:possibly|potentially)|"
        r"(?:perhaps|possibly) (?:may|might|could))(?![a-z])", 0),
    "disclaimer_count": ("重复声明", "这些小节是否需要独立阅读？", DISCLAIMER.pattern, 1),
    "distinguish_count": ("反复预告区别", "能直接写出差别吗？", DISTINGUISH, 4),
    "meta_count": ("频繁预告和回顾", "哪些话能帮助读者找到内容？", META, 3),
    "not_a_but_b_count": (
        "反复对比", "两种说法的差别会影响理解吗？",
        NOT_A_BUT_B, 3),
}
THRESHOLDS = {name: spec[3] for name, spec in RULES.items()}
PATTERNS = {name: re.compile(spec[2], re.I) for name, spec in RULES.items()}


THRESHOLDS["heading_same_prefix"] = 3
COUNT_PER_K_RATES = {
    "distinguish_count": 1.0,
    "meta_count": 0.8,
    "not_a_but_b_count": 0.8,
}


def effective_thresholds(chars):
    limits = dict(THRESHOLDS)
    for key, rate in COUNT_PER_K_RATES.items():
        limits[key] = max(THRESHOLDS[key], math.ceil(chars / 1000 * rate))
    return limits


def strip_non_prose(lines):
    """提取常见 Markdown 正文，保留原行号。"""
    out = []
    fence = None
    in_math = False
    start = 0
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                start = i + 1
                break
    for idx in range(start, len(lines)):
        raw = lines[idx]
        s = raw.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + r"{%d,}" % len(fence), s):
                fence = None
            continue
        if in_math:
            if s == "$$":
                in_math = False
            continue
        marker = re.match(r"^(?:[-+*]\s+|\d+[.)]\s+)?(`{3,}|~{3,})", s)
        if marker or s == "$$":
            fence = marker.group(1) if marker else None
            in_math = marker is None
            out.append((idx + 1, "", "blank"))
            continue
        if re.fullmatch(r"#{1,3}\s+(?:参考资料|参考文献|References)\s*#*", s, re.I):
            break
        if s.startswith("$$") and s.endswith("$$") and len(s) > 4:
            continue
        if not s or s.startswith(">") or s.startswith("|") or s.startswith("![") or s.startswith("<a ") \
                or re.match(r"^\[[^\]]+\]:\s*\S+", s) or s in ("---", "***"):
            out.append((idx + 1, "", "blank"))
            continue
        m = HEADING.match(s)
        if m:
            out.append((idx + 1, m.group(2).strip(), "heading"))
            continue
        if s.startswith("# "):
            continue  # 文章大标题
        if LIST_MARKER.match(s):
            out.append((idx + 1, "", "blank"))
            s = LIST_MARKER.sub("", s, count=1).strip()
            if not s:
                continue
        text = re.sub(r"(`+).+?\1", " ", s)
        text = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", text)  # 引用式链接
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"\$[^$]+\$", "X", text)
        text = re.sub(r"https?://[^\s<>（）)\u4e00-\u9fff]+", " ", text)
        out.append((idx + 1, text, "prose"))
    return out


def paragraphs(items):
    """把连续 prose 行合并成段落：[(起始行号, 段落文本)]。"""
    paras, buf, first = [], [], None
    for ln, text, kind in items:
        if kind == "prose":
            if first is None:
                first = ln
            buf.append(text)
        else:
            if buf:
                paras.append((first, "".join(buf)))
            buf, first = [], None
    if buf:
        paras.append((first, "".join(buf)))
    return paras


def sentences(text):
    return [x for x in SENT_SPLIT.split(text) if x.strip()]


def matches(text, key):
    """具体的示例声明只报一次，同行其他限定仍单独检查。"""
    if key == "repeated_caveat_count":
        text = DISCLAIMER.sub(lambda m: " " * len(m.group()), text)
    return PATTERNS[key].finditer(text)


def analyze(path):
    source = sys.stdin.read() if str(path) == "-" else Path(path).read_text(encoding="utf-8-sig")
    lines = source.lstrip("\ufeff").splitlines()
    items = strip_non_prose(lines)
    prose = "\n".join(t for _, t, k in items if k == "prose")
    chars = len(re.sub(r"\s", "", prose))
    k = max(chars / 1000, 0.001)
    paras = paragraphs(items)
    headings = [(ln, t) for ln, t, kind in items if kind == "heading"]

    def per_k(pat):
        return round(len(pat.findall(prose)) / k, 2)

    # 段尾限定
    tail_hits = []
    for ln, p in paras:
        ss = sentences(p)
        if len(p) >= 40 and ss and (NEGATION_CAVEAT.search(ss[-1]) or HEDGE.search(ss[-1])):
            tail_hits.append((ln, ss[-1].strip()))
    long_paras = [p for p in paras if len(p[1]) >= 40]
    tail_ratio = round(len(tail_hits) / max(len(long_paras), 1), 2)

    # 小节末段总结句
    section_ends = []
    cur_last = None
    for ln, text, kind in items + [(10**9, "", "heading")]:
        if kind == "heading":
            if cur_last:
                section_ends.append(cur_last)
            cur_last = None
        elif kind == "prose":
            cur_last = (ln, text)
    summary_hits = []
    for ln, text in section_ends:
        ss = sentences(text)
        last = ss[-1].strip() if ss else ""
        if last and SUMMARY_TAIL.search(last):
            summary_hits.append((ln, last))
    summary_ratio = round(len(summary_hits) / max(len(section_ends), 1), 2)

    # 标题
    titles = [HEADING_NUM_PREFIX.sub("", t) for _, t in headings]
    concl = [(ln, t) for (ln, t), tt in zip(headings, titles) if is_conclusion_heading(tt)]
    prefix_count = {}
    for (ln, t), tt in zip(headings, titles):
        if tt:
            prefix_count.setdefault(heading_prefix_key(tt), []).append((ln, t))
    worst_prefix = max(prefix_count.items(), key=lambda kv: len(kv[1]), default=("", []))

    para_lens = [len(p) for _, p in long_paras]
    cv = round(statistics.pstdev(para_lens) / statistics.mean(para_lens), 2) if len(para_lens) > 2 else None

    m = {
        "chars": chars,
        "negation_per_k": per_k(NEGATION_CAVEAT),
        "hedge_per_k": per_k(HEDGE),
        "directive_per_k": per_k(DIRECTIVE),
        "caveat_tail_ratio": tail_ratio,
        "headings": len(headings),
        "chars_per_heading": round(chars / max(len(headings), 1)),
        "heading_conclusion_ratio": round(len(concl) / max(len(headings), 1), 2),
        "heading_same_prefix": len(worst_prefix[1]),
        "section_summary_ratio": summary_ratio,
        "first_person_count": len(FIRST_PERSON.findall(prose)),
        "we_count": len(WE.findall(prose)),
        "paragraph_length_cv": cv,
    }

    limits = effective_thresholds(chars)
    flags = []
    for key in RULES:
        evidence = []
        count = 0
        for ln, text, kind in items:
            if kind != "prose":
                continue
            n = sum(1 for _ in matches(text, key))
            if n:
                evidence.append((ln, text))
                count += n
        m[key] = count
        if count > limits[key]:
            flags.append({"metric": key, "value": count, "limit": limits[key],
                          "advice": RULES[key][1], "evidence": evidence})
    # 相同的栏目名可在各章复用，只检查不同标题的起首词。
    if len({title for _, title in worst_prefix[1]}) > limits["heading_same_prefix"]:
        flags.append({"metric": "heading_same_prefix", "value": m["heading_same_prefix"],
                      "limit": limits["heading_same_prefix"], "evidence": worst_prefix[1],
                      "advice": "如果相同的开头方便读者查找，就保留。"})
    notes = ["请结合上下文判断。保留必要的术语、限定和警告。"]
    if re.search(r"[a-zA-Z]", prose):
        notes.append("中英文都检查具体措辞。旧版每千字频率、段尾和人称统计只匹配中文，混排时不宜比较这些数值。")
    if not chars:
        notes.append("未提取到正文，请检查输入格式。")
    return m, flags, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-hits", type=int, default=8, help="每项最多列出的命中行数")
    a = ap.parse_args()
    if a.max_hits < 0:
        ap.error("--max-hits 不能为负数")
    try:
        m, flags, notes = analyze(a.file)
    except (OSError, UnicodeError) as exc:
        print(f"无法读取 {a.file}：{exc}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({"metrics": m, "thresholds": effective_thresholds(m["chars"]), "flags": flags, "notes": notes},
                         ensure_ascii=False, indent=2))
        return 1 if flags else 0
    print(f"正文 {m['chars']} 个非空白字符，共 {len(flags)} 类提示。")
    for f in flags:
        key = f["metric"]
        label = "标题开头重复" if key == "heading_same_prefix" else RULES[key][0]
        print(f"\n{label}（{f['value']} 处）　{f['advice']}")
        for ln, t in f["evidence"][:a.max_hits]:
            if key == "heading_same_prefix":
                print(f"  L{ln}  {t}")
                continue
            match = next(matches(t, key))
            left, right = max(0, match.start() - 25), match.end() + 40
            snippet = ("…" if left else "") + t[left:right] + ("…" if len(t) > right else "")
            print(f"  L{ln}  {snippet}")
        remaining = len(f["evidence"]) - a.max_hits
        if remaining > 0:
            print(f"  另有 {remaining} 行，可用 --json 查看。")
    if not m["chars"]:
        print(notes[-1])
    elif flags:
        print(notes[0])
    return 1 if flags else 0


if __name__ == "__main__":
    raise SystemExit(main())
