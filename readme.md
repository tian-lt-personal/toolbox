# Toolbox

Shared tools for Git and Codex. Requires Bash and standard Unix utilities;
the Git setup also requires Git. Session learning during Codex refresh requires
Python 3.7 or later and the Codex CLI.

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

### Learning from sessions

Each `refresh` also collects learnings from completed local Codex turns and,
normally no more than once a week, proposes changes to the source instructions.
The command shows the diff and asks whether to apply it; in a non-interactive
shell the proposal remains pending until a later interactive refresh. Accepted changes
are installed by the same refresh and remain visible in the Git working tree.
The job runs when you refresh; it does not install a background scheduler.
If learning fails or its dependencies are missing, instruction refresh still
continues and reports a warning.

Learning state and configuration live in `$CODEX_HOME/toolbox-learning` (or
`~/.codex/toolbox-learning`). The first refresh creates `config.json`; edit it
to disable learning or restrict collection to particular directories:

```json
{
  "enabled": true,
  "include_roots": ["/path/to/allowed/projects"],
  "exclude_roots": ["/path/to/allowed/projects/private"],
  "max_turns_per_refresh": 12,
  "proposal_interval_days": 7
}
```

By default, an empty `include_roots` includes all local projects. Only local
persisted CLI, IDE, exec, and app-server sessions are considered; cloud-only
and ephemeral sessions are not available to this collector. The app-server
history API was tested with Codex CLI 0.179.0. The configured
Codex provider receives excerpts of selected user and assistant text again during
analysis. Long messages are truncated, so some context can be missed.
Common credential patterns are masked, but this is not complete redaction;
exclude sensitive projects. The private learning directory contains paraphrased
candidates, source references including project paths, and pending prompt
contents. It does not intentionally store raw session transcripts. Uninstall
preserves this directory. Changing the project filters also prevents previously
collected excluded evidence from being reused.
