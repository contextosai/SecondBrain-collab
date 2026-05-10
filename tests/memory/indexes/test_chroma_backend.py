"""Conformance tests for the Chroma backend (legacy)."""

from __future__ import annotations

import pytest

from tests.memory.indexes._shared import conformance_suite, skip_if_unavailable

pytestmark = [pytest.mark.slow]


@pytest.fixture
def backend(tmp_path):
    skip_if_unavailable("chroma")
    from brain.memory.indexes.chroma_backend import ChromaVectorBackend

    b = ChromaVectorBackend(tmp_path, "test_chroma_collection")
    yield b
    b.close()


def test_chroma_backend_passes_conformance(backend):
    conformance_suite(backend)
