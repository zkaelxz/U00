#!/bin/bash
# Installs what the test suite needs when a Claude Code on the web session
# starts, so `python run_tests.py` works immediately. Does nothing on a
# local machine (your own venv is left alone).
set -euo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

cd "$CLAUDE_PROJECT_DIR"

# Use the known-good version pins once they exist (roadmap Step 1c).
CONSTRAINTS=()
if [ -f constraints.txt ]; then
  CONSTRAINTS=(-c constraints.txt)
fi

# The type and import checkers are pinned in tools/check_change.py (TYPE_CHECK,
# IMPORT_CHECK); reading them from there keeps the two from drifting, and
# check_change.py can then skip its own reinstall.
CHECKER_PINS=($(grep -ohE "(basedpyright|import-linter)==[0-9.]+" tools/check_change.py | sort -u))

# Core app + test runner, plus the light optional libraries whose tests
# would otherwise be skipped. Heavy/GPU extras (torch, pyannote, whisper,
# omnivoice, paddleocr) are deliberately left out -- tests mock them.
# Cloud containers' system Python can be marked "externally managed";
# this is a throwaway container, so installing into it directly is fine.
# --use-pep517: jieba ships only an sdist whose legacy `setup.py
# bdist_wheel` build fails against the container's system setuptools,
# which aborted the whole install (no pytest, no fastapi).
PIP_BREAK_SYSTEM_PACKAGES=1 python3 -m pip install --quiet --disable-pip-version-check \
  --use-pep517 \
  "${CONSTRAINTS[@]}" \
  -r requirements-core.txt \
  -r requirements-ci.txt \
  "${CHECKER_PINS[@]}" \
  jieba pypinyin opencc-python-reimplemented \
  opencv-python-headless pytesseract numpy pillow

# The app's modules are imported from the repo root in tests.
echo 'export PYTHONPATH="$CLAUDE_PROJECT_DIR${PYTHONPATH:+:$PYTHONPATH}"' >> "$CLAUDE_ENV_FILE"

# docs/frontend-design-system.md tells Playwright users to set this; the
# container's preinstalled browser is not where Playwright looks by default.
if [ -x /opt/pw-browsers/chromium ]; then
  echo 'export PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium' >> "$CLAUDE_ENV_FILE"
fi

# Skipped when present so a resumed container does not pay for it again.
for dir in frontend frontend/openapi-gen; do
  if [ -f "$dir/package-lock.json" ] && [ ! -d "$dir/node_modules" ]; then
    (cd "$dir" && npm ci --silent --no-audit --no-fund)
  fi
done
