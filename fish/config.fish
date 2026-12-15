# ~/.config/fish/config.fish

# --- Environment Variables ---

fish_add_path $HOME/.local/bin $HOME/.local/binary
fish_add_path $HOME/.config/composer/vendor/bin $HOME/.npm-global/bin
fish_add_path $HOME/.cargo/bin $HOME/.local/npm/bin $HOME/.composer/vendor/bin
fish_add_path $HOME/.opencode/bin

# --- Automatic Proxy Setup (from setup.sh) ---
if functions -q set_proxy
    set_proxy
end

# --- Source Custom Configuration Snippets ---
for rc in ~/.config/fish/conf.d/*.fish
    source "$rc"
end

# --- Configuration Options ---
set -g fish_features '!'bracketed-paste
set -g fish_transient_prompt 1
# Let modern terminals (kitty, VTE, etc.) reflow lines themselves on resize;
# fish's SIGWINCH repaint races with terminal reflow and kitty's OSC 133
# prompt clearing, which can leave blank lines or erase previous output.
set -g fish_handle_reflow 0

if status is-interactive
    printf '\e[?1004l' # disable terminal focus reporting
end

bind alt-backspace backward-kill-word

# Initialize after other PATH changes so nvm's Node takes precedence.
if not set -q NVM_DIR; or test -z "$NVM_DIR"
    set -gx NVM_DIR "$HOME/.nvm"
else
    set -gx NVM_DIR "$NVM_DIR"
end
if test -s "$NVM_DIR/nvm.sh"
    __hypaurora_nvm init
end
