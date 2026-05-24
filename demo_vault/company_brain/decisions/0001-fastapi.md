# ADR 0001 — Adopt FastAPI for new HTTP services

DECISION: we standardize on FastAPI for new HTTP services.

Rationale: native async, Pydantic-driven request validation, openapi for free,
and overlap with our existing kernel + agent contracts (which already use
Pydantic). Considered Flask (sync default, more glue) and Starlette directly
(too low-level for app teams).

Impacted entities: [[platform/api]] [[platform/auth]]
