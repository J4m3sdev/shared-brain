#!/bin/sh
# Opt-in git pre-commit hook: privacy-lint the staged files before each commit.
# Install (see docs/privacy.md): ln -s ../../tools/pre-commit-hook.sh .git/hooks/pre-commit
# Output names file, line and rule only. Bypass once with `git commit --no-verify`.
top="$(git rev-parse --show-toplevel)" || exit 2
cd "$top" || exit 2
exec python3 tools/brain_lint_privacy.py --staged
