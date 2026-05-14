package main

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/hyperledger/fabric-chaincode-go/shimtest"
	"github.com/hyperledger/fabric-contract-api-go/contractapi"
	"github.com/stretchr/testify/assert"
)

// mockContext is a minimal TransactionContext backed by a MockStub.
// We use the real contractapi.TransactionContext and inject our MockStub.
func newContext(t *testing.T) (*contractapi.TransactionContext, *shimtest.MockStub) {
	t.Helper()
	stub := shimtest.NewMockStub("langledger", nil)
	stub.MockTransactionStart("tx-" + t.Name())
	ctx := new(contractapi.TransactionContext)
	ctx.SetStub(stub)
	return ctx, stub
}

const (
	tenantA   = "tenant-a"
	tenantB   = "tenant-b"
	eventOne  = "evt-1"
	eventTwo  = "evt-2"
	hashOne   = "1111111111111111111111111111111111111111111111111111111111111111"
	hashTwo   = "2222222222222222222222222222222222222222222222222222222222222222"
	hashThree = "3333333333333333333333333333333333333333333333333333333333333333"
)

func TestInitLedger_NoOp(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	err := cc.InitLedger(ctx)
	assert.NoError(t, err)
}

func TestStoreHash_GenesisFirstRecord(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	rec, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)
	assert.NotNil(t, rec)
	assert.Equal(t, eventOne, rec.EventID)
	assert.Equal(t, tenantA, rec.TenantID)
	assert.Equal(t, hashOne, rec.PayloadHash)
	assert.Equal(t, GenesisHash, rec.PrevHash)
	assert.Equal(t, uint64(0), rec.ChainIndex)
}

func TestStoreHash_ChainsIndexIncrements(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	r1, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)
	assert.Equal(t, uint64(0), r1.ChainIndex)

	r2, err := cc.StoreHash(ctx, tenantA, eventTwo, hashTwo, hashOne)
	assert.NoError(t, err)
	assert.Equal(t, uint64(1), r2.ChainIndex)
	assert.Equal(t, hashOne, r2.PrevHash)
}

func TestStoreHash_RejectsMismatchedPrev(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	_, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)

	// Wrong prev_hash for the second record
	_, err = cc.StoreHash(ctx, tenantA, eventTwo, hashTwo, hashThree)
	assert.Error(t, err)
	assert.True(t, strings.Contains(err.Error(), "integrity violation"))
}

func TestStoreHash_IdempotentOnSamePayload(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	r1, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)

	// Re-submit the same (tenant, event, hash) — must succeed and return existing.
	r2, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)
	assert.Equal(t, r1.EventID, r2.EventID)
	assert.Equal(t, r1.PayloadHash, r2.PayloadHash)
	assert.Equal(t, r1.ChainIndex, r2.ChainIndex)

	// Head should still be index 0 (no double-advance).
	head, err := cc.GetChainHead(ctx, tenantA)
	assert.NoError(t, err)
	assert.Equal(t, uint64(0), head.ChainIndex)
	assert.Equal(t, eventOne, head.EventID)
}

func TestStoreHash_RejectsResubmitWithDifferentHash(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	_, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)

	// Same event, different payload hash — integrity violation.
	_, err = cc.StoreHash(ctx, tenantA, eventOne, hashTwo, GenesisHash)
	assert.Error(t, err)
	assert.True(t, strings.Contains(err.Error(), "integrity violation"))
}

func TestGetHash_ReturnsStoredRecord(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	stored, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)

	got, err := cc.GetHash(ctx, tenantA, eventOne)
	assert.NoError(t, err)
	assert.Equal(t, stored.PayloadHash, got.PayloadHash)
	assert.Equal(t, stored.EventID, got.EventID)
	assert.Equal(t, stored.ChainIndex, got.ChainIndex)
}

func TestGetHash_NotFound(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	_, err := cc.GetHash(ctx, tenantA, "missing-event")
	assert.Error(t, err)
}

func TestGetChainHead_GenesisWhenEmpty(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	head, err := cc.GetChainHead(ctx, tenantA)
	assert.NoError(t, err)
	assert.Equal(t, GenesisHash, head.PayloadHash)
	assert.Equal(t, "", head.EventID)
	assert.Equal(t, uint64(0), head.ChainIndex)
}

func TestGetChainHead_AfterWrites(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	_, _ = cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	_, _ = cc.StoreHash(ctx, tenantA, eventTwo, hashTwo, hashOne)

	head, err := cc.GetChainHead(ctx, tenantA)
	assert.NoError(t, err)
	assert.Equal(t, eventTwo, head.EventID)
	assert.Equal(t, hashTwo, head.PayloadHash)
	assert.Equal(t, uint64(1), head.ChainIndex)
}

func TestPerTenantChainsAreIsolated(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	// Tenant A
	_, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)
	// Tenant B should also start at genesis — not blocked by tenant A's head.
	_, err = cc.StoreHash(ctx, tenantB, eventOne, hashTwo, GenesisHash)
	assert.NoError(t, err)

	headA, _ := cc.GetChainHead(ctx, tenantA)
	headB, _ := cc.GetChainHead(ctx, tenantB)
	assert.Equal(t, hashOne, headA.PayloadHash)
	assert.Equal(t, hashTwo, headB.PayloadHash)
}

func TestVerifyHash_Match(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	_, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)

	res, err := cc.VerifyHash(ctx, tenantA, eventOne, hashOne)
	assert.NoError(t, err)

	var parsed map[string]interface{}
	assert.NoError(t, json.Unmarshal([]byte(res), &parsed))
	assert.Equal(t, true, parsed["found"])
	assert.Equal(t, true, parsed["match"])
	assert.Equal(t, hashOne, parsed["stored_hash"])
}

func TestVerifyHash_Mismatch(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	_, err := cc.StoreHash(ctx, tenantA, eventOne, hashOne, GenesisHash)
	assert.NoError(t, err)

	res, err := cc.VerifyHash(ctx, tenantA, eventOne, hashTwo)
	assert.NoError(t, err)

	var parsed map[string]interface{}
	assert.NoError(t, json.Unmarshal([]byte(res), &parsed))
	assert.Equal(t, true, parsed["found"])
	assert.Equal(t, false, parsed["match"])
	assert.Equal(t, hashOne, parsed["stored_hash"])
}

func TestVerifyHash_NotFound(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}
	res, err := cc.VerifyHash(ctx, tenantA, "missing-event", hashOne)
	assert.NoError(t, err)

	var parsed map[string]interface{}
	assert.NoError(t, json.Unmarshal([]byte(res), &parsed))
	assert.Equal(t, false, parsed["found"])
	assert.Equal(t, false, parsed["match"])
	assert.Nil(t, parsed["stored_hash"])
}

func TestStoreHash_RejectsBadInput(t *testing.T) {
	ctx, stub := newContext(t)
	defer stub.MockTransactionEnd("tx-" + t.Name())

	cc := &LangLedgerContract{}

	// Empty strings
	_, err := cc.StoreHash(ctx, "", eventOne, hashOne, GenesisHash)
	assert.Error(t, err)
	_, err = cc.StoreHash(ctx, tenantA, "", hashOne, GenesisHash)
	assert.Error(t, err)

	// Wrong length
	_, err = cc.StoreHash(ctx, tenantA, eventOne, "deadbeef", GenesisHash)
	assert.Error(t, err)
	_, err = cc.StoreHash(ctx, tenantA, eventOne, hashOne, "deadbeef")
	assert.Error(t, err)
}
