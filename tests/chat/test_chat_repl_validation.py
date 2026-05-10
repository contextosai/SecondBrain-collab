from __future__ import annotations

from brain.chat.repl import _prevalidate_slash_input


class _Registry:
    def __init__(self) -> None:
        self._commands = {
            "help": object(),
            "web": object(),
            "mode": object(),
            "think": object(),
            "topk": object(),
            "status": object(),
        }

    def command_names(self):
        return tuple(self._commands.keys())

    def get(self, name: str):
        return self._commands.get(name)


def test_prevalidate_slash_input_detects_unknown_command():
    registry = _Registry()
    message = _prevalidate_slash_input("/unknown-cmd", registry)
    assert message is not None
    assert "Unknown command" in message


def test_prevalidate_slash_input_allows_partial_command_prefix():
    registry = _Registry()
    assert _prevalidate_slash_input("/we", registry) is None


def test_prevalidate_slash_input_detects_bad_web_arg():
    registry = _Registry()
    message = _prevalidate_slash_input("/web maybe", registry)
    assert message == "Expected /web on|off|auto."


def test_prevalidate_slash_input_detects_bad_topk():
    registry = _Registry()
    message = _prevalidate_slash_input("/topk nope", registry)
    assert message == "/topk expects an integer from 1 to 50."


def test_prevalidate_slash_input_detects_syntax_error():
    registry = _Registry()
    message = _prevalidate_slash_input('/web "on', registry)
    assert message is not None
    assert "Command syntax error:" in message
