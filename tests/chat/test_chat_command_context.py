from io import StringIO

from rich.console import Console

from brain.chat.commands.base import CommandContext


def test_command_context_print_json_disables_markup_parsing():
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None)
    ctx = CommandContext(
        console=console,
        event_log=None,
        settings=None,
        tools=None,
        harness=None,
        session_store=None,
        compactor=None,
        auto_compact=False,
    )

    payload = {"anchor": "[/opt/SecondBrain/vault/path.md]", "text": "ok"}
    ctx.print_json(payload)
    rendered = output.getvalue()
    assert "[/opt/SecondBrain/vault/path.md]" in rendered
