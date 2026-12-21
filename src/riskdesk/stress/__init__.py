"""Stress runs: a defined shock executed on a fork of chain state at a pinned block.

The runner starts a local Anvil fork, changes the market's oracle or its exit pools, and
liquidates with a simple liquidator. It sends transactions to that local fork only. It
holds no key and reaches the real network through read-only calls.
"""
