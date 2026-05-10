"""Minimal custom tool example for public builders."""

from __future__ import annotations

from brain.patterns import ReActAgent
from brain.patterns.tools import tool
from brain.providers import LocalEchoProvider


@tool("Return the current status for a named project")
def project_status(project: str) -> str:
    catalog = {
        "orion": "Orion is in release-prep: docs cleanup, operator polish, and launch FAQ remain.",
        "atlas": "Atlas is in maintenance mode.",
    }
    return catalog.get(project.lower(), f"No status found for {project}.")


def main() -> None:
    agent = ReActAgent(
        provider=LocalEchoProvider(),
        tools={"project_status": project_status},
    )
    result = agent.run("What is the status of Orion?")
    print(result.answer)


if __name__ == "__main__":
    main()
