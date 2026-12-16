#!/usr/bin/env bash
# Reproducible setup for the offline Altium bridge.
#
# - creates a venv with altium_monkey dependencies
# - wires the VENDORED altium_monkey and our src/ onto the venv path
#   (no install needed, patches to vendor code take effect immediately)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$HERE/.venv"

if [[ ! -d "$VENV" ]]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install "altium-monkey[examples]"
  # Drop the pip-installed package: we use the vendored copy instead.
  "$VENV/bin/pip" uninstall -y altium-monkey || true
fi

SITE="$("$VENV/bin/python" -c 'import site; print(site.getsitepackages()[0])')"
cat > "$SITE/_altium_local.pth" <<PTH
$HERE/vendor/altium_monkey/src/py
$HERE/src
PTH

"$VENV/bin/python" -c "import altium_monkey; print('altium_monkey', altium_monkey.__version__, 'from', altium_monkey.__file__)"
echo "Ready. Use: ./altium-bridge <command> ..."
