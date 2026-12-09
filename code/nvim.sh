#!/bin/bash

function set_proxy {
    # Set socks proxy based on GNOME settings

    # Check if gsettings command exists
    if ! command -v gsettings > /dev/null 2>&1; then
        echo "Warning: gsettings command not found. Cannot set proxy." >&2
        return 1
    fi

    # Get the proxy mode, remove single quotes
    # Use tr to remove single quotes
    PROXY_MODE=$(gsettings get org.gnome.system.proxy mode | tr -d "'")

    if [ "$PROXY_MODE" = "manual" ]; then
        # Get the SOCKS proxy host and port
        SOCKS_HOST=$(gsettings get org.gnome.system.proxy.socks host | tr -d "'")
        SOCKS_PORT=$(gsettings get org.gnome.system.proxy.socks port)

        # Check if host is not empty and port is a number greater than 0
        # -n checks for non-empty string
        # > is used for numerical comparison within (( )) or [ ] with -gt
        if [ -n "$SOCKS_HOST" ] && [ "$SOCKS_PORT" -gt 0 ] 2>/dev/null; then # 2>/dev/null suppresses errors if SOCKS_PORT is not a number
            # Set the proxy environment variables (global and exported)
            export all_proxy="socks5://$SOCKS_HOST:$SOCKS_PORT"
            export ALL_PROXY="socks5://$SOCKS_HOST:$SOCKS_PORT"
            # echo "Proxy set to socks5://$SOCKS_HOST:$SOCKS_PORT" # Optional debug message
        else
            echo "Warning: Manual proxy mode detected, but SOCKS host/port not configured or invalid." >&2
            # Ensure proxy vars are unset if config is bad
            unset all_proxy
            unset ALL_PROXY
        fi
    else
        # Unset proxy variables if not in manual mode
        unset all_proxy
        unset ALL_PROXY
        # echo "Proxy disabled (mode: $PROXY_MODE)." # Optional debug message
    fi
}

set_proxy

export PHP_CS_FIXER_IGNORE_ENV=true

export PATH="$HOME/.local/bin:$HOME/.local/npm/bin:$HOME/.cargo/bin:$HOME/.config/composer/vendor/bin:$HOME/.npm-global/bin:$PATH"

if [[ "$1" == "kitty" ]]; then
    shift
    $HOME/.local/binary/kitty/bin/kitty -o linux_use_gtk_window=no -o background_opacity=1 -o window_padding_width="0 0" -o modify_font='cell_height 9px' --class="neovide" -e bash -c "nvim $@"
elif [[ "$1" == "ghostty" ]]; then
    shift
    ghostty --gtk-titlebar=false --class="org.nvim.neovide" \
        --window-padding-x=0 --window-padding-y=0 \
        -e /bin/bash -c "sleep .1 && nvim" -- "$@"
else
    "neovide" --wayland_app_id "neovide" --neovim-bin "nvim"
fi
