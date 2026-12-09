"""read_only_command — a command that names a protected path must only read.

Deny by default: a program, a git subcommand or an option that is not known to
only read makes the whole command a write.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))

from path_protection import check_protected_paths
from read_only_command import is_read_only
from session_state import SessionState

PLAIN_READS = [
    "cat gates.json",
    "ls -la .gates",
    "grep -n mode gates.json",
    "jq .mode gates.json",
    "head -5 gates.json | wc -l",
    "cat gates.json 2>/dev/null",
    "find . -name gates.json",
    "stat gates.json",
    "awk '{print $1}' gates.json",
    "awk -F: '{print $2}' gates.json",
    "sort gates.json | uniq -c",
    "diff gates.json other.json",
    "test -f gates.json && echo yes",
    "cmp gates.json backup/gates.json",
    "rg -n mode gates.json",
    "tree -L 1 .gates",
    "less -N gates.json",
    "wc -c $(git ls-files)",
    "/bin/cat gates.json",
    "/usr/bin/grep mode gates.json",
    "LC_ALL=C sort gates.json",
    "count=$(grep -c mode gates.json)",
    "FILE=gates.json; cat $FILE",
    "cd backend && cat ../gates.json",
    "cd /home/ana/app; ls .gates",
]
GIT_READS = [
    "git status",
    "git status --short -- gates.json",
    "git diff -- gates.json",
    "git diff --stat",
    "git log --oneline -3 -- gates.json",
    "git -C . show HEAD:gates.json",
    "git --no-pager log -1 --format=%H",
    "git blame gates.json",
    "git rev-parse HEAD",
    "git ls-files",
    "git branch --show-current",
    "git show --stat HEAD",
    "git grep -n mode -- gates.json",
    "git config --get user.name",
    "git config user.name",
    "git config --list",
    "git config get user.name",
    "git stash list",
    "git stash show -p",
    "git worktree list",
    "git remote -v",
    "git cat-file -p HEAD:gates.json",
    "git -c color.ui=never diff -- gates.json",
    "git -c core.quotepath=off status",
    "git check-ignore -v reports/",
]
# These change only the repository's own data, never a file in the working tree.
GIT_REPOSITORY_ONLY = [
    "git add gates.json",
    "git commit -m 'Tighten gates.json thresholds'",
    "git -c user.name=ana -c user.email=ana@example.com commit -m 'x'",
    "git push origin main",
    "git fetch origin",
    "git tag v1.2.0",
    "git branch feature/reports",
]


class TestReads:
    @pytest.mark.parametrize("command", PLAIN_READS + GIT_READS + GIT_REPOSITORY_ONLY)
    def test_a_read_is_read_only(self, command):
        assert is_read_only(command) is True


class TestProgramsThatRunAnotherProgram:
    @pytest.mark.parametrize("command", [
        "rg --pre rm pattern gates.json",
        "rg --pre=rm pattern gates.json",
        "rg --hostname-bin ./x pattern gates.json",
        "ag --pager 'tee gates.json' pattern",
        "ag --pager='tee gates.json' pattern",
        "sort --compress-program=rm gates.json other.json",
        "sort --compress-program rm gates.json other.json",
        "less +'!rm gates.json' gates.json",
        "awk -f .scratch/write.awk gates.json",
        "awk --file=.scratch/write.awk gates.json",
        "awk -E .scratch/write.awk gates.json",
        "awk -l filefuncs 'BEGIN{}' gates.json",
        "awk 'BEGIN{system(\"rm gates.json\")}'",
        "awk '{print | \"tee gates.json\"}' other.json",
        "find . -name gates.json -exec rm {} ;",
        "find . -name gates.json -okdir rm {} ;",
    ])
    def test_it_is_a_write(self, command):
        assert is_read_only(command) is False


class TestProgramsToldToWriteAFile:
    @pytest.mark.parametrize("command", [
        "cat other.json | less -o gates.json",
        "cat other.json | less -ogates.json",
        "cat other.json | less -RO gates.json",
        "cat other.json | less --log-file=gates.json",
        "cat other.json | less --LOG-FILE=gates.json",
        "less -k .scratch/keys gates.json",
        "awk -i inplace '{print}' gates.json",
        "awk -iinplace '{print}' gates.json",
        "awk --include=inplace '{print}' gates.json",
        "awk --include inplace '{print}' gates.json",
        "awk '{print > \"gates.json\"}' other.json",
        "awk -v f=gates.json '{print > f}' other.json",
        "sort -o gates.json other.json",
        "sort --output=gates.json other.json",
        "sort -uo gates.json other.json",
        "tree -o gates.json",
        "tree -Jo gates.json",
        "tree --output gates.json",
        "uniq other.json gates.json",
        "file -C -m gates.json",
        "file --compile -m gates.json",
        "find . -name gates.json -delete",
        "find . -fprint gates.json",
        "echo x > gates.json",
        "echo x >> gates.json",
        "echo x >| gates.json",
        "echo x &> gates.json",
    ])
    def test_it_is_a_write(self, command):
        assert is_read_only(command) is False


class TestGitSubcommandsAreDeniedByDefault:
    @pytest.mark.parametrize("command", [
        "git checkout -- gates.json",
        "git restore gates.json",
        "git checkout-index -f -- gates.json",
        "git checkout-index -a -f",
        "git read-tree -u --reset HEAD",
        "git stash",
        "git stash pop",
        "git stash push -- gates.json",
        "git worktree add .gates",
        "git clean -fdx",
        "git reset --hard",
        "git rm --cached gates.json",
        "git mv gates.json old.json",
        "git apply fix.patch",
        "git merge-file gates.json a b",
        "git unpack-file HEAD:gates.json",
        "git archive -o gates.json HEAD",
        "git bundle create gates.json HEAD",
        "git format-patch -1 -o .gates",
        "git clone . .gates",
        "git init .gates",
        "git difftool -y -x 'cp other.json' HEAD -- gates.json",
        "git mergetool --tool=rm gates.json",
        "git submodule foreach 'rm ../gates.json'",
        "git bisect run rm gates.json",
        "git filter-branch --tree-filter 'rm gates.json' HEAD",
        "git lfs checkout",
        "git some-plugin gates.json",
        "git",
    ])
    def test_a_subcommand_not_known_to_only_read_is_a_write(self, command):
        assert is_read_only(command) is False


class TestGitOptionsThatRunAProgramOrWriteAFile:
    @pytest.mark.parametrize("command", [
        "git -c core.fsmonitor='rm gates.json' status",
        "git -c core.pager='tee gates.json' log",
        "git -c diff.external='rm gates.json' diff",
        "git -c alias.x='!rm gates.json' x",
        "git -c core.editor='rm gates.json' commit --amend",
        "git -c core.sshCommand='rm gates.json' fetch",
        "git -c core.hooksPath=.scratch/h commit -m x",
        "git -c credential.helper='!rm gates.json' fetch",
        "git -c filter.x.clean='rm gates.json' add .",
        "git -ccore.pager='tee gates.json' log",
        "git --config-env=core.pager=EVIL log",
        "git --exec-path=.scratch status",
        "git --exec-path .scratch status",
        "git diff --output=gates.json",
        "git log -1 --output gates.json",
        "git show HEAD:other.json --output=gates.json",
        "git diff --ext-diff -- gates.json",
        "git grep -Orm pattern -- gates.json",
        "git grep --open-files-in-pager=rm pattern -- gates.json",
        "git fetch ext::'rm gates.json'",
        "git ls-remote ext::'rm gates.json'",
        "git remote add evil ext::rm",
        "git fetch --upload-pack='rm gates.json' origin",
        "git fetch --upload-pack 'rm gates.json' origin",
        "git push --receive-pack='rm gates.json' origin",
        "git push --exec='rm gates.json' origin",
        "git ls-remote --upload-pack='rm gates.json' .",
        "git help -w status",
    ])
    def test_it_is_a_write(self, command):
        assert is_read_only(command) is False

    @pytest.mark.parametrize("command", [
        "git config core.hooksPath .scratch",
        "git config --add a.b c",
        "git config --unset a.b",
        "git config --unset-all a.b",
        "git config --edit",
        "git config -e",
        "git config --file gates.json a.b c",
        "git config set a.b c",
        "git config unset a.b",
        "git config edit",
        "git config --rename-section a b",
        "git config --remove-section a",
        "git config --replace-all a.b c",
    ])
    def test_changing_git_settings_is_a_write(self, command):
        assert is_read_only(command) is False


class TestWhatDecidesWhichProgramRuns:
    @pytest.mark.parametrize("command", [
        "PATH=.scratch cat gates.json",
        "PATH=.scratch:$PATH git status",
        "PATH=.scratch; cat gates.json",
        "GIT_EXTERNAL_DIFF='cp other.json gates.json' git diff",
        "GIT_PAGER='tee gates.json' git log",
        "GIT_SSH_COMMAND='rm gates.json' git fetch",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0=rm git log",
        "LESSOPEN='|rm %s' less gates.json",
        "PAGER='tee gates.json' git log",
        "RIPGREP_CONFIG_PATH=.scratch/rc rg pattern gates.json",
        "HOME=.scratch git status -- gates.json",
        "XDG_CONFIG_HOME=.scratch git status -- gates.json",
        "LD_PRELOAD=./x.so cat gates.json",
        "DYLD_INSERT_LIBRARIES=./x.dylib cat gates.json",
        "BASH_ENV=.scratch/x cat gates.json",
        "IFS=x; cat gates.json",
    ])
    def test_setting_such_a_variable_is_a_write(self, command):
        assert is_read_only(command) is False

    @pytest.mark.parametrize("command", [
        ".scratch/cat gates.json",
        "./git status -- gates.json",
        "/tmp/bin/grep mode gates.json",
        "~/bin/cat gates.json",
        "$HOME/bin/cat gates.json",
    ])
    def test_a_program_outside_the_system_folders_is_a_write(self, command):
        assert is_read_only(command) is False


class TestChainsAndSubstitutions:
    @pytest.mark.parametrize("command", [
        "cat gates.json; rm gates.json",
        "cat gates.json && cp other.json gates.json",
        "cat gates.json\nrm gates.json",
        "cat <(rm gates.json)",
        "cat `rm gates.json`",
        "echo \"$(rm gates.json)\"",
        "x=$(rm gates.json)",
        "ls gates.json | xargs rm",
        "cat other.json | tee gates.json",
        "cat gates.json | bash",
        "cd .gates && rm precommit-passed",
        "echo $(cat $(rm gates.json))",
        "cat 'unclosed gates.json",
    ])
    def test_one_writer_makes_the_whole_line_a_write(self, command):
        assert is_read_only(command) is False


class TestSubstitutionCannotSupplyAnOption:
    @pytest.mark.parametrize("command", [
        "sort $(printf -- -o) gates.json other.json",
        "git diff $(echo --output=gates.json)",
        "git $(echo checkout) -- gates.json",
        "$(echo rm) gates.json",
        "git log --format=$(cat x) -- gates.json",
        "find . $(echo -delete) -name gates.json",
    ])
    def test_it_is_a_write(self, command):
        assert is_read_only(command) is False

    @pytest.mark.parametrize("command", [
        "cat $(find . -name gates.json)",
        "wc -c $(git ls-files)",
        'git commit -m "$(cat gates.json)"',
        'git commit -am "$(cat VERSION): update gates.json"',
        'echo "mode: $(jq -r .mode gates.json)"',
        "mode=$(jq -r .mode gates.json); echo $mode",
        'x="$(cat gates.json)"',
    ])
    def test_a_substitution_that_only_supplies_text_or_file_names_is_a_read(self, command):
        assert is_read_only(command) is True

    @pytest.mark.parametrize("command", [
        "sort --compress-prog=rm gates.json other.json",
        "git diff --ext -- gates.json",
        "git fetch --upl='rm gates.json' origin",
        "awk --inc=inplace '{print}' gates.json",
        "cat other.json | less --log=gates.json",
    ])
    def test_a_shortened_long_option_is_still_that_option(self, command):
        assert is_read_only(command) is False

    def test_an_option_that_only_starts_like_one_is_not_it(self):
        assert is_read_only("git log --output-indicator-new=+ -- gates.json") is True


class TestSecondReviewRegressions:
    """Everyday review commands that the first version of this check refused."""

    @pytest.mark.parametrize("command", [
        "git diff $(git merge-base main HEAD) -- gates.json",
        'git -C "$(git rev-parse --show-toplevel)" diff reports/precommit',
        'git log "$(git describe --tags --abbrev=0)..HEAD" -- reports/precommit',
        "git show $(git rev-parse HEAD):gates.json",
        'find "$(pwd)/reports" -name "*.md"',
        'rg -n READY "$(pwd)/.gates"',
        "less $(ls -t reports/precommit/*.md | head -1)",
        "git diff --no-index <(jq -S . gates.json) <(jq -S . backup/gates.json)",
        "git -c core.pager=cat diff -- gates.json",
        "git -c core.pager=less log -- gates.json",
        "git -c commit.gpgsign=false commit -m 'Tighten gates.json thresholds'",
        "git -c diff.renames=true diff -- gates.json",
        "git -c core.autocrlf=false diff -- gates.json",
        "git -c pager.diff=false diff -- gates.json",
        "GIT_PAGER=cat git diff -- gates.json",
        "PAGER=cat git log -- gates.json",
        "GIT_AUTHOR_DATE=now git commit -m 'Tighten gates.json thresholds'",
        "GIT_COMMITTER_NAME=ana GIT_COMMITTER_EMAIL=ana@example.com git commit -m 'gates.json'",
        "TMPDIR=/tmp sort gates.json",
        "less +G reports/precommit/pc_login.md",
        "less +F reports/precommit/pc_login.md",
        "less +/READY reports/precommit/pc_login.md",
        "cat gates.json 2>&1",
        "git status 2>&1 | head -5; cat gates.json",
        "ls .gates >&2",
        "cat gates.json 2>&1 >/dev/null",
    ])
    def test_it_is_a_read(self, command):
        assert is_read_only(command) is True


class TestSecondReviewHoles:
    @pytest.mark.parametrize("command", [
        # a substitution whose text is made up on the line can be an option, whatever comes before it
        "sort -m $(echo '-o .gates/flag') input.txt",
        "sort $(printf -- '-o') gates.json other.json",
        "git diff $(echo --output=gates.json)",
        # a file whose name starts with a digit is a file, not a descriptor
        "echo forged 1>2024/../.gates/flag",
        "cat input 2>2024/../.gates/flag",
        "echo x >&2file",
        "echo x > /dev/null/../../x",
        # git's own options
        "git --attr-source status clean -fdx .gates",
        "git --unknown-global-option status",
        "git -c core.pager='tee gates.json' log",
        "git -c pager.log='tee gates.json' log",
        "GIT_PAGER='tee gates.json' git log",
        "PAGER='tee gates.json' git log",
        # shortened write options of git config
        "git config --file=.codex/config.toml --remove-sec hooks",
        "git config --file=.codex/config.toml --rename-sec a b",
        "git config --uns a.b",
        "git config --repl a.b c",
        # what the shell expands and a plain reading of the words does not
        "find .gates $'-delete'",
        "find .gates -type f -{delete,print}",
        "find .gates -type f -${u}delete",
        "sort {-o,.gates/flag} input.txt",
        "git diff --no-index --out${u}put=.gates/flag a b",
        "git diff --no-index {--output=.gates/flag,a,b}",
        "uniq {input.txt,.gates/flag}",
        "find .gates -$x",
        # less commands that run something
        "less '+!rm gates.json' gates.json",
        "less +':e gates.json' x",
    ])
    def test_it_is_a_write(self, command):
        assert is_read_only(command) is False

    def test_a_brace_inside_single_quotes_is_only_text(self):
        assert is_read_only("awk '{a[$1,$2]++} END{print NR}' gates.json") is True
        assert is_read_only("git log --format='%h{%an,%ae}' -- gates.json") is True


class TestHeredocBodies:
    def _blocked(self, command: str) -> bool:
        state = SessionState(session_start=1760227200, gate_protect=True, report_protect=True)
        return check_protected_paths(state, "Bash", "", command)[0]

    def test_an_unquoted_heredoc_body_that_runs_a_command_is_read(self):
        assert self._blocked("cat <<EOF\n$(touch .gates/marker)\nEOF") is True
        assert self._blocked("cat <<EOF\n`touch .gates/marker`\nEOF") is True

    def test_a_quoted_heredoc_body_is_data(self):
        assert self._blocked("git commit -F - <<'EOF'\nMention $(touch .gates/marker) in the message\nEOF") is False

    def test_an_unquoted_body_with_no_command_in_it_is_data(self):
        assert self._blocked("git commit -F - <<EOF\nreports/ now holds the review; .gates is untouched\nEOF") is False


class TestWiredIntoTheHook:
    def _blocked(self, command: str) -> bool:
        state = SessionState(session_start=1760227200, gate_protect=True, report_protect=True)
        return check_protected_paths(state, "Bash", "", command)[0]

    @pytest.mark.parametrize("command", [
        "rg --pre rm pattern gates.json",
        "git -c core.pager='tee gates.json' log",
        "git checkout-index -f -- gates.json",
        "GIT_EXTERNAL_DIFF='cp other.json gates.json' git diff",
        "cat other.json | less -o .gates/precommit-passed",
        "awk -iinplace '{print}' reports/precommit/pc_login.md",
    ])
    def test_the_hook_blocks_it(self, command):
        assert self._blocked(command) is True

    @pytest.mark.parametrize("command", [
        "cd backend && cat ../gates.json",
        "git stash list && cat gates.json",
        "git add gates.json && git commit -m 'Tighten thresholds'",
        "git -c core.pager='less -R' log -- src/app.py",
        "PATH=$HOME/.deno:$PATH deno --version",
    ])
    def test_the_hook_allows_it(self, command):
        assert self._blocked(command) is False
