#!/bin/bash
set -e

cd "$(dirname "$0")"

# Create venv if missing
if [ ! -d .venv ]; then
    echo "Creating virtual environment..."
    python -m venv .venv
fi

source .venv/bin/activate

# Install / sync dependencies
pip install -r requirements.txt -q

# Load .env if present (non-secret config)
if [ -f .env ]; then
    echo "Loading .env..."
    set -a
    source .env
    set +a
fi

# Pull secrets from Kubernetes if kubectl is available
if command -v kubectl &> /dev/null; then
    echo "Pulling secrets from Kubernetes..."
    export LAKEFS_ACCESS_KEY=$(kubectl get secret lakefs-credentials -o jsonpath='{.data.lakefs-access-key}' | base64 -d)
    export LAKEFS_SECRET_KEY=$(kubectl get secret lakefs-credentials -o jsonpath='{.data.lakefs-secret-key}' | base64 -d)
    export CKAN_API_TOKEN=$(kubectl get secret ckan-credentials -o jsonpath='{.data.ckan-api-token}' | base64 -d)
    export BLACKBOARD_PASSWORD=$(kubectl get secret blackboard-credentials -o jsonpath='{.data.blackboard-password}' | base64 -d)
    echo "Secrets loaded."
else
    echo "kubectl not found — skipping K8s secrets. Set LAKEFS_ACCESS_KEY, LAKEFS_SECRET_KEY, CKAN_API_TOKEN, BLACKBOARD_PASSWORD manually."
fi

# Local development: the server refuses to start on the shipped default storage
# secret. Generate a throwaway one if none was provided (sessions reset on restart).
if [ -z "${SESSION_SECRET:-}" ]; then
    export SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
    echo "Generated a local SESSION_SECRET (sessions will not survive a restart)."
fi
if [ -z "${AUTH_MASTER_SECRET:-}" ]; then
    export AUTH_MASTER_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
    echo "Generated a local AUTH_MASTER_SECRET (login tokens will not survive a restart)."
fi

echo ""
PORT=${PORT:-8000}
echo "Starting EPISERVE API server at http://localhost:${PORT}"
echo "Docs at http://localhost:${PORT}/docs"
echo ""

PYTHONPATH=. uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --reload --forwarded-allow-ips='*'
