#!/bin/bash
###############################################################################
# Pre-flight Port Check
#
# Checks if required ports are available before starting the local stack.
# Offers to kill processes occupying required ports.
#
# Usage:
#   ./scripts/setup/check-ports.sh
###############################################################################

# Required ports for local stack
PORTS=(8545)
PORT_NAMES=(
    "8545:Anvil"
)

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

echo -e "${YELLOW}Checking port availability...${NC}"

BLOCKED_PORTS=()
BLOCKED_PIDS=()
BLOCKED_NAMES=()

for entry in "${PORT_NAMES[@]}"; do
    port="${entry%%:*}"
    name="${entry##*:}"

    pid=$(lsof -t -i :$port 2>/dev/null | head -1)
    if [ -n "$pid" ]; then
        cmd=$(ps -p $pid -o comm= 2>/dev/null || echo "unknown")
        echo -e "  ${RED}✗${NC} Port $port ($name) - in use by $cmd (PID $pid)"
        BLOCKED_PORTS+=("$port")
        BLOCKED_PIDS+=("$pid")
        BLOCKED_NAMES+=("$name")
    fi
done

if [ ${#BLOCKED_PORTS[@]} -eq 0 ]; then
    echo -e "${GREEN}✅ All ports available!${NC}"
    exit 0
fi

echo ""
echo -e "${YELLOW}Found ${#BLOCKED_PORTS[@]} port(s) in use.${NC}"
echo ""

# Interactive mode - ask to kill
if [ -t 0 ]; then
    read -p "Kill blocking processes? [y/N] " -n 1 -r
    echo ""

    if [[ $REPLY =~ ^[Yy]$ ]]; then
        for i in "${!BLOCKED_PIDS[@]}"; do
            pid="${BLOCKED_PIDS[$i]}"
            port="${BLOCKED_PORTS[$i]}"
            name="${BLOCKED_NAMES[$i]}"

            echo -n "  Killing PID $pid (port $port)... "
            if kill "$pid" 2>/dev/null; then
                echo -e "${GREEN}done${NC}"
            else
                echo -e "${RED}failed (try sudo)${NC}"
            fi
        done

        # Wait for ports to be released
        sleep 1
        echo -e "${GREEN}✅ Ports cleared. Ready to start the local stack.${NC}"
        exit 0
    else
        echo -e "${YELLOW}Aborted. Please free the ports manually.${NC}"
        exit 1
    fi
else
    # Non-interactive mode
    echo "Run with: kill ${BLOCKED_PIDS[*]}"
    exit 1
fi
