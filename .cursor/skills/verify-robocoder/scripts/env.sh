#!/usr/bin/env bash
# Source me: shared paths for the verify-robocoder skill.
export REPO="${REPO:-/workspace/robocoder}"
export VENV="${VENV:-/tmp/verify-robocoder-venv}"      # kept outside the repo
export PWDIR="${PWDIR:-/tmp/verify-robocoder-pw}"      # holds playwright-core
export MUJOCO_GL=egl
export PORT="${PORT:-4173}"
export EVID_ROOT="${EVID_ROOT:-/tmp/verify-robocoder}"
export PATH="$VENV/bin:$PATH"
