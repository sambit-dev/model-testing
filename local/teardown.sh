#!/usr/bin/env bash
# Deletes the local kind cluster and stops the Colima VM. The model server is stopped separately (Ctrl-C).
set -euo pipefail
kind delete cluster --name llm-local
colima stop
