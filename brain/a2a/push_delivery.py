"""Best-effort push-notification delivery for local A2A tasks."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any

from .models import A2APushNotificationConfig, A2AStreamResponse, A2ATask


_A2A_PROTOCOL_VERSION = "1.0"
_A2A_JSON_MEDIA_TYPE = "application/a2a+json"


@dataclass(slots=True)
class A2APushDeliveryAttempt:
    config_id: str
    url: str
    ok: bool
    status_code: int | None = None
    error: str | None = None


@dataclass
class A2APushDeliveryEngine:
    event_log: Any | None = None
    timeout_s: float = 5.0
    user_agent: str = "SecondBrain-A2A/1.0"

    def deliver(
        self,
        *,
        task: A2ATask,
        configs: list[A2APushNotificationConfig],
        events: list[A2AStreamResponse],
    ) -> list[A2APushDeliveryAttempt]:
        if not configs:
            return []

        _ = events
        body = json.dumps(
            {"task": task.model_dump(by_alias=True, exclude_none=True, mode="json")},
            ensure_ascii=True,
        ).encode("utf-8")

        attempts: list[A2APushDeliveryAttempt] = []
        for config in configs:
            headers = {
                "Content-Type": _A2A_JSON_MEDIA_TYPE,
                "A2A-Version": _A2A_PROTOCOL_VERSION,
                "User-Agent": self.user_agent,
                "X-A2A-Task-Id": task.id,
            }
            if config.token:
                headers["X-A2A-Token"] = config.token
            if config.authentication and config.authentication.credentials:
                headers["Authorization"] = (
                    f"{config.authentication.scheme} {config.authentication.credentials}"
                )

            request = urllib.request.Request(
                config.url,
                data=body,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                    status_code = getattr(response, "status", None) or response.getcode()
                attempts.append(
                    A2APushDeliveryAttempt(
                        config_id=config.id,
                        url=config.url,
                        ok=200 <= int(status_code) < 300,
                        status_code=int(status_code),
                        error=None if 200 <= int(status_code) < 300 else f"HTTP {status_code}",
                    )
                )
            except urllib.error.HTTPError as exc:
                attempts.append(
                    A2APushDeliveryAttempt(
                        config_id=config.id,
                        url=config.url,
                        ok=False,
                        status_code=int(exc.code),
                        error=str(exc),
                    )
                )
            except Exception as exc:
                attempts.append(
                    A2APushDeliveryAttempt(
                        config_id=config.id,
                        url=config.url,
                        ok=False,
                        error=str(exc),
                    )
                )

        if self.event_log is not None:
            self.event_log.log_event(
                event_type="a2a.push_notify",
                actor="a2a_push_delivery",
                inputs={"task_id": task.id, "config_count": len(configs)},
                outputs={"attempts": [asdict(attempt) for attempt in attempts]},
                status="completed",
                latency_ms=0,
            )
        return attempts
