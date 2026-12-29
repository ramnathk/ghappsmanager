#!/bin/sh
# Install the script to ~/Applications and, first time only, your list to ~/.config/ghappsmanager.
set -eu
cd "$(dirname "$0")"
python3 test_ghappsmanager.py
mkdir -p "$HOME/Applications" "$HOME/.config/ghappsmanager"
install -m 755 ghappsmanager.py "$HOME/Applications/ghappsmanager.py"
for f in github-apps-manifest.md state.json; do
    if [ -e "$f" ] && [ ! -e "$HOME/.config/ghappsmanager/$f" ]; then
        cp "$f" "$HOME/.config/ghappsmanager/$f"
    fi
done
echo "installed ~/Applications/ghappsmanager.py, list in ~/.config/ghappsmanager"
