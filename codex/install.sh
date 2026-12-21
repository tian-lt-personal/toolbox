#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: bash codex/install.sh [install|refresh|uninstall|cleanup]\n'
  printf '  install    Install the index and topic files (default)\n'
  printf '  refresh    Collect learnings, update repository guidance, and install it\n'
  printf '  uninstall  Remove the managed index, topics, and temporary files\n'
  printf '  cleanup    Alias for uninstall\n'
}

if [ "$#" -gt 1 ]; then
  usage >&2
  exit 2
fi
action=${1:-install}
case "$action" in
  -h|--help|help) usage; exit 0 ;;
  cleanup) action=uninstall ;;
  install|refresh|uninstall) ;;
  *) usage >&2; exit 2 ;;
esac

script_dir=$(cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
source_file="$script_dir/development-instructions.md"
codex_dir=${CODEX_HOME:-"${HOME:?HOME must be set when CODEX_HOME is unset}/.codex"}
topic_dir="$codex_dir/toolbox-development"
topics=(research.md system-design.md architecture.md implementation.md review.md cpp.md csharp.md)
start_marker='<!-- toolbox:development-instructions:start -->'
end_marker='<!-- toolbox:development-instructions:end -->'

cleanup_leftovers() {
  local file name
  if [ -d "$codex_dir" ]; then
    for file in "$codex_dir"/.toolbox-agents.????????; do
      name=${file##*/}
      if [[ $name =~ ^\.toolbox-agents\.[[:alnum:]]{8}$ ]] && [ -f "$file" ] && [ ! -L "$file" ]; then
        rm -f "$file"
        printf 'Removed temporary file: %s\n' "$file"
      fi
    done
  fi
  if [ -d "$topic_dir" ] && [ ! -L "$topic_dir" ]; then
    for file in "$topic_dir"/.toolbox-topic.????????; do
      name=${file##*/}
      if [[ $name =~ ^\.toolbox-topic\.[[:alnum:]]{8}$ ]] && [ -f "$file" ] && [ ! -L "$file" ]; then
        rm -f "$file"
        printf 'Removed temporary file: %s\n' "$file"
      fi
    done
  fi
}

if [ "$action" = uninstall ]; then
  if [ ! -d "$codex_dir" ]; then
    printf 'No Codex installation found in %s.\n' "$codex_dir"
    exit 0
  fi

  if [ -L "$topic_dir" ] || { [ -e "$topic_dir" ] && [ ! -d "$topic_dir" ]; }; then
    printf 'Error: topic destination must be a directory, not a symlink: %s\n' "$topic_dir" >&2
    exit 1
  fi
  for topic in "${topics[@]}"; do
    topic_target="$topic_dir/$topic"
    if [ -L "$topic_target" ] || { [ -e "$topic_target" ] && [ ! -f "$topic_target" ]; }; then
      printf 'Error: topic destination must be a regular file, not a symlink or directory: %s\n' "$topic_target" >&2
      exit 1
    fi
  done

  umask 077
  staged_agents=''
  staged_override=''
  stage=''
  trap 'if [ -n "$stage" ]; then rm -f "$stage"; fi; if [ -n "$staged_agents" ]; then rm -f "$staged_agents"; fi; if [ -n "$staged_override" ]; then rm -f "$staged_override"; fi' EXIT

  for target in "$codex_dir/AGENTS.md" "$codex_dir/AGENTS.override.md"; do
    if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$target" ]; }; then
      printf 'Error: instructions target must be a regular file, not a symlink or directory: %s\n' "$target" >&2
      exit 1
    fi
    if [ ! -f "$target" ]; then continue; fi

    stage=$(mktemp "$codex_dir/.toolbox-agents.XXXXXXXX")
    if awk -v start="$start_marker" -v end="$end_marker" '
      $0 == start { if (inside || seen) { bad = 1; exit } inside = 1; seen = 1; next }
      $0 == end { if (!inside) { bad = 1; exit } inside = 0; next }
      !inside { print }
      END { if (inside || bad) exit 1; if (!seen) exit 3 }
    ' "$target" > "$stage"; then
      if [ "$target" = "$codex_dir/AGENTS.md" ]; then
        staged_agents=$stage
      else
        staged_override=$stage
      fi
      stage=''
    else
      status=$?
      if [ "$status" -ne 3 ]; then
        printf 'Error: invalid or duplicate toolbox markers in %s; file was not changed.\n' "$target" >&2
        exit 1
      fi
      rm -f "$stage"
      stage=''
    fi
  done

  if [ -n "$staged_agents" ]; then
    mv -f "$staged_agents" "$codex_dir/AGENTS.md"
    staged_agents=''
  fi
  if [ -n "$staged_override" ]; then
    mv -f "$staged_override" "$codex_dir/AGENTS.override.md"
    staged_override=''
  fi
  for topic in "${topics[@]}"; do
    if [ -f "$topic_dir/$topic" ]; then rm -f "$topic_dir/$topic"; fi
  done
  cleanup_leftovers
  if [ -d "$topic_dir" ]; then rmdir "$topic_dir" 2>/dev/null || true; fi
  printf 'Uninstalled development guidance from %s.\n' "$codex_dir"
  printf 'Start a new Codex session to apply the change.\n'
  exit 0
fi

if [ ! -f "$source_file" ] || [ ! -r "$source_file" ]; then
  printf 'Error: instructions not found or not readable: %s\n' "$source_file" >&2
  exit 1
fi

for topic in "${topics[@]}"; do
  if [ ! -f "$script_dir/topics/$topic" ] || [ ! -r "$script_dir/topics/$topic" ]; then
    printf 'Error: topic not found or not readable: %s\n' "$script_dir/topics/$topic" >&2
    exit 1
  fi
done

mkdir -p "$codex_dir"
target="$codex_dir/AGENTS.md"
if [ -s "$codex_dir/AGENTS.override.md" ]; then
  target="$codex_dir/AGENTS.override.md"
fi

if [ -L "$target" ] || { [ -e "$target" ] && [ ! -f "$target" ]; }; then
  printf 'Error: instructions target must be a regular file, not a symlink or directory: %s\n' "$target" >&2
  exit 1
fi

umask 077
temp_file=$(mktemp "$codex_dir/.toolbox-agents.XXXXXXXX")
topic_temp=''
trap 'rm -f "$temp_file"; if [ -n "$topic_temp" ]; then rm -f "$topic_temp"; fi' EXIT

input_file=/dev/null
if [ -f "$target" ]; then input_file=$target; fi
render_index() {
  awk -v start="$start_marker" -v end="$end_marker" -v source="$source_file" '
  function insert_section( result, line) {
    print start
    while ((result = (getline line < source)) > 0) print line
    close(source)
    if (result < 0) { bad = 1; return }
    print end
  }
  $0 == start {
    if (inside || seen) { bad = 1; exit }
    inside = 1; seen = 1; insert_section(); next
  }
  $0 == end { if (!inside) { bad = 1; exit } inside = 0; next }
  !inside { print; last = $0 }
  END {
    if (inside || bad) exit 1
    if (!seen) {
      if (NR > 0 && last != "") print ""
      insert_section()
    }
    if (bad) exit 1
  }
' "$input_file" > "$temp_file"
}
if ! render_index; then
  printf 'Error: invalid or duplicate toolbox markers or unreadable instructions; %s was not changed.\n' "$target" >&2
  exit 1
fi

if [ -L "$topic_dir" ] || { [ -e "$topic_dir" ] && [ ! -d "$topic_dir" ]; }; then
  printf 'Error: topic destination must be a directory, not a symlink: %s\n' "$topic_dir" >&2
  exit 1
fi
mkdir -p "$topic_dir"
for topic in "${topics[@]}"; do
  topic_target="$topic_dir/$topic"
  if [ -L "$topic_target" ] || { [ -e "$topic_target" ] && [ ! -f "$topic_target" ]; }; then
    printf 'Error: topic destination must be a regular file, not a symlink or directory: %s\n' "$topic_target" >&2
    exit 1
  fi
done

if [ "$action" = refresh ]; then
  if command -v python3 >/dev/null 2>&1 && command -v codex >/dev/null 2>&1; then
    if ! python3 "$script_dir/learning/refresh.py"; then
      printf 'Warning: learning failed; continuing with the existing prompt sources.\n' >&2
    fi
    if ! render_index; then
      printf 'Error: could not render updated instructions; %s was not changed.\n' "$target" >&2
      exit 1
    fi
  else
    printf 'Learning skipped: python3 and codex are required.\n' >&2
  fi
fi

for topic in "${topics[@]}"; do
  topic_temp=$(mktemp "$topic_dir/.toolbox-topic.XXXXXXXX")
  cat "$script_dir/topics/$topic" > "$topic_temp"
  mv -f "$topic_temp" "$topic_dir/$topic"
  topic_temp=''
done

mv -f "$temp_file" "$target"
printf 'Installed development guidance index in %s\n' "$target"
printf 'Installed topic files in %s\n' "$topic_dir"
printf 'Start a new Codex session to load them.\n'
