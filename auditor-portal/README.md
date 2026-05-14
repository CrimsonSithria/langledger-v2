# LangLedger — Auditor Portal

A public, no-login verification UI for LangLedger v2. An auditor or regulator
pastes an event ID at a public URL and sees a 3 / 4-layer integrity proof
WITHOUT any account.

The portal never sees the agent's prompts or responses — only the hashes, the
chain proof, and the on-chain anchor receipt, exactly what
`/public/verify/{event_id}` on the ingester returns.

## Layout

```
auditor-portal/
  src/
    pages/Home.tsx     # search box + landing page
    pages/Verify.tsx   # the 3/4-layer verification view
    api.ts             # single fetcher for /public/verify/{event_id}
    App.tsx            # routes
    main.tsx           # entry
    styles.css         # hand-written CSS, no framework
  index.html
  vite.config.ts       # /public proxy → localhost:8000 in dev
  Dockerfile           # multi-stage build → nginx
  nginx.conf           # SPA + /public proxy
```

## Development

```bash
pnpm install            # or npm install
cp .env.example .env    # set VITE_INGESTER_URL if you need
pnpm dev                # http://localhost:5173 → proxies /public → :8000
```

By default the dev server proxies `/public/*` to `http://localhost:8000`, so a
locally running ingester will work without any env config. Set
`VITE_INGESTER_URL` only when you want to point at a remote ingester from a
dev build.

## Production build

```bash
pnpm build              # → static dist/
pnpm preview            # serves the built dist/ locally
```

## Docker

```bash
docker build \
  --build-arg VITE_INGESTER_URL=https://ingester.example.com \
  -t langledger-auditor-portal .

docker run --rm -p 8080:80 \
  -e INGESTER_URL=https://ingester.example.com \
  langledger-auditor-portal
```

- `VITE_INGESTER_URL` is baked at build time and used by the SPA's `fetch`.
- `INGESTER_URL` is read at container start by nginx for the `/public/`
  reverse proxy fallback (useful if you'd rather not expose the ingester
  directly to the browser).

For most deployments you can leave `VITE_INGESTER_URL` empty and use the
nginx proxy — the SPA will then call same-origin `/public/...`.

## Deploy targets

Any static host works:

- **Vercel / Netlify / Cloudflare Pages** — set `VITE_INGESTER_URL` as a build
  env var, build command `pnpm build`, output `dist`.
- **Self-hosted nginx** — copy `dist/` to your webroot and add a `/public/`
  reverse proxy to your ingester (see `nginx.conf`).
- **Docker** — multi-stage image above.

## Verify locally with the SDK

Don't trust this portal — recompute the proof yourself:

```bash
pip install langledger
python -c "
from langledger import LangledgerClient
print(LangledgerClient(url='YOUR_INGESTER_URL').verify_event('EVENT_ID'))
"
```
