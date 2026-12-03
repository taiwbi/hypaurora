set -gx EDITOR nvim
set -gx VISUAL nvim

if test -r "$HOME/.keys/OPENROUTER"
    set -l openrouter_key (string trim < "$HOME/.keys/OPENROUTER")
    if test -n "$openrouter_key"
        set -gx OPENROUTER_API_KEY "$openrouter_key"
    end
end
