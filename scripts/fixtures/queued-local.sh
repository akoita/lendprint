#!/usr/bin/env bash
# Rebuild tests/snapshots/queued/local-metamorpho-v1.1.rpc.json.
#
# Deploys the released Morpho Blue and MetaMorpho V1.1 code on a local Anvil chain (chain
# id 1, nothing forked, nothing sent anywhere else), queues four changes on a vault, then
# records `riskdesk queued` reading it. The markets, tokens and amounts are made up.
#
# Needs: anvil and cast (Foundry, the version in .tool-versions: block hashes differ
# between versions), solc 0.8.19 and 0.8.26 (static binaries from the
# ethereum/solidity GitHub releases), git, and the repository's uv environment.
# Sources, by commit:
#   morpho-org/metamorpho-v1.1   0f9b82723d804b78bd4b76c0fe81a14722aa2550
#   its lib/morpho-blue          78a059bd7318418465b06b8da96dc133e31ed3d9
#   its lib/openzeppelin-contracts 932fddf69a699a9a80fd2396fd1a2ab91cdda123
#
# Usage: SOLC19=/path/solc-0.8.19 SOLC26=/path/solc-0.8.26 scripts/fixtures/queued-local.sh
set -euo pipefail

: "${SOLC19:?path to solc 0.8.19}" "${SOLC26:?path to solc 0.8.26}"
REPO=$(cd "$(dirname "$0")/../.." && pwd)
WORK=$(mktemp -d)
PORT=8599
R=http://127.0.0.1:$PORT
OWN=0xf39Fd6e51aad88F6F4ce6aB8827279cfFFb92266 # Anvil's first default account
MB=0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb  # Morpho Blue's address on Ethereum

git clone -q https://github.com/morpho-org/metamorpho-v1.1.git "$WORK/mm"
cd "$WORK/mm"
git checkout -q 0f9b82723d804b78bd4b76c0fe81a14722aa2550
git submodule update -q --init lib/morpho-blue lib/openzeppelin-contracts
git -C lib/morpho-blue checkout -q 78a059bd7318418465b06b8da96dc133e31ed3d9
git -C lib/openzeppelin-contracts checkout -q 932fddf69a699a9a80fd2396fd1a2ab91cdda123
B=lib/morpho-blue/src
"$SOLC19" --optimize --via-ir --bin -o "$WORK/blue" $B/Morpho.sol $B/mocks/ERC20Mock.sol \
  $B/mocks/OracleMock.sol $B/mocks/IrmMock.sol
"$SOLC26" --optimize --via-ir --evm-version cancun --bin --base-path . --include-path lib \
  -o "$WORK/mm-out" src/MetaMorphoV1_1.sol
"$SOLC26" --optimize --bin --base-path . --include-path lib -o "$WORK/oz" \
  lib/openzeppelin-contracts/contracts/mocks/token/ERC20Mock.sol

# A fixed start time and 12 s between blocks, so the recording is the same on every run.
anvil --chain-id 1 --port $PORT --code-size-limit 100000 --timestamp 1798243200 --silent &
ANVIL=$!
trap 'kill $ANVIL' EXIT
sleep 2
cast rpc --rpc-url $R anvil_setBlockTimestampInterval 12 >/dev/null

dep() { cast send --rpc-url $R --unlocked --from $OWN --create "0x$(cat "$1")${2:-}" --json |
  python3 -c 'import json,sys;print(json.load(sys.stdin)["contractAddress"])'; }
tx() { cast send --rpc-url $R --unlocked --from $OWN "$@" >/dev/null; }

# Morpho Blue at its Ethereum address, so the risk desk's reader finds it.
blue=$(dep "$WORK/blue/Morpho.bin" "$(cast abi-encode 'f(address)' $OWN | cut -c3-)")
cast rpc --rpc-url $R anvil_setCode $MB "$(cast code --rpc-url $R "$blue")" >/dev/null
cast rpc --rpc-url $R anvil_setStorageAt $MB 0x0 "$(cast abi-encode 'f(address)' $OWN)" >/dev/null
loan=$(dep "$WORK/oz/ERC20Mock.bin")
col=$(dep "$WORK/blue/ERC20Mock.bin")
oracle=$(dep "$WORK/blue/OracleMock.bin")
irm=$(dep "$WORK/blue/IrmMock.bin")
tx "$oracle" "setPrice(uint256)" 1000000000000000000000000000000000000
tx $MB "enableIrm(address)" "$irm"
for lltv in 860000000000000000 915000000000000000 945000000000000000; do
  tx $MB "enableLltv(uint256)" $lltv
  tx $MB "createMarket((address,address,address,address,uint256))" "($loan,$col,$oracle,$irm,$lltv)"
done
mp() { echo "($loan,$col,$oracle,$irm,$1)"; }
id() { cast keccak "$(cast abi-encode 'f(address,address,address,address,uint256)' "$loan" "$col" "$oracle" "$irm" "$1")"; }
A=$(mp 860000000000000000) B=$(mp 915000000000000000) C=$(mp 945000000000000000)
IA=$(id 860000000000000000) IC=$(id 945000000000000000)
CAP="submitCap((address,address,address,address,uint256),uint256)"
ACCEPT="acceptCap((address,address,address,address,uint256))"

# A vault with a two-day timelock, 1000 tokens: 300 in market C, 700 in market A.
vault=$(dep "$WORK/mm-out/MetaMorphoV1_1.bin" "$(cast abi-encode \
  'f(address,address,uint256,address,string,string)' $OWN $MB 172800 "$loan" 'Local USD vault' lUSD |
  cut -c3-)")
tx "$vault" "setCurator(address)" $OWN
tx "$vault" "setIsAllocator(address,bool)" $OWN true
tx "$vault" "submitGuardian(address)" 0x1111111111111111111111111111111111111111
tx "$vault" "$CAP" "$A" 1000000000000000000000000
tx "$vault" "$CAP" "$C" 300000000000000000000
now=$(cast block --rpc-url $R latest --field timestamp)
cast rpc --rpc-url $R evm_mine $((now + 172801)) >/dev/null
tx "$vault" "$ACCEPT" "$A"
tx "$vault" "$ACCEPT" "$C"
tx "$vault" "setSupplyQueue(bytes32[])" "[$IC,$IA]"
tx "$loan" "mint(address,uint256)" $OWN 1000000000000000000000
tx "$loan" "approve(address,uint256)" "$vault" 1000000000000000000000
tx "$vault" "deposit(uint256,address)" 1000000000000000000000 $OWN

# The four queued changes.
tx "$vault" "$CAP" "$B" 500000000000000000000
tx "$vault" "submitTimelock(uint256)" 86400
tx "$vault" "submitGuardian(address)" 0x2222222222222222222222222222222222222222
tx "$vault" "$CAP" "$C" 0
tx "$vault" "submitMarketRemoval((address,address,address,address,uint256))" "$C"

cd "$REPO"
uv run riskdesk queued "$vault" --chain-id 1 --rpc $R \
  --record tests/snapshots/queued/local-metamorpho-v1.1.rpc.json || [ $? -eq 1 ]
