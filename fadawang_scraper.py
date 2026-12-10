#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
最高人民法院官网「法答网精选答问」增量抓取脚本
=================================================

功能
----
1. 从 https://www.court.gov.cn 的首页、站内搜索结果、法院资讯列表页三个入口
   枚举「法答网」相关问答文章；
2. 抓取每篇文章的标题、来源、发布时间、责任编辑与正文，保存为 Markdown；
3. 与本地 data/index.json 中的历史记录比对，已抓取过的不再重复抓取，
   每次只增量补齐新出现的文章；
4. 每次运行结束重新生成《法答网答问目录.md》，并写入 logs/ 运行日志。

用法
----
双击「启动抓取.bat」即可（推荐）。
命令行方式：
    python fadawang_scraper.py                # 增量更新
    python fadawang_scraper.py --force        # 强制全部重新抓取
    python fadawang_scraper.py --dry-run      # 只列出待抓取清单，不下载
    python fadawang_scraper.py --deep 40      # 列表页回溯 40 页（用于补漏）
    python fadawang_scraper.py --include-related  # 同时抓取其它「法答网」相关新闻

目录结构（均在本脚本所在文件夹内）
    data/index.json          抓取状态（增量比对依据）
    data/articles/*.md       每篇文章的正文
    法答网答问目录.md         全部已抓取文章的清单
    logs/run_*.log           每次运行的日志

依赖
----
仅使用 Python 3.7+ 标准库，无需安装第三方包。
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html as html_module
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# =============================================================================
# 可调整的配置
# =============================================================================

BASE_URL = "https://www.court.gov.cn"
HOME_URL = BASE_URL + "/index.html"

# 站内搜索使用的关键词（会依次检索并合并结果）
SEARCH_KEYWORDS = ["法答网精选答问", "法答网答问", "精选答问"]

# 列表页入口：(相对路径, 栏目名)
LIST_CHANNELS = [
    ("/zixun/gengduo/24.html", "最高人民法院新闻"),
    ("/zixun/gengduo/23.html", "要闻"),
]

# 默认回溯的列表页页数（每页约 20 条）；--deep 可加大
DEFAULT_LIST_PAGES = 8

# 标题命中规则：必须含「法答网」，且（默认）含「答问」或「问答」
TITLE_MUST = "法答网"
TITLE_SHOULD = ("答问", "问答")

# 请求参数（单位：秒）
TIMEOUT = 30
RETRIES = 3
DELAY_MIN, DELAY_MAX = 0.8, 1.6

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 路径
SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"
ARTICLE_DIR = DATA_DIR / "articles"
INDEX_FILE = DATA_DIR / "index.json"
LOG_DIR = SCRIPT_DIR / "logs"
CATALOG_FILE = SCRIPT_DIR / "法答网答问目录.md"

# 首次运行回溯的最早日期（法答网精选答问首篇发布于 2023 年）
EARLIEST_DATE = dt.date(2023, 1, 1)

# 文件名中禁止出现的字符（Windows）
ILLEGAL_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


# =============================================================================
# 日志
# =============================================================================


class Logger:
    """同时输出到控制台与日志文件。"""

    def __init__(self) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.path = LOG_DIR / f"run_{stamp}.log"
        self._fh = open(self.path, "w", encoding="utf-8")

    def __call__(self, msg: str = "") -> None:
        line = f"[{dt.datetime.now():%H:%M:%S}] {msg}" if msg else ""
        print(line)
        self._fh.write(line + "\n")
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


# =============================================================================
# 网络请求
# =============================================================================

_last_request_at = [0.0]


class FetchError(RuntimeError):
    pass


def _polite_sleep() -> None:
    elapsed = time.time() - _last_request_at[0]
    target = random.uniform(DELAY_MIN, DELAY_MAX)
    if elapsed < target:
        time.sleep(target - elapsed)


def _detect_encoding(raw: bytes) -> str:
    m = re.search(rb'charset=["\']?\s*([\w-]+)', raw[:4000], re.I)
    if m:
        enc = m.group(1).decode("ascii", "ignore").lower()
        if enc in ("gb2312", "gbk"):
            return "gb18030"
        if enc in ("utf-8", "utf8"):
            return "utf-8"
        return enc
    return "utf-8"


def http_get(url: str, retries: int = RETRIES) -> str:
    """GET 页面并返回解码后的文本，失败自动重试。"""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        "Referer": BASE_URL + "/",
        "Connection": "close",
    }
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        _polite_sleep()
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                raw = resp.read()
            if not raw:
                raise FetchError("响应内容为空")
            return raw.decode(_detect_encoding(raw), errors="replace")
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, FetchError) as exc:
            last_err = exc
            _last_request_at[0] = time.time()
            if attempt < retries:
                time.sleep(2 * attempt)
    raise FetchError(f"{url} 抓取失败：{last_err}")


# =============================================================================
# HTML 解析工具
# =============================================================================


def strip_tags(fragment: str) -> str:
    return re.sub(r"<[^>]+>", "", fragment)


def clean_title(raw: str) -> str:
    """清理标题：去标签、反转义、压缩空白。"""
    text = raw or ""
    for _ in range(2):  # 处理 &lt;p&gt; 之类二次编码
        text = strip_tags(text)
        text = html_module.unescape(text)
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    text = re.sub(r"\s+", " ", text)
    # 原文标题常在「——」前后断行，转换后会多出空格，这里还原
    text = re.sub(r"\s+(?=——)", "", text)
    text = re.sub(r"(?<=——)\s+", "", text)
    return text.strip(" 　-—")


def absolute_url(href: str) -> str:
    return urllib.parse.urljoin(BASE_URL + "/", href.strip())


def balanced_div(html_text: str, attr_pattern: str) -> str | None:
    """
    提取指定属性所在 <div> 的内部 HTML，按 <div> 嵌套深度配对，避免截断。
    attr_pattern 例如 'id="zoom"'。
    """
    m = re.search(r"<div\b[^>]*" + attr_pattern + r"[^>]*>", html_text, re.I)
    if not m:
        return None
    start = m.end()
    depth = 1
    pos = start
    tag_re = re.compile(r"<(/?)div\b[^>]*>", re.I)
    for tag in tag_re.finditer(html_text, start):
        if tag.group(1):
            depth -= 1
            if depth == 0:
                return html_text[start:tag.start()]
        else:
            depth += 1
    return html_text[start:]


def body_to_markdown(inner_html: str) -> str:
    """把正文 HTML 转成便于阅读的 Markdown 段落。"""
    text = inner_html
    text = re.sub(r"<script.*?</script>", "", text, flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", "", text, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p\s*>", "\n\n", text, flags=re.I)
    text = re.sub(r"<p\b[^>]*>", "\n\n", text, flags=re.I)
    text = re.sub(r"</div\s*>", "\n\n", text, flags=re.I)
    text = re.sub(r"<div\b[^>]*>", "\n\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_module.unescape(text)
    text = text.replace("\u00a0", " ").replace("\r", "")

    lines: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip(" \t\u3000")
        line = re.sub(r"[ \t]{2,}", " ", line)
        if not line:
            continue
        if lines and line == lines[-1]:
            continue
        lines.append(line)

    out: list[str] = []
    for line in lines:
        if re.match(r"^问题\s*\d+\s*[：:]", line):
            out.append("## " + line)
        elif re.match(r"^开栏语$", line):
            out.append("## 开栏语")
        elif re.match(r"^答疑意见\s*[：:]", line):
            out.append(re.sub(r"^答疑意见\s*[：:]\s*", "**答疑意见：** ", line))
        elif re.match(r"^咨询人\s*[：:]", line) or re.match(r"^答疑专家\s*[：:]", line):
            out.append("> " + line)
        else:
            out.append(line)
    return "\n\n".join(out)


# =============================================================================
# 候选文章枚举
# =============================================================================

LINK_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.S | re.I)
HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.I)
TITLE_ATTR_RE = re.compile(r'title\s*=\s*["\'](.*?)["\']', re.S | re.I)


def is_target_title(title: str, include_related: bool = False) -> bool:
    if TITLE_MUST not in title:
        return False
    if include_related:
        return True
    return any(k in title for k in TITLE_SHOULD)


def looks_like_article(url: str) -> bool:
    return bool(re.search(r"/(?:zixun|fabu|shenpan|jianshe)/xiangqing/\d+\.html$", url))


def collect_from_home(include_related: bool) -> list[tuple[str, str, str]]:
    """从首页提取候选链接。"""
    found: list[tuple[str, str, str]] = []
    try:
        page = http_get(HOME_URL)
    except FetchError as exc:
        log(f"  [警告] 首页抓取失败：{exc}")
        return found
    for m in LINK_RE.finditer(page):
        attrs, inner = m.group(1), m.group(2)
        hm = HREF_RE.search(attrs)
        if not hm:
            continue
        url = absolute_url(hm.group(1))
        if not looks_like_article(url):
            continue
        tm = TITLE_ATTR_RE.search(attrs)
        title = clean_title(tm.group(1) if tm else strip_tags(inner))
        if title and is_target_title(title, include_related):
            found.append((url, title, ""))
    return found


ITEM_RE = re.compile(r"<li\b[^>]*>(.*?)</li>", re.S | re.I)


def parse_list_items(page: str) -> list[tuple[str, str, str]]:
    """解析列表型页面（搜索结果页、栏目列表页）的条目。"""
    items: list[tuple[str, str, str]] = []
    for block in ITEM_RE.finditer(page):
        seg = block.group(1)
        am = LINK_RE.search(seg)
        if not am:
            continue
        hm = HREF_RE.search(am.group(1))
        if not hm:
            continue
        url = absolute_url(hm.group(1))
        if not looks_like_article(url):
            continue
        tm = TITLE_ATTR_RE.search(am.group(1))
        title = clean_title(tm.group(1) if tm else strip_tags(am.group(2)))
        dm = re.search(r'<i class="date">\s*([0-9\-/]+)', seg)
        date = dm.group(1) if dm else ""
        items.append((url, title, date))
    return items


def collect_from_search(include_related: bool, max_pages: int = 30) -> list[tuple[str, str, str]]:
    """遍历站内搜索结果（可回溯全部历史）。"""
    found: list[tuple[str, str, str]] = []
    for kw in SEARCH_KEYWORDS:
        page_no = 1
        total_pages = 1
        while page_no <= min(total_pages, max_pages):
            url = f"{BASE_URL}/search.html?" + urllib.parse.urlencode(
                {"content": kw, "page": page_no}
            )
            try:
                page = http_get(url)
            except FetchError as exc:
                log(f"  [警告] 搜索页抓取失败：{exc}")
                break
            items = parse_list_items(page)
            for item in items:
                if is_target_title(item[1], include_related):
                    found.append(item)
            hits = [int(n) for n in re.findall(r"page=(\d+)", page)]
            if hits:
                total_pages = max(hits)
            if not items:
                break
            page_no += 1
        log(f"  搜索「{kw}」：命中 {sum(1 for i in found)} 条候选（累计）")
    return found


def collect_from_lists(
    include_related: bool, max_pages: int, stop_date: dt.date
) -> list[tuple[str, str, str]]:
    """遍历栏目列表页，用于兜住搜索索引尚未收录的最新文章。"""
    found: list[tuple[str, str, str]] = []
    for rel_path, name in LIST_CHANNELS:
        base = BASE_URL + rel_path
        for page_no in range(1, max_pages + 1):
            url = base if page_no == 1 else base.replace(".html", f"_{page_no}.html")
            try:
                page = http_get(url)
            except FetchError as exc:
                log(f"  [警告] 列表页抓取失败：{exc}")
                break
            items = parse_list_items(page)
            if not items:
                break
            for item in items:
                if is_target_title(item[1], include_related):
                    found.append(item)
            dates = [i[2] for i in items if i[2]]
            oldest = min(dates) if dates else ""
            if oldest and _parse_date(oldest) and _parse_date(oldest) < stop_date:
                break
        log(f"  列表「{name}」：扫描至第 {page_no} 页")
    return found


def _parse_date(text: str) -> dt.date | None:
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text or "")
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


# =============================================================================
# 文章解析
# =============================================================================


def parse_article(page_html: str, url: str) -> dict:
    """解析文章页，返回标题、时间、来源、正文等字段。"""
    tm = re.search(r'<div class="title">\s*(.*?)\s*</div>', page_html, re.S)
    if tm:
        title = clean_title(tm.group(1))
    else:
        hm = re.search(r"<title>\s*(.*?)\s*</title>", page_html, re.S)
        title = clean_title(hm.group(1)) if hm else ""
        title = re.sub(r"\s*-\s*中华人民共和国最高人民法院$", "", title)

    dm = re.search(r"发布时间[：:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s+[0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?)", page_html)
    publish = dm.group(1).strip() if dm else ""

    sm = re.search(r"来源[：:]\s*([^<\s][^<]*)", page_html)
    source = clean_title(sm.group(1)) if sm else ""

    em = re.search(r"责任编辑[：:]\s*([^<]*)", page_html)
    editor = clean_title(em.group(1)) if em else ""

    inner = balanced_div(page_html, 'id="zoom"')
    if inner is None:
        inner = balanced_div(page_html, 'class="txt_txt"') or ""
    body = body_to_markdown(inner)

    return {
        "title": title,
        "publish": publish,
        "source": source,
        "editor": editor,
        "body": body,
    }


def batch_of(title: str) -> str:
    m = re.search(r"第([一二三四五六七八九十百零〇\d]+)批", title)
    return f"第{m.group(1)}批" if m else ""


def topic_of(title: str) -> str:
    for sep in ("——", "—", "：", ":"):
        if sep in title:
            part = title.split(sep, 1)[1].strip()
            if part and part != title:
                return part
    m = re.search(r"[（(][^）)]*[）)]\s*(.+)$", title)
    return m.group(1).strip() if m else ""


def safe_filename(date_prefix: str, title: str, url: str, used: set[str]) -> str:
    stem = f"{date_prefix}_{title}" if date_prefix else title
    stem = ILLEGAL_FILENAME_CHARS.sub("", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    if len(stem) > 80:
        stem = stem[:80].rstrip(" .")
    candidate = stem
    n = 2
    while candidate in used:
        candidate = f"{stem}_{n}"
        n += 1
    used.add(candidate)
    return candidate + ".md"


CN_NUM = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
          "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_to_int(text: str) -> int | None:
    """把「四十」「二十九」「十」「十二」等中文数字转成整数。"""
    s = (text or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if all(ch in CN_NUM for ch in s):  # 逐位，如「二〇二四」
        value = 0
        for ch in s:
            value = value * 10 + CN_NUM[ch]
        return value
    if "十" in s:
        left, _, right = s.partition("十")
        if left and left not in CN_NUM:
            return None
        if right and right not in CN_NUM:
            return None
        tens = CN_NUM.get(left, 1) if left else 1
        ones = CN_NUM.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


def yaml_str(value) -> str:
    """输出 YAML 双引号字符串，转义反斜杠与双引号，压掉换行。"""
    text = "" if value is None else str(value)
    text = re.sub(r"[\r\n]+", " ", text).strip()
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def build_front_matter(meta: dict, body: str) -> list[str]:
    """生成 YAML Front Matter（供 Obsidian / RAG / 静态站点直接读取）。"""
    publish = meta.get("publish") or ""
    tags: list[str] = ["法答网", "精选答问"]
    for extra in (meta.get("batch"), meta.get("topic")):
        if extra and extra not in tags:
            tags.append(extra)

    fm = [
        "---",
        f"title: {yaml_str(meta.get('title'))}",
        f"article_id: {yaml_str(meta.get('id'))}",
        f"publish_date: {yaml_str(publish)}",
        f"publish_date_short: {yaml_str(publish[:10])}",
        f"source: {yaml_str(meta.get('source'))}",
    ]
    if meta.get("editor"):
        fm.append(f"editor: {yaml_str(meta['editor'])}")
    if meta.get("batch"):
        fm.append(f"batch: {yaml_str(meta['batch'])}")
        no = cn_to_int(re.sub(r"[^一二三四五六七八九十百零〇\d]", "", meta["batch"]))
        if no:
            fm.append(f"batch_no: {no}")
    if meta.get("topic"):
        fm.append(f"topic: {yaml_str(meta['topic'])}")
    fm += [
        f"url: {yaml_str(meta.get('url'))}",
        f"fetched_at: {yaml_str(meta.get('fetched_at'))}",
        f"char_count: {len(body or '')}",
        "tags:",
    ]
    fm += [f"  - {yaml_str(t)}" for t in tags]
    fm.append("---")
    return fm


def render_markdown(meta: dict, body: str) -> str:
    lines = build_front_matter(meta, body) + [
        "",
        f"# {meta['title']}",
        "",
        f"- **发布日期**：{meta.get('publish') or '未标注'}",
        f"- **来源**：{meta.get('source') or '未标注'}",
    ]
    if meta.get("batch"):
        lines.append(f"- **栏目批次**：{meta['batch']}")
    if meta.get("topic"):
        lines.append(f"- **专题**：{meta['topic']}")
    lines += [
        f"- **原文链接**：{meta['url']}",
        f"- **抓取时间**：{meta['fetched_at']}",
    ]
    if meta.get("editor"):
        lines.append(f"- **责任编辑**：{meta['editor']}")
    lines += [
        "",
        "---",
        "",
        body or "（正文未能解析，请访问原文链接核对）",
        "",
        "---",
        "",
        "> 本文由本地脚本自动抓取自最高人民法院官方网站，仅供学习研究使用，"
        "引用请以官网上发布的原文为准。",
        "",
    ]
    return "\n".join(lines)


# =============================================================================
# 状态（增量比对）
# =============================================================================


def load_index() -> dict:
    if not INDEX_FILE.exists():
        return {"version": 1, "updated_at": "", "articles": {}}
    try:
        with open(INDEX_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data.setdefault("articles", {})
        return data
    except Exception as exc:
        backup = INDEX_FILE.with_suffix(".json.bak")
        try:
            os.replace(INDEX_FILE, backup)
            log(f"  [警告] 索引文件损坏（{exc}），已备份为 {backup.name}，本次按全新抓取处理。")
        except Exception:
            log(f"  [警告] 索引文件损坏（{exc}），本次按全新抓取处理。")
        return {"version": 1, "updated_at": "", "articles": {}}


def save_index(index: dict) -> None:
    index["updated_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp = INDEX_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, INDEX_FILE)


def title_key(title: str) -> str:
    return re.sub(r"[\s\u3000]+", "", title or "")


def article_id(url: str) -> str:
    m = re.search(r"/xiangqing/(\d+)\.html", url)
    return m.group(1) if m else ""


# =============================================================================
# 目录生成
# =============================================================================


def rebuild_catalog(index: dict) -> None:
    records = list(index["articles"].values())
    records.sort(key=lambda r: (r.get("publish") or "", r.get("title") or ""), reverse=True)

    lines = [
        "# 法答网精选答问 · 本地抓取目录",
        "",
        f"- 累计篇数：**{len(records)}**",
        f"- 目录更新时间：{dt.datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 数据来源：{BASE_URL}",
        "",
        "| 序号 | 批次 | 专题 | 发布日期 | 标题 | 本地文件 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for i, r in enumerate(records, 1):
        lines.append(
            "| {i} | {batch} | {topic} | {date} | {title} | `{file}` |".format(
                i=i,
                batch=r.get("batch") or "-",
                topic=r.get("topic") or "-",
                date=(r.get("publish") or "-")[:10],
                title=(r.get("title") or "").replace("|", "｜"),
                file=Path(r.get("file", "")).name,
            )
        )
    lines.append("")
    CATALOG_FILE.write_text("\n".join(lines), encoding="utf-8")


# =============================================================================
# 主流程
# =============================================================================


def main() -> int:
    parser = argparse.ArgumentParser(
        description="抓取最高人民法院官网「法答网精选答问」，支持增量更新。"
    )
    parser.add_argument("--force", action="store_true", help="忽略历史记录，全部重新抓取")
    parser.add_argument("--dry-run", action="store_true", help="只列出待抓取清单，不下载")
    parser.add_argument("--deep", type=int, default=DEFAULT_LIST_PAGES, help="列表页回溯页数，默认 8")
    parser.add_argument("--include-related", action="store_true", help="同时抓取其它法答网相关新闻")
    parser.add_argument("--no-list", action="store_true", help="跳过列表页扫描，仅用搜索与首页")
    args = parser.parse_args()

    ARTICLE_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    started = dt.datetime.now()
    log("=" * 62)
    log("最高人民法院官网 · 法答网精选答问 增量抓取")
    log(f"运行时间：{started:%Y-%m-%d %H:%M:%S}")
    log(f"工作目录：{SCRIPT_DIR}")
    log("=" * 62)

    index = load_index()
    articles = index["articles"]
    log(f"本地已有记录：{len(articles)} 篇")

    seen_ids = {a.get("id"): u for u, a in articles.items() if a.get("id")}
    seen_titles = {title_key(a.get("title", "")): u for u, a in articles.items() if a.get("title")}

    # ---- 1. 枚举候选 ----
    log("\n[1/4] 枚举候选文章…")
    candidates: list[tuple[str, str, str]] = []
    candidates += collect_from_home(args.include_related)
    candidates += collect_from_search(args.include_related)
    if not args.no_list:
        stop = EARLIEST_DATE
        if articles:
            newest = max((_parse_date(a.get("publish", "")) or EARLIEST_DATE) for a in articles.values())
            stop = max(EARLIEST_DATE, newest - dt.timedelta(days=120))
        candidates += collect_from_lists(args.include_related, args.deep, stop)

    # 去重（同一 URL 只保留一次，保留首次出现的标题）
    unique: dict[str, tuple[str, str, str]] = {}
    for url, title, date in candidates:
        if url not in unique or (not unique[url][1] and title):
            unique[url] = (url, title, date)
    log(f"  候选合计：{len(unique)} 个唯一链接")

    # ---- 2. 与本地比对，筛出新文章 ----
    log("\n[2/4] 与本地记录比对…")
    todo: list[tuple[str, str, str]] = []
    skipped = 0
    for url, title, date in unique.values():
        if not args.force:
            if url in articles:
                rec = articles[url]
                if (SCRIPT_DIR / rec.get("file", "")).exists():
                    skipped += 1
                    continue
                todo.append((url, title or rec.get("title", ""), date))
                continue
            aid = article_id(url)
            if aid and aid in seen_ids:
                skipped += 1
                continue
            if title and title_key(title) in seen_titles:
                skipped += 1
                continue
        todo.append((url, title, date))
    log(f"  已存在跳过：{skipped} 篇")
    log(f"  本次待抓取：{len(todo)} 篇")

    if not todo:
        log("\n  没有新文章，无需抓取。")
        rebuild_catalog(index)
        log(f"\n目录已刷新：{CATALOG_FILE.name}")
        log(f"当前累计：{len(articles)} 篇")
        log("\n" + "=" * 62)
        log("完成。本地已是最新。")
        return 0

    if args.dry_run:
        log("\n[试运行] 待抓取清单：")
        for i, (url, title, date) in enumerate(todo, 1):
            log(f"  {i:>2}. [{date or '---- -- --'}] {title or '(标题待解析)'}  {url}")
        log("\n试运行结束，未做任何下载。")
        return 0

    # ---- 3. 抓取并保存 ----
    log(f"\n[3/4] 开始抓取正文（共 {len(todo)} 篇，间隔约 1 秒）…")
    used_names = {Path(a.get("file", "")).stem for a in articles.values()}
    ok, failed = 0, []

    for i, (url, title, list_date) in enumerate(todo, 1):
        log(f"  ({i}/{len(todo)}) {title or url}")
        try:
            page = http_get(url)
            parsed = parse_article(page, url)
        except FetchError as exc:
            log(f"       [失败] {exc}")
            failed.append((url, title, str(exc)))
            continue

        final_title = parsed["title"] or title or f"未命名-{article_id(url)}"
        body = parsed["body"]
        if not body.strip():
            log("       [提示] 正文为空，仍记录链接以便人工复核")

        publish = parsed["publish"] or (f"{list_date} 00:00:00" if list_date else "")
        date_prefix = (publish or "")[:10] or dt.date.today().isoformat()
        # 已抓过的文章沿用原文件名，避免重复运行时产生 _2、_3 副本
        old = articles.get(url)
        if old and old.get("file"):
            rel_path = Path(old["file"])
        else:
            others = {Path(a.get("file", "")).stem
                      for u2, a in articles.items() if u2 != url}
            fname = safe_filename(date_prefix, final_title, url, others | used_names)
            rel_path = Path("data") / "articles" / fname
        abs_path = SCRIPT_DIR / rel_path

        meta = {
            "title": final_title,
            "id": article_id(url),
            "publish": publish,
            "source": parsed["source"],
            "editor": parsed["editor"],
            "batch": batch_of(final_title),
            "topic": topic_of(final_title),
            "url": url,
            "fetched_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        abs_path.write_text(render_markdown(meta, body), encoding="utf-8")

        articles[url] = {
            "id": article_id(url),
            "title": final_title,
            "batch": meta["batch"],
            "topic": meta["topic"],
            "publish": publish,
            "source": parsed["source"],
            "editor": parsed["editor"],
            "file": rel_path.as_posix(),
            "chars": len(body),
            "hash": hashlib.sha1(body.encode("utf-8")).hexdigest()[:16],
            "fetched_at": meta["fetched_at"],
        }
        seen_ids[article_id(url)] = url
        seen_titles[title_key(final_title)] = url
        ok += 1
        log(f"       已保存：{rel_path.name}（{len(body)} 字）")

        save_index(index)  # 每篇即时落盘，中途中断也不丢进度

    save_index(index)

    # ---- 4. 收尾 ----
    log("\n[4/4] 更新目录…")
    rebuild_catalog(index)

    log("\n" + "-" * 62)
    log(f"本次新增：{ok} 篇；跳过已存在：{skipped} 篇；失败：{len(failed)} 篇")
    log(f"本地累计：{len(articles)} 篇")
    log(f"文章目录：{ARTICLE_DIR}")
    log(f"清单文件：{CATALOG_FILE.name}")
    if failed:
        log("\n以下文章抓取失败，下次运行会自动重试：")
        for url, title, err in failed:
            log(f"  - {title or '(无标题)'}  {url}")
    log(f"耗时：{(dt.datetime.now() - started).total_seconds():.1f} 秒")
    log("=" * 62)
    return 0 if not failed else 1


log = Logger()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("\n已中断。已抓取的内容均已保存，下次运行会继续增量补齐。")
        sys.exit(130)
    except Exception as exc:  # 兜底，避免双击运行时窗口瞬间关闭看不到错误
        import traceback

        log("\n[未预期错误] " + str(exc))
        log(traceback.format_exc())
        sys.exit(1)
    finally:
        log.close()
