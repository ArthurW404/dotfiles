---
name: git-workflow
description: >-
  Standard Git branching, commit formatting, review hygiene, and pull request workflow.
  Activate this skill when creating branches, crafting commits, staging changes,
  rebasing, or preparing pull requests to enforce branch safety and clean commit history.
---

# Git Workflow & Best Practices Skill

Follow these engineering standards whenever branching, staging, committing, or preparing pull requests.

## 1. Branch Safety & Lifecycle
- **Never commit or push directly to `main` or `master`.**
- **Session Start & Freshness Check**:
  Before starting work in a new session, creating a feature branch, or adding a worktree:
  1. Always run `git fetch origin`.
  2. Verify base branch freshness against latest `origin/main` (or `origin/master`).
  3. Every PR must target `main` or `master` directly (no stacked PR chains onto unmerged feature branches unless explicitly requested). If work depends on another unmerged PR, wait for it to merge into `main`/`master` before branching the follow-up slice, keep slices independent against `main`/`master`, or combine tightly coupled small changes into one cohesive PR.
- **Branch & Worktree Creation**:
  Always create branches or worktrees directly from the freshly fetched remote tracking branch (`origin/main` or `origin/master`) or an up-to-date local base. In Antigravity sandboxed execution, remote Git commands (`fetch`, `pull`, `push`) touch the network and must run with `BypassSandbox: true`.
  - **Standard In-Tree Branch (Direct from Remote Tracking Ref — Recommended)**:
    ```sh
    git fetch origin
    git checkout -b <type>/<short-description> origin/main  # or origin/master
    ```
  - **Alternative (Fast-Forward Local Base First)**:
    ```sh
    git checkout main  # or master
    git merge --ff-only origin/main  # or origin/master
    git checkout -b <type>/<short-description>
    ```
    *(Without checking out local base: `git fetch origin main:main` or `git fetch origin master:master`)*
  - **Worktree**:
    ```sh
    git fetch origin
    git worktree add <path> -b <type>/<short-description> origin/main  # or origin/master
    ```
    Never check out `main` or `master` inside a linked worktree (detach at `origin/main` if needed) so the primary repository can always check out its default branch. Never create ad-hoc worktrees in `/tmp` (Antigravity denies `read_file` outside the workspace). Merged worktrees untouched for 24h are pruned hourly by `dotfiles-sync` (`worktree-cleanup`), or run `worktree-cleanup --hours 0` after merging.
- **PR / Issue Body Safety (`--body-file`)**:
  - When running `gh pr create`, `gh pr comment`, or `gh pr edit` with multi-line markdown or code backticks, write the body to a scratch file and pass `--body-file <path>`. Passing backticks inside double-quoted `--body "..."` triggers zsh command substitution and disables command prefix auto-approval.
  - `gh pr diff <N>` accepts at most one argument (no `-- <path>` filtering); inspect per-file diffs with `git diff origin/main...origin/<branch> -- <path>` or list touched files via `gh pr diff <N> --name-only`.
- **Standard Branch Types**:
  - `feat/` — New user-facing feature or enhancement
  - `fix/` — Bug fix
  - `refactor/` — Code restructuring with no behavior change
  - `perf/` — Performance optimization
  - `test/` — Adding or correcting tests
  - `docs/` — Documentation updates
  - `chore/` — Tooling, dependency updates, dotfile configuration

## 2. Atomic Commits
- Each commit must represent a **single logical change** that builds cleanly and passes tests independently.
- **Never mix formatting/refactoring with behavioral changes in the same commit.** If you format a file and fix a bug, split into two commits: `refactor(...)` followed by `fix(...)`.
- Use interactive staging to split unrelated edits:
  ```sh
  git add -p <file>
  ```

## 3. Commit Message Anatomy
Follow the Conventional Commits specification and Chris Beams' rules for commit messages:

```text
<type>(<scope>): <imperative subject line in 50 characters or less>

<Optional detailed body explaining the "why" and trade-offs, wrapped at
72 characters per line. Do not merely restate what lines changed; explain
the motivation, context, and any alternatives considered.>

<Optional footer, e.g. Refs #123 or Resolves #456>
```

### The 7 Golden Rules of Commit Subject Lines:
1. Separate subject from body with a blank line.
2. Limit the subject line to 50 characters (hard ceiling at 72).
3. Do not capitalize the first letter after `<type>(<scope>):`.
4. Do not end the subject line with a period.
5. Use the **imperative mood** (e.g. `add feature`, `fix bug`, `refactor auth` — never `added`, `fixes`, `fixing`).
6. Wrap the body at 72 characters.
7. Use the body to explain **what and why** vs. *how*.

## 4. Pre-Commit Secret & Diff Audit
Before running `git commit`:
1. Check working directory status:
   ```sh
   git status -sb
   ```
2. Review staged changes line-by-line:
   ```sh
   git diff --staged
   ```
3. Audit for secrets: Ensure no `.env`, API tokens, private keys, or test credentials are staged.

## 5. History & Rebasing Hygiene
- Keep history linear by rebasing feature branches against main:
  ```sh
  git fetch origin
  git rebase origin/main
  ```
- If you need to update a remote feature branch after rebasing, **never use `--force`**. Always use `--force-with-lease`:
  ```sh
  git push --force-with-lease origin <branch-name>
  ```

## 6. PR Sizing & Slicing Playbook
Small pull requests dramatically accelerate review cycles, improve bug detection, and minimize merge conflicts.

### The Diff Budget:
- **Target Size**: **< 200 lines of functional diff** across **≤ 3–5 files** (excluding snapshots and generated code). Review time: **< 10 minutes**.
- **Warning Threshold**: **> 300 lines**. The agent must stop and recommend splitting into sequential PR slices before proceeding.
- **Hard Ceiling**: **> 500 lines**. Prohibited unless a purely mechanical refactor or automated file rename.

### The 4-Slice Decomposition Pattern:
When implementing any multi-step feature or architectural refactor, slice horizontally or vertically into independent PRs:

| Slice | Focus | Target Diff | Review Burden |
|---|---|---|---|
| **Slice 1: Foundation** | Protocols, domain models, types, and type-conformance tests | ~80–150 lines | 3–5 mins |
| **Slice 2: Core Logic** | Pure algorithm/engine implementation + isolated unit tests | ~150–250 lines | 5–10 mins |
| **Slice 3: Integration** | Adapters, broker/API providers, persistence, or data pipelines | ~150–250 lines | 5–10 mins |
| **Slice 4: Presentation** | UI wiring (Streamlit/React), CLI commands, or user endpoints | ~100–200 lines | 5 mins |

### Milestone Planning:
Implementation plans (`implementation_plan.md`) must structure deliverables into these explicit PR milestones. Never start Slice 2 until Slice 1 is code-reviewed and approved.

### Execution-Ready Milestone Plans (Two-Tier Model Handoff):
When an implementation plan is drafted for execution by faster or subagent models (e.g. Gemini Flash, Haiku):
- **Exact File Paths & Interfaces**: State exact file paths, class/function names, and typed parameter signatures.
- **Explicit Negative Constraints**: State clearly what NOT to build, files NOT to create (e.g. "Do NOT create new JSON cache files", "Do NOT commit sqlite files").
- **Target Libraries**: Explicitly name standard domain libraries to use instead of hand-rolling custom math.
- **Explicit Verification Commands**: State the exact standalone test and lint commands (e.g., `uv run pytest -q --tb=short tests/test_foo.py` and `uv run ruff check`, invoked separately without `&&` so prefix approvals match).

## 7. Structured PR Review Artifact (`pr<N>_review.md`)
For complex/multi-PR cycles or when explicitly requested, generate a structured markdown artifact (`pr<N>_review.md`) following this schema (skip for routine small PRs where the PR description already covers it):

```markdown
# PR #<N> Review: `<branch-name>` → `main`

**Status:** Ready for review / merge. All tests passing.
**Diff Stats:** `+<additions> / -<deletions> lines across <files> files`
**PR Link:** [Repo#N](https://github.com/owner/repo/pull/N)

---

## 🟢 Resolved in this Cycle
| Issue / Feature | Resolution |
|---|---|
| **#1 Short Title** | Clear description of what was changed and where it is tested. |

---

## 📋 Decisions for User Consideration
1. **Trade-off or Optional Path**:
   - Explanation of alternatives, trade-offs, and recommended path.

---

## 🧪 Verification
- Test command and results (e.g. `uv run pytest: 42/42 passed in 0.8s`).
- Linters and typechecks (e.g. `ruff check: 100% clean`).
```

## 8. Session Handoff Digest (`handoff.md`)
When explicitly handing off unfinished work between sessions, agents, or models, produce a standardized `handoff.md` artifact:

```markdown
# Session Handoff: `<branch-name>`

- **Active Branch**: `feat/...` (based on commit `abc1234`)
- **Upstream PR**: [Repo#N](https://github.com/owner/repo/pull/N) (or unpushed)
- **Completed**:
  - `path/to/file.py`: Implemented X and verified with Y.
- **Pending Tasks**:
  - [ ] Implement Z in `path/to/other.py`
  - [ ] Run test suite: `uv run pytest tests/test_...`
- **Known Blockers / Notes**:
  - Note any required environment variables or prerequisite PR dependencies.
- **Resume Prompt**:
  > "Continue implementing Slice 2 from `implementation_plan.md`: focus on `path/to/other.py`..."
```

## 9. Debugging with `git bisect`
When hunting for a regression:
```sh
git bisect start
git bisect bad HEAD
git bisect good <known-good-commit>
git bisect run <test-command>
git bisect reset
```
