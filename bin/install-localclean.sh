#!/bin/zsh
#
# Helper script to make `localclean` available from anywhere.
#
# Run this once:
#   ./bin/install-localclean.sh
#
# It will offer to add a convenient alias to your ~/.zshrc (macOS default shell).

set -e

SCRIPT_DIR="${0:A:h}"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
WRAPPER="$PROJECT_DIR/bin/localclean"

echo "localclean installer"
echo "===================="
echo

# Check if alias already exists
if grep -q "alias localclean=" ~/.zshrc 2>/dev/null; then
    echo "✓ You already have a 'localclean' alias in ~/.zshrc"
    echo "  Current line:"
    grep "alias localclean=" ~/.zshrc
    echo
    echo "To update it, edit ~/.zshrc manually."
    exit 0
fi

echo "This will add the following line to your ~/.zshrc:"
echo
echo "    alias localclean='$WRAPPER'"
echo

read -q "REPLY?Add this alias now? [y/N] " || { echo; echo "Cancelled."; exit 0; }
echo

# Add the alias
echo "" >> ~/.zshrc
echo "# localclean - privacy-first Mac maintenance tool" >> ~/.zshrc
echo "alias localclean='$WRAPPER'" >> ~/.zshrc

echo "✓ Added to ~/.zshrc"
echo
echo "Reload your shell configuration with:"
echo "    source ~/.zshrc"
echo
echo "Then you can run from anywhere:"
echo "    localclean scan"
echo "    localclean maintain --tasks uninstall"
echo "    localclean --help"
echo
echo "Done!"
