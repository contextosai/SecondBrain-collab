cd /opt/SecondBrain

bash scripts/sb-gateway stop --all --config /opt/SecondBrain/.secondbrain/gateway.yaml
bash scripts/sb-gateway start --config /opt/SecondBrain/.secondbrain/gateway.yaml
bash scripts/sb-gateway status --config /opt/SecondBrain/.secondbrain/gateway.yaml
bash scripts/sb-gateway logs --follow --config /opt/SecondBrain/.secondbrain/gateway.yaml
