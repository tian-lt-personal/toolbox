# Toolbox

Small tools to share across machines.

## Git aliases

Requires Bash and Git. Clone this repository and run the installer:

```bash
git clone https://github.com/tian-lt-personal/toolbox.git
cd toolbox
bash git/install.sh
```

The installer adds aliases to your global Git configuration (usually
`~/.gitconfig`). Existing global aliases with the same names are kept, so it is
safe to run the installer again. Repository-specific aliases can still override
the global ones. To change or remove an alias, use `git config --global`, for
example `git config --global --unset alias.st`.

| Alias | Command | Use |
| --- | --- | --- |
| `git st` | `git status` | Show working tree status |
| `git co` | `git checkout` | Switch branches or restore files |
| `git br` | `git branch` | List or manage branches |
| `git ci` | `git commit` | Create a commit |
| `git df` | `git diff` | Show unstaged changes |
| `git ds` | `git diff --staged` | Show staged changes |
| `git unstage <path>` | `git reset HEAD -- <path>` | Unstage a path |
| `git last` | `git log -1 HEAD` | Show the latest commit |
| `git lg` | `git log --graph --oneline --decorate --all` | Show branch history |

The installer can be run from any working directory. You can also run
`bash git/setup-git.sh` directly from the repository root.
