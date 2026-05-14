import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  PublicLayerResult,
  PublicVerifyResult,
  publicVerify,
} from "../api";

type Verdict =
  | { kind: "verified" }
  | { kind: "tampered"; reason: string }
  | { kind: "dev" }
  | { kind: "anchor_unavailable"; reason: string };

function verdictFor(r: PublicVerifyResult): Verdict {
  if (r.dev_mode) return { kind: "dev" };

  const l1Bad = !r.layer_1_content.valid;
  const l2Bad = !r.layer_2_chain.valid;
  const l3 = r.layer_3_anchor;
  const l3Unavailable =
    l3 != null &&
    !l3.valid &&
    typeof l3.error === "string" &&
    l3.error.toLowerCase().includes("unavailable");

  if (l1Bad || l2Bad) {
    const reasons = [
      l1Bad ? "content hash mismatch" : null,
      l2Bad ? "chain link mismatch" : null,
    ].filter(Boolean);
    return { kind: "tampered", reason: reasons.join(", ") };
  }

  if (l3Unavailable) {
    return {
      kind: "anchor_unavailable",
      reason: l3?.error ?? "anchor unavailable",
    };
  }

  if (l3 && !l3.valid) {
    return { kind: "tampered", reason: l3.error ?? "anchor mismatch" };
  }

  if (r.is_valid) return { kind: "verified" };

  return { kind: "tampered", reason: "unknown failure" };
}

function CopyButton({ value, label }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="copy-btn"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } catch {
          // ignore
        }
      }}
      aria-label={`Copy ${label ?? "value"}`}
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function LayerRow({
  index,
  title,
  description,
  result,
}: {
  index: number;
  title: string;
  description: string;
  result: PublicLayerResult | null | "na";
}) {
  let icon: string;
  let cls: string;
  let label: string;
  if (result === "na") {
    icon = "—";
    cls = "na";
    label = "Not applicable";
  } else if (result == null) {
    icon = "—";
    cls = "na";
    label = "Not checked";
  } else if (result.valid) {
    icon = "✓";
    cls = "valid";
    label = "Valid";
  } else {
    icon = "✗";
    cls = "invalid";
    label = "Failed";
  }

  return (
    <div className={`layer-row layer-${cls}`}>
      <div className="layer-icon" aria-hidden="true">
        {icon}
      </div>
      <div className="layer-body">
        <div className="layer-title">
          <span className="layer-index">Layer {index}</span>
          <span className="layer-name">{title}</span>
          <span className="layer-status" aria-label={label}>
            {label}
          </span>
        </div>
        <p className="layer-desc">{description}</p>
        {result && result !== "na" && result.error && (
          <p className="layer-error">Error: {result.error}</p>
        )}
      </div>
    </div>
  );
}

function HashRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="hash-row">
      <div className="hash-label">{label}</div>
      <code className="hash-value">{value}</code>
      <CopyButton value={value} label={label} />
    </div>
  );
}

export default function Verify() {
  const { eventId } = useParams<{ eventId: string }>();
  const [data, setData] = useState<PublicVerifyResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [showDetail, setShowDetail] = useState(true);

  useEffect(() => {
    if (!eventId) return;
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    setData(null);
    publicVerify(eventId, ctrl.signal)
      .then((res) => setData(res))
      .catch((e: unknown) => {
        if ((e as { name?: string }).name === "AbortError") return;
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => setLoading(false));
    return () => ctrl.abort();
  }, [eventId]);

  if (!eventId) {
    return (
      <section className="container">
        <p>
          Missing event ID. <Link to="/">Back to home</Link>.
        </p>
      </section>
    );
  }

  if (loading) {
    return (
      <section className="container">
        <div className="banner banner-loading">
          <h1>Verifying…</h1>
          <p>
            Recomputing hashes and querying the anchor backend for{" "}
            <code>{eventId}</code>.
          </p>
        </div>
      </section>
    );
  }

  if (error) {
    return (
      <section className="container">
        <div className="banner banner-invalid">
          <h1>Could not verify</h1>
          <p>{error}</p>
          <p>
            <Link to="/">&larr; Try another event ID</Link>
          </p>
        </div>
      </section>
    );
  }

  if (!data) return null;

  const verdict = verdictFor(data);
  let bannerClass = "banner-valid";
  let bannerTitle = "VERIFIED";
  let bannerIcon = "✓";
  let bannerSub = "All integrity layers passed.";
  if (verdict.kind === "tampered") {
    bannerClass = "banner-invalid";
    bannerTitle = "TAMPERED";
    bannerIcon = "✗";
    bannerSub = `Integrity check failed (${verdict.reason}). This record cannot be trusted.`;
  } else if (verdict.kind === "dev") {
    bannerClass = "banner-warn";
    bannerTitle = "DEV MODE";
    bannerIcon = "⚠";
    bannerSub =
      "Content and chain layers were verified, but this ingester has no on-chain anchor configured. Layer 3 was not checked.";
  } else if (verdict.kind === "anchor_unavailable") {
    bannerClass = "banner-warn";
    bannerTitle = "ANCHOR UNAVAILABLE";
    bannerIcon = "⚠";
    bannerSub =
      "Content and chain layers passed, but the on-chain anchor backend is temporarily unreachable. Try again shortly — this is not a verdict.";
  }

  const shareUrl = data.portal_share_url ?? window.location.href;

  return (
    <section className="container verify">
      <div className={`banner ${bannerClass}`}>
        <div className="banner-row">
          <div className="banner-icon" aria-hidden="true">
            {bannerIcon}
          </div>
          <div>
            <h1>{bannerTitle}</h1>
            <p>{bannerSub}</p>
          </div>
        </div>
        <dl className="banner-meta">
          <div>
            <dt>Event ID</dt>
            <dd>
              <code>{data.event_id}</code>
            </dd>
          </div>
          <div>
            <dt>Chain index</dt>
            <dd>#{data.chain_index}</dd>
          </div>
          <div>
            <dt>Verified at</dt>
            <dd>{new Date(data.verified_at).toLocaleString()}</dd>
          </div>
          {data.anchor_backend && (
            <div>
              <dt>Anchor backend</dt>
              <dd>{data.anchor_backend}</dd>
            </div>
          )}
        </dl>
      </div>

      <section className="panel">
        <h2>Per-layer detail</h2>
        <div className="layers">
          <LayerRow
            index={1}
            title="Content hash"
            description="The event's payload hashes to the value the server recorded."
            result={data.layer_1_content}
          />
          <LayerRow
            index={2}
            title="Chain link"
            description="This event correctly continues the previous chain entry."
            result={data.layer_2_chain}
          />
          <LayerRow
            index={3}
            title="On-chain anchor"
            description={
              data.anchor_backend
                ? `The hash matches what is stored on ${data.anchor_backend}.`
                : "On-chain anchor — not configured for this ingester (dev mode)."
            }
            result={data.dev_mode ? "na" : data.layer_3_anchor}
          />
          <LayerRow
            index={4}
            title="Public Merkle anchor"
            description="A public Merkle root will be published in Phase 6 so this portal is no longer a trust anchor."
            result="na"
          />
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>Cryptographic detail</h2>
          <button
            type="button"
            className="link-btn"
            onClick={() => setShowDetail((v) => !v)}
            aria-expanded={showDetail}
          >
            {showDetail ? "Hide" : "Show"}
          </button>
        </div>
        {showDetail && (
          <div className="detail">
            <HashRow label="event_id" value={data.event_id} />
            <HashRow
              label="chain_index"
              value={String(data.chain_index)}
            />
            <HashRow label="payload_hash" value={data.payload_hash} />
            <HashRow label="chain_hash" value={data.chain_hash} />
            <HashRow label="prev_chain_hash" value={data.prev_chain_hash} />
            {data.anchor_receipt && (
              <>
                <h3 className="detail-sub">Anchor receipt</h3>
                <HashRow
                  label="backend"
                  value={data.anchor_receipt.backend}
                />
                {data.anchor_receipt.transaction_id && (
                  <HashRow
                    label="transaction_id"
                    value={data.anchor_receipt.transaction_id}
                  />
                )}
                {data.anchor_receipt.block_number != null && (
                  <HashRow
                    label="block_number"
                    value={String(data.anchor_receipt.block_number)}
                  />
                )}
                {data.anchor_receipt.sequence_number != null && (
                  <HashRow
                    label="sequence_number"
                    value={String(data.anchor_receipt.sequence_number)}
                  />
                )}
                {data.anchor_receipt.consensus_timestamp && (
                  <HashRow
                    label="consensus_timestamp"
                    value={data.anchor_receipt.consensus_timestamp}
                  />
                )}
              </>
            )}
          </div>
        )}
      </section>

      <section className="panel">
        <h2>Share this verification</h2>
        <p className="muted">
          Anyone with this link can re-run the verification themselves.
        </p>
        <div className="share">
          <code className="share-url">{shareUrl}</code>
          <CopyButton value={shareUrl} label="permalink" />
        </div>
      </section>

      <section className="panel">
        <h2>Recompute locally</h2>
        <p className="muted">
          Don&rsquo;t trust this portal. Recompute the proof on your own
          machine with the open-source SDK:
        </p>
        <pre>
          <code>{`pip install langledger
python -c "
from langledger import LangledgerClient
print(LangledgerClient(url='YOUR_INGESTER_URL').verify_event('${data.event_id}'))
"`}</code>
        </pre>
        <p>
          <a
            href="https://github.com/CrimsonSithria/langledger-v2"
            target="_blank"
            rel="noreferrer"
          >
            github.com/CrimsonSithria/langledger-v2 &rarr;
          </a>
        </p>
      </section>
    </section>
  );
}
