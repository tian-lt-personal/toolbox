# Toolbox

Shared tools for Git and Codex. Requires Bash and standard Unix utilities;
the Git setup also requires Git.

```bash
git clone https://github.com/tian-lt-personal/toolbox.git
cd toolbox
```

## Git aliases

```bash
bash git/install.sh
```

Adds common aliases (`st`, `co`, `br`, `ci`, `df`, `ds`, `unstage`, `last`,
and `lg`) to your global Git config. Existing aliases are preserved. See
[setup-git.sh](git/setup-git.sh) for their definitions.

## Codex instructions

```bash
bash codex/install.sh          # install
bash codex/install.sh refresh  # update after pulling changes
bash codex/install.sh uninstall # remove; cleanup is an alias
```

The installer preserves existing instructions and adds an index to the global
Codex instructions file under `~/.codex` (or `$CODEX_HOME`). It installs topic
files alongside it; Codex reads relevant topics as needed. Start a new session
to load changes. Remote environments need their own installation.

Edit [the index](codex/development-instructions.md) or [topic files](codex/topics/)
and refresh to apply changes. If a global `AGENTS.override.md` is added or
removed, refresh again. Run uninstall only when no other installer is running.
