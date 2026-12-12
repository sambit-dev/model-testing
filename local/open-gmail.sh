#!/usr/bin/env bash
# Serves the Gmail plugin's browser pages at http://localhost:3003: the Google sign-in redirect
# (/oauth/callback) and the send-confirmation pages. Keep running while using Gmail in the chat.
set -euo pipefail
exec kubectl --context kind-llm-local -n llm port-forward svc/gmail-api 3003:8000
