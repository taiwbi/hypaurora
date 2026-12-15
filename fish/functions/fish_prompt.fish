# Native fish prompt
#
# Layout:
#   [user] dir branch $ COMMAND
# When the terminal is narrower than 50 columns it splits into two lines.
function fish_prompt
    set -l last_status $status
    set -l reset (set_color normal)

    # Prompt symbol: $ colored green on success, red on failure
    set -l symbol '$'
    if test (id -u) -eq 0
        set symbol '#'
    end
    set -l prompt_color (set_color green)
    if test $last_status -ne 0
        set prompt_color (set_color red)
    end
    set -l prompt_char "$prompt_color$symbol$reset"

    # Tell kitty not to erase the prompt on window resize since we disable
    # fish's SIGWINCH repaint (fish_handle_reflow=0) and let kitty reflow cleanly.
    if set -q KITTY_WINDOW_ID; and not contains -- --final-rendering $argv
        printf '\e]133;A;click_events=1;redraw=0\a'
    end

    # Native transient prompt (fish 4.1+ via fish_transient_prompt=1).
    # Keep the full prompt when Enter is pressed on an empty command line.
    if contains -- --final-rendering $argv
        set -l cmdline (string trim -- (string join \n -- (commandline)))
        if test -n "$cmdline"
            printf '%s ' "$prompt_char"
            return
        end
    end

    # Colors (using standard color names to support terminal themes)
    set -l color_user_root red
    set -l color_user_ssh magenta
    set -l color_dir blue
    set -l color_git_clean green
    set -l color_git_dirty yellow

    set -l prompt_text ''

    # Segment 1: User (only if root or SSH)
    if test (id -u) -eq 0
        set prompt_text (set_color $color_user_root)(whoami)$reset' '
    else if set -q SSH_CONNECTION; or set -q SSH_TTY; or set -q SSH_CLIENT
        set prompt_text (set_color $color_user_ssh)(whoami)'@'(prompt_hostname)$reset' '
    end

    # Segment 2: Directory
    set prompt_text "$prompt_text"(set_color $color_dir)(_prompt_pwd)$reset

    # Segment 3: Git
    set -l git_info (_prompt_git)
    set -l git_status $status
    if test $git_status -eq 0
        set prompt_text "$prompt_text "(set_color $color_git_clean)$git_info$reset
    else if test $git_status -eq 1
        set prompt_text "$prompt_text "(set_color $color_git_dirty)$git_info$reset
    end

    set -l cols $COLUMNS
    test -n "$cols"; or set cols 80

    # Print prompt
    if test $cols -lt 50
        printf '%s\n%s ' "$prompt_text" "$prompt_char"
    else
        printf '%s %s ' "$prompt_text" "$prompt_char"
    end
end

# Ensure the prompt starts on a real new line when the previous command left
# partial output without a trailing newline. Running this on fish_postexec
# fires before fish's built-in ⏎ + space-padding auto-wrap, so the previous
# output line is terminated by a hard newline instead of trailing spaces with a
# soft-wrap flag (which would otherwise merge with the next prompt on resize or
# double/triple click).
function _prompt_ensure_fresh_line --on-event fish_postexec
    status is-interactive; or return 0
    test "$TERM" != dumb; or return 0
    test -t 0; and test -t 2; or return 0

    command bash -c '
        read -t 0 <&0 2>/dev/null && exit 0
        pos=""
        if IFS= read -rs -t 0.5 -d R -p $'\''\e[6n'\'' pos <&0; then
            if [[ $pos =~ \[([0-9]+)\;([0-9]+)$ ]] && (( 10#${BASH_REMATCH[2]} > 1 )); then
                printf '\''\n'\'' >&2
            fi
        fi
    '
end

# Enable fish's native transient prompt so fish itself manages repaints,
# pager mode, wrapped lines, and window resizes without manual ANSI cursor math.
set -g fish_transient_prompt 1
