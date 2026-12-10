#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
法答网抓取结果 · 自然人姓名脱敏清洗
====================================

脱敏口径（按用户确认）
----------------------
1. 只处理 **自然人姓名**：咨询人、答疑专家、点评专家、责任编辑等署名；
2. 机构名称（各级法院、法学院校、银行等）、法律法规与司法解释全称、
   案例名称、案号一律保持原样，确保法条引用与溯源信息不失真；
3. 姓名统一改为「姓 + 某」（如"张三"→"张某"），复姓保留（"欧阳修"→"欧阳某"），
   少数民族姓名按「·」分段处理（结果形如"古某·赛某"）；
4. 正文中以"原告""被告""劳动者"等角色表述的当事人，以及原已化名的
   "刘某魁""孙某梅"等，均不再改动。

用法
----
    python desensitize.py --dry-run      # 只预览替换结果，不写文件
    python desensitize.py                # 生成 data/articles_脱敏
    python desensitize.py --mode full    # 不保留姓氏，统一改为"某某"

输出
----
    data/articles_脱敏/*.md              脱敏后的正文（文件名与原始一致）
    data/articles_脱敏/_清洗报告.md       规则说明与逐篇统计
    脱敏对照表（内部核对，请勿外传）.csv   原姓名→脱敏值 的对照，供人工核验
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SRC_DIR = SCRIPT_DIR / "data" / "articles"
OUT_DIR = SCRIPT_DIR / "data" / "articles_脱敏"
MAP_FILE = SCRIPT_DIR / "脱敏对照表（内部核对，请勿外传）.csv"
REPORT_NAME = "_清洗报告.md"

# 署名标签
LABEL_RE = re.compile(r"(咨询人|答疑专家|点评专家|点评人|撰稿人|作者)\s*[：:]")
# 版头「责任编辑」
FRONT_RE = re.compile(r"^(- \*\*责任编辑\*\*[：:]\s*)(.+?)\s*$")
# YAML Front Matter 中的 editor 字段
YAML_EDITOR_RE = re.compile(r'^(editor\s*:\s*)"(.*)"\s*$')

# 单位名称的结尾词（用于区分"单位"与"姓名"）
AFFIL_KW = (
    "人民法院", "法院", "人民法庭", "法庭", "审判庭", "研究室", "办公室",
    "委员会", "中心", "庭", "室", "科", "处", "部", "局", "院", "所", "办", "组",
)

# 不可能出现在自然人姓名中的词（注意：不能用「科」「庭」等单字，
# 否则「张科」「李科」这类含「科」字的姓名会被误判为单位名称）
KW_FORBIDDEN_IN_NAME = (
    "人民法院", "法院", "法庭", "审判庭", "研究室", "办公室", "委员会", "中心",
    "大学", "学院", "教授", "导师", "主任", "理事", "会长", "所长", "主编",
    "研究员", "书记", "审判", "执行局",
)

# 复姓
COMPOUND = {
    "欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "长孙",
    "宇文", "司徒", "鲜于", "独孤", "南宫", "万俟", "闻人", "夏侯", "赫连", "澹台",
    "公羊", "太史", "端木", "百里", "呼延", "东郭", "西门", "令狐", "钟离", "申屠",
    "轩辕", "叔孙", "仲孙",
}

NAME_CHAR = re.compile(r"^[\u4e00-\u9fa5·]+$")


def has_affil_kw(text: str) -> bool:
    return any(kw in text for kw in AFFIL_KW)


def has_forbidden_kw(text: str) -> bool:
    return any(kw in text for kw in KW_FORBIDDEN_IN_NAME)


def mask_name(name: str, mode: str = "surname") -> str:
    """把一个姓名转成化名。"""
    compact = name.replace(" ", "").replace("\u3000", "")
    if "·" in compact:  # 少数民族姓名
        parts = [p for p in compact.split("·") if p]
        return "·".join(mask_name(p, mode) for p in parts)
    if mode == "full":
        return "某某" if len(compact) >= 2 else compact
    if len(compact) <= 1:
        return compact
    if compact[:2] in COMPOUND:
        return compact[:2] + "某"
    return compact[0] + "某"


def locate_name(seg: str) -> tuple[int, int] | None:
    """
    在一段「单位 + 姓名」的文本里，定位姓名的起止下标。
    返回 (start, end)；无法判定时返回 None。
    """
    s = seg.rstrip()
    if not s:
        return None
    window = 16 if "·" in s[-16:] else 12
    win_start = max(0, len(s) - window)
    tail = s[win_start:]

    for length in range(2, min(12, len(tail)) + 1):
        cand = tail[-length:]
        if cand[0].isspace():
            continue
        compact = cand.replace(" ", "").replace("\u3000", "")
        if not NAME_CHAR.match(compact):
            continue
        if "某" in compact:  # 已脱敏，跳过
            continue
        if "·" in compact:
            if len(compact) > 12:
                continue
        elif len(compact) > 5:
            continue
        if has_forbidden_kw(compact):
            continue
        prefix = s[: len(s) - length]
        if not prefix:
            continue
        prev = prefix[-1]
        if prev.isspace() or prev in "）)】》" or prefix.endswith(AFFIL_KW):
            return len(s) - length, len(s)
    return None


def mask_line(line: str, mode: str, reps: list[tuple[str, str]]) -> str:
    """处理一行中的全部署名标签。"""
    marks = list(LABEL_RE.finditer(line))
    if not marks:
        return line

    out: list[str] = []
    cursor = 0
    for i, mark in enumerate(marks):
        out.append(line[cursor: mark.end()])
        seg_end = marks[i + 1].start() if i + 1 < len(marks) else len(line)
        seg = line[mark.end(): seg_end]

        lead = seg[: len(seg) - len(seg.lstrip())]
        body = seg.strip()
        hit = locate_name(body) if body else None
        if hit:
            start, end = hit
            original = body[start:end]
            masked = mask_name(original, mode)
            if masked != original:
                reps.append((original, masked))
                body = body[:start] + masked + body[end:]
        else:
            if body:
                reps.append(("⚠未识别:" + body[-20:], "—"))
        out.append(lead + body)
        cursor = seg_end
    out.append(line[cursor:])
    return "".join(out)


def process_text(text: str, mode: str, reps: list[tuple[str, str]]) -> str:
    new_lines = []
    for line in text.split("\n"):
        ym = YAML_EDITOR_RE.match(line)
        if ym:
            name = ym.group(2).strip()
            masked = mask_name(name, mode) if name else name
            if masked != name:
                reps.append((name, masked))
            new_lines.append(f'{ym.group(1)}"{masked}"')
            continue
        fm = FRONT_RE.match(line)
        if fm:
            name = fm.group(2).strip()
            masked = mask_name(name, mode)
            if masked != name:
                reps.append((name, masked))
            new_lines.append(fm.group(1) + masked)
            continue
        new_lines.append(mask_line(line, mode, reps))
    return "\n".join(new_lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="对法答网抓取结果做自然人姓名脱敏")
    parser.add_argument("--mode", choices=["surname", "full"], default="surname",
                        help="surname=保留姓（默认，如蒋某）；full=统一某某")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    parser.add_argument("--src", default=str(SRC_DIR))
    parser.add_argument("--out", default=str(OUT_DIR))
    args = parser.parse_args()

    src = Path(args.src)
    out = Path(args.out)
    if not src.exists():
        print(f"[错误] 源目录不存在：{src}")
        return 1

    files = sorted(src.glob("*.md"))
    if not files:
        print(f"[错误] {src} 下没有 .md 文件")
        return 1

    print(f"源目录：{src}")
    print(f"输出目录：{out if not args.dry_run else '（试运行，不写入）'}")
    print(f"脱敏模式：{'姓+某' if args.mode == 'surname' else '某某'}")
    print(f"待处理文件：{len(files)} 篇\n")

    all_reps: list[tuple[str, str]] = []
    per_file: list[tuple[str, int, int]] = []   # (文件名, 替换处数, 未识别数)
    masked_texts: dict[str, str] = {}

    for f in files:
        text = f.read_text(encoding="utf-8")
        reps: list[tuple[str, str]] = []
        new_text = process_text(text, args.mode, reps)
        masked_texts[f.name] = new_text
        bad = sum(1 for a, _ in reps if a.startswith("⚠未识别"))
        per_file.append((f.name, len(reps) - bad, bad))
        all_reps.extend(reps)

    good = [(a, b) for a, b in all_reps if not a.startswith("⚠未识别")]
    bad = [(a, b) for a, b in all_reps if a.startswith("⚠未识别")]

    # 去重统计
    counter = Counter(a for a, _ in good)
    file_hits: dict[str, set[str]] = defaultdict(set)
    for f in files:
        text = f.read_text(encoding="utf-8")
        for name in counter:
            if name in text:
                file_hits[name].add(f.name)

    print("=" * 64)
    print(f"替换合计：{len(good)} 处")
    print(f"涉及自然人：{len(counter)} 人（去重后）")
    print(f"未识别行：{len(bad)} 处")
    print("=" * 64)

    if args.dry_run:
        print("\n【试运行】替换明细（原值 → 脱敏值）：\n")
        for i, (orig, masked) in enumerate(good, 1):
            print(f"{i:>3}. {orig:<28} → {masked}")
        if bad:
            print("\n【需人工处理】以下段落的姓名未能自动识别：")
            for orig, _ in bad:
                print("   ", orig)
        print("\n试运行结束，未写入任何文件。")
        return 0

    out.mkdir(parents=True, exist_ok=True)
    for name, text in masked_texts.items():
        (out / name).write_text(text, encoding="utf-8")

    # 对照表（供人工核验，含原姓名，切勿外传）
    with open(MAP_FILE, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["原姓名", "脱敏后", "出现次数", "涉及文件数"])
        for name, cnt in counter.most_common():
            writer.writerow([name, mask_name(name, args.mode), cnt, len(file_hits.get(name, ()))])

    # 清洗报告
    report = [
        "# 法答网精选答问 · 脱敏清洗报告",
        "",
        f"- 清洗时间：{__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 源目录：`{src.relative_to(SCRIPT_DIR).as_posix()}`（未改动）",
        f"- 输出目录：`{out.relative_to(SCRIPT_DIR).as_posix()}`",
        f"- 处理文件：{len(files)} 篇",
        f"- 替换姓名：{len(good)} 处，涉及自然人 {len(counter)} 人",
        f"- 脱敏模式：{'保留姓氏（姓 + 某）' if args.mode == 'surname' else '统一替换为某某'}",
        "",
        "## 脱敏规则",
        "",
        "1. 仅处理自然人姓名（咨询人、答疑专家、点评专家、责任编辑等署名）；",
        "2. 机构名称、法律法规与司法解释全称、案例名称、案号一律原样保留；",
        "3. 复姓保留（欧阳某），少数民族姓名按「·」分段处理（古某·赛某）；",
        "4. 正文中的角色化表述（原告、被告、劳动者）及原有化名（刘某魁、孙某梅）不改动。",
        "",
        "## 元信息字段（YAML Front Matter）",
        "",
        "| 字段 | 含义 | 示例 |",
        "| --- | --- | --- |",
        "| title | 文章标题 | 法答网精选答问（第四十批）——专利司法保护专题 |",
        "| article_id | 官网文章编号 | 519921 |",
        "| publish_date | 发布时间（原样保留） | 2026-12-10 08:57:50 |",
        "| publish_date_short | 发布日，便于排序筛选 | 2026-12-10 |",
        "| source | 来源媒体 | 人民法院报 |",
        "| editor | 责任编辑（已脱敏） | 刘某 |",
        "| batch | 栏目批次 | 第四十批 |",
        "| batch_no | 批次序号（数值型，可排序） | 40 |",
        "| topic | 专题名称 | 专利司法保护专题 |",
        "| url | 原文链接 | https://www.court.gov.cn/... |",
        "| fetched_at | 抓取时间 | 2026-12-10 16:51:29 |",
        "| char_count | 正文字符数（数值型） | 3303 |",
        "| tags | 标签数组 | 法答网 / 精选答问 / 第四十批 / 专利司法保护专题 |",
        "",
        "## 逐篇统计",
        "",
        "| 序号 | 文件 | 替换处数 |",
        "| --- | --- | --- |",
    ]
    for i, (name, cnt, _) in enumerate(per_file, 1):
        report.append(f"| {i} | `{name}` | {cnt} |")
    report += [
        "",
        f"> 原姓名与化名的对照关系另见 `{MAP_FILE.name}`，仅供本地核验，请勿随数据外传。",
        "",
    ]
    (out / REPORT_NAME).write_text("\n".join(report), encoding="utf-8")

    print(f"\n已生成：{out}（{len(masked_texts)} 个文件 + 清洗报告）")
    print(f"对照表：{MAP_FILE.name}")
    if bad:
        print(f"\n[注意] 有 {len(bad)} 处署名未能自动识别，请人工处理：")
        for orig, _ in bad:
            print("   ", orig)
    return 0


if __name__ == "__main__":
    sys.exit(main())
