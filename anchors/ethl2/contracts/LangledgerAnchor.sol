// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// @title LangledgerAnchor
/// @notice Append-only registry of LangLedger event hashes on an EVM chain.
/// @dev    Designed for Ethereum L2s (Base, Optimism, Arbitrum) where gas is
///         cheap. Each event takes one storage slot and ~30k gas to write.
contract LangledgerAnchor {
    struct Record {
        bytes32 payloadHash;
        bytes32 prevHash;
        bytes32 tenantIdHash;
        uint64 blockNumber;
        uint64 timestamp;
        address writer;
    }

    /// @notice keccak256(eventId) -> Record
    mapping(bytes32 => Record) public records;

    /// @notice Track latest head per tenant for chain-link checks.
    /// @dev    keccak256(tenantId) -> last payloadHash written
    mapping(bytes32 => bytes32) public heads;

    /// @notice keccak256(tenantId) -> count of records (per-tenant index).
    mapping(bytes32 => uint64) public counts;

    /// @notice Authorized writer (typically the ingester's wallet).
    address public owner;

    event HashStored(
        bytes32 indexed eventIdHash,
        bytes32 indexed tenantIdHash,
        bytes32 payloadHash,
        bytes32 prevHash,
        uint64  chainIndex
    );

    error NotOwner();
    error AlreadyAnchored();
    error PrevHashMismatch();

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    constructor() {
        owner = msg.sender;
    }

    /// @notice Transfer ownership (zero address disables further writes).
    function transferOwnership(address newOwner) external onlyOwner {
        owner = newOwner;
    }

    /// @notice Anchor a hash. Reverts if already anchored or prev_hash mismatch.
    /// @param  eventIdHash    keccak256 of the off-chain event UUID
    /// @param  tenantIdHash   keccak256 of the off-chain tenant id
    /// @param  payloadHash    SHA-256 of the canonical event JSON (as bytes32)
    /// @param  prevHash       expected current head; "0" * 32 at genesis
    function storeHash(
        bytes32 eventIdHash,
        bytes32 tenantIdHash,
        bytes32 payloadHash,
        bytes32 prevHash
    ) external onlyOwner returns (uint64 chainIndex) {
        if (records[eventIdHash].payloadHash != bytes32(0)) {
            revert AlreadyAnchored();
        }
        bytes32 head = heads[tenantIdHash];
        if (head != prevHash) {
            revert PrevHashMismatch();
        }

        chainIndex = counts[tenantIdHash];
        counts[tenantIdHash] = chainIndex + 1;
        heads[tenantIdHash] = payloadHash;
        records[eventIdHash] = Record({
            payloadHash: payloadHash,
            prevHash: prevHash,
            tenantIdHash: tenantIdHash,
            blockNumber: uint64(block.number),
            timestamp: uint64(block.timestamp),
            writer: msg.sender
        });

        emit HashStored(eventIdHash, tenantIdHash, payloadHash, prevHash, chainIndex);
    }

    /// @notice Read-only — returns the stored record for an event.
    function getRecord(bytes32 eventIdHash) external view returns (Record memory) {
        return records[eventIdHash];
    }

    /// @notice Verify match without returning the record (gas-cheap for callers).
    function verifyHash(bytes32 eventIdHash, bytes32 expectedHash)
        external
        view
        returns (bool found, bool matches)
    {
        bytes32 stored = records[eventIdHash].payloadHash;
        if (stored == bytes32(0)) {
            return (false, false);
        }
        return (true, stored == expectedHash);
    }

    /// @notice Current head for a tenant (genesis returns 0x0).
    function getHead(bytes32 tenantIdHash) external view returns (bytes32, uint64) {
        return (heads[tenantIdHash], counts[tenantIdHash]);
    }
}
