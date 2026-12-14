#!/usr/bin/env python3
"""Safe post-merge repo & OneDrive QBank cleanup tool (dry-run by default).

Usage:
    python tools/clean_repo.py                        # dry-run on repo
    python tools/clean_repo.py --include-onedrive     # dry-run on repo + OneDrive
    python tools/clean_repo.py --apply --prune-branches --include-onedrive
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_ONEDRIVE_DIR = Path(
    r"C:\Users\miyag\OneDrive - qnu.edu.vn\ADM\1 Nhật Bản học\QBank"
)

TMP_MIN_AGE_SECONDS = 24 * 3600

PROTECTED_DATA_NAMES = frozenset({
    "qbank.db",
    "assessment_platform.db",
    "media",
    "cloudflared.exe",
    "jlpt_kanji.json",
    "AI_QC_GUIDELINES.md",
})

PROTECTED_ROOT_NAMES = frozenset({
    ".git",
    "QBank.exe",
    "QBankMCP.exe",
    "GEMINI.md",
    "CLAUDE.md",
    "AGENTS.md",
    "WORKFLOW_MCP_AUTOMATION.md",
    "README.md",
    "VERSION",
    "mcp_manifest.json",
    "app.py",
    "mcp_server.py",
    "mau_nhap",
    "static",
    "templates",
    "tests",
    "tools",
    "workflows",
    "Claude outputs",
})

CACHE_DIR_NAMES = frozenset({".pytest_cache", ".pytest_cache(1)", "__pycache__(1)"})
SCRATCH_DIR_NAMES = frozenset({"scratch", "scratch(1)", "Temp"})

_DRAFT_PATH_RE = re.compile(
    r"(scratch|tmp|\.bak$|\.old\.|_draft|-MYAGI-|\.log$|\.tmp$)",
    re.IGNORECASE,
)


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if *path* is a symlink or Windows NTFS junction/reparse point."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(path, "is_junction", None)
        if callable(is_junc) and is_junc():
            return True
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
        return bool(attrs & reparse_flag)
    except OSError:
        return False


def _is_protected(path: Path, app_root: Path) -> bool:
    """Return True if *path* is protected or is a symlink/junction."""
    if _is_reparse_or_symlink(path):
        return True
    name = path.name
    if name == ".env" or name.startswith(".env."):
        return True
    if name.endswith(".db-wal") or name.endswith(".db-shm"):
        return True
    if path.parent == app_root and name in PROTECTED_ROOT_NAMES:
        return True
    data_dir = app_root / "data"
    if path.parent == data_dir and name in PROTECTED_DATA_NAMES:
        return True
    return False


def _is_stale_zero_tmp(path: Path, now: float) -> bool:
    """Return True only for 0-byte .tmp files older than 24 hours (non-symlink)."""
    if _is_reparse_or_symlink(path) or not path.is_file():
        return False
    if not path.name.endswith(".tmp"):
        return False
    st = path.stat()
    return st.st_size == 0 and (now - st.st_mtime) > TMP_MIN_AGE_SECONDS


def _add_item(
    items: list[dict[str, Any]],
    seen: set[Path],
    path: Path,
    category: str,
    app_root: Path,
) -> None:
    if path in seen or not path.exists() or _is_protected(path, app_root):
        return
    seen.add(path)
    kind = "dir" if path.is_dir() else "file"
    size = 0 if path.is_dir() else path.stat().st_size
    items.append({"path": str(path), "kind": kind, "size": size, "category": category})


def rotate_backups(
    backup_dir: Path,
    keep_backups: int = 1,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Return backup files to delete: stale >24h 0-byte .tmp plus older valid (size > 0) backups."""
    if keep_backups < 1:
        raise ValueError("keep_backups must be >= 1")
    if not backup_dir.is_dir() or _is_reparse_or_symlink(backup_dir):
        return []

    ref_now = time.time() if now is None else now
    to_delete: list[dict[str, Any]] = []
    valid: list[tuple[float, Path, int]] = []

    for entry in backup_dir.iterdir():
        if _is_reparse_or_symlink(entry) or not entry.is_file():
            continue
        st = entry.stat()
        if _is_stale_zero_tmp(entry, ref_now):
            to_delete.append({
                "path": str(entry),
                "kind": "file",
                "size": st.st_size,
                "category": "backup_stale_tmp",
            })
        elif st.st_size == 0 or entry.name.endswith(".tmp"):
            # Do not delete fresh/non-empty .tmp or other 0-byte files, and do not count toward keep_backups
            continue
        else:
            valid.append((st.st_mtime, entry, st.st_size))

    valid.sort(key=lambda t: t[0], reverse=True)
    for _, entry, sz in valid[keep_backups:]:
        to_delete.append({
            "path": str(entry),
            "kind": "file",
            "size": sz,
            "category": "backup_old",
        })
    return to_delete


def _collect_app_root(
    app_root: Path,
    keep_backups: int,
    items: list[dict[str, Any]],
    seen: set[Path],
    is_repo_qbank: bool = False,
    now: float | None = None,
) -> None:
    if not app_root.is_dir() or _is_reparse_or_symlink(app_root):
        return

    ref_now = time.time() if now is None else now

    for dname in CACHE_DIR_NAMES | SCRATCH_DIR_NAMES:
        _add_item(items, seen, app_root / dname, "cache_or_scratch", app_root)

    if is_repo_qbank:
        for dname in ("build", "dist"):
            _add_item(items, seen, app_root / dname, "build_artifact", app_root)
        for spec in app_root.glob("*.spec"):
            _add_item(items, seen, spec, "build_artifact", app_root)

    for root, dirs, _ in os.walk(app_root, followlinks=False):
        root_path = Path(root)
        dirs[:] = [
            d for d in dirs
            if d != ".git" and not _is_reparse_or_symlink(root_path / d)
        ]
        for d in list(dirs):
            if d == "__pycache__":
                _add_item(items, seen, root_path / d, "cache", app_root)
                dirs.remove(d)

    for entry in app_root.iterdir():
        if _is_reparse_or_symlink(entry) or not entry.is_file():
            continue
        name = entry.name
        if name == "qbank.db":
            if entry.stat().st_size == 0:
                _add_item(items, seen, entry, "stray_zero_db", app_root)
            continue
        if (
            name.endswith(".old.py")
            or name.endswith(".bak")
            or re.search(r"-MYAGI-.*\.(csv|db)$", name)
            or _is_stale_zero_tmp(entry, ref_now)
        ):
            _add_item(items, seen, entry, "conflict_or_stale", app_root)

    data_dir = app_root / "data"
    if data_dir.is_dir() and not _is_reparse_or_symlink(data_dir):
        for entry in data_dir.iterdir():
            if _is_protected(entry, app_root):
                continue
            if entry.is_dir():
                if entry.name == "update" or entry.name == "migration" or entry.name.startswith("migration_"):
                    _add_item(items, seen, entry, "migration_or_update", app_root)
            elif entry.is_file():
                n = entry.name
                if (
                    re.search(r"-MYAGI-.*\.db$", n)
                    or re.match(r"qbank_truoc_.*\.db$", n)
                    or _is_stale_zero_tmp(entry, ref_now)
                ):
                    _add_item(items, seen, entry, "data_stale", app_root)

        for b_item in rotate_backups(data_dir / "backup", keep_backups=keep_backups, now=ref_now):
            p = Path(b_item["path"])
            if p not in seen:
                seen.add(p)
                items.append(b_item)


def check_git_untracked_drafts(repo_root: Path) -> list[str]:
    """Return untracked draft/temp paths from `git status` (warning-only)."""
    if not (repo_root / ".git").exists():
        return []
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        return []
    warnings: list[str] = []
    for line in proc.stdout.splitlines():
        if line.startswith("?? "):
            rel = line[3:].strip().strip('"')
            if _DRAFT_PATH_RE.search(rel):
                warnings.append(rel)
    return warnings


def prune_worktrees(repo_root: Path, apply: bool = False) -> list[str]:
    """List (and optionally prune) stale git worktrees."""
    if not (repo_root / ".git").exists():
        return []
    args = ["git", "-C", str(repo_root), "worktree", "prune", "--verbose"]
    if not apply:
        args.append("--dry-run")
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        return []
    lines = [ln.strip() for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
    return lines


def prune_merged_branches(repo_root: Path, apply: bool = False) -> list[str]:
    """List (and optionally delete with safe -d) local branches merged into main."""
    if not (repo_root / ".git").exists():
        return []
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "branch", "--merged", "main"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        return []
    branches = []
    for line in proc.stdout.splitlines():
        name = line.strip()
        if not name or name.startswith("*") or name in ("main", "master"):
            continue
        branches.append(name)
    if apply:
        for b in branches:
            subprocess.run(
                ["git", "-C", str(repo_root), "branch", "-d", b],
                check=False,
                capture_output=True,
                text=True,
            )
    return branches


def plan_cleanup(
    repo_root: Path | None = None,
    onedrive_dir: Path | None = None,
    keep_backups: int = 1,
    prune_branches: bool = False,
    prune_worktrees_flag: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Plan cleanup across repo_root and optional onedrive_dir without deleting."""
    if keep_backups < 1:
        raise ValueError("keep_backups must be >= 1")

    ref_now = time.time() if now is None else now
    items: list[dict[str, Any]] = []
    seen: set[Path] = set()

    if repo_root is not None and repo_root.is_dir() and not _is_reparse_or_symlink(repo_root):
        for dname in CACHE_DIR_NAMES | SCRATCH_DIR_NAMES:
            _add_item(items, seen, repo_root / dname, "cache_or_scratch", repo_root)
        qbank_sub = repo_root / "qbank"
        if qbank_sub.is_dir():
            _collect_app_root(qbank_sub, keep_backups, items, seen, is_repo_qbank=True, now=ref_now)
        else:
            _collect_app_root(repo_root, keep_backups, items, seen, is_repo_qbank=True, now=ref_now)

    if onedrive_dir is not None and onedrive_dir.is_dir():
        _collect_app_root(onedrive_dir, keep_backups, items, seen, is_repo_qbank=False, now=ref_now)

    branches = prune_merged_branches(repo_root, apply=False) if (prune_branches and repo_root) else []
    wt_prunes = (
        prune_worktrees(repo_root, apply=False)
        if ((prune_worktrees_flag or prune_branches) and repo_root)
        else []
    )
    draft_warnings = check_git_untracked_drafts(repo_root) if repo_root else []
    return {
        "items": items,
        "branches": branches,
        "worktree_prunes": wt_prunes,
        "git_draft_warnings": draft_warnings,
        "total_bytes": sum(i["size"] for i in items),
    }


def apply_cleanup(
    plan: dict[str, Any],
    repo_root: Path | None = None,
    prune_branches: bool = False,
    prune_worktrees_flag: bool = False,
) -> dict[str, Any]:
    """Execute deletions from *plan* and return summary."""
    deleted = 0
    errors: list[str] = []
    for item in plan.get("items", []):
        p = Path(item["path"])
        if _is_reparse_or_symlink(p):
            continue
        try:
            if p.is_dir():
                shutil.rmtree(p)
                deleted += 1
            elif p.is_file():
                p.unlink()
                deleted += 1
        except OSError as exc:
            errors.append(f"{p}: {exc}")

    pruned = prune_merged_branches(repo_root, apply=True) if (prune_branches and repo_root) else []
    wt_pruned = (
        prune_worktrees(repo_root, apply=True)
        if ((prune_worktrees_flag or prune_branches) and repo_root)
        else []
    )
    return {
        "deleted": deleted,
        "pruned_branches": pruned,
        "pruned_worktrees": wt_pruned,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe post-merge repo & backup cleanup")
    default_repo = Path(__file__).resolve().parents[2]
    parser.add_argument("--repo-root", type=Path, default=default_repo)
    parser.add_argument("--onedrive-dir", type=Path, default=None)
    parser.add_argument("--include-onedrive", action="store_true")
    parser.add_argument("--keep-backups", type=int, default=1)
    parser.add_argument("--prune-branches", action="store_true")
    parser.add_argument("--prune-worktrees", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Actually delete planned items")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args(argv)

    if args.keep_backups < 1:
        print("Error: --keep-backups must be >= 1", file=sys.stderr)
        return 2

    od_dir = args.onedrive_dir or (DEFAULT_ONEDRIVE_DIR if args.include_onedrive else None)
    plan = plan_cleanup(
        repo_root=args.repo_root,
        onedrive_dir=od_dir,
        keep_backups=args.keep_backups,
        prune_branches=args.prune_branches,
        prune_worktrees_flag=args.prune_worktrees,
    )

    result: dict[str, Any] = {"mode": "apply" if args.apply else "dry-run", "plan": plan}
    if args.apply:
        result["applied"] = apply_cleanup(
            plan,
            repo_root=args.repo_root,
            prune_branches=args.prune_branches,
            prune_worktrees_flag=args.prune_worktrees,
        )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        mb = round(plan["total_bytes"] / (1024 * 1024), 2)
        print(
            f"[{result['mode'].upper()}] {len(plan['items'])} items (~{mb} MB), "
            f"{len(plan['branches'])} merged branches, {len(plan['worktree_prunes'])} stale worktrees"
        )
        for it in plan["items"][:30]:
            print(f"  - [{it['category']}] {it['path']}")
        if len(plan["items"]) > 30:
            print(f"  ... and {len(plan['items']) - 30} more")
        if plan["git_draft_warnings"]:
            print("Git untracked draft warnings:")
            for w in plan["git_draft_warnings"]:
                print(f"  ! {w}")
        if args.apply:
            ap = result["applied"]
            print(
                f"Deleted: {ap['deleted']}, Pruned branches: {len(ap['pruned_branches'])}, "
                f"Pruned worktrees: {len(ap['pruned_worktrees'])}, Errors: {len(ap['errors'])}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
