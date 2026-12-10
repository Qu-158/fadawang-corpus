#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一键发布：抓取 → 脱敏 → 提交 → 推送
=====================================

双击 `上传更新.bat` 即执行本脚本，完成以下流程：

1. 增量抓取最高人民法院官网「法答网精选答问」（`fadawang_scraper.py`）
2. 重新生成脱敏语料（`desensitize.py`）
3. `git add -A` 暂存变更
4. **安全检查**：若暂存区出现未脱敏原件、姓名对照表等敏感文件，立即中止并回滚暂存
5. 有实质变更则提交并推送；无变更则安静退出

设计说明
--------
- 批处理（.bat）在 chcp 65001 下解析含中文的行会出错，因此 .bat 只保留 ASCII 提示，
  全部中文输出与判断逻辑放在本脚本中；
- 仅"清洗报告时间戳"变动时不产生提交，避免仓库历史被空提交污染；
- 推送失败（断网、凭证过期）不会破坏本地提交，下次运行可继续推送。

用法
----
    python publish.py              完整流程
    python publish.py --dry-run    只演示将发生什么，不提交、不推送
    python publish.py --no-push    提交但不推送
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INDEX_FILE = ROOT / "data" / "index.json"

# 绝不允许进入版本库的路径（.gitignore 之外的第二道闸门）
FORBIDDEN_PREFIX = ("data/articles/", "logs/", "data_备份")
FORBIDDEN_NAME = ("index.json",)
FORBIDDEN_SUFFIX = (".csv",)

REPORT_NAME = "_清洗报告.md"
# 每次运行都会刷新"生成时间"的产物，语料无变化时不单独提交
TIMESTAMP_ARTIFACTS = {REPORT_NAME, "法答网答问目录.md"}


def say(msg: str = "") -> None:
    print(msg, flush=True)


def run(cmd: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture,
    )


def git(*args: str, capture: bool = True) -> subprocess.CompletedProcess:
    return run(["git", *args], capture=capture)


def count_articles() -> int:
    try:
        data = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        return len(data.get("articles", {}))
    except Exception:
        return -1


def staged_files() -> list[str]:
    proc = git("diff", "--cached", "--name-only")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def is_forbidden(path: str) -> bool:
    p = path.replace("\\", "/")
    if p.startswith(FORBIDDEN_PREFIX):
        return True
    if Path(p).name in FORBIDDEN_NAME:
        return True
    return p.endswith(FORBIDDEN_SUFFIX)


def main() -> int:
    parser = argparse.ArgumentParser(description="法答网语料一键发布：抓取→脱敏→提交→推送")
    parser.add_argument("--dry-run", action="store_true", help="只演示流程，不提交不推送")
    parser.add_argument("--no-push", action="store_true", help="提交但不推送")
    args = parser.parse_args()

    started = dt.datetime.now()
    say("=" * 62)
    say("法答网语料 · 一键更新")
    say(f"运行时间：{started:%Y-%m-%d %H:%M:%S}")
    say(f"工作目录：{ROOT}")
    say("=" * 62)

    if not (ROOT / ".git").exists():
        say("[错误] 当前目录不是 Git 仓库，无法提交。请先在 E:\\Qu 执行 git init。")
        return 1

    before = count_articles()

    # ---------- 1. 抓取 ----------
    say("\n[1/4] 增量抓取…")
    code = run([sys.executable, str(ROOT / "fadawang_scraper.py")]).returncode
    after = count_articles()
    new_count = max(0, after - before) if before >= 0 and after >= 0 else 0
    if code not in (0, 1):
        say(f"[警告] 抓取脚本异常退出（代码 {code}），继续后续步骤。")
    elif code == 1:
        say("[提示] 有部分文章抓取失败，已记录日志，下次运行会自动重试。")
    say(f"       本次新增 {new_count} 篇，本地累计 {after} 篇")

    # ---------- 2. 脱敏 ----------
    say("\n[2/4] 重新生成脱敏语料…")
    code = run([sys.executable, str(ROOT / "desensitize.py")]).returncode
    if code != 0:
        say(f"[警告] 脱敏脚本异常退出（代码 {code}），请检查后重跑。")
        return 1

    # ---------- 3. 暂存与安全检查 ----------
    say("\n[3/4] 检查待提交内容…")
    git("add", "-A")
    staged = staged_files()
    if not staged:
        say("       没有文件变更，仓库已是最新。")
        say("\n" + "=" * 62)
        say("完成：无需提交。")
        return 0

    bad = [p for p in staged if is_forbidden(p)]
    if bad:
        say("\n[已中止] 暂存区出现敏感文件，可能包含真实姓名或本地状态：")
        for p in bad:
            say(f"         - {p}")
        git("reset", "-q")
        say("\n已回滚暂存区，未做任何提交。请检查 .gitignore 后重试。")
        return 2

    say(f"       待提交文件 {len(staged)} 个：")
    for p in staged[:8]:
        say(f"         · {p}")
    if len(staged) > 8:
        say(f"         … 另有 {len(staged) - 8} 个")

    # 仅"生成时间"类产物变动时跳过提交，避免空提交污染历史
    if new_count == 0 and all(Path(p).name in TIMESTAMP_ARTIFACTS for p in staged):
        say("\n       语料无变化（仅目录/报告的时间戳更新），跳过提交。")
        if args.dry_run:
            git("reset", "-q")
        else:
            git("restore", "--source=HEAD", "--staged", "--worktree", "--", *staged)
        say("\n" + "=" * 62)
        say("完成：本地与远端均已是最新。")
        return 0

    if args.dry_run:
        say("\n[试运行] 将执行：git commit + git push，此处不实际执行。")
        return 0

    # ---------- 4. 提交与推送 ----------
    say("\n[4/4] 提交并推送…")
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    if new_count:
        message = f"更新语料：{stamp}（新增 {new_count} 篇）"
        body = f"自动更新：抓取 {new_count} 篇新文章并重新生成脱敏版本。"
    else:
        message = f"更新文档与脚本：{stamp}"
        body = "自动更新：本次无新增语料，仅提交代码或文档改动。"
    proc = git("commit", "-m", message, "-m", body)
    if proc.returncode != 0:
        say("[错误] 提交失败：")
        say((proc.stdout + proc.stderr).strip()[:800])
        return 1
    say(f"       已提交：{message}")

    if args.no_push:
        say("       已跳过推送（--no-push）。")
        return 0

    proc = git("push", "-u", "origin", "HEAD")
    if proc.returncode != 0:
        say("\n[警告] 推送失败，本地提交已保留。常见原因与处理：")
        say("  1) 未登录或凭证过期 → 在终端执行 gh auth login")
        say("  2) 网络不可达       → 恢复网络后重新双击本文件")
        say("  3) 远端有新提交     → 执行 git pull --rebase 后重试")
        say("\n原始输出：")
        say((proc.stdout + proc.stderr).strip()[:800])
        return 1

    remote = git("remote", "get-url", "origin").stdout.strip()
    say(f"       已推送至：{remote}")
    say("\n" + "=" * 62)
    say(f"完成：新增 {new_count} 篇，提交 {len(staged)} 个文件，耗时 "
        f"{(dt.datetime.now() - started).total_seconds():.0f} 秒。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
