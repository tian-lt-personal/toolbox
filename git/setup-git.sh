#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 0 ]; then
  printf 'Usage: bash git/setup-git.sh\n' >&2
  exit 2
fi

if ! command -v git >/dev/null 2>&1; then
  printf 'Error: Git is required. Install Git and try again.\n' >&2
  exit 1
fi

add_alias() {
  local name=$1 value=$2 status

  if git config --global --get "alias.$name" >/dev/null; then
    printf 'Keeping existing alias: %s\n' "$name"
  else
    status=$?
    if [ "$status" -ne 1 ]; then
      return "$status"
    fi
    git config --global "alias.$name" "$value"
    printf 'Added alias: %s\n' "$name"
  fi
}

add_alias st 'status'
add_alias co 'checkout'
add_alias br 'branch'
add_alias ci 'commit'
add_alias df 'diff'
add_alias ds 'diff --staged'
add_alias unstage 'reset HEAD --'
add_alias last 'log -1 HEAD'
add_alias lg 'log --graph --oneline --decorate --all'
