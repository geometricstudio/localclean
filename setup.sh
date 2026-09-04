#!/bin/zsh
# One-time setup for localclean development

set -e

echo "Setting up localclean..."

if [ ! -d ".venv" ]; then
    python3 -m venv .venv
    echo "Created .venv"
fi

source .venv/bin/activate

echo "Upgrading pip..."
python -m pip install --upgrade pip setuptools wheel

echo "Installing dependencies..."
pip install -r requirements.txt

echo ""
echo "✅ Setup complete."
echo ""
echo "Activate with:"
echo "  source .venv/bin/activate"
echo ""
echo "Then try:"
echo "  python -m localclean.cli --help"
echo "  ./localclean.py scan"
echo ""
echo "For daily use, you can add an alias or symlink the venv python."
echo ""
echo "Even easier: run the one-time installer:"
echo "  ./bin/install-localclean.sh"
echo ""
echo "Then you can just type 'localclean' from anywhere after reloading your shell."
