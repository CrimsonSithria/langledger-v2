export interface PublicLayerResult {
  valid: boolean;
  error: string | null;
}

export interface PublicAnchorReceipt {
  backend: string;
  transaction_id: string | null;
  block_number: number | null;
  sequence_number: number | null;
  consensus_timestamp: string | null;
}

export interface PublicVerifyResult {
  event_id: string;
  is_valid: boolean;
  chain_index: number;
  payload_hash: string;
  chain_hash: string;
  prev_chain_hash: string;
  layer_1_content: PublicLayerResult;
  layer_2_chain: PublicLayerResult;
  layer_3_anchor: PublicLayerResult | null;
  anchor_receipt: PublicAnchorReceipt | null;
  dev_mode: boolean;
  anchor_backend: string | null;
  verified_at: string;
  portal_share_url: string | null;
}

const BASE = import.meta.env.VITE_INGESTER_URL || "";

export async function publicVerify(
  eventId: string,
  signal?: AbortSignal,
): Promise<PublicVerifyResult> {
  const resp = await fetch(
    `${BASE}/public/verify/${encodeURIComponent(eventId)}`,
    { signal },
  );
  if (resp.status === 404) {
    throw new Error(
      "Event not found. Either the ID is wrong or it has not been ingested into this LangLedger instance.",
    );
  }
  if (resp.status === 429) {
    throw new Error("Rate-limited. Try again in a minute.");
  }
  if (!resp.ok) {
    const body = await resp.text();
    throw new Error(
      `Verification failed (HTTP ${resp.status}): ${body.slice(0, 200)}`,
    );
  }
  return resp.json();
}
