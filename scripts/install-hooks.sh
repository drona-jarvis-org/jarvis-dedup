#!/usr/bin/env bash
# Install the repository's git hooks. Run once after cloning:
#
#   ./scripts/install-hooks.sh
#
# Hooks live in .githooks/ so they are version-controlled; git does not use
# that directory until core.hooksPath points at it, which is what this does.
set -euo pipefail
cd "$(dirname "$0")/.."
git config core.hooksPath .githooks
chmod +x .githooks/* scripts/check-secrets.sh 2>/dev/null || true
echo "Hooks installed (core.hooksPath = .githooks)."
echo "  pre-commit: refuses to commit anything that looks like a credential."
echo "To bypass once:  git commit --no-verify"
