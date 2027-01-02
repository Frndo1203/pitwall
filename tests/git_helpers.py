"""Commits on Acme's repository, as the Fixer's tools will make them."""

from pathlib import Path

from pitwall.git import git


def commit_all(repo: Path) -> str:
    """Commits everything in the folder, and returns the full hash."""
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Fixer", "-c", "user.email=fixer@acme.example", "commit", "--quiet", "-m", "Fix")
    return git(repo, "rev-parse", "HEAD").strip()
