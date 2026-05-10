import json
from io import StringIO
from types import SimpleNamespace

from rich.console import Console

from brain.chat.commands.core import PackCommand


def test_pack_command_does_not_parse_markup_from_json_payload():
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None)
    ctx = SimpleNamespace(
        console=console,
        print_json=lambda payload: console.print(
            json.dumps(payload, indent=2, ensure_ascii=False, default=str),
            markup=False,
        ),
    )
    state = SimpleNamespace(
        last_context_pack={
            "anchor": "[/opt/SecondBrain/vault/05_playbooks/example.md]",
            "text": "safe output",
        }
    )

    command = PackCommand(ctx)
    assert command.handle(["/pack"], state, ctx) is False
    rendered = output.getvalue()
    assert "[/opt/SecondBrain/vault/05_playbooks/example.md]" in rendered
