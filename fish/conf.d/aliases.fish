# --- Aliases (can also go in conf.d/aliases.fish) ---
# Keep simple aliases here or move them to conf.d/

alias fastfetch 'env -u NO_COLOR fastfetch'
alias ff fastfetch

alias vi 'command nvim'
alias v 'command nvim'
alias cvi 'command nvim --clean'
alias nvim 'echo "Use vi :)"'
alias cc 'claude'
alias cx 'codex'
alias oc 'OPENCODE_ENABLE_EXA=1 OPENCODE_TUI_CONFIG=~/.config/opencode/tui.json opencode'
alias cl clear
alias cd.. 'cd ..'
alias .. 'cd ..'
alias ... 'cd ../..'
alias .... 'cd ../../..'
alias ..... 'cd ../../../..'
alias ...... 'cd ../../../../..'

# Interactive aliases (safety)
alias rm 'rm -i'
alias mv 'mv -i'
alias cp 'cp -i' # Added common one
alias mkdir 'mkdir -p'

# Colorize output (only for commands with native color support)
alias ls 'ls --color=always --group-directories-first -F'
alias dir 'dir --color=always'
alias vdir 'vdir --color=always'
alias grep 'grep --color=always'
alias egrep 'egrep --color=always'
alias fgrep 'fgrep --color=always'
alias diff 'diff --color=always'
alias ip 'ip -c=always'
alias gcc 'gcc -fdiagnostics-color=always'
alias g++ 'g++ -fdiagnostics-color=always'

# Proxy aliases
alias disable-proxy 'set -e http_proxy; set -e HTTP_PROXY; set -e https_proxy; set -e HTTPS_PROXY; set -e ftp_proxy; set -e FTP_PROXY; set -e all_proxy; set -e ALL_PROXY; set -e no_proxy; set -e NO_PROXY'

# Utility Aliases
alias df 'df -h'
alias free 'free -m' # Use -m for megabytes (or -h for human) like original free='free -h'
alias aria 'disable-proxy; aria2c -x 16'
alias sens 'sensors; and printf "\\r\\rNvidia GPU temp: %s°C\\n" (nvidia-smi --query-gpu=temperature.gpu --format=csv,noheader,nounits)' # Use printf and ;and

function ariap
    # Strip the protocol prefix (e.g., "socks5://") from the variable
    set -l proxy_host (string replace -r '.*//' '' -- "$ALL_PROXY")

    # Run aria2c with the cleaned proxy and forward all other arguments
    aria --all-proxy="$proxy_host" $argv
end

# PHP/Laravel Aliases
alias artisan 'php artisan'
alias ide-helper 'php artisan ide-helper:models --nowrite; and php artisan ide-helper:generate; and php artisan ide-helper:eloquent; and php artisan ide-helper:meta'
alias side-helper 'sail artisan ide-helper:models --nowrite; and sail artisan ide-helper:generate; and sail artisan ide-helper:eloquent; and sail artisan ide-helper:meta'
alias sail 'sh $([ -f sail ] && echo sail || echo vendor/bin/sail)'

# IP Aliases
alias myip 'curl --silent "https://api.ipinfo.io/lite/me?token=$(cat $HOME/.keys/IPINFO)"'

# Conditional Aliases (Example: icat)
if test "$TERM" = xterm-ghostty -o "$TERM" = xterm-kitty -o "$TERM_PROGRAM" = Boxxy
    if command -v kitten >/dev/null
        alias icat 'kitten icat'
    end
end

if test "$TERM" = xterm-kitty
    alias ssh 'kitten ssh'
end
