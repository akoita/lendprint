#!/bin/bash
###############################################################################
# Stop Anvil Networks
#
# Stops all Anvil networks started by start-anvil-networks.sh
###############################################################################

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PIDS_FILE="$PROJECT_ROOT/.anvil-pids"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo -e "${YELLOW}Stopping Anvil networks...${NC}"

if [ -f "$PIDS_FILE" ]; then
    PIDS=$(cat "$PIDS_FILE")
    for PID in $PIDS; do
        if kill -0 $PID 2>/dev/null; then
            kill $PID 2>/dev/null && echo "  Stopped PID $PID"
        fi
    done
    rm -f "$PIDS_FILE"
else
    # Fallback: kill any anvil with our chain IDs
    pkill -f "anvil --chain-id 3133" 2>/dev/null || true
fi

# Clean up
rm -f "$PROJECT_ROOT/.env.local.networks"

echo -e "${GREEN}✅ All Anvil networks stopped${NC}"
