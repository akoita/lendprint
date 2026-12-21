// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// @title MockLINK
/// @notice Minimal 18-decimals ERC20 standing in for the Chainlink token in tests.
contract MockLINK is ERC20 {
    constructor() ERC20("Mock LINK", "mLINK") {}

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }
}
