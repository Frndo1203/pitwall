import pytest

from pitwall.thread import BrokenThread, Thread
from pitwall.turns import InvalidTurn
from thread_helpers import msg


@pytest.fixture
def path(tmp_path):
    return tmp_path / "threads" / "7f3a.jsonl"


@pytest.fixture
def thread(path):
    thread = Thread.create(path)
    thread.post(msg("opened"))
    thread.post(msg("diagnosis"))
    return thread


def test_posting_numbers_and_dates_the_message(thread):
    posted = thread.post(msg("objection", about="msg-2"))
    assert posted.id == "msg-3"
    assert posted.at.tzinfo is not None
    assert thread.messages[-1] == posted


def test_reopening_gives_the_same_state(thread, path):
    reopened = Thread.open(path)
    assert reopened.messages == thread.messages
    assert reopened.state == thread.state
    reopened.post(msg("no_objection", about="msg-2"))
    assert Thread.open(path).state.turn.owner == "fixer"


def test_refused_message_is_not_written(thread, path):
    before = path.read_bytes()
    with pytest.raises(InvalidTurn):
        thread.post(msg("patch"))
    assert path.read_bytes() == before
    assert len(thread.messages) == 2


def test_existing_thread_is_not_overwritten(thread, path):
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        Thread.create(path)
    assert path.read_bytes() == before


def test_broken_line_is_reported(thread, path):
    path.write_bytes(path.read_bytes()[:-30])
    with pytest.raises(BrokenThread, match="line 2"):
        Thread.open(path)


def test_lost_line_end_is_reported(thread, path):
    # The JSON is whole, but the next message would be glued to it.
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(BrokenThread, match="line 2"):
        Thread.open(path)


def test_missing_line_is_reported(thread, path):
    thread.post(msg("objection", about="msg-2"))
    lines = path.read_text().splitlines(keepends=True)
    path.write_text(lines[0] + lines[2])
    with pytest.raises(BrokenThread, match="line 2"):
        Thread.open(path)


def test_line_that_breaks_the_turn_rules_is_reported(thread, path):
    lines = path.read_text().splitlines(keepends=True)
    path.write_text(lines[0] + lines[1].replace("investigator", "reviewer"))
    with pytest.raises(BrokenThread, match="line 2"):
        Thread.open(path)


def test_gap_in_the_numbering_is_reported(thread, path):
    path.write_text(path.read_text().replace('"msg-2"', '"msg-3"'))
    with pytest.raises(BrokenThread, match="line 2: expected msg-2"):
        Thread.open(path)


def test_file_that_is_not_text_is_reported(thread, path):
    path.write_bytes(path.read_bytes() + b"\xff\xfe\n")
    with pytest.raises(BrokenThread, match="line 3"):
        Thread.open(path)


def test_failed_write_leaves_the_thread_as_it_was(thread, path, monkeypatch):
    before = path.read_bytes()
    real_open = type(path).open

    def full_disk(self, *args, **kwargs):
        file = real_open(self, *args, **kwargs)

        class Full:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                file.close()

            def __getattr__(self, name):
                return getattr(file, name)

            def write(self, data):
                return file.write(data[:40])

        return Full()

    with monkeypatch.context() as patch:
        patch.setattr(type(path), "open", full_disk)
        with pytest.raises(OSError):
            thread.post(msg("no_objection", about="msg-2"))
    assert path.read_bytes() == before
    thread.post(msg("no_objection", about="msg-2"))
    assert Thread.open(path).state == thread.state


def test_post_is_refused_when_someone_else_wrote_to_the_file(thread, path):
    Thread.open(path).post(msg("no_objection", about="msg-2"))
    before = path.read_bytes()
    with pytest.raises(BrokenThread, match="changed"):
        thread.post(msg("objection", about="msg-2"))
    assert path.read_bytes() == before
