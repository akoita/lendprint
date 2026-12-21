#!/bin/bash
###############################################################################
# Multi-Chain Health Check
#
# Verifies each configured local Anvil chain responds and reports the expected
# chain ID. Intended as a quick smoke test after make local-multichain*.
###############################################################################

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$(dirname "$SCRIPT_DIR")")"
NETWORKS_FILE="$PROJECT_ROOT/.env.local.networks"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${BLUE}╔════════════════════════════════════════════════════════════╗${NC}"
echo -e "${BLUE}║              Multi-Chain Health Check                     ║${NC}"
echo -e "${BLUE}╚════════════════════════════════════════════════════════════╝${NC}"
echo ""

if ! command -v cast > /dev/null 2>&1; then
    echo -e "${RED}Error: cast not found. Install Foundry first.${NC}"
    exit 1
fi

if [ ! -f "$NETWORKS_FILE" ]; then
    echo -e "${RED}Error: no multichain network config found.${NC}"
    echo "  Run: make local-multichain CHAINS=3"
    exit 1
fi

source "$NETWORKS_FILE"

if [ -z "$NUM_CHAINS" ]; then
    echo -e "${RED}Error: NUM_CHAINS missing from $NETWORKS_FILE${NC}"
    exit 1
fi

FAILURES=0

for i in $(seq 1 "$NUM_CHAINS"); do
    CHAIN_ID_VAR="CHAIN_${i}_ID"
    RPC_VAR="CHAIN_${i}_RPC"
    EXPECTED_CHAIN_ID=${!CHAIN_ID_VAR}
    RPC_URL=${!RPC_VAR}

    echo -n "Chain $i (${RPC_URL})... "

    if ! ACTUAL_CHAIN_ID=$(cast chain-id --rpc-url "$RPC_URL" 2>/dev/null); then
        echo -e "${RED}unreachable${NC}"
        FAILURES=$((FAILURES + 1))
        continue
    fi

    if [ "$ACTUAL_CHAIN_ID" != "$EXPECTED_CHAIN_ID" ]; then
        echo -e "${RED}wrong chain id${NC} (expected $EXPECTED_CHAIN_ID, got $ACTUAL_CHAIN_ID)"
        FAILURES=$((FAILURES + 1))
        continue
    fi

    BLOCK_NUMBER=$(cast block-number --rpc-url "$RPC_URL" 2>/dev/null || echo "unknown")
    echo -e "${GREEN}ok${NC} (chain-id=$ACTUAL_CHAIN_ID, block=$BLOCK_NUMBER)"
done

echo ""

if [ "$FAILURES" -gt 0 ]; then
    echo -e "${RED}Health check failed: $FAILURES chain(s) unhealthy.${NC}"
    exit 1
fi

echo -e "${GREEN}All $NUM_CHAINS configured chains are healthy.${NC}"
