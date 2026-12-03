#!/usr/bin/env bash

# Export local API keys from ~/.keys into the user systemd/GNOME environment
# so GUI apps (such as Boxxy Terminal) can read them without storing secrets
# in tracked configuration files.

set -Eeuo pipefail

key_file="${HOME}/.keys/OPENROUTER"
if [[ -r "$key_file" ]]; then
    IFS= read -r key < "$key_file" || true
    key="${key%$'\r'}"
    if [[ -n "$key" ]]; then
        printf 'OPENROUTER_API_KEY=%s\n' "$key"
    fi
fi
