"""The git hooks refuse a commit or a push that carries a secret.

Fake keys are created while the tests run, so no secret-shaped text is ever saved in the repo.
"""

import os
import secrets
import shutil
import string
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).parents[1]
SYSTEM_PATH = "/usr/bin:/bin"  # has git, never gitleaks


def letters(count: int) -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(count))


def fake_key(kind: str = "api03") -> str:
    return f"sk-ant-{kind}-" + letters(93) + "AA"


def fake_token() -> str:
    """A GitHub token. Only gitleaks looks for it, so it shows when gitleaks is blinded."""
    return "ghp_" + letters(36)


def git(cwd: Path, *args: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
    # Without the GIT_ variables, these tests also work when a git hook runs them.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    if path is not None:
        env["PATH"] = path
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, errors="replace")


def ok(cwd: Path, *args: str) -> str:
    result = git(cwd, *args)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throwaway clone with our hooks and one clean commit already pushed."""
    ok(tmp_path, "init", "--bare", "-b", "main", "remote.git")
    clone = tmp_path / "clone"
    ok(tmp_path, "init", "-b", "main", "clone")
    # The same copy that the README tells people to make.
    shutil.copytree(REPO / ".githooks", clone / ".git" / "hooks", dirs_exist_ok=True)
    ok(clone, "config", "user.name", "Test")
    ok(clone, "config", "user.email", "test@example.com")
    ok(clone, "remote", "add", "origin", "../remote.git")
    commit(clone, "README.md", "hello\n")
    ok(clone, "push", "-u", "origin", "main")
    return clone


def install_command() -> str:
    """The command that README.md tells people to run."""
    readme = (REPO / "README.md").read_text()
    [command] = [line for line in readme.splitlines() if line.startswith("git config ")]
    return command


def commit(repo: Path, name: str, text: str, *options: str) -> None:
    (repo / name).write_text(text)
    ok(repo, "add", "-A")
    ok(repo, "commit", "-m", f"change {name}", *options)


def test_commit_with_a_key_is_refused_and_the_key_is_not_printed(repo: Path) -> None:
    key = fake_key()
    before = ok(repo, "rev-parse", "HEAD")
    (repo / "settings.py").write_text(f'KEY = "{key}"\n')
    ok(repo, "add", "-A")

    result = git(repo, "commit", "-m", "add settings")

    assert result.returncode != 0
    assert "settings.py" in result.stdout + result.stderr
    assert key[:30] not in result.stdout + result.stderr
    assert ok(repo, "rev-parse", "HEAD") == before


def test_an_allow_comment_does_not_hide_a_key(repo: Path) -> None:
    (repo / "settings.py").write_text(f'TOKEN = "{fake_token()}"  # gitleaks:' + "allow\n")
    ok(repo, "add", "-A")
    assert git(repo, "commit", "-m", "add settings").returncode != 0


@pytest.mark.parametrize("kind", ["api03", "oat01", "abc", "aBc"])
def test_every_kind_of_anthropic_key_is_refused(repo: Path, kind: str) -> None:
    """Keys tied to a user have three letters and no number. gitleaks does not know them."""
    (repo / "settings.py").write_text(f'KEY = "{fake_key(kind)}"\n')
    ok(repo, "add", "-A")
    assert git(repo, "commit", "-m", "add settings").returncode != 0

    ok(repo, "commit", "-m", "add settings", "--no-verify")
    assert git(repo, "push").returncode != 0


# The usual gitleaks scan misses every one of these.
HIDDEN = {
    "followed by a comma": ("list.txt", "{key},x\n", "utf-8"),
    "escaped JSON": ("reply.json", '"{{\\"x-api-key\\":\\"{key}\\"}}"\n', "utf-8"),
    "file type gitleaks skips": ("drawing.svg", "{key}\n", "utf-8"),
    "UTF-16 file": ("notes.txt", "{key}\n", "utf-16"),
    "NUL byte": ("dump.bin", "\0{key}\n", "utf-8"),
    "token in a UTF-16 file": ("notes.txt", "{token}\n", "utf-16"),
    "token after a NUL byte": ("dump.bin", "\0{token}\n", "utf-8"),
}


@pytest.mark.parametrize("name, text, encoding", HIDDEN.values(), ids=HIDDEN.keys())
def test_a_hidden_key_is_refused(repo: Path, name: str, text: str, encoding: str) -> None:
    (repo / name).write_bytes(text.format(key=fake_key(), token=fake_token()).encode(encoding))
    ok(repo, "add", "-A")
    assert git(repo, "commit", "-m", "add file").returncode != 0

    ok(repo, "commit", "-m", "add file", "--no-verify")
    assert git(repo, "push").returncode != 0


CONFIGS = {
    "allows every path": "[extend]\nuseDefault = true\n[allowlist]\npaths = ['.*']\n",
    "allows every text": "[extend]\nuseDefault = true\n[allowlist]\nregexes = ['.*']\n",
    # Without `useDefault`, gitleaks has no rules at all. Easy to forget.
    "has no rules": "[allowlist]\npaths = ['docs/.*']\n",
}


@pytest.mark.parametrize("setup", ["color", "attributes", *CONFIGS])
def test_git_settings_do_not_blind_gitleaks(repo: Path, setup: str) -> None:
    if setup == "color":
        ok(repo, "config", "color.ui", "always")
    elif setup in CONFIGS:
        commit(repo, ".gitleaks.toml", CONFIGS[setup])
    else:
        commit(repo, ".gitattributes", "*.py -diff\n")
    (repo / "settings.py").write_text(f'TOKEN = "{fake_token()}"\n')
    ok(repo, "add", "-A")
    assert git(repo, "commit", "-m", "add settings").returncode != 0

    ok(repo, "commit", "-m", "add settings", "--no-verify")
    assert git(repo, "push").returncode != 0


def test_push_to_another_address_checks_what_the_first_one_has(repo: Path, tmp_path: Path) -> None:
    commit(repo, "settings.py", f'KEY = "{fake_key()}"\n', "--no-verify")
    ok(repo, "push", "--no-verify")
    ok(tmp_path, "init", "--bare", "-b", "main", "public.git")
    ok(repo, "remote", "set-url", "origin", "../public.git")

    assert git(repo, "push", "origin", "main").returncode != 0


@pytest.mark.parametrize("place", ["branch", "worktree"])
def test_hooks_run_on_an_old_branch_without_their_folder(tmp_path: Path, place: str) -> None:
    ok(tmp_path, "init", "--bare", "-b", "main", "remote.git")
    ok(tmp_path, "init", "-b", "old", "clone")
    clone = tmp_path / "clone"
    ok(clone, "config", "user.name", "Test")
    ok(clone, "config", "user.email", "test@example.com")
    ok(clone, "remote", "add", "origin", "../remote.git")
    commit(clone, "README.md", "hello\n")
    ok(clone, "switch", "-c", "main")
    shutil.copytree(REPO / ".githooks", clone / ".githooks")
    ok(clone, "add", "-A")
    ok(clone, "commit", "-m", "add hooks")
    subprocess.run(install_command(), shell=True, cwd=clone, check=True)
    if place == "branch":
        ok(clone, "switch", "old")
        old = clone
    else:
        old = tmp_path / "old"
        ok(clone, "worktree", "add", str(old), "old")
    assert not (old / ".githooks").exists()

    (old / "settings.py").write_text(f'KEY = "{fake_key()}"\n')
    ok(old, "add", "-A")
    assert git(old, "commit", "-m", "add settings").returncode != 0

    ok(old, "commit", "-m", "add settings", "--no-verify")
    assert git(old, "push", "origin", "old").returncode != 0


def test_push_refuses_a_commit_hidden_by_git_replace(repo: Path) -> None:
    commit(repo, "settings.py", f'KEY = "{fake_key()}"\n', "--no-verify")
    commit(repo, "settings.py", "KEY = None\n")
    ok(repo, "replace", "--graft", "HEAD", "HEAD~2")
    assert git(repo, "push").returncode != 0


def test_push_refuses_a_token_in_the_first_commit(repo: Path) -> None:
    ok(repo, "config", "log.showRoot", "false")
    ok(repo, "switch", "--orphan", "fresh")
    commit(repo, "settings.py", f'TOKEN = "{fake_token()}"\n', "--no-verify")
    refused = git(repo, "push", "origin", "fresh")
    assert refused.returncode != 0
    assert "settings.py" in refused.stdout + refused.stderr


@pytest.mark.parametrize("tool", ["grep", "tr", "cut"])
def test_push_is_refused_when_a_tool_breaks(repo: Path, tmp_path: Path, tool: str) -> None:
    commit(repo, "clean.txt", "clean\n")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / tool).write_text("#!/bin/sh\nexit 2\n")
    (tmp_path / "bin" / tool).chmod(0o755)
    assert git(repo, "push", path=f"{tmp_path / 'bin'}:{os.environ['PATH']}").returncode != 0


def test_ci_scans_every_branch(repo: Path) -> None:
    workflow = yaml.safe_load((REPO / ".github/workflows/gitleaks.yml").read_text())
    steps = workflow["jobs"]["gitleaks"]["steps"]
    assert steps[0]["with"]["fetch-depth"] == 0
    shutil.copytree(REPO / ".githooks", repo / ".githooks")

    def scan() -> int:
        return subprocess.run(["bash", "-ec", steps[-1]["run"]], cwd=repo, capture_output=True).returncode

    assert scan() == 0
    ok(repo, "switch", "-c", "side")
    (repo / "settings.py").write_text(f'KEY = "{fake_key()}"\n')
    ok(repo, "add", "settings.py")
    ok(repo, "commit", "-m", "add settings", "--no-verify")
    ok(repo, "switch", "main")
    assert scan() != 0


def test_push_refuses_a_token_in_a_tag_message(repo: Path) -> None:
    ok(repo, "tag", "-a", "v1", "-m", f"token {fake_token()}")
    assert git(repo, "push", "origin", "v1").returncode != 0


def test_push_refuses_a_key_that_a_later_commit_removed(repo: Path) -> None:
    commit(repo, "settings.py", f'KEY = "{fake_key()}"\n', "--no-verify")
    commit(repo, "settings.py", "KEY = None\n")
    pushed = ok(repo, "rev-parse", "origin/main")

    assert git(repo, "push").returncode != 0
    assert ok(repo, "ls-remote", "origin", "refs/heads/main").split()[0] == pushed


def test_push_refuses_a_key_typed_while_merging(repo: Path) -> None:
    ok(repo, "switch", "-c", "side")
    commit(repo, "side.txt", "side\n")
    ok(repo, "switch", "main")
    commit(repo, "main.txt", "main\n")
    ok(repo, "merge", "--no-commit", "--no-ff", "side")
    commit(repo, "settings.py", f'TOKEN = "{fake_token()}"\n', "--no-verify")

    refused = git(repo, "push")
    assert refused.returncode != 0
    assert "settings.py" in refused.stdout + refused.stderr


@pytest.mark.parametrize("order", [("a-dirty", "b-clean"), ("b-clean", "a-dirty")])
def test_push_checks_every_ref_it_sends(repo: Path, order: tuple[str, str]) -> None:
    ok(repo, "switch", "-c", "a-dirty")
    commit(repo, "settings.py", f'KEY = "{fake_key()}"\n', "--no-verify")
    ok(repo, "switch", "-c", "b-clean", "main")
    commit(repo, "clean.txt", "clean\n")

    assert git(repo, "push", "origin", *order).returncode != 0


def test_clean_commit_push_and_branch_deletion_pass(repo: Path) -> None:
    ok(repo, "switch", "-c", "clean")
    commit(repo, "clean.txt", "clean\n")
    ok(repo, "push", "origin", "clean")
    ok(repo, "push", "origin", "--delete", "clean")


def test_commit_and_push_are_refused_without_gitleaks(repo: Path) -> None:
    (repo / "clean.txt").write_text("clean\n")
    ok(repo, "add", "-A")
    refused = git(repo, "commit", "-m", "clean", path=SYSTEM_PATH)
    assert refused.returncode != 0
    assert "gitleaks" in refused.stderr

    ok(repo, "commit", "-m", "clean")
    refused = git(repo, "push", path=SYSTEM_PATH)
    assert refused.returncode != 0
    assert "gitleaks" in refused.stderr


def test_another_gitleaks_version_is_refused(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    other = tmp_path / "bin" / "gitleaks"
    other.write_text("#!/bin/sh\necho 0.0.1\n")
    other.chmod(0o755)
    (repo / "clean.txt").write_text("clean\n")
    ok(repo, "add", "-A")

    refused = git(repo, "commit", "-m", "clean", path=f"{other.parent}:{SYSTEM_PATH}")

    assert refused.returncode != 0
    assert "0.0.1" in refused.stderr


def test_push_is_refused_when_the_history_cannot_be_read(repo: Path) -> None:
    commit(repo, "clean.txt", "clean\n")
    blob = ok(repo, "rev-parse", "HEAD~1:README.md")
    commit(repo, "README.md", "changed\n")
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    assert git(repo, "push").returncode != 0


@pytest.mark.parametrize(
    "name",
    [".env", ".env.local", "egress.key", "ca.pem", "secrets/a.txt", "secrets.yaml", "key.conf"],
)
def test_secret_files_are_ignored(name: str) -> None:
    assert git(REPO, "check-ignore", "-q", "--no-index", name).returncode == 0


@pytest.mark.parametrize("name", [".env.example", "secrets.example.yaml", "docker/squid/squid.conf"])
def test_templates_are_not_ignored(name: str) -> None:
    assert git(REPO, "check-ignore", "-q", "--no-index", name).returncode == 1
