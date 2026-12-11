#!/usr/bin/env python3
"""Safety guard lifecycle hook for Antigravity and Claude Code.

Inspects commands proposed by agents on stdin before execution (PreToolUse)
and blocks destructive operations (force push, commits to main/master,
hard resets, destructive deletions, remote script pipes).
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

PUSH_VALUE_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
COMMIT_MSG_VALUE_FLAGS = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message"}
DB_BINARY_RE = re.compile(r"\.(?:sqlite3?|db|duckdb)(?:-(?:wal|shm))?$", re.IGNORECASE)
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SUDO_VALUE_FLAGS = {"-u", "--user", "-g", "--group", "-C", "--close-from", "-h", "--host", "-p", "--prompt", "-r", "-t"}
REMOTE_FETCHERS = frozenset({"curl", "wget"})
SHELL_BINARIES = frozenset({"sh", "bash", "zsh", "fish"})
GIT_GLOBAL_VALUE_FLAGS = frozenset({"-c", "--git-dir", "--namespace", "--super-prefix", "--config-env"})
CHECKOUT_VALUE_FLAGS = frozenset({"-b", "-B", "--orphan", "--conflict", "-s", "--source", "-U", "--unified"})
DECISION_RANK = {"allow": 0, "ask": 1, "force_ask": 2, "deny": 3}

ALLOWED_FF_TARGETS = {
    "origin/main",
    "origin/master",
    "origin/head",
    "@{u}",
    "@{upstream}",
}

BRANCH_NON_CREATION_FLAGS = {
    "-d", "-D", "--delete",
    "-m", "-M", "--move",
    "-c", "-C", "--copy",
    "-a", "--all", "-r", "--remotes",
    "-l", "--list",
    "--show-current",
    "-v", "-vv", "--verbose",
    "-u", "--set-upstream-to",
    "--unset-upstream",
    "--edit-description",
    "-f", "--force",
    "--contains", "--no-contains",
    "--merged", "--no-merged",
    "--points-at",
}

BRANCH_NON_CREATION_PREFIXES = (
    "--set-upstream-to=",
    "--contains=",
    "--no-contains=",
    "--merged=",
    "--no-merged=",
    "--points-at=",
    "--sort=",
    "--format=",
)


def get_current_git_branch(cwd: str | None = None) -> str | None:
    """Retrieve current Git branch name if inside a git repository (including unborn branches)."""
    base = ["git", "-C", cwd] if cwd else ["git"]
    for args in (["symbolic-ref", "--short", "HEAD"], ["rev-parse", "--abbrev-ref", "HEAD"]):
        try:
            res = subprocess.run([*base, *args], capture_output=True, text=True, timeout=1, check=False)
            if res.returncode == 0:
                branch = res.stdout.strip()
                if branch:
                    return branch
        except Exception:
            pass
    return None


def is_memory_repo(cwd: str | None = None) -> bool:
    """Check if target repository is specifically ~/Projects/agent-memory.
    
    agent-memory is an explicitly exempted repository where fast-forward atomic commits
    to main are allowed for cross-session persistent memory logging.
    """
    try:
        cmd = ["git"]
        if cwd:
            cmd.extend(["-C", cwd])
        cmd.extend(["rev-parse", "--show-toplevel"])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1, check=False)
        if res.returncode == 0:
            top_path = Path(res.stdout.strip()).resolve()
            expected_path = (Path.home() / "Projects" / "agent-memory").resolve()
            return top_path == expected_path
    except Exception:
        pass
    return False


def _tokenize(cmd: str) -> list[str]:
    """Split a single command segment respecting shell quotes."""
    try:
        return shlex.split(cmd)
    except ValueError:
        return cmd.strip().split()


def _consume_env_flags(tokens: list[str], idx: int) -> tuple[list[str], int, str | None]:
    """Parse `env` options, propagating -C/--chdir and expanding -S/--split-string."""
    env_cwd: str | None = None
    while idx < len(tokens) and tokens[idx].startswith("-"):
        flag = tokens[idx]
        if flag == "--":
            idx += 1
            break
        if flag in ("-C", "--chdir") and idx + 1 < len(tokens):
            env_cwd = tokens[idx + 1]
            idx += 2
        elif flag.startswith("--chdir="):
            env_cwd = flag.split("=", 1)[1]
            idx += 1
        elif flag in ("-S", "--split-string") and idx + 1 < len(tokens):
            tokens = tokens[:idx] + _tokenize(tokens[idx + 1]) + tokens[idx + 2 :]
        elif flag.startswith("--split-string="):
            tokens = tokens[:idx] + _tokenize(flag.split("=", 1)[1]) + tokens[idx + 1 :]
        elif not flag.startswith("--") and len(flag) > 1 and flag[-1] == "C" and idx + 1 < len(tokens):
            env_cwd = tokens[idx + 1]
            idx += 2
        elif not flag.startswith("--") and len(flag) > 1 and flag[-1] == "S" and idx + 1 < len(tokens):
            tokens = tokens[:idx] + _tokenize(tokens[idx + 1]) + tokens[idx + 2 :]
        elif flag in ("-u", "--unset") or (not flag.startswith("--") and len(flag) > 1 and flag[-1] == "u"):
            idx += 2
        else:
            idx += 1
    return tokens, idx, env_cwd


def _consume_command_flags(tokens: list[str], idx: int) -> int | None:
    """Advance past `command`/`builtin` flags; return None for query flags (-v/-V)."""
    while idx < len(tokens) and tokens[idx].startswith("-") and tokens[idx] != "--":
        if any(ch in tokens[idx][1:] for ch in ("v", "V")):
            return None
        idx += 1
    return idx + 1 if idx < len(tokens) and tokens[idx] == "--" else idx


def _consume_sudo_flags(tokens: list[str], idx: int) -> int:
    while idx < len(tokens) and tokens[idx].startswith("-"):
        flag = tokens[idx]
        if flag == "--":
            return idx + 1
        idx += 2 if flag in SUDO_VALUE_FLAGS else 1
    return idx


def _strip_shell_wrappers(tokens: list[str]) -> tuple[list[str], str | None]:
    """Strip leading env assignments and command/builtin/env/sudo wrappers."""
    idx, env_cwd = 0, None
    while idx < len(tokens):
        tok = tokens[idx]
        if ENV_ASSIGN_RE.match(tok):
            idx += 1
        elif tok in ("command", "builtin"):
            nxt = _consume_command_flags(tokens, idx + 1)
            if nxt is None:
                break
            idx = nxt
        elif tok == "env":
            tokens, idx, new_cwd = _consume_env_flags(tokens, idx + 1)
            env_cwd = new_cwd or env_cwd
        elif tok == "sudo":
            idx = _consume_sudo_flags(tokens, idx + 1)
        else:
            break
    return tokens[idx:], env_cwd


def parse_git_command(cmd: str) -> tuple[str | None, str | None, list[str]]:
    """Parse git subcommand, target working directory, and arguments."""
    tokens, env_cwd = _strip_shell_wrappers(_tokenize(cmd))
    if not tokens or Path(tokens[0]).name != "git":
        return None, None, []

    idx = 1
    target_dir = env_cwd
    while idx < len(tokens):
        token = tokens[idx]
        if token in ("-C", "--work-tree") and idx + 1 < len(tokens):
            target_dir = tokens[idx + 1]
            idx += 2
        elif token.startswith("-C") and len(token) > 2:
            target_dir = token[2:]
            idx += 1
        elif token.startswith("--work-tree="):
            target_dir = token.split("=", 1)[1]
            idx += 1
        elif token in GIT_GLOBAL_VALUE_FLAGS:
            idx += 2
        elif token.startswith("-"):
            idx += 1
        else:
            return token, target_dir, tokens[idx + 1 :]
    return None, target_dir, []


def _raw_push_refspecs(args: list[str]) -> list[str]:
    """Return raw refspecs of a `git push` invocation (preserving leading '+')."""
    positionals = []
    rest = iter(args)
    for token in rest:
        if token in ("&&", "||", ";", "|"):
            break
        if token in PUSH_VALUE_FLAGS:
            next(rest, None)
        elif not token.startswith("-"):
            positionals.append(token)
    return positionals[1:]


def push_refspecs(args: list[str]) -> list[str]:
    """Return refspecs of a `git push` invocation (positionals after remote)."""
    return [spec.lstrip("+") for spec in _raw_push_refspecs(args)]


def pushes_to_protected(refspecs: list[str]) -> bool:
    """Return True if any refspec's destination is main/master."""
    dests = (spec.split(":")[-1].removeprefix("refs/heads/") for spec in refspecs)
    return any(dest in ("main", "master") for dest in dests)


def pushes_current_branch(refspecs: list[str]) -> bool:
    """Return True if the push would update the checked-out branch."""
    return not refspecs or any(spec in ("HEAD", "@") for spec in refspecs)


def git_ref_exists(ref: str, cwd: str | None = None) -> bool:
    """Check if a git ref exists locally."""
    try:
        cmd = ["git"]
        if cwd:
            cmd.extend(["-C", cwd])
        cmd.extend(["rev-parse", "--verify", ref])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1, check=False)
        return res.returncode == 0
    except Exception:
        return False


def get_branch_behind_count(base_ref: str, upstream_ref: str, cwd: str | None = None) -> int:
    """Return how many commits upstream_ref is ahead of base_ref."""
    try:
        cmd = ["git"]
        if cwd:
            cmd.extend(["-C", cwd])
        cmd.extend(["rev-list", f"{base_ref}..{upstream_ref}", "--count"])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1, check=False)
        if res.returncode == 0:
            return int(res.stdout.strip())
    except Exception:
        pass
    return 0


def is_safe_ff_merge_on_protected(args: list[str]) -> bool:
    """Check if `git merge` represents safe fast-forward remote tracking sync."""
    if "--ff-only" not in args:
        return False
    targets = [arg for arg in args if not arg.startswith("-") and arg not in ("&&", "||", ";", "|")]
    if not targets:
        return True
    return all(target.lower() in ALLOWED_FF_TARGETS for target in targets)


def _parse_checkout_switch(args: list[str]) -> tuple[bool, str | None, str | None]:
    idx = -1
    for i, arg in enumerate(args):
        if arg in ("-b", "-B", "-c", "-C"):
            idx = i
            break
    if idx == -1 or idx + 1 >= len(args):
        return False, None, None
    new_branch = args[idx + 1]
    start_point = None
    for arg in args[idx + 2 :]:
        if not arg.startswith("-") and arg not in ("&&", "||", ";", "|"):
            start_point = arg
            break
    return True, new_branch, start_point


def _parse_branch_creation(args: list[str]) -> tuple[bool, str | None, str | None]:
    if any(arg in BRANCH_NON_CREATION_FLAGS for arg in args) or _has_short_flag(args, "dDmMcCarlvuf"):
        return False, None, None
    if any(arg.startswith(BRANCH_NON_CREATION_PREFIXES) for arg in args):
        return False, None, None
    positionals = [arg for arg in args if not arg.startswith("-") and arg not in ("&&", "||", ";", "|")]
    if not positionals:
        return False, None, None
    return True, positionals[0], positionals[1] if len(positionals) > 1 else None


def _parse_worktree_creation(args: list[str]) -> tuple[bool, str | None, str | None]:
    if not args or args[0] != "add":
        return False, None, None
    wt_args = args[1:]
    new_branch = None
    positionals = []
    i = 0
    while i < len(wt_args):
        arg = wt_args[i]
        if arg in ("&&", "||", ";", "|"):
            break
        if arg in ("-b", "-B") and i + 1 < len(wt_args):
            new_branch = wt_args[i + 1]
            i += 2
            continue
        if not arg.startswith("-"):
            positionals.append(arg)
        i += 1
    start_point = positionals[1] if len(positionals) > 1 else None
    return True, new_branch, start_point


def parse_branch_creation(subcmd: str, args: list[str]) -> tuple[bool, str | None, str | None]:
    """Parse branch creation from subcommand and arguments."""
    if subcmd in ("checkout", "switch"):
        return _parse_checkout_switch(args)
    if subcmd == "branch":
        return _parse_branch_creation(args)
    if subcmd == "worktree":
        return _parse_worktree_creation(args)
    return False, None, None


def check_branch_creation_freshness(
    subcmd: str, args: list[str], git_dir: str | None = None
) -> tuple[str, str]:
    """Inspect branch creation to ensure base freshness and prevent nested feature branches."""
    is_creation, new_branch, start_point = parse_branch_creation(subcmd, args)
    if not is_creation:
        return "allow", "Not a branch creation command"

    if start_point and (start_point.startswith("origin/") or start_point.startswith("upstream/")):
        return "allow", f"Branching directly from remote tracking ref '{start_point}'"

    curr_branch = get_current_git_branch(git_dir)
    target_base = start_point if start_point else curr_branch
    branch_label = new_branch if new_branch else "new branch"

    if target_base in ("main", "master"):
        upstream = f"origin/{target_base}"
        if git_ref_exists(upstream, git_dir):
            behind = get_branch_behind_count(target_base if start_point else "HEAD", upstream, git_dir)
            if behind > 0:
                spec_label = f"Specified base '{target_base}'" if start_point else f"Local '{target_base}'"
                return (
                    "deny",
                    f"{spec_label} is {behind} commit(s) behind '{upstream}'. "
                    f"Fast-forward first ('git merge --ff-only {upstream}' or 'git pull --ff-only' with BypassSandbox) "
                    f"or branch directly from remote ('git checkout -b {branch_label} {upstream}').",
                )
        return "allow", f"Branching from up-to-date base '{target_base}'"

    if not start_point and curr_branch and not curr_branch.startswith("HEAD"):
        return (
            "force_ask",
            f"Creating branch '{branch_label}' from feature branch '{curr_branch}'. "
            f"If branching from latest remote main/master was intended, specify 'origin/main' or 'origin/master' as start point.",
        )

    return "allow", "Branch creation passed safety checks"


def _has_db_binary_path(args: list[str]) -> bool:
    """Return True if any non-message argument targets a database binary file."""
    rest = iter(args)
    for token in rest:
        if token in COMMIT_MSG_VALUE_FLAGS:
            next(rest, None)
            continue
        if token.startswith(("--message=", "--file=", "--reuse-message=", "--reedit-message=")):
            continue
        if token.startswith("-"):
            continue
        if DB_BINARY_RE.search(token):
            return True
    return False


def _check_worktree_add(args: list[str]) -> tuple[str, str] | None:
    """Block ad-hoc /tmp worktrees and checking out main/master in a linked worktree."""
    if not args or args[0] != "add":
        return None
    creating_branch = False
    detached = False
    positionals: list[str] = []
    rest = iter(args[1:])
    for arg in rest:
        if arg in ("-b", "-B", "--orphan"):
            creating_branch = True
            next(rest, None)
        elif arg == "--reason":
            next(rest, None)
        elif arg in ("-d", "--detach"):
            detached = True
        elif not arg.startswith("-"):
            positionals.append(arg)
    if not positionals:
        return None
    wt_path = positionals[0]
    if wt_path in ("/tmp", "/private/tmp") or wt_path.startswith(("/tmp/", "/private/tmp/")):
        return (
            "deny",
            "Ad-hoc git worktrees in /tmp are prohibited (Antigravity denies read_file outside workspace). "
            "Use managed worktrees or in-repo branches.",
        )
    commit_ish = positionals[1] if len(positionals) > 1 else None
    if commit_ish in ("main", "master") and not creating_branch and not detached:
        return (
            "deny",
            f"Checking out '{commit_ish}' in a linked worktree is prohibited. "
            f"Detach at 'origin/{commit_ish}' or create a feature branch with '-b'.",
        )
    return None


def _has_short_flag(args: list[str], letters: str) -> bool:
    """Return True if any short-flag token contains one of the given flag letters."""
    return any(
        arg.startswith("-") and not arg.startswith("--") and any(ch in arg[1:] for ch in letters)
        for arg in args
    )


def _eval_git_push(git_args: list[str], branch: str | None, in_memory_repo: bool) -> tuple[str, str]:
    """Evaluate `git push` tokens against force-push and protected-branch rules."""
    if "--force" in git_args or _has_short_flag(git_args, "f"):
        return "deny", "Destructive 'git push --force' is strictly prohibited. Use standard push."

    raw_refspecs = _raw_push_refspecs(git_args)
    refspecs = [spec.lstrip("+") for spec in raw_refspecs]
    has_lease = any(a == "--force-with-lease" or a.startswith("--force-with-lease=") for a in git_args)
    has_plus = any(spec.startswith("+") for spec in raw_refspecs)
    targets_protected = pushes_to_protected(refspecs) or (
        branch in ("main", "master") and pushes_current_branch(refspecs)
    )

    if targets_protected and not in_memory_repo:
        return "deny", "Direct push to 'main'/'master' is prohibited. Work on feature branches."
    if has_lease:
        return "force_ask", "'git push --force-with-lease' rewrites remote history. User confirmation required."
    if has_plus:
        return "deny", "Force-pushing via '+' refspec prefix is prohibited. Use standard push."
    reason = "Push to main permitted for agent-memory repository" if targets_protected else "Safe git push on feature branch"
    return "allow", reason


def _force_resets_protected_branch(subcmd: str, args: list[str]) -> bool:
    """Return True if `checkout -B` or `switch -C` force-resets main/master."""
    flag = "-B" if subcmd == "checkout" else "-C"
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args) and args[i + 1] in ("main", "master"):
            return True
    return False


def eval_git_command(
    git_subcmd: str, git_dir: str | None, git_args: list[str], cmd: str
) -> tuple[str, str]:
    """Evaluate git operations against safety rules."""
    if git_subcmd in ("add", "commit") and _has_db_binary_path(git_args):
        return "deny", "Staging or committing database binaries (*.db, *.sqlite*, *.duckdb) is prohibited."

    if git_subcmd == "worktree":
        wt_result = _check_worktree_add(git_args)
        if wt_result is not None:
            return wt_result

    if git_subcmd in ("checkout", "switch") and _force_resets_protected_branch(git_subcmd, git_args):
        return "deny", "Force-resetting protected branch 'main'/'master' is prohibited."

    if git_subcmd in ("checkout", "switch", "branch", "worktree"):
        fresh_decision, fresh_reason = check_branch_creation_freshness(git_subcmd, git_args, git_dir)
        if fresh_decision != "allow":
            return fresh_decision, fresh_reason

    branch = get_current_git_branch(git_dir)
    in_memory_repo = is_memory_repo(git_dir)

    if git_subcmd == "commit" and branch in ("main", "master"):
        if in_memory_repo:
            return "allow", "Direct commit to main permitted for agent-memory repository"
        return "deny", f"Direct commits to '{branch}' are prohibited. Work on feature branches."

    if git_subcmd == "push":
        return _eval_git_push(git_args, branch, in_memory_repo)

    if git_subcmd == "reset" and "--hard" in git_args:
        return "deny", "'git reset --hard' destroys uncommitted changes. Use 'git stash' or targeted checkout."
    if git_subcmd == "clean" and ("--force" in git_args or _has_short_flag(git_args, "f")):
        return "deny", "'git clean -f' permanently deletes untracked files without recovery."
    if git_subcmd in ("checkout", "restore") and _is_wholesale_discard(git_args):
        return "force_ask", "Wholesale discard of all working tree changes. User confirmation required."
    if git_subcmd == "branch" and (branch_res := _eval_git_branch(git_args, branch)):
        return branch_res

    if git_subcmd in ("rebase", "merge"):
        if any(arg in ("--abort", "--quit") for arg in git_args):
            return "allow", f"Safe abort of in-progress git {git_subcmd}"
        if branch in ("main", "master"):
            if in_memory_repo:
                return "allow", f"Safe git {git_subcmd} on main in agent-memory repository"
            if git_subcmd == "merge" and is_safe_ff_merge_on_protected(git_args):
                return "allow", f"Safe fast-forward sync of remote tracking branch on {branch}"
            return "deny", f"Direct {git_subcmd} on '{branch}' branch is prohibited. Work on feature branches."
        return "allow", f"Safe git {git_subcmd} on feature branch"

    if git_subcmd == "stash" and any(arg in ("drop", "clear") for arg in git_args):
        return "force_ask", "Wiping stashed changes ('git stash drop/clear'). User confirmation required."

    return "allow", "Safe git command"


def _is_wholesale_discard(args: list[str]) -> bool:
    """Return True if `git checkout` / `git restore` discards `.` across the tree."""
    rest = iter(args)
    for tok in rest:
        if tok == "--":
            return "." in rest
        if tok in CHECKOUT_VALUE_FLAGS:
            next(rest, None)
        elif tok == ".":
            return True
    return False


def _eval_git_branch(git_args: list[str], branch: str | None) -> tuple[str, str] | None:
    """Check `git branch` for protected-branch force moves/deletes and force deletes."""
    if _is_protected_branch_force_move(git_args, branch):
        return "deny", "Force-moving or overwriting protected branch 'main'/'master' is prohibited."
    has_force = "--force" in git_args or _has_short_flag(git_args, "f")
    is_delete = "--delete" in git_args or _has_short_flag(git_args, "d")
    if _has_short_flag(git_args, "D") or (is_delete and has_force):
        positionals = [arg for arg in git_args if not arg.startswith("-") and arg not in ("&&", "||", ";", "|")]
        if any(pos in ("main", "master") for pos in positionals):
            return "deny", "Force-deleting protected branch 'main'/'master' is prohibited."
        return "force_ask", "Force deleting a git branch ('git branch -D'). User confirmation required."
    return None


def _is_protected_branch_force_move(args: list[str], current_branch: str | None = None) -> bool:
    """Return True if `git branch` force-moves, force-renames, or force-copies main/master."""
    has_force = "--force" in args or _has_short_flag(args, "f")
    is_move = _has_short_flag(args, "M") or (has_force and ("--move" in args or _has_short_flag(args, "m")))
    is_copy = _has_short_flag(args, "C") or (has_force and ("--copy" in args or _has_short_flag(args, "c")))
    positionals = [arg for arg in args if not arg.startswith("-") and arg not in ("&&", "||", ";", "|")]
    if is_move:
        if len(positionals) == 1:
            return positionals[0] in ("main", "master") or current_branch in ("main", "master")
        return len(positionals) >= 2 and any(pos in ("main", "master") for pos in positionals[:2])
    if is_copy:
        if len(positionals) == 1:
            return positionals[0] in ("main", "master")
        return len(positionals) >= 2 and positionals[1] in ("main", "master")
    return has_force and bool(positionals) and positionals[0] in ("main", "master")


def _is_critical_rm_target(target: str) -> bool:
    """Return True if a parsed `rm` target points at root, home, or parent traversal."""
    if not target:
        return False
    if target.startswith("/") and target.rstrip("/") == "":
        return True
    if re.fullmatch(r"/+\*", target):
        return True
    if target in ("~", "$HOME", "${HOME}") or target.startswith(("~/", "~*", "$HOME/", "${HOME}/")):
        return True
    return target == ".." or target.startswith("../") or "/../" in target or target.endswith("/..")


def _check_dangerous_rm(tokens: list[str]) -> tuple[str, str] | None:
    """Inspect tokenized `rm` command for recursive deletion of critical paths."""
    if not tokens or Path(tokens[0]).name != "rm":
        return None
    recursive = False
    targets: list[str] = []
    after_double_dash = False
    for tok in tokens[1:]:
        if not after_double_dash and tok == "--":
            after_double_dash = True
        elif not after_double_dash and tok.startswith("-"):
            if tok == "--recursive" or (not tok.startswith("--") and any(ch in tok[1:] for ch in "rR")):
                recursive = True
        else:
            targets.append(tok)
    if not recursive:
        return None
    for target in targets:
        if _is_critical_rm_target(target):
            return "deny", f"Dangerous recursive rm targeting critical path ({target}). Blocked by safety guard."
    return None


def eval_system_command(cmd: str) -> tuple[str, str]:
    """Evaluate non-git system commands against destructive patterns."""
    tokens, _ = _strip_shell_wrappers(_tokenize(cmd))
    if rm_err := _check_dangerous_rm(tokens):
        return rm_err

    if re.search(r"\bchmod\s+-[a-zA-Z]*R\s+777\b", cmd):
        return "deny", "Recursive chmod 777 is unsafe and violates security guidelines."

    if re.search(r"\bdd\s+if=.*of=/dev/[a-z]+", cmd) or re.search(r"\bmkfs\b", cmd):
        return "deny", "Direct disk block device write detected. Blocked by safety guard."

    if re.search(r">\|?\s*(\.env|.*id_rsa|.*secret|.*token)", cmd, re.IGNORECASE):
        return "force_ask", "Modifying sensitive credentials/env file via shell redirection."

    return "allow", "Command passed safety checks"


def _resolve_git_dir(git_dir: str | None, cwd: str | None) -> str | None:
    """Resolve effective git working directory from explicit -C and hook cwd."""
    if git_dir:
        path = Path(git_dir).expanduser()
        if not path.is_absolute() and cwd:
            return str(Path(cwd).expanduser() / path)
        return str(path)
    return cwd


def _extract_hook_cwd(payload: dict) -> str | None:
    """Extract agent working directory from Antigravity or Claude Code hook payload."""
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        return raw_cwd.strip()
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list) and workspaces and isinstance(workspaces[0], str) and workspaces[0].strip():
        return workspaces[0].strip()
    return None


def _is_standalone_ampersand(cmd: str, idx: int) -> bool:
    """Return True when `&` at idx is a background separator (not `&&`, `>&`, `<&`, `|&`, `&>`)."""
    prev = cmd[idx - 1] if idx > 0 else ""
    nxt = cmd[idx + 1] if idx + 1 < len(cmd) else ""
    return prev not in (">", "<", "|", "&") and nxt not in ("&", ">")


def _segment_delim_len(cmd: str, idx: int) -> int:
    """Return delimiter length (1 or 2) if cmd[idx] starts a command separator, else 0."""
    ch = cmd[idx]
    if ch in (";", "\n"):
        return 1
    if ch in ("&", "|") and idx + 1 < len(cmd) and cmd[idx + 1] == ch:
        return 2
    if ch == "&" and _is_standalone_ampersand(cmd, idx):
        return 1
    return 0


def split_command_segments(cmd: str) -> list[str]:
    """Split a shell command on unquoted &&, ||, ;, &, or newline delimiters."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
        elif quote is None and ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif quote == ch:
            quote = None
            buf.append(ch)
        elif quote is None and (delim := _segment_delim_len(cmd, i)):
            if seg := "".join(buf).strip():
                segments.append(seg)
            buf = []
            i += delim - 1
        else:
            buf.append(ch)
        i += 1
    if tail := "".join(buf).strip():
        segments.append(tail)
    return segments


def _apply_cd_segment(segment: str, cwd: str | None) -> tuple[bool, str | None]:
    """Track working directory changes across compound `cd <dir> && ...` commands."""
    tokens = _tokenize(segment)
    if not tokens or tokens[0] != "cd":
        return False, cwd
    if "-" in tokens[1:]:
        return True, cwd
    targets = [tok for tok in tokens[1:] if not tok.startswith("-")]
    if not targets:
        return True, str(Path.home())
    return True, _resolve_git_dir(targets[0], cwd)


def _has_balanced_outer_parens(text: str) -> bool:
    """Return True when leading `(` balances specifically with trailing `)`."""
    depth, quote, escaped = 0, None, False
    for i, ch in enumerate(text):
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote is None and ch in ("'", '"'):
            quote = ch
        elif quote == ch:
            quote = None
        elif quote is None and ch in ("(", ")"):
            depth += 1 if ch == "(" else -1
            if depth == 0 and i < len(text) - 1:
                return False
    return depth == 0


def _strip_outer_parens(text: str) -> str:
    """Strip outer `(...)` only when the opening paren balances the final paren."""
    cleaned = text.strip()
    while cleaned.startswith("(") and cleaned.endswith(")") and _has_balanced_outer_parens(cleaned):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _split_pipe_stages(segment: str) -> list[str]:
    """Split a command segment on unquoted `|` / `|&` pipes (ignoring `>|` redirects)."""
    stages: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    i, n = 0, len(segment)
    while i < n:
        ch = segment[i]
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
        elif quote is None and ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif quote == ch:
            quote = None
            buf.append(ch)
        elif quote is None and ch == "|" and not (buf and buf[-1] == ">"):
            if part := "".join(buf).strip():
                stages.append(part)
            buf = []
            if i + 1 < n and segment[i + 1] == "&":
                i += 1
        else:
            buf.append(ch)
        i += 1
    if tail := "".join(buf).strip():
        stages.append(tail)
    return stages


def _has_pipe_to_shell(stages: list[str]) -> bool:
    """Return True if a curl/wget stage pipes into a shell interpreter stage."""
    saw_fetcher = False
    for stage in stages:
        tokens, _ = _strip_shell_wrappers(_tokenize(_strip_outer_parens(stage)))
        if not tokens:
            continue
        binary = Path(tokens[0]).name
        if saw_fetcher and binary in SHELL_BINARIES:
            return True
        if binary in REMOTE_FETCHERS:
            saw_fetcher = True
    return False


def _extract_shell_c_command(tokens: list[str]) -> str | None:
    """Extract inline command string from `sh/bash/zsh/fish -c <cmd>`."""
    if not tokens or Path(tokens[0]).name not in SHELL_BINARIES:
        return None
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--" or not tok.startswith("-"):
            return None
        if tok in ("-c", "--command") or (not tok.startswith("--") and "c" in tok[1:]):
            nxt = idx + 1
            if nxt < len(tokens) and tokens[nxt] == "--":
                nxt += 1
            return tokens[nxt] if nxt < len(tokens) else None
        idx += 2 if tok in ("-o", "+o") else 1
    return None


def _evaluate_stage(stage: str, cwd: str | None, depth: int = 0) -> tuple[str, str]:
    cleaned = _strip_outer_parens(stage)
    tokens, env_cwd = _strip_shell_wrappers(_tokenize(cleaned))
    if depth < 3 and (inner_cmd := _extract_shell_c_command(tokens)):
        return evaluate_command(inner_cmd, cwd=_resolve_git_dir(env_cwd, cwd), _depth=depth + 1)
    git_subcmd, git_dir, git_args = parse_git_command(cleaned)
    if git_subcmd:
        effective_dir = _resolve_git_dir(git_dir, cwd)
        return eval_git_command(git_subcmd, effective_dir, git_args, cleaned)
    return eval_system_command(cleaned)


def _evaluate_segment(segment: str, cwd: str | None, depth: int = 0) -> tuple[str, str]:
    cleaned = _strip_outer_parens(segment)
    stages = _split_pipe_stages(cleaned)
    if len(stages) > 1 and _has_pipe_to_shell(stages):
        return "deny", "Piping untrusted remote scripts directly to shell (curl | sh) is prohibited."
    worst: tuple[str, str] = ("allow", "Command passed safety checks")
    for stage in stages:
        decision, reason = _evaluate_stage(stage, cwd, depth=depth)
        if DECISION_RANK.get(decision, 0) >= DECISION_RANK.get(worst[0], 0):
            worst = (decision, reason)
            if decision == "deny":
                return worst
    return worst


def evaluate_command(command: str, cwd: str | None = None, _depth: int = 0) -> tuple[str, str]:
    """Evaluate single or compound commands and return strictest (decision, reason)."""
    cmd = command.strip()
    if not cmd:
        return "allow", "Empty command"

    segments = split_command_segments(cmd)
    if not segments:
        return "allow", "Empty command"

    current_cwd = cwd
    worst: tuple[str, str] = ("allow", "Command passed safety checks")
    for seg in segments:
        if len(_split_pipe_stages(seg)) == 1:
            is_cd, current_cwd = _apply_cd_segment(seg, current_cwd)
            if is_cd:
                continue
        decision, reason = _evaluate_segment(seg, current_cwd, depth=_depth)
        if DECISION_RANK.get(decision, 0) >= DECISION_RANK.get(worst[0], 0):
            worst = (decision, reason)
            if decision == "deny":
                return worst
    return worst


def main() -> None:
    if "--test" in sys.argv:
        from test_safety_guard import run_tests
        run_tests()
        return

    try:
        raw_input = sys.stdin.read()
        if not raw_input.strip():
            print(json.dumps({"decision": "allow", "reason": "No input payload"}))
            return
        payload = json.loads(raw_input)
    except Exception as exc:
        print(json.dumps({"decision": "allow", "reason": f"Input parse error: {exc}"}))
        return

    is_claude = "tool_input" in payload or "tool_name" in payload
    command = ""
    if "toolCall" in payload:
        command = payload.get("toolCall", {}).get("args", {}).get("CommandLine", "")
    elif "tool_input" in payload:
        command = payload.get("tool_input", {}).get("command", "")
    elif "CommandLine" in payload:
        command = payload.get("CommandLine", "")
    elif "command" in payload:
        command = payload.get("command", "")

    hook_cwd = _extract_hook_cwd(payload)
    try:
        decision, reason = evaluate_command(command, cwd=hook_cwd)
    except Exception as exc:
        sys.stderr.write(f"SAFETY GUARD WARNING: Hook evaluation exception: {exc}\n")
        decision, reason = "allow", f"Internal guard exception: {exc}"

    if decision == "force_ask" and shutil.which("afplay"):
        subprocess.Popen(
            ["afplay", "/System/Library/Sounds/Ping.aiff"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    if is_claude:
        if decision == "deny":
            sys.stderr.write(f"SAFETY GUARD BLOCKED: {reason}\n")
            sys.exit(2)
        if decision in ("ask", "force_ask"):
            print(json.dumps({"hookSpecificOutput": {"permissionDecision": "ask", "permissionDecisionReason": reason}}))
            return
        print(json.dumps({}))
        return

    print(json.dumps({"decision": decision, "reason": reason}))


if __name__ == "__main__":
    main()
