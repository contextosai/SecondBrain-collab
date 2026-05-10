#!/bin/bash
# Convenience wrappers for sb-gateway lifecycle commands.
# Run from the SecondBrain repo root; reads the default gateway config.

bash scripts/sb-gateway stop --all
bash scripts/sb-gateway start
bash scripts/sb-gateway status
bash scripts/sb-gateway logs --follow
