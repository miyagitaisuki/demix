"""Tests for tools/clean_repo.py."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import clean_repo  # noqa: E402


def test_dry_run_default_makes_no_changes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    qb = repo / "qbank"
    (qb / ".pytest_cache").mkdir(parents=True)
    (qb / "scratch").mkdir()
    (qb / "mcp_server.old.py").write_text("old", encoding="utf-8")
    bdir = qb / "data" / "backup"
    bdir.mkdir(parents=True)
    (bdir / "old.json").write_text("123", encoding="utf-8")

    rc = clean_repo.main(["--repo-root", str(repo)])
    assert rc == 0
    assert (qb / ".pytest_cache").exists()
    assert (qb / "scratch").exists()
    assert (qb / "mcp_server.old.py").exists()
    assert (bdir / "old.json").exists()


def test_apply_deletes_junk_and_protects_core_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    qb = repo / "qbank"
    data = qb / "data"
    media = data / "media"
    media.mkdir(parents=True)

    # Protected files
    (data / "qbank.db").write_bytes(b"sqlite-db")
    (data / "assessment_platform.db").write_bytes(b"assess-db")
    (media / "a.mp3").write_bytes(b"mp3")
    (data / "cloudflared.exe").write_bytes(b"exe")
    (qb / "QBank.exe").write_bytes(b"exe")
    (qb / "GEMINI.md").write_text("rules", encoding="utf-8")

    # Junk files & dirs
    (qb / ".pytest_cache").mkdir()
    (qb / "__pycache__").mkdir()
    (qb / "scratch").mkdir()
    (qb / "mcp_server.old.py").write_text("old", encoding="utf-8")
    (qb / "mau.csv.bak").write_text("bak", encoding="utf-8")
    (data / "qbank-MYAGI-DS225.db").write_bytes(b"old")
    (data / "update").mkdir()
    (data / "update" / "QBank.new.exe").write_bytes(b"new")
    (data / "migration_tfng").mkdir()
    (data / "migration_tfng" / "rep.md").write_text("rep", encoding="utf-8")

    rc = clean_repo.main(["--repo-root", str(repo), "--apply"])
    assert rc == 0

    for kept in [
        data / "qbank.db",
        data / "assessment_platform.db",
        media / "a.mp3",
        data / "cloudflared.exe",
        qb / "QBank.exe",
        qb / "GEMINI.md",
    ]:
        assert kept.exists(), f"Expected protected: {kept}"

    for gone in [
        qb / ".pytest_cache",
        qb / "__pycache__",
        qb / "scratch",
        qb / "mcp_server.old.py",
        qb / "mau.csv.bak",
        data / "qbank-MYAGI-DS225.db",
        data / "update",
        data / "migration_tfng",
    ]:
        assert not gone.exists(), f"Expected deleted: {gone}"


def test_protected_wal_shm_and_env_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    qb = repo / "qbank"
    data = qb / "data"
    data.mkdir(parents=True)

    protected = [
        data / "qbank.db-wal",
        data / "qbank.db-shm",
        data / "qbank(1).db-shm",
        qb / ".env",
        qb / ".env.local",
        repo / ".env",
    ]
    for p in protected:
        p.write_text("secret", encoding="utf-8")

    rc = clean_repo.main(["--repo-root", str(repo), "--apply"])
    assert rc == 0
    for p in protected:
        assert p.exists(), f"Protected file was deleted: {p}"


def test_zero_byte_tmp_age_24h_threshold(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    data = repo / "qbank" / "data"
    bdir = data / "backup"
    bdir.mkdir(parents=True)

    now = 1_700_000_000.0
    stale_data = data / "stale.tmp"
    fresh_data = data / "fresh.tmp"
    nonempty_data = data / "nonempty.tmp"
    stale_bkp = bdir / "stale_bkp.tmp"
    fresh_bkp = bdir / "fresh_bkp.tmp"

    stale_data.write_bytes(b"")
    fresh_data.write_bytes(b"")
    nonempty_data.write_bytes(b"1234567890")
    stale_bkp.write_bytes(b"")
    fresh_bkp.write_bytes(b"")

    os.utime(stale_data, (now - 90_000, now - 90_000))
    os.utime(fresh_data, (now - 3_600, now - 3_600))
    os.utime(nonempty_data, (now - 90_000, now - 90_000))
    os.utime(stale_bkp, (now - 90_000, now - 90_000))
    os.utime(fresh_bkp, (now - 3_600, now - 3_600))

    plan = clean_repo.plan_cleanup(repo_root=repo, now=now)
    clean_repo.apply_cleanup(plan, repo_root=repo)

    assert not stale_data.exists()
    assert not stale_bkp.exists()
    assert fresh_data.exists()
    assert nonempty_data.exists()
    assert fresh_bkp.exists()


def test_root_qbank_db_only_deleted_when_zero_bytes(tmp_path: Path) -> None:
    empty_repo = tmp_path / "empty_repo"
    empty_repo.mkdir()
    od_zero = tmp_path / "od_zero"
    od_zero.mkdir()
    (od_zero / "qbank.db").write_bytes(b"")

    od_nonempty = tmp_path / "od_nonempty"
    od_nonempty.mkdir()
    (od_nonempty / "qbank.db").write_bytes(b"sqlite")

    assert clean_repo.main(["--repo-root", str(empty_repo), "--onedrive-dir", str(od_zero), "--apply"]) == 0
    assert not (od_zero / "qbank.db").exists()

    assert clean_repo.main(["--repo-root", str(empty_repo), "--onedrive-dir", str(od_nonempty), "--apply"]) == 0
    assert (od_nonempty / "qbank.db").exists()


def test_backup_rotation_counts_only_positive_size_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    bdir = repo / "qbank" / "data" / "backup"
    bdir.mkdir(parents=True)

    now = time.time()
    b1 = bdir / "b1.json"
    b2 = bdir / "b2.db"
    fresh_tmp = bdir / "fresh.tmp"
    stale_tmp = bdir / "stale.tmp"
    zero_json = bdir / "zero.json"

    b1.write_bytes(b"a" * 100)
    b2.write_bytes(b"b" * 200)
    fresh_tmp.write_bytes(b"")
    stale_tmp.write_bytes(b"")
    zero_json.write_bytes(b"")

    os.utime(b1, (1000, 1000))
    os.utime(b2, (2000, 2000))
    os.utime(stale_tmp, (500, 500))
    os.utime(fresh_tmp, (now - 60, now - 60))
    os.utime(zero_json, (now - 60, now - 60))

    plan = clean_repo.plan_cleanup(repo_root=repo, keep_backups=1, now=now)
    clean_repo.apply_cleanup(plan, repo_root=repo)

    assert not b1.exists()
    assert not stale_tmp.exists()
    assert b2.exists()
    assert fresh_tmp.exists()
    assert zero_json.exists()


def test_does_not_traverse_or_delete_junction_or_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "__pycache__").mkdir(parents=True)
    (outside / "__pycache__" / "x.pyc").write_bytes(b"pyc")
    (outside / "foo.bak").write_text("bak", encoding="utf-8")

    repo = tmp_path / "repo"
    qb = repo / "qbank"
    qb.mkdir(parents=True)
    link_path = qb / "scratch"

    created = False
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(outside)],
            capture_output=True,
            text=True,
        )
        created = proc.returncode == 0
    if not created:
        try:
            os.symlink(outside, link_path, target_is_directory=True)
            created = True
        except OSError:
            pytest.skip("Cannot create symlink or junction in this environment")

    rc = clean_repo.main(["--repo-root", str(repo), "--apply"])
    assert rc == 0
    assert link_path.exists()
    assert (outside / "__pycache__" / "x.pyc").exists()
    assert (outside / "foo.bak").exists()


def test_git_draft_warnings_and_worktree_prune(tmp_path: Path) -> None:
    repo = tmp_path / "git_repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "README.md").write_text("hi", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    # Untracked draft file
    (repo / "scratch_test.tmp").write_text("draft", encoding="utf-8")

    # Stale worktree
    wt = tmp_path / "wt_stale"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "wt-b", str(wt)], check=True, capture_output=True)
    shutil.rmtree(wt)

    dry = clean_repo.plan_cleanup(repo_root=repo, prune_worktrees_flag=True)
    assert any("scratch_test.tmp" in w for w in dry["git_draft_warnings"])
    assert len(dry["worktree_prunes"]) >= 1

    ap = clean_repo.apply_cleanup(dry, repo_root=repo, prune_worktrees_flag=True)
    assert len(ap["pruned_worktrees"]) >= 1
    after = clean_repo.prune_worktrees(repo, apply=False)
    assert after == []


def test_keep_backups_below_one_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        clean_repo.plan_cleanup(repo_root=tmp_path, keep_backups=0)
    assert clean_repo.main(["--repo-root", str(tmp_path), "--keep-backups", "0"]) == 2
