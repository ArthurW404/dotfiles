#!/usr/bin/env bash
# Cross-platform (Linux native apt/pacman/dnf & macOS Homebrew) idempotent installer
# Links dotfiles, sets up the Universal Agent Hub, and optionally installs core CLI tools.

set -euo pipefail

DOTFILES_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OS_NAME="$(uname -s)"
DRY_RUN=false
INSTALL_PACKAGES=false

# Auto-enable Linux desktop/X11 configs on Linux unless --no-x11 is passed; can also force with --x11
if [[ "$OS_NAME" == "Linux" ]]; then
    INSTALL_X11=true
else
    INSTALL_X11=false
fi

for arg in "$@"; do
    case "$arg" in
        -n|--dry-run)
            DRY_RUN=true
            ;;
        -p|--packages)
            INSTALL_PACKAGES=true
            ;;
        --linux|--x11)
            INSTALL_X11=true
            ;;
        --no-linux|--no-x11)
            INSTALL_X11=false
            ;;
        -h|--help)
            echo "Usage: $(basename "$0") [--dry-run|-n] [--packages|-p] [--x11|--no-x11]"
            echo "  --dry-run, -n       Preview operations without modifying files"
            echo "  --packages, -p      Install core packages (apt/pacman/dnf on Linux, brew on macOS)"
            echo "  --x11, --linux      Link Linux/X11 desktop configs (auto-enabled on Linux)"
            echo "  --no-x11, --no-linux Skip Linux/X11 desktop configs"
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 1
            ;;
    esac
done

install_system_packages() {
    echo "=== Installing Core CLI Packages ($OS_NAME) ==="
    if [[ "$OS_NAME" == "Darwin" ]]; then
        if command -v brew >/dev/null 2>&1; then
            local cmd="brew install fish neovim tmux ripgrep fd jq uv fzf zoxide git-delta starship eza gh ast-grep"
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would run: $cmd"
            else
                $cmd
            fi
        else
            echo "[skip] Homebrew not found on macOS"
        fi
    elif [[ "$OS_NAME" == "Linux" ]]; then
        if command -v apt-get >/dev/null 2>&1; then
            local cmd="sudo apt-get update && sudo apt-get install -y fish zsh vim neovim tmux git git-delta curl ripgrep fd-find jq fzf zoxide eza gh zsh-autosuggestions zsh-syntax-highlighting"
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would run (Debian/Ubuntu apt): $cmd"
            else
                sudo apt-get update
                sudo apt-get install -y fish zsh vim neovim tmux git git-delta curl ripgrep fd-find jq fzf zoxide eza gh zsh-autosuggestions zsh-syntax-highlighting
            fi
        elif command -v pacman >/dev/null 2>&1; then
            local cmd="sudo pacman -S --needed --noconfirm fish zsh vim neovim tmux git git-delta curl ripgrep fd jq uv fzf zoxide eza starship github-cli ast-grep zsh-autosuggestions zsh-syntax-highlighting"
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would run (Arch pacman): $cmd"
            else
                $cmd
            fi
        elif command -v dnf >/dev/null 2>&1; then
            local cmd="sudo dnf install -y fish zsh vim neovim tmux git git-delta curl ripgrep fd-find jq fzf zoxide eza starship gh zsh-autosuggestions zsh-syntax-highlighting"
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would run (Fedora dnf): $cmd"
            else
                $cmd
            fi
        else
            echo "[skip] No supported Linux package manager (apt-get, pacman, dnf) detected"
        fi

        # Install uv on Linux via standalone installer if not already present
        if ! command -v uv >/dev/null 2>&1; then
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would install uv to ~/.local/bin via https://astral.sh/uv/install.sh"
            else
                curl -LsSf https://astral.sh/uv/install.sh | sh
            fi
        fi

        # Install starship on Linux via standalone installer if not already present
        if ! command -v starship >/dev/null 2>&1; then
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would install starship to ~/.local/bin via https://starship.rs/install.sh"
            else
                mkdir -p "$HOME/.local/bin"
                curl -sS https://starship.rs/install.sh | sh -s -- -y -b "$HOME/.local/bin"
            fi
        fi

        # Install ast-grep via uv on Linux distros without native packaging (Debian/Fedora)
        if ! command -v ast-grep >/dev/null 2>&1 && command -v uv >/dev/null 2>&1; then
            if [[ "$DRY_RUN" == true ]]; then
                echo "[dry-run] Would run: uv tool install ast-grep-cli"
            else
                uv tool install ast-grep-cli
            fi
        fi
    fi
    echo ""
}

link_item() {
    local src="$1"
    local dst="$2"
    local parent_dir
    parent_dir="$(dirname "$dst")"

    local check_src="$src"
    if [[ "$src" != /* ]]; then
        check_src="$parent_dir/$src"
    fi

    if [[ ! -e "$check_src" ]]; then
        echo "[skip] Source does not exist: $src"
        return 0
    fi

    # Already linked to the exact target
    if [[ -L "$dst" ]] && [[ "$(readlink "$dst")" == "$src" ]]; then
        echo "[ok]   $dst -> $src"
        return 0
    fi

    if [[ "$DRY_RUN" == true ]]; then
        if [[ -e "$dst" && ! -L "$dst" ]]; then
            echo "[dry-run] Would back up existing $dst to ${dst}.bak"
        fi
        echo "[dry-run] Would link $dst -> $src"
        return 0
    fi

    mkdir -p "$parent_dir"

    # Back up existing regular file or directory before replacing with symlink
    if [[ -e "$dst" && ! -L "$dst" ]]; then
        local backup="${dst}.bak.$(date +%Y%m%d%H%M%S)"
        mv "$dst" "$backup"
        echo "[bak]  Backed up existing $dst -> $backup"
    fi

    ln -sfn "$src" "$dst"
    echo "[link] $dst -> $src"
}

echo "=== Detected OS: $OS_NAME ==="

if [[ "$INSTALL_PACKAGES" == true ]]; then
    install_system_packages
fi

echo "=== Linking Shell & Editor Configurations ==="
link_item "$DOTFILES_DIR/.config/fish/config.fish" "$HOME/.config/fish/config.fish"
link_item "$DOTFILES_DIR/.zshenv"                  "$HOME/.zshenv"
link_item "$DOTFILES_DIR/.zshrc"                   "$HOME/.zshrc"
link_item "$DOTFILES_DIR/.bashrc"                  "$HOME/.bashrc"
link_item "$DOTFILES_DIR/.vimrc"                   "$HOME/.vimrc"
link_item "$DOTFILES_DIR/.config/nvim"             "$HOME/.config/nvim"
link_item "$DOTFILES_DIR/.config/tmux/tmux.conf"   "$HOME/.config/tmux/tmux.conf"
link_item "$DOTFILES_DIR/.config/ripgrep/rc"       "$HOME/.config/ripgrep/rc"
link_item "$DOTFILES_DIR/.config/starship.toml"    "$HOME/.config/starship.toml"
link_item "$DOTFILES_DIR/.config/ruff/ruff.toml"   "$HOME/.config/ruff/ruff.toml"

# Preserve local git identity in untracked $DOTFILES_DIR/.gitconfig.local if an unlinked ~/.gitconfig exists
if [[ -f "$HOME/.gitconfig" && ! -L "$HOME/.gitconfig" && ! -f "$DOTFILES_DIR/.gitconfig.local" ]]; then
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would copy existing ~/.gitconfig to $DOTFILES_DIR/.gitconfig.local"
    else
        cp "$HOME/.gitconfig" "$DOTFILES_DIR/.gitconfig.local"
        echo "[init] Copied existing ~/.gitconfig -> $DOTFILES_DIR/.gitconfig.local"
    fi
fi

link_item "$DOTFILES_DIR/.gitconfig"               "$HOME/.gitconfig"
link_item "$DOTFILES_DIR/.config/git/ignore"       "$HOME/.config/git/ignore"
link_item "$DOTFILES_DIR/bin/dotfiles-sync"        "$HOME/.local/bin/dotfiles-sync"
link_item "$DOTFILES_DIR/bin/worktree-cleanup"     "$HOME/.local/bin/worktree-cleanup"
link_item "$DOTFILES_DIR/bin/compact-log"          "$HOME/.local/bin/compact-log"

# On Debian/Ubuntu, apt installs `fd-find` as `fdfind` and `bat` as `batcat`.
# Link them into ~/.local/bin so non-interactive agent subshells can invoke `fd` and `bat` directly.
if ! command -v fd >/dev/null 2>&1 && command -v fdfind >/dev/null 2>&1; then
    link_item "$(command -v fdfind)" "$HOME/.local/bin/fd"
fi
if ! command -v bat >/dev/null 2>&1 && command -v batcat >/dev/null 2>&1; then
    link_item "$(command -v batcat)" "$HOME/.local/bin/bat"
fi

# Initialize git submodules if inside dotfiles git repo
if [[ -d "$DOTFILES_DIR/.git" && -f "$DOTFILES_DIR/.gitmodules" ]]; then
    echo ""
    echo "=== Initializing Git Submodules ==="
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would run: git submodule update --init --recursive"
    else
        git -C "$DOTFILES_DIR" submodule update --init --recursive
    fi
fi

echo ""
echo "=== Linking Universal Agent Hub (Antigravity & Claude) ==="
# Ensure curated external skills from submodules are symlinked into agents/skills/
if [[ -d "$DOTFILES_DIR/external/anthropics-skills/skills" ]]; then
    mkdir -p "$DOTFILES_DIR/agents/skills"
    anthropic_curated=(
        "frontend-design"
        "webapp-testing"
        "mcp-builder"
        "skill-creator"
    )
    for skill_name in "${anthropic_curated[@]}"; do
        if [[ -d "$DOTFILES_DIR/external/anthropics-skills/skills/$skill_name" && ! -e "$DOTFILES_DIR/agents/skills/$skill_name" && ! -L "$DOTFILES_DIR/agents/skills/$skill_name" ]]; then
            link_item "../../external/anthropics-skills/skills/$skill_name" "$DOTFILES_DIR/agents/skills/$skill_name"
        fi
    done
fi

if [[ -d "$DOTFILES_DIR/external/google-skills/skills" ]]; then
    mkdir -p "$DOTFILES_DIR/agents/skills"
    google_curated=(
        "cloud/gcloud"
        "cloud/google-cloud-recipe-onboarding"
        "cloud/google-cloud-recipe-auth"
        "cloud/cloud-run-basics"
        "cloud/cloud-sql-basics"
        "cloud/cloud-build-basics"
        "cloud/bigquery-basics"
        "cloud/spanner-basics"
        "cloud/google-cloud-storage-basics"
        "cloud/gke-golden-path"
        "cloud/gemini-api"
        "cloud/gemini-live-api"
        "cloud/gemini-agents-api"
        "cloud/developing-genkit-python"
        "cloud/google-cloud-solution-build-deploy-agents"
        "cloud/google-cloud-solution-multi-agent-security"
        "developers/retrieving-developer-knowledge"
        "developers/finding-google-skills"
        "identity/sign-in-with-google-web"
    )
    for entry in "${google_curated[@]}"; do
        skill_name="$(basename "$entry")"
        if [[ ! -e "$DOTFILES_DIR/agents/skills/$skill_name" && ! -L "$DOTFILES_DIR/agents/skills/$skill_name" ]]; then
            link_item "../../external/google-skills/skills/$entry" "$DOTFILES_DIR/agents/skills/$skill_name"
        fi
    done
fi

# Antigravity global rules, skills, hooks, MCP servers & project links
link_item "$DOTFILES_DIR/agents/AGENTS.md"         "$HOME/.gemini/GEMINI.md"
link_item "$DOTFILES_DIR/agents/AGENTS.md"         "$HOME/.gemini/config/AGENTS.md"
link_item "$DOTFILES_DIR/agents/skills.json"       "$HOME/.gemini/config/skills.json"
link_item "$DOTFILES_DIR/agents/hooks.json"        "$HOME/.gemini/config/hooks.json"
link_item "$DOTFILES_DIR/agents/mcp_config.json"   "$HOME/.gemini/config/mcp_config.json"
link_item "../agents/hooks.json"                   "$DOTFILES_DIR/.agents/hooks.json"

# Claude Code global instructions, skills & subagents
link_item "$DOTFILES_DIR/agents/AGENTS.md"         "$HOME/.claude/CLAUDE.md"
link_item "$DOTFILES_DIR/agents/skills"            "$HOME/.claude/skills"
link_item "$DOTFILES_DIR/agents/subagents"         "$HOME/.claude/agents"
link_item "../agents/subagents"                    "$DOTFILES_DIR/.agents/subagents"

# Agent Memory repository & CLI helper
MEMORY_DIR="$HOME/Projects/agent-memory"
MEMORY_REPO="${AGENT_MEMORY_REPO:-git@github.com:ArthurW404/agent-memory.git}"
if [[ ! -d "$MEMORY_DIR" ]]; then
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would clone $MEMORY_REPO -> $MEMORY_DIR"
    else
        echo "[clone] Cloning $MEMORY_REPO -> $MEMORY_DIR..."
        mkdir -p "$(dirname "$MEMORY_DIR")"
        if ! GIT_TERMINAL_PROMPT=0 git clone "$MEMORY_REPO" "$MEMORY_DIR" 2>/dev/null; then
            echo "[skip] Could not clone $MEMORY_REPO (offline or unauthorized); skipping memory links"
        fi
    fi
fi

if [[ -d "$MEMORY_DIR" ]]; then
    link_item "$MEMORY_DIR"                        "$HOME/.gemini/memory"
    link_item "$MEMORY_DIR"                        "$HOME/.claude/memory"
    if [[ -f "$MEMORY_DIR/bin/agent-memory" ]]; then
        link_item "$MEMORY_DIR/bin/agent-memory"   "$HOME/.local/bin/agent-memory"
    fi
fi

# Sync baseline permissions & safety hooks into Antigravity & Claude Code
if [[ -f "$DOTFILES_DIR/agents/hooks/sync_permissions.py" ]]; then
    echo ""
    echo "=== Syncing Agent Permissions & Safety Hooks ==="
    if [[ "$DRY_RUN" == true ]]; then
        python3 "$DOTFILES_DIR/agents/hooks/sync_permissions.py" --dry-run
    else
        python3 "$DOTFILES_DIR/agents/hooks/sync_permissions.py"
        if [[ -d "$DOTFILES_DIR/.git" ]]; then
            cur_branch="$(git -C "$DOTFILES_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")"
            is_dirty="$(git -C "$DOTFILES_DIR" status --porcelain --untracked-files=no 2>/dev/null || true)"
            if [[ ( "$cur_branch" == "master" || "$cur_branch" == "main" ) && -z "$is_dirty" ]]; then
                head_full="$(git -C "$DOTFILES_DIR" rev-parse HEAD 2>/dev/null || echo "")"
                if [[ -n "$head_full" ]]; then
                    sync_state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/dotfiles"
                    mkdir -p "$sync_state_dir" 2>/dev/null || true
                    printf '%s\n' "$head_full" > "$sync_state_dir/last-synced-rev" 2>/dev/null || true
                    printf '%s\n' "$head_full" > "$sync_state_dir/last-perms-rev" 2>/dev/null || true
                fi
            fi
        fi
    fi
fi

# Verify agent hook unit tests pass
echo ""
echo "=== Running Agent Hook Verification ==="
for entry in \
    "safety_guard.py:--test" \
    "breadcrumb.py:--test" \
    "context_guard.py:--test" \
    "skill_lint.py:--test" \
    "sync_permissions.py:--test" \
    "test_notifier.py:"
do
    hook_script="$DOTFILES_DIR/agents/hooks/${entry%%:*}"
    hook_flag="${entry#*:}"
    [[ -f "$hook_script" ]] || continue
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would run: python3 $hook_script${hook_flag:+ $hook_flag}"
    elif [[ -n "$hook_flag" ]]; then
        python3 "$hook_script" "$hook_flag"
    else
        python3 "$hook_script"
    fi
done
if [[ -f "$DOTFILES_DIR/bin/test_worktree_cleanup.py" ]]; then
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would run: python3 $DOTFILES_DIR/bin/test_worktree_cleanup.py"
    else
        python3 "$DOTFILES_DIR/bin/test_worktree_cleanup.py"
    fi
fi
if [[ -f "$DOTFILES_DIR/bin/test_compact_log.py" ]]; then
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would run: python3 $DOTFILES_DIR/bin/test_compact_log.py"
    else
        python3 "$DOTFILES_DIR/bin/test_compact_log.py"
    fi
fi

# On macOS, clear gatekeeper provenance on dotfiles to prevent seatbelt sandbox restrictions
if [[ "$OS_NAME" == "Darwin" ]] && command -v xattr >/dev/null 2>&1; then
    xattr -dr com.apple.provenance "$DOTFILES_DIR" 2>/dev/null || true
fi

echo ""
echo "=== Configuring Background Dotfiles & Agent Sync ==="
if [[ "$OS_NAME" == "Darwin" ]]; then
    plist_src="$DOTFILES_DIR/launchd/com.user.dotfiles-sync.plist"
    plist_dst="$HOME/Library/LaunchAgents/com.user.dotfiles-sync.plist"
    link_item "$plist_src" "$plist_dst"
    if [[ "$DRY_RUN" == true ]]; then
        echo "[dry-run] Would load LaunchAgent: launchctl load -w $plist_dst"
    else
        launchctl unload "$plist_dst" 2>/dev/null || true
        launchctl load -w "$plist_dst" 2>/dev/null || true
        echo "[ok]   LaunchAgent registered (runs hourly & on wake)"
    fi
elif [[ "$OS_NAME" == "Linux" ]]; then
    if command -v systemctl >/dev/null 2>&1; then
        sys_dir="$HOME/.config/systemd/user"
        mkdir -p "$sys_dir"
        link_item "$DOTFILES_DIR/systemd/dotfiles-sync.service" "$sys_dir/dotfiles-sync.service"
        link_item "$DOTFILES_DIR/systemd/dotfiles-sync.timer"   "$sys_dir/dotfiles-sync.timer"
        if [[ "$DRY_RUN" == true ]]; then
            echo "[dry-run] Would enable systemd timer: systemctl --user enable --now dotfiles-sync.timer"
        else
            systemctl --user daemon-reload 2>/dev/null || true
            systemctl --user enable --now dotfiles-sync.timer 2>/dev/null || true
            echo "[ok]   Systemd user timer enabled (runs hourly)"
        fi
    fi
fi

if [[ "$INSTALL_X11" == true ]]; then
    echo ""
    echo "=== Linking Linux / X11 Configurations ==="
    link_item "$DOTFILES_DIR/linux/.Xresources"        "$HOME/.Xresources"
    link_item "$DOTFILES_DIR/linux/.fehbg"             "$HOME/.fehbg"
    link_item "$DOTFILES_DIR/linux/.config/i3"         "$HOME/.config/i3"
    link_item "$DOTFILES_DIR/linux/.config/i3blocks"   "$HOME/.config/i3blocks"
fi

echo ""
echo "Done!"
