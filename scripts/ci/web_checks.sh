#!/usr/bin/env bash
# Every check for the web app (ADR-032): types, lint, and a production build. CI runs `npm ci`
# first; run it locally too, with dependencies already installed:
#   scripts/ci/web_checks.sh
# The build needs no secrets: Clerk's keys are read at request time, not at build time.
set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root/web"

step() { printf '\n== web: %s\n' "$1"; }

# Next generates the route types (LayoutProps, PageProps) into .next/types; a fresh checkout has
# none, so tsc needs them generated first or it fails where a local run with a stale .next passes.
step "next typegen"
npx --no-install next typegen

step "tsc"
npx --no-install tsc --noEmit

step "eslint"
npm run lint

step "next build"
NEXT_PUBLIC_AGENT_API_URL="${NEXT_PUBLIC_AGENT_API_URL:-http://127.0.0.1:8100}" npm run build
