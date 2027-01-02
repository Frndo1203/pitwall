"""Read-only access to the frozen evidence of one incident. Nothing outside the bundle can be read."""

from pathlib import Path


MAX_CHARS = 20_000  # per read, because one line can be as long as the file


class OutsideBundle(ValueError):
    """The path leads out of the bundle."""


class Evidence:
    def __init__(self, bundle_dir: Path) -> None:
        self._root = bundle_dir.resolve(strict=True)

    def list_files(self) -> list[str]:
        found = (path for path in self._root.rglob("*") if path.is_file() and not path.is_symlink())
        return sorted(path.relative_to(self._root).as_posix() for path in found)

    def read(self, file: str, offset: int = 0, limit: int = 200) -> str:
        """`limit` lines of a file, after skipping `offset` lines. Says so when it has to cut them."""
        if offset < 0 or limit < 1:
            raise ValueError("offset must be 0 or more, and limit 1 or more")
        text = "\n".join(self._text(file).split("\n")[offset : offset + limit])
        if len(text) > MAX_CHARS:
            return f"{text[:MAX_CHARS]}\n[cut here: {len(text) - MAX_CHARS} more characters]"
        return text

    def lines(self, file: str) -> list[str]:
        return self._text(file).split("\n")

    def contains(self, file: str, quote: str) -> bool:
        """True if the file has this exact text. An empty quote proves nothing."""
        return bool(quote.strip()) and quote in self._text(file)

    def _text(self, file: str) -> str:
        path = (self._root / file).resolve()  # follows symlinks and `..` before the check
        if not path.is_relative_to(self._root):
            raise OutsideBundle(f"`{file}` is outside the bundle")
        if not path.is_file():  # the system's own error would show where the bundle is on the computer
            raise FileNotFoundError(f"`{file}` is not a file of the bundle")
        return path.read_text(encoding="utf-8", errors="replace")
