#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 0 ]; then
  printf 'Usage: bash git/install.sh\n' >&2
  exit 2
fi

script_dir=$(cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
exec bash "$script_dir/setup-git.sh"
