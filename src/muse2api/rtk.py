"""Deterministic zero-dependency RTK-style tool output compressor for coding agents.

Reduces noisy shell/git/test/grep/directory outputs before sending tool results
to Muse so long coding sessions burn fewer weekly quota tokens and keep context focused.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict

_DETECT_WINDOW = 4096

_RE_GIT_LOG = re.compile(r"^[*|/\\ ]*commit [0-9a-f]{7,40}\b", re.M)
_RE_GIT_DIFF = re.compile(r"^diff --git ", re.M)
_RE_GIT_HUNK = re.compile(r"^@@ ", re.M)
_RE_GIT_STATUS = re.compile(r"^On branch |^nothing to commit|^Changes (?:not |to be )|^Untracked files:", re.M)
_RE_PORCELAIN = re.compile(r"^[ MADRCU?!][ MADRCU?!] \S")
_RE_NUMBERED = re.compile(r"^\s*\d+\|")
_RE_PYTEST = re.compile(r"=== test session starts")
_RE_BUILD = re.compile(
    r"^(?:npm (?:warn|error|ERR!)|yarn (?:warn|error)|\s*Compiling\s+\S+|\s*Downloading\s+\S+|"
    r"added \d+ package|\[ERROR\]|BUILD (?:SUCCESS|FAILED)|\s*Finished\s+|Successfully (?:installed|built)|ERROR:)",
    re.I | re.M,
)
_RE_TREE = re.compile(r"[├└]──|│  ")
_RE_LS_ROW = re.compile(r"^[-dlbcps][rwx-]{9}")
_RE_LS_TOTAL = re.compile(r"^total \d+$", re.M)
_RE_WIN_PATH = re.compile(r"^[A-Za-z]:[\\/]")


def _is_grep_line(line: str) -> bool:
    first = line.find(":")
    if first <= 0:
        return False
    second = line.find(":", first + 1)
    if second <= first + 1:
        return False
    return line[first + 1:second].isdigit()


def _is_path_like(line: str) -> bool:
    t = line.strip()
    if not t:
        return False
    if _RE_WIN_PATH.match(t):
        return True
    if ":" in t:
        return False
    return t.startswith((".", "/")) or "/" in t


def _is_mostly_porcelain(head: str) -> bool:
    lines = [l for l in head.splitlines() if l.strip()]
    if len(lines) < 3:
        return False
    num_hits = sum(1 for l in lines if _RE_NUMBERED.match(l))
    if num_hits / len(lines) >= 0.6:
        return False
    hits = sum(1 for l in lines if _RE_PORCELAIN.match(l))
    return hits / len(lines) >= 0.6


def _filter_git_log(text: str) -> str:
    out: list[str] = []
    cur_commit = ""
    kept_msg = False
    for line in text.splitlines():
        if line.startswith("commit "):
            cur_commit = line.split()[1][:10]
            kept_msg = False
        elif line.startswith(("Author:", "Date:")):
            continue
        elif line.strip() and not kept_msg and cur_commit:
            out.append(f"{cur_commit} {line.strip()}")
            kept_msg = True
            if len(out) >= 60:
                out.append("[... older commits omitted]")
                break
    return "\n".join(out) if out else text


def _filter_git_diff(text: str) -> str:
    out: list[str] = []
    file_lines = 0
    omitted_in_file = 0
    max_per_file = 80
    for line in text.splitlines():
        if line.startswith("diff --git "):
            if omitted_in_file:
                out.append(f"[... {omitted_in_file} diff lines omitted]")
                omitted_in_file = 0
            file_lines = 0
            out.append(line)
            continue
        if line.startswith(("index ", "old mode", "new mode")):
            continue
        if line.startswith(("--- ", "+++ ", "@@ ")):
            out.append(line)
            continue
        if file_lines < max_per_file:
            out.append(line)
            file_lines += 1
        else:
            omitted_in_file += 1
    if omitted_in_file:
        out.append(f"[... {omitted_in_file} diff lines omitted]")
    return "\n".join(out)


def _filter_git_status(text: str) -> str:
    out: list[str] = []
    section_count = 0
    omitted = 0
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("(use "):
            continue
        if line.startswith(("On branch ", "Your branch ", "Changes ", "Untracked files:")):
            if omitted:
                out.append(f"  [... +{omitted} more files]")
                omitted = 0
            section_count = 0
            out.append(s)
            continue
        if section_count < 30:
            out.append(line.rstrip())
            section_count += 1
        else:
            omitted += 1
    if omitted:
        out.append(f"  [... +{omitted} more files]")
    return "\n".join(out)


def _filter_pytest(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    passed_skipped = 0
    in_failures = False
    for line in lines:
        if line.startswith(("=== FAILURES", "=== ERRORS", "=== short test summary")):
            in_failures = True
        if in_failures:
            out.append(line)
            continue
        if " PASSED" in line or line.strip().endswith("... ok"):
            passed_skipped += 1
            continue
        if line.strip():
            out.append(line)
    if passed_skipped:
        out.insert(0, f"[{passed_skipped} passing test lines compacted]")
    return _smart_truncate("\n".join(out), max_lines=120)


def _filter_build(text: str) -> str:
    out: list[str] = []
    skipped = 0
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if re.match(r"^(?:Compiling|Downloading|Fetching|Updating|Unpacking|Reading|Building)\b", s):
            skipped += 1
            continue
        out.append(line.rstrip())
    if skipped:
        out.insert(0, f"[{skipped} progress lines omitted]")
    return _smart_truncate("\n".join(out), max_lines=100)


def _filter_grep(text: str) -> str:
    grouped: dict[str, list[str]] = defaultdict(list)
    order: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        first = line.find(":")
        second = line.find(":", first + 1) if first > 0 else -1
        if first > 0 and second > first + 1 and line[first + 1:second].isdigit():
            fpath = line[:first]
            rest = f"L{line[first + 1:second]}: {line[second + 1:].strip()[:160]}"
            if fpath not in grouped:
                order.append(fpath)
            grouped[fpath].append(rest)
        else:
            if "_other" not in grouped:
                order.append("_other")
            grouped["_other"].append(line[:180])
    out: list[str] = []
    for fpath in order[:40]:
        items = grouped[fpath]
        if fpath != "_other":
            out.append(f"{fpath} ({len(items)} matches):")
        for item in items[:10]:
            out.append(f"  {item}")
        if len(items) > 10:
            out.append(f"  [... +{len(items) - 10} more matches]")
    if len(order) > 40:
        out.append(f"[... +{len(order) - 40} more files]")
    return "\n".join(out)


def _filter_find(text: str) -> str:
    grouped: dict[str, list[str]] = defaultdict(list)
    order: list[str] = []
    for line in text.splitlines():
        p = line.strip()
        if not p:
            continue
        parent = os.path.dirname(p) or "."
        base = os.path.basename(p) or p
        if parent not in grouped:
            order.append(parent)
        grouped[parent].append(base)
    out: list[str] = []
    for parent in order[:40]:
        names = grouped[parent]
        shown = ", ".join(names[:20])
        suffix = f" (+{len(names) - 20} more)" if len(names) > 20 else ""
        out.append(f"{parent}/: {shown}{suffix}")
    if len(order) > 40:
        out.append(f"[... +{len(order) - 40} more directories]")
    return "\n".join(out)


def _filter_ls(text: str) -> str:
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if _RE_LS_ROW.match(s):
            parts = s.split(None, 8)
            if len(parts) >= 9:
                out.append(f"{parts[0][0]} {parts[4]} {parts[8]}")
                continue
        out.append(s)
    return _smart_truncate("\n".join(out), max_lines=80)


def _filter_dedup_log(text: str) -> str:
    out: list[str] = []
    prev: str | None = None
    count = 0
    for line in text.splitlines():
        s = line.rstrip()
        if s == prev:
            count += 1
            continue
        if prev is not None:
            out.append(f"{prev} (x{count})" if count > 1 else prev)
        prev = s
        count = 1
    if prev is not None:
        out.append(f"{prev} (x{count})" if count > 1 else prev)
    return _smart_truncate("\n".join(out), max_lines=100)


def _smart_truncate(text: str, max_lines: int = 90, max_chars: int = 4500) -> str:
    lines = text.splitlines()
    if len(lines) > max_lines:
        head_n = max_lines // 2
        tail_n = max_lines - head_n
        omitted = len(lines) - head_n - tail_n
        text = "\n".join(lines[:head_n] + [f"[... {omitted} lines omitted ...]"] + lines[-tail_n:])
    if len(text) > max_chars:
        half = max_chars // 2
        omitted_chars = len(text) - max_chars
        text = text[:half] + f"\n[... {omitted_chars} chars omitted ...]\n" + text[-half:]
    return text


def detect_filter_name(text: str) -> str | None:
    head = text[:_DETECT_WINDOW]
    if _RE_GIT_LOG.search(head):
        return "git_log"
    if _RE_GIT_DIFF.search(head) or _RE_GIT_HUNK.search(head):
        return "git_diff"
    if _RE_GIT_STATUS.search(head):
        return "git_status"
    if _RE_PYTEST.search(head):
        return "pytest"
    if _RE_BUILD.search(head):
        return "build_output"
    if _is_mostly_porcelain(head):
        return "git_status"
    lines = head.splitlines()
    non_empty = [l for l in lines if l.strip()]
    if any(_is_grep_line(l) for l in non_empty[:5]):
        return "grep"
    if len(non_empty) >= 3 and all(_is_path_like(l) for l in non_empty):
        return "find"
    if _RE_TREE.search(head):
        return "tree"
    if _RE_LS_TOTAL.search(head) or sum(1 for l in lines if _RE_LS_ROW.match(l)) >= 3:
        return "ls"
    if len(non_empty) >= 5:
        return "dedup_log"
    if len(text.splitlines()) >= 60 or len(text) >= 4000:
        return "smart_truncate"
    return None


_FILTERS = {
    "git_log": _filter_git_log,
    "git_diff": _filter_git_diff,
    "git_status": _filter_git_status,
    "pytest": _filter_pytest,
    "build_output": _filter_build,
    "grep": _filter_grep,
    "find": _filter_find,
    "tree": lambda t: _smart_truncate(t, max_lines=80),
    "ls": _filter_ls,
    "dedup_log": _filter_dedup_log,
    "smart_truncate": _smart_truncate,
}


def compress_tool_output(
    text: str,
    *,
    min_chars: int = 1800,
    min_savings_ratio: float = 0.15,
) -> tuple[str, str | None]:
    """Compress verbose tool output deterministically; returns (result, filter_name_or_None)."""
    if not isinstance(text, str) or len(text) < min_chars:
        return text, None
    fname = detect_filter_name(text)
    if not fname:
        return text, None
    fn = _FILTERS[fname]
    compressed = fn(text)
    if not compressed or len(compressed) >= len(text) * (1.0 - min_savings_ratio):
        return text, None
    return compressed, fname
