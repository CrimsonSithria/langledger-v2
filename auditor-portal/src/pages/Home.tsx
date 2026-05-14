import { FormEvent, useState } from "react";
import { useNavigate } from "react-router-dom";

const SDK_SNIPPET = `pip install langledger
python -c "
from langledger import LangledgerClient
print(LangledgerClient(url='YOUR_INGESTER_URL').verify_event('EVENT_ID'))
"`;

export default function Home() {
  const navigate = useNavigate();
  const [eventId, setEventId] = useState("");
  const [error, setError] = useState<string | null>(null);

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    const trimmed = eventId.trim();
    if (!trimmed) {
      setError("Enter an event ID.");
      return;
    }
    setError(null);
    navigate(`/verify/${encodeURIComponent(trimmed)}`);
  };

  return (
    <section className="container home">
      <div className="hero">
        <h1>
          Verify an AI event.
          <br />
          <span className="hero-accent">No account required.</span>
        </h1>
        <p className="hero-sub">
          Anyone can verify the integrity of an AI agent&rsquo;s actions logged
          in LangLedger. Paste an event ID below. We will recompute the
          cryptographic chain, query the on-chain anchor (when configured), and
          tell you whether the record has been tampered with &mdash; without
          exposing any prompt or response content.
        </p>

        <form className="search-form" onSubmit={onSubmit}>
          <label htmlFor="event-id" className="sr-only">
            Event ID
          </label>
          <input
            id="event-id"
            type="text"
            placeholder="Paste an event ID (UUID)…"
            value={eventId}
            onChange={(e) => setEventId(e.target.value)}
            autoFocus
            autoComplete="off"
            spellCheck={false}
            aria-invalid={error ? "true" : "false"}
            aria-describedby={error ? "search-error" : undefined}
          />
          <button type="submit">Verify</button>
        </form>
        {error && (
          <p id="search-error" className="search-error" role="alert">
            {error}
          </p>
        )}

        <p className="trust">
          We never see the agent&rsquo;s prompts or responses. Only the hashes,
          the chain proof, and the blockchain anchor receipt. Verification is
          end-to-end deterministic &mdash; anyone can recompute it themselves
          with the open-source SDK.
        </p>
      </div>

      <div className="info-grid">
        <article className="info-card">
          <h2>How it works</h2>
          <ol>
            <li>
              <strong>Content hash.</strong> Each event payload is hashed
              (SHA-256) at ingest. We recompute that hash on demand.
            </li>
            <li>
              <strong>Chain link.</strong> Events form a tamper-evident hash
              chain. We confirm this event correctly continues the previous
              entry.
            </li>
            <li>
              <strong>On-chain anchor.</strong> The chain hash is anchored to a
              public blockchain (Hedera, Polygon, etc.) for non-repudiation.
            </li>
            <li>
              <strong>Public Merkle anchor</strong>{" "}
              <span className="muted">(Phase 6)</span>. A batch root will be
              published publicly so this portal isn&rsquo;t a trust anchor
              either.
            </li>
          </ol>
        </article>

        <article className="info-card">
          <h2>Verify locally with the SDK</h2>
          <p className="muted">
            Don&rsquo;t take our word for it. Recompute the proof on your
            machine.
          </p>
          <pre>
            <code>{SDK_SNIPPET}</code>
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
        </article>
      </div>
    </section>
  );
}
