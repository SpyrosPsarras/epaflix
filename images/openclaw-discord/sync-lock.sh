#!/usr/bin/env bash
# Renovate post-upgrade task: rebuild package-lock.json with the base image's npm, so the image build's lock check passes.
# shortcut: npm is pinned by hand to the base image's npm (12.2.3 in openclaw 2026.11.13); update it when a base image bump changes npm (the build's lock check fails loudly if missed).
# A full install, not --package-lock-only: with a cold cache the lock-only run leaves out @openclaw/discord's bundled
# dependencies, and the image build's install then rewrites the lock (#2560). npm 12 counts registry tarballs as remote.
set -euo pipefail
cd "$(dirname "$0")"
trap 'rm -rf node_modules' EXIT
npx --yes npm@12.2.3 install --ignore-scripts --no-audit --no-fund --allow-remote=all
