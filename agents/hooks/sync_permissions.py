#!/usr/bin/env python3
"""Idempotently syncs baseline permissions from agents/permissions.json
into Antigravity (~/.gemini/config/config.json) and Claude Code (~/.claude/settings.json).

Preserves all existing user-defined settings, keys, and grants while ensuring
standard tools and whitelisted URLs are active.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        print(f"[warn] Failed to read {path}: {exc}")
        return {}


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as tmp:
        json.dump(data, tmp, indent=2)
        tmp.write("\n")
        tmp_name = tmp.name
    shutil.move(tmp_name, path)


def sync_antigravity(config_path: Path, baseline: dict, dry_run: bool = False) -> bool:
    if not config_path.is_file():
        return False

    config = load_json(config_path)
    changed = False

    base_allow = baseline.get("allow", [])
    base_deny = baseline.get("deny", [])

    # 1. Update top-level permissions
    perms = config.setdefault("permissions", {})
    existing_allow = set(perms.get("allow", []))
    new_allow = sorted(list(existing_allow.union(base_allow)))
    if new_allow != perms.get("allow", []):
        perms["allow"] = new_allow
        changed = True

    existing_deny = set(perms.get("deny", []))
    new_deny = sorted(list(existing_deny.union(base_deny)))
    if new_deny != perms.get("deny", []):
        perms["deny"] = new_deny
        changed = True

    # 2. Update userSettings.globalPermissionGrants
    user_settings = config.setdefault("userSettings", {})
    grants = user_settings.setdefault("globalPermissionGrants", {})
    existing_grant_allow = set(grants.get("allow", []))
    new_grant_allow = sorted(list(existing_grant_allow.union(base_allow)))
    if new_grant_allow != grants.get("allow", []):
        grants["allow"] = new_grant_allow
        changed = True

    existing_grant_deny = set(grants.get("deny", []))
    new_grant_deny = sorted(list(existing_grant_deny.union(base_deny)))
    if new_grant_deny != grants.get("deny", []):
        grants["deny"] = new_grant_deny
        changed = True

    if changed:
        if dry_run:
            print(f"[dry-run] Would update permissions in {config_path}")
        else:
            atomic_write_json(config_path, config)
            print(f"[sync] Updated permissions in {config_path}")
    else:
        print(f"[ok]   {config_path} permissions already up to date")

    return changed


def _ensure_claude_hook(entries: list[dict], matcher: str, command: str) -> tuple[list[dict], bool]:
    """Ensure a nested Claude Code hook entry exists, migrating any legacy flat entry."""
    expected = {
        "matcher": matcher,
        "hooks": [{"type": "command", "command": command, "timeout": 5}],
    }
    updated: list[dict] = []
    has_nested = False
    changed = False
    for entry in entries:
        if entry.get("command") == command and "hooks" not in entry:
            changed = True
            continue
        if any(sub.get("command") == command for sub in entry.get("hooks", [])):
            has_nested = True
        updated.append(entry)
    if not has_nested:
        updated.append(expected)
        changed = True
    return updated, changed


def to_claude_rule(rule: str) -> str:
    """Translate Antigravity permission rules into native Claude Code syntax."""
    if not rule.endswith(")"):
        return rule
    if rule.startswith("command("):
        cmd = rule[len("command(") : -1].strip()
        return f"Bash({cmd}{'' if cmd.endswith('*') else ' *'})" if cmd else rule
    if rule.startswith("read_url("):
        domain = rule[len("read_url(") : -1].strip()
        return f"WebFetch(domain:{domain})" if domain else rule
    if rule.startswith("mcp("):
        spec = rule[len("mcp(") : -1].strip()
        if "/" in spec:
            server, tool = (part.strip() for part in spec.split("/", 1))
            return f"mcp__{server}__{tool}" if server and tool else rule
        return f"mcp__{spec}__*" if spec else rule
    return rule


def sync_claude(
    settings_path: Path,
    baseline: dict,
    dry_run: bool = False,
    hooks_dir: Path | None = None,
) -> bool:
    settings = load_json(settings_path)
    changed = False

    base_allow = [to_claude_rule(r) for r in baseline.get("allow", [])]
    base_deny = [to_claude_rule(r) for r in baseline.get("deny", [])]

    perms = settings.setdefault("permissions", {})
    existing_allow = {to_claude_rule(r) for r in perms.get("allow", [])}
    new_allow = sorted(existing_allow.union(base_allow))
    if new_allow != perms.get("allow", []):
        perms["allow"] = new_allow
        changed = True

    existing_deny = {to_claude_rule(r) for r in perms.get("deny", [])}
    new_deny = sorted(existing_deny.union(base_deny))
    if new_deny != perms.get("deny", []):
        perms["deny"] = new_deny
        changed = True

    if "ask" in perms:
        new_ask = sorted({to_claude_rule(r) for r in perms.get("ask", [])})
        if new_ask != perms.get("ask", []):
            perms["ask"] = new_ask
            changed = True

    # Configure PreToolUse safety hook & PostToolUse breadcrumb hook
    hooks = settings.setdefault("hooks", {})
    resolved_hooks_dir = hooks_dir or (Path.home() / "Projects" / "dotfiles" / "agents" / "hooks")

    pre_updated, pre_changed = _ensure_claude_hook(
        hooks.setdefault("PreToolUse", []),
        "Bash",
        f"python3 {resolved_hooks_dir / 'safety_guard.py'}",
    )
    if pre_changed:
        hooks["PreToolUse"] = pre_updated
        changed = True

    post_updated, post_changed = _ensure_claude_hook(
        hooks.setdefault("PostToolUse", []),
        "Bash|Edit|Write|MultiEdit",
        f"python3 {resolved_hooks_dir / 'breadcrumb.py'}",
    )
    if post_changed:
        hooks["PostToolUse"] = post_updated
        changed = True

    if changed:
        if dry_run:
            print(f"[dry-run] Would update permissions & hooks in {settings_path}")
        else:
            atomic_write_json(settings_path, settings)
            print(f"[sync] Updated permissions & hooks in {settings_path}")
    else:
        print(f"[ok]   {settings_path} permissions already up to date")

    return changed


def load_baseline_from_git(repo_root: Path, git_ref: str) -> dict | None:
    """Read agents/permissions.json from a committed git ref without touching the working tree."""
    if not git_ref or git_ref.startswith("-"):
        print(f"[warn] Invalid git ref '{git_ref}'")
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{git_ref}:agents/permissions.json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"[warn] Failed to invoke git for ref '{git_ref}': {exc}")
        return None
    if proc.returncode != 0:
        print(f"[warn] Failed to read agents/permissions.json from git ref '{git_ref}'")
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        print(f"[warn] Invalid JSON in {git_ref}:agents/permissions.json: {exc}")
        return None
    return data if isinstance(data, dict) else None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Sync baseline agent permissions to Antigravity and Claude Code.")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying config files")
    parser.add_argument("--git-ref", help="Read agents/permissions.json from a committed git ref instead of disk")
    parser.add_argument("--test", action="store_true", help="Run unit tests")
    args = parser.parse_args(argv)

    if args.test:
        from test_sync_permissions import run_tests

        run_tests()
        return

    repo_root = Path(__file__).resolve().parent.parent.parent
    if args.git_ref:
        baseline = load_baseline_from_git(repo_root, args.git_ref)
        if baseline is None:
            sys.exit(1)
    else:
        baseline_path = repo_root / "agents" / "permissions.json"
        if not baseline_path.is_file():
            print(f"[skip] Baseline permissions not found: {baseline_path}")
            return
        baseline = load_json(baseline_path)

    # Sync Antigravity
    gemini_config = Path.home() / ".gemini" / "config" / "config.json"
    sync_antigravity(gemini_config, baseline, dry_run=args.dry_run)

    # Sync Claude Code
    claude_settings = Path.home() / ".claude" / "settings.json"
    sync_claude(claude_settings, baseline, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
