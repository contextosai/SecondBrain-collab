#!/bin/bash
# Ingest the SecondBrain repo's docs and markdown into the vault index.
# Run from the repo root.
sb ingest-repo . --include "docs/**,*.md"
