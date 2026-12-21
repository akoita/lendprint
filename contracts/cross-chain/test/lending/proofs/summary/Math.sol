// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

interface FreeValues {
    function createUint256(string memory name) external view returns (uint256);
}

/// @title Math, summarised for the proofs
/// @notice Stands in for OpenZeppelin's `Math` in the proofs-only build: `mulDiv` returns
///         any value, so a property proved on this build holds whatever `mulDiv` computes.
library Math {
    enum Rounding {
        Floor,
        Ceil,
        Trunc,
        Expand
    }

    function mulDiv(uint256, uint256, uint256) internal pure returns (uint256) {
        return _any();
    }

    function mulDiv(uint256, uint256, uint256, Rounding) internal pure returns (uint256) {
        return _any();
    }

    function min(uint256 a, uint256 b) internal pure returns (uint256) {
        return a < b ? a : b;
    }

    function _any() private pure returns (uint256) {
        function() internal view returns (uint256) viewed = _anyView;
        function() internal pure returns (uint256) asPure;
        assembly {
            asPure := viewed
        }
        return asPure();
    }

    function _anyView() private view returns (uint256) {
        return FreeValues(0xF3993A62377BCd56AE39D773740A5390411E8BC9).createUint256("mulDiv");
    }
}
