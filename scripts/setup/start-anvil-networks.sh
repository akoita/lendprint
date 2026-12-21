#!/bin/bash
###############################################################################
# Start Multiple Anvil Networks
#
# Spawns N Anvil instances for multi-chain local testing.
# Each chain has a unique chain ID and port matching config/networks.json.
#
# Usage:
#   ./scripts/setup/start-anvil-networks.sh [NUM_CHAINS]
#   ./scripts/setup/start-anvil-networks.sh 3    # Start 3 chains (default)
#   ./scripts/setup/start-anvil-networks.sh 2    # Start 2 chains
#
# Chain Allocation (matches config/networks.json):
#   Chain 1 "Ethereum":  ID=31337, Port=31447
#   Chain 2 "Polygon":   ID=31338, Port=31448
#   Chain 3 "Base":      ID=31339, Port=31449
###############################################################################

set -e

# Configuration - ports match config/networks.json
NUM_CHAINS=${1:-3}  # Default to 3 chains
BASE_CHAIN_ID=31337
BASE_PORT=31447  # Matches config/networks.json
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$(dirname "$SCRIPT_DIR")")"

# Chain names for display and config
CHAIN_NAMES=("Ethereum" "Polygon" "Base" "Chain4" "Chain5" "Chain6" "Chain7" "Chain8" "Chain9" "Chain10")
# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${BLUE}╔════════════════════════════════════════════════════════════╗${NC}"
echo -e "${BLUE}║          Multi-Chain Local Network Launcher                ║${NC}"
echo -e "${BLUE}╚════════════════════════════════════════════════════════════╝${NC}"
echo ""
echo -e "${YELLOW}Starting $NUM_CHAINS Anvil networks...${NC}"
echo ""

# Check if anvil is installed
if ! command -v anvil &> /dev/null; then
    echo -e "${RED}Error: anvil not found. Install Foundry first.${NC}"
    echo "  curl -L https://foundry.paradigm.xyz | bash"
    exit 1
fi

# Stop any existing anvil processes
echo -e "${YELLOW}Cleaning up existing processes and checking for port conflicts...${NC}"

# 1. Kill any existing binary anvil processes
pkill -f "anvil --chain-id 3133" 2>/dev/null || true

# 2. Check for port conflicts (specifically Docker containers from this project)
for i in $(seq 1 $NUM_CHAINS); do
    PORT=$((BASE_PORT + i - 1))
    if ss -tulpn 2>/dev/null | grep -q ":$PORT "; then
        # Check if it's a Docker container from our project
        CONTAINER_NAME=$(docker ps --filter "publish=$PORT" --format "{{.Names}}" | grep "lendprint" || true)
        if [ -n "$CONTAINER_NAME" ]; then
            echo -e "${YELLOW}  Found Docker container '$CONTAINER_NAME' on port $PORT. Stopping it...${NC}"
            docker stop "$CONTAINER_NAME" >/dev/null 2>&1 || true
        else
            # Try to kill whatever is on that port if it's not a system process
            echo -e "${YELLOW}  Port $PORT is occupied. Attempting to free it...${NC}"
            fuser -k "${PORT}/tcp" >/dev/null 2>&1 || true
        fi
    fi
done

sleep 1
echo -e "${GREEN}✓ Cleanup complete${NC}"

# Create networks config file
NETWORKS_FILE="$PROJECT_ROOT/.env.local.networks"
echo "# Multi-Chain Network Configuration" > "$NETWORKS_FILE"
echo "# Generated at $(date -Iseconds)" >> "$NETWORKS_FILE"
echo "NUM_CHAINS=$NUM_CHAINS" >> "$NETWORKS_FILE"
echo "" >> "$NETWORKS_FILE"

# Array to store PIDs
PIDS=()

# Create state directory for persistence
STATE_DIR="$PROJECT_ROOT/.anvil-state"
mkdir -p "$STATE_DIR"

# Start each chain
for i in $(seq 1 $NUM_CHAINS); do
    CHAIN_ID=$((BASE_CHAIN_ID + i - 1))
    PORT=$((BASE_PORT + i - 1))
    STATE_FILE="$STATE_DIR/chain-$i.json"
    CHAIN_NAME="${CHAIN_NAMES[$((i-1))]}"

    echo -n "  $CHAIN_NAME (ID: $CHAIN_ID, Port: $PORT)... "

    # Check if we have existing state to load
    if [ -f "$STATE_FILE" ]; then
        echo -n "(loading saved state) "
    fi

    # Start Anvil detached from the parent shell so the chains survive after
    # the make/script process exits.
    # --state is an alias for both --load-state and --dump-state.
    nohup setsid anvil \
        --chain-id $CHAIN_ID \
        --port $PORT \
        --host 0.0.0.0 \
        --block-time 2 \
        --accounts 10 \
        --balance 10000 \
        --state "$STATE_FILE" \
        --silent \
        > /dev/null 2>&1 < /dev/null &

    PID=$!
    PIDS+=($PID)

    # Wait for it to start
    sleep 1

    # Verify it's running
    if kill -0 $PID 2>/dev/null; then
        echo -e "${GREEN}✓ Started (PID: $PID)${NC}"

        # Add to config
        echo "CHAIN_${i}_ID=$CHAIN_ID" >> "$NETWORKS_FILE"
        echo "CHAIN_${i}_PORT=$PORT" >> "$NETWORKS_FILE"
        echo "CHAIN_${i}_RPC=http://localhost:$PORT" >> "$NETWORKS_FILE"
        echo "CHAIN_${i}_PID=$PID" >> "$NETWORKS_FILE"
        echo "" >> "$NETWORKS_FILE"
    else
        echo -e "${RED}✗ Failed to start${NC}"
        exit 1
    fi
done

# Write PID file for cleanup
PIDS_FILE="$PROJECT_ROOT/.anvil-pids"
echo "${PIDS[*]}" > "$PIDS_FILE"

# Generate JSON config file
CONFIG_FILE="$PROJECT_ROOT/config/local-multichain.json"
echo "{" > "$CONFIG_FILE"
echo "  \"generated\": \"$(date -Iseconds)\"," >> "$CONFIG_FILE"
echo "  \"numChains\": $NUM_CHAINS," >> "$CONFIG_FILE"
echo "  \"chains\": [" >> "$CONFIG_FILE"
for i in $(seq 1 $NUM_CHAINS); do
    CHAIN_ID=$((BASE_CHAIN_ID + i - 1))
    PORT=$((BASE_PORT + i - 1))
    CHAIN_NAME="${CHAIN_NAMES[$((i-1))]}"
    COMMA=""
    if [ $i -lt $NUM_CHAINS ]; then COMMA=","; fi
    echo "    { \"name\": \"$CHAIN_NAME\", \"chainId\": $CHAIN_ID, \"port\": $PORT, \"rpc\": \"http://localhost:$PORT\" }$COMMA" >> "$CONFIG_FILE"
done
echo "  ]," >> "$CONFIG_FILE"
echo "  \"contracts\": {}," >> "$CONFIG_FILE"
echo "  \"testAccounts\": [" >> "$CONFIG_FILE"
echo "    { \"address\": \"0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266\", \"privateKey\": \"0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80\", \"label\": \"Deployer\" }," >> "$CONFIG_FILE"
echo "    { \"address\": \"0x70997970C51812dc3A010C7d01b50e0d17dc79C8\", \"privateKey\": \"0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d\", \"label\": \"Account 1\" }" >> "$CONFIG_FILE"
echo "  ]" >> "$CONFIG_FILE"
echo "}" >> "$CONFIG_FILE"

echo ""
echo -e "${GREEN}✅ All $NUM_CHAINS networks started!${NC}"
echo ""
echo -e "${YELLOW}Network Summary:${NC}"
echo "┌───────────┬──────────┬───────┬─────────────────────────┐"
echo "│ Chain     │ Chain ID │ Port  │ RPC URL                 │"
echo "├───────────┼──────────┼───────┼─────────────────────────┤"
for i in $(seq 1 $NUM_CHAINS); do
    CHAIN_ID=$((BASE_CHAIN_ID + i - 1))
    PORT=$((BASE_PORT + i - 1))
    CHAIN_NAME="${CHAIN_NAMES[$((i-1))]}"
    printf "│ %-9s │ %-8s │ %-5s │ %-23s │\n" "$CHAIN_NAME" "$CHAIN_ID" "$PORT" "http://localhost:$PORT"
done
echo "└───────────┴──────────┴───────┴─────────────────────────┘"
echo ""
echo -e "${YELLOW}Config:${NC} $CONFIG_FILE"
echo ""
echo -e "${YELLOW}Test Accounts (same on all chains):${NC}"
echo "  Account 0: 0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"
echo "  Private:   0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
echo ""
echo -e "${YELLOW}Commands:${NC}"
echo "  Stop networks:    make local-multichain-stop"
echo "  Deploy contracts: make local-multichain-deploy"
echo "  Reset state:      rm -rf .anvil-state/ && make local-multichain-full"
echo ""
echo -e "${GREEN}💾 State persistence enabled - contracts survive restarts!${NC}"
echo "  State saved to: .anvil-state/"
echo ""
