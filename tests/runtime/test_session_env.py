"""Tests for brain.runtime.session_env — LocalSessionEnv + InMemorySessionEnv."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.runtime.session_env import (
    EnvStat,
    InMemorySessionEnv,
    LocalSessionEnv,
    SessionEnv,
    SessionEnvExecNotSupported,
    SessionEnvPathError,
    make_in_memory_env,
    make_local_env,
)

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# Path normalisation rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env_factory",
    [
        lambda tmp: LocalSessionEnv(tmp),
        lambda _tmp: InMemorySessionEnv(),
    ],
)
def test_rejects_absolute_paths(tmp_path: Path, env_factory) -> None:
    env = env_factory(tmp_path)
    with pytest.raises(SessionEnvPathError):
        env.read_file("/etc/passwd")


@pytest.mark.parametrize(
    "env_factory",
    [
        lambda tmp: LocalSessionEnv(tmp),
        lambda _tmp: InMemorySessionEnv(),
    ],
)
def test_rejects_dotdot_paths(tmp_path: Path, env_factory) -> None:
    env = env_factory(tmp_path)
    with pytest.raises(SessionEnvPathError):
        env.read_file("../escape.txt")


# ---------------------------------------------------------------------------
# LocalSessionEnv
# ---------------------------------------------------------------------------


def test_local_write_and_read_roundtrip(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    env.write_file("hello.txt", "world")
    assert env.read_file("hello.txt") == "world"
    info = env.stat("hello.txt")
    assert info == EnvStat(is_file=True, is_dir=False, size=5)


def test_local_write_creates_parent_dirs(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    env.write_file("a/b/c/note.md", "deep")
    assert (tmp_path / "a" / "b" / "c" / "note.md").read_text() == "deep"


def test_local_listdir_sorted(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    env.write_file("z.txt", "1")
    env.write_file("a.txt", "2")
    env.write_file("m.txt", "3")
    assert env.listdir() == ["a.txt", "m.txt", "z.txt"]


def test_local_stat_missing_returns_none(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    assert env.stat("missing.txt") is None


def test_local_mkdir_idempotent(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    env.mkdir("docs")
    env.mkdir("docs")  # no error
    assert env.stat("docs") is not None


def test_local_rm_file(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    env.write_file("delete-me.txt", "x")
    env.rm("delete-me.txt")
    assert env.stat("delete-me.txt") is None


def test_local_rm_directory_requires_recursive(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    env.write_file("dir/inside.txt", "x")
    with pytest.raises(SessionEnvPathError):
        env.rm("dir")
    env.rm("dir", recursive=True)
    assert env.stat("dir") is None


def test_local_rm_refuses_root(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    with pytest.raises(SessionEnvPathError):
        env.rm("", recursive=True)


def test_local_scope_returns_isolated_child(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    child = env.scope("nested/area")
    child.write_file("note.txt", "scoped")
    assert (tmp_path / "nested" / "area" / "note.txt").read_text() == "scoped"
    # Child env can't escape to parent.
    with pytest.raises(SessionEnvPathError):
        child.read_file("../../leaked.txt")


def test_local_exec_returns_stdout(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    result = env.exec(["python", "-c", "print('hi')"])
    assert result.returncode == 0
    assert "hi" in result.stdout
    assert result.timed_out is False


def test_local_exec_timeout(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    result = env.exec(["python", "-c", "import time; time.sleep(5)"], timeout_s=0.2)
    assert result.timed_out is True
    assert result.returncode == -1


def test_local_exec_empty_argv_raises(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    with pytest.raises(ValueError):
        env.exec([])


def test_local_create_root_false_requires_existing(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    with pytest.raises(SessionEnvPathError):
        LocalSessionEnv(missing, create_root=False)


def test_local_satisfies_protocol(tmp_path: Path) -> None:
    env = LocalSessionEnv(tmp_path)
    assert isinstance(env, SessionEnv)


# ---------------------------------------------------------------------------
# InMemorySessionEnv
# ---------------------------------------------------------------------------


def test_inmem_write_and_read() -> None:
    env = InMemorySessionEnv()
    env.write_file("a/b/c.txt", "memory")
    assert env.read_file("a/b/c.txt") == "memory"
    info = env.stat("a/b/c.txt")
    assert info is not None and info.is_file and info.size == 6


def test_inmem_listdir_after_writes() -> None:
    env = InMemorySessionEnv()
    env.write_file("docs/one.md", "1")
    env.write_file("docs/two.md", "2")
    assert env.listdir("docs") == ["one.md", "two.md"]


def test_inmem_stat_missing_returns_none() -> None:
    env = InMemorySessionEnv()
    assert env.stat("nope.txt") is None


def test_inmem_mkdir_then_listdir() -> None:
    env = InMemorySessionEnv()
    env.mkdir("plans")
    assert env.listdir("plans") == []


def test_inmem_rm_directory_requires_recursive() -> None:
    env = InMemorySessionEnv()
    env.write_file("dir/inside.txt", "x")
    with pytest.raises(SessionEnvPathError):
        env.rm("dir")
    env.rm("dir", recursive=True)
    assert env.stat("dir") is None


def test_inmem_rm_root_rejected() -> None:
    env = InMemorySessionEnv()
    with pytest.raises(SessionEnvPathError):
        env.rm("", recursive=True)


def test_inmem_exec_not_supported() -> None:
    env = InMemorySessionEnv()
    with pytest.raises(SessionEnvExecNotSupported):
        env.exec(["echo", "hi"])


def test_inmem_scope_isolates_subtree() -> None:
    env = InMemorySessionEnv()
    env.write_file("outer/note.txt", "outer-data")
    child = env.scope("outer")
    assert child.read_file("note.txt") == "outer-data"
    child.write_file("inner.txt", "child-write")
    # Parent sees the write under the scoped path.
    assert env.read_file("outer/inner.txt") == "child-write"
    # Child cannot reach parent siblings.
    with pytest.raises(SessionEnvPathError):
        child.read_file("../sibling.txt")


def test_inmem_satisfies_protocol() -> None:
    env = InMemorySessionEnv()
    assert isinstance(env, SessionEnv)


def test_inmem_overwrite_file() -> None:
    env = InMemorySessionEnv()
    env.write_file("x.txt", "first")
    env.write_file("x.txt", "second")
    assert env.read_file("x.txt") == "second"


def test_inmem_write_into_dir_raises() -> None:
    env = InMemorySessionEnv()
    env.mkdir("dir")
    with pytest.raises(SessionEnvPathError):
        env.write_file("dir", "content")


def test_inmem_read_dir_raises() -> None:
    env = InMemorySessionEnv()
    env.mkdir("dir")
    with pytest.raises(FileNotFoundError):
        env.read_file("dir")


# ---------------------------------------------------------------------------
# Convenience constructors
# ---------------------------------------------------------------------------


def test_make_local_env_creates_root(tmp_path: Path) -> None:
    target = tmp_path / "fresh"
    env = make_local_env(target)
    assert target.is_dir()
    env.write_file("hi.txt", "x")
    assert (target / "hi.txt").read_text() == "x"


def test_make_in_memory_env_seed_files() -> None:
    env = make_in_memory_env(seed_files=[("a.txt", "1"), ("dir/b.txt", "2")])
    assert env.read_file("a.txt") == "1"
    assert env.read_file("dir/b.txt") == "2"
