#!/bin/sh
# Install the script to ~/.local/bin and, first time only, your manifest to ~/.config/ghappsmanager.
set -eu
cd "$(dirname "$0")"

# Tests run silently behind a spinner; their output is shown only if they fail.
log=$(mktemp)
pid=
trap 'if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || :; fi; rm -f "$log"' EXIT
trap 'exit 130' INT TERM
python3 test_ghappsmanager.py >"$log" 2>&1 &
pid=$!
if [ -t 2 ]; then
    while kill -0 "$pid" 2>/dev/null; do
        for c in '|' / - '\'; do
            printf '\r%s running tests' "$c" >&2
            sleep 0.1
        done
    done
    printf '\r\033[K' >&2
fi
status=0
wait "$pid" || status=$?
pid=
if [ "$status" -ne 0 ]; then
    cat "$log" >&2
    exit "$status"
fi

mkdir -p "$HOME/.local/bin" "$HOME/.config/ghappsmanager"
install -m 755 ghappsmanager.py "$HOME/.local/bin/ghappsmanager"
for f in github-apps-manifest.md state.json; do
    if [ -e "$f" ] && [ ! -e "$HOME/.config/ghappsmanager/$f" ]; then
        cp "$f" "$HOME/.config/ghappsmanager/$f"
    fi
done
echo "installed ~/.local/bin/ghappsmanager, manifest in ~/.config/ghappsmanager"
