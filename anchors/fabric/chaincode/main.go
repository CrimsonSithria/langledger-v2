// LangLedger v2 chaincode — append-only hash ledger with per-tenant chains.
// Anchored hashes from the LangLedger ingester land here as the source-of-truth
// for Layer 3 verification.
package main

import (
	"encoding/json"
	"fmt"
	"log"
	"time"

	"github.com/hyperledger/fabric-contract-api-go/contractapi"
)

const (
	GenesisHash = "0000000000000000000000000000000000000000000000000000000000000000"
	keyRecord   = "REC"  // record key prefix: REC~<tenant>~<event_id>
	keyHead     = "HEAD" // head key prefix: HEAD~<tenant>
)

// AuditRecord — what's stored on-chain per event.
type AuditRecord struct {
	EventID     string `json:"event_id"`
	TenantID    string `json:"tenant_id"`
	PayloadHash string `json:"payload_hash"` // 64-char hex
	PrevHash    string `json:"prev_hash"`    // 64-char hex, "0"*64 at genesis
	ChainIndex  uint64 `json:"chain_index"`  // 0-indexed, per-tenant
	Timestamp   string `json:"timestamp"`    // ISO 8601 from tx time
	TxID        string `json:"tx_id"`        // Fabric tx id
}

// HeadState — per-tenant chain tip.
type HeadState struct {
	TenantID    string `json:"tenant_id"`
	EventID     string `json:"event_id"`     // empty at genesis
	PayloadHash string `json:"payload_hash"` // "0"*64 at genesis
	ChainIndex  uint64 `json:"chain_index"`  // 0 at genesis
	UpdatedAt   string `json:"updated_at"`
}

// LangLedgerContract — the contract type.
type LangLedgerContract struct {
	contractapi.Contract
}

// InitLedger — no-op; heads are lazily created per tenant on first StoreHash.
func (c *LangLedgerContract) InitLedger(ctx contractapi.TransactionContextInterface) error {
	return nil
}

// recordKey builds the composite key for a record.
func recordKey(ctx contractapi.TransactionContextInterface, tenantID, eventID string) (string, error) {
	return ctx.GetStub().CreateCompositeKey(keyRecord, []string{tenantID, eventID})
}

// headKey builds the composite key for a head.
func headKey(ctx contractapi.TransactionContextInterface, tenantID string) (string, error) {
	return ctx.GetStub().CreateCompositeKey(keyHead, []string{tenantID})
}

// getHead reads the current head for a tenant. Returns genesis state if none exists.
func (c *LangLedgerContract) getHead(ctx contractapi.TransactionContextInterface, tenantID string) (*HeadState, error) {
	k, err := headKey(ctx, tenantID)
	if err != nil {
		return nil, err
	}
	raw, err := ctx.GetStub().GetState(k)
	if err != nil {
		return nil, fmt.Errorf("read head: %w", err)
	}
	if raw == nil {
		return &HeadState{
			TenantID:    tenantID,
			EventID:     "",
			PayloadHash: GenesisHash,
			ChainIndex:  0,
		}, nil
	}
	var h HeadState
	if err := json.Unmarshal(raw, &h); err != nil {
		return nil, fmt.Errorf("unmarshal head: %w", err)
	}
	return &h, nil
}

// txTimestamp returns the tx's ISO-8601 consensus timestamp.
func txTimestamp(ctx contractapi.TransactionContextInterface) (string, error) {
	ts, err := ctx.GetStub().GetTxTimestamp()
	if err != nil {
		return "", err
	}
	t := time.Unix(ts.Seconds, int64(ts.Nanos)).UTC()
	return t.Format("2006-01-02T15:04:05.000000Z"), nil
}

// StoreHash anchors a hash. Idempotent on (tenantID, eventID).
//
// Validation:
//   - prevHash must equal current head's PayloadHash (or GenesisHash if no head exists)
//   - re-submission of an existing eventID with a MATCHING payloadHash returns the existing record
//   - re-submission with a different payloadHash is rejected (integrity violation)
func (c *LangLedgerContract) StoreHash(
	ctx contractapi.TransactionContextInterface,
	tenantID string,
	eventID string,
	payloadHash string,
	prevHash string,
) (*AuditRecord, error) {
	if tenantID == "" || eventID == "" || payloadHash == "" || prevHash == "" {
		return nil, fmt.Errorf("all of tenant_id, event_id, payload_hash, prev_hash are required")
	}
	if len(payloadHash) != 64 || len(prevHash) != 64 {
		return nil, fmt.Errorf("payload_hash and prev_hash must be 64 hex chars")
	}

	// Idempotency check
	recKey, err := recordKey(ctx, tenantID, eventID)
	if err != nil {
		return nil, err
	}
	existingRaw, err := ctx.GetStub().GetState(recKey)
	if err != nil {
		return nil, fmt.Errorf("idempotency read: %w", err)
	}
	if existingRaw != nil {
		var existing AuditRecord
		if err := json.Unmarshal(existingRaw, &existing); err != nil {
			return nil, fmt.Errorf("unmarshal existing: %w", err)
		}
		if existing.PayloadHash != payloadHash {
			return nil, fmt.Errorf("integrity violation: event %s already anchored with different payload_hash", eventID)
		}
		return &existing, nil
	}

	// Validate prev_hash against current head
	head, err := c.getHead(ctx, tenantID)
	if err != nil {
		return nil, err
	}
	if prevHash != head.PayloadHash {
		return nil, fmt.Errorf("integrity violation: prev_hash %s does not match current head %s for tenant %s", prevHash, head.PayloadHash, tenantID)
	}

	ts, err := txTimestamp(ctx)
	if err != nil {
		return nil, err
	}
	txID := ctx.GetStub().GetTxID()

	record := &AuditRecord{
		EventID:     eventID,
		TenantID:    tenantID,
		PayloadHash: payloadHash,
		PrevHash:    prevHash,
		ChainIndex:  head.ChainIndex, // genesis = 0; subsequent = prev head's idx + 1 (below)
		Timestamp:   ts,
		TxID:        txID,
	}
	// On the very first record per tenant, head.ChainIndex == 0 and head.EventID == "" — the record is index 0.
	// On subsequent records, we increment.
	if head.EventID != "" {
		record.ChainIndex = head.ChainIndex + 1
	}

	recRaw, err := json.Marshal(record)
	if err != nil {
		return nil, err
	}
	if err := ctx.GetStub().PutState(recKey, recRaw); err != nil {
		return nil, fmt.Errorf("write record: %w", err)
	}

	// Update head
	newHead := &HeadState{
		TenantID:    tenantID,
		EventID:     eventID,
		PayloadHash: payloadHash,
		ChainIndex:  record.ChainIndex,
		UpdatedAt:   ts,
	}
	hk, err := headKey(ctx, tenantID)
	if err != nil {
		return nil, err
	}
	headRaw, err := json.Marshal(newHead)
	if err != nil {
		return nil, err
	}
	if err := ctx.GetStub().PutState(hk, headRaw); err != nil {
		return nil, fmt.Errorf("write head: %w", err)
	}

	return record, nil
}

// GetHash returns the on-chain record for a given event, or an error if not found.
func (c *LangLedgerContract) GetHash(
	ctx contractapi.TransactionContextInterface,
	tenantID string,
	eventID string,
) (*AuditRecord, error) {
	k, err := recordKey(ctx, tenantID, eventID)
	if err != nil {
		return nil, err
	}
	raw, err := ctx.GetStub().GetState(k)
	if err != nil {
		return nil, err
	}
	if raw == nil {
		return nil, fmt.Errorf("event %s not found for tenant %s", eventID, tenantID)
	}
	var rec AuditRecord
	if err := json.Unmarshal(raw, &rec); err != nil {
		return nil, err
	}
	return &rec, nil
}

// GetChainHead returns the current tip for a tenant.
func (c *LangLedgerContract) GetChainHead(
	ctx contractapi.TransactionContextInterface,
	tenantID string,
) (*HeadState, error) {
	return c.getHead(ctx, tenantID)
}

// VerifyHash returns a JSON-encoded result describing whether the on-chain
// stored hash matches expectedHash. Shape:
//
//	{"found": bool, "match": bool, "stored_hash": string|null, "expected": string}
func (c *LangLedgerContract) VerifyHash(
	ctx contractapi.TransactionContextInterface,
	tenantID string,
	eventID string,
	expectedHash string,
) (string, error) {
	rec, err := c.GetHash(ctx, tenantID, eventID)
	if err != nil {
		// Not found — return a structured response, not an error
		return fmt.Sprintf(`{"found":false,"match":false,"stored_hash":null,"expected":%q}`, expectedHash), nil
	}
	match := rec.PayloadHash == expectedHash
	return fmt.Sprintf(`{"found":true,"match":%t,"stored_hash":%q,"expected":%q}`, match, rec.PayloadHash, expectedHash), nil
}

func main() {
	cc, err := contractapi.NewChaincode(&LangLedgerContract{})
	if err != nil {
		log.Panicf("create chaincode: %v", err)
	}
	if err := cc.Start(); err != nil {
		log.Panicf("start chaincode: %v", err)
	}
}
