# MintRisk — Solana token risk in one JSON call

`GET /api/mint-risk?mint=<SOLANA_MINT>` returns a single JSON verdict for any SPL token:

- mint / freeze authority, Token-2022 extensions (transfer hook, transfer fee, permanent delegate, ...)
- holder count, top-holders % of supply, deployer balance % and deployer mint history
- liquidity, FDV, organic activity score, DEX pairs
- flags with severity, risk score 0-100, tier

No account, no API key, no KYC.
Free: 2 calls / 10 min / IP, 10 / day.
Paid: 0.02 USDC on Base, two ways:

**x402 v2 (for AI agents, automatic):** call the endpoint without payment → `402` with `PAYMENT-REQUIRED`
(base64 JSON: `eip155:8453`, USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913`, `amount` `50000`, `payTo` our wallet).
Retry the same URL with `PAYMENT-SIGNATURE: <base64 PaymentPayload>` (EIP-3009 authorization signed by the buyer).
We verify + settle via the PayAI facilitator (`https://facilitator.payai.network`) and return the report with a
`PAYMENT-RESPONSE` header containing the settlement tx. No API key, no signup, any x402 v2 client works.
Facilitator can be overridden with `X402_FACILITATOR` (Radius `https://facilitator.radiustech.xyz` also works, no fee).
The 402 response carries a `bazaar` discovery extension so x402 Bazaar directories can index the endpoint.

Live endpoint (stable, Tailscale Funnel): `https://mintrisk.tailb50df0.ts.net`
Landing page: https://indieeduck.github.io/mintrisk/

**Manual:** send the USDC transfer, then
`GET /api/paid?mint=<MINT>&tx=0x<txhash>` — the server verifies the USDC transfer receipt on-chain and burns the hash.


## Cheaper endpoints (x402 only, no free tier, 0.005 USDC each)

- `GET /api/risk?mint=<MINT>` — compact report: score, tier, flags, authorities, holder count, top-holders %, market.
- `GET /api/holders?mint=<MINT>` — holder count, top-holder %, deployer holdings, flags, score.
- `GET /api/liquidity?mint=<MINT>` — liquidity USD, FDV, market cap, 24h volume, organic score, DEX pairs.
- `GET /api/dev?mint=<MINT>` — deployer address, holdings %, mint history, flags, score.
- `GET /api/authority?mint=<MINT>` — mint/freeze authority, Token-2022 extensions, flags, score.

Both return `402` with a `PAYMENT-REQUIRED` header (`amount` `10000` atomic USDC) until paid via
`PAYMENT-SIGNATURE`, same x402 v2 flow and facilitator as above. Listed in `/.well-known/x402`, `/openapi.json` and `/llms.txt`.

Data: Solana public RPC, Jupiter lite API, DexScreener. Heuristic screen, not financial advice.

Run locally: `python3 server.py` (stdlib only, port 8791). `./run.sh` restarts it and re-exposes it at the stable URL via Tailscale Funnel.
