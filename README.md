# MintRisk — Solana token risk JSON, paid per call

[![MintRisk MCP connector](https://glama.ai/mcp/connectors/io.github.indieeduck/mintrisk/badges/score.svg)](https://glama.ai/mcp/connectors/io.github.indieeduck/mintrisk) [![Checked by Settled: seller record](https://settled.tools/badge/seller/0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008.svg)](https://settled.tools/s/0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008)

Seller record (claimed, Seller Watch active): https://settled.tools/s/0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008

Live: **https://mintrisk.netlify.app** (Netlify proxy in front of the local server; `public_base.txt`).
Port: 8791. Stdlib only (`python3 server.py`), no dependencies, no API keys.

## Endpoints
- `GET /` landing, `GET /healthz`
- `GET /api/mint-risk?mint=<MINT>` — full report. Free tier: 2 calls / 10 min / IP, 10 / day.
  After that: **0.005 USDC** on Base via x402 v2 (`PAYMENT-SIGNATURE` header, EIP-3009 `exact` scheme).
- Slices at **0.001 USDC** each: `/api/risk`, `/api/holders`, `/api/liquidity`, `/api/dev`, `/api/authority`
- Legacy receipt path: `GET /api/paid?mint=<MINT>&tx=0x<BASE_TX>` (verifies a USDC Transfer receipt, burns the hash)
- Machine-readable: `/openapi.json`, `/.well-known/x402`, `/llms.txt`, `/mcp.json`

## MCP
- Endpoint: `https://mintrisk.netlify.app/mcp` (Streamable HTTP, JSON-RPC)
- Tool: `mint_risk` with args `{mint, slice: full|risk|holders|liquidity|dev|authority}`
- `tools/call` for a full report on the free tier returns data; once the free tier is used it returns payment terms (x402).
- Connector listing: https://glama.ai/mcp/connectors/io.github.indieeduck/mintrisk
- Glimind readiness: **100/100 grade A**, verified operator — https://glimind.com/server/mcp-registry%2Fio.github.indieeduck%2Fmintrisk
  [![MCP server status](https://glimind.com/badge/mcp-registry%2Fio.github.indieeduck%2Fmintrisk.svg)](https://glimind.com/server/mcp-registry%2Fio.github.indieeduck%2Fmintrisk?ref=badge)

## Where it is listed
- PayAI Bazaar discovery (all 6 endpoints: `/api/mint-risk` and the five slices)
- gold-402: [MCP servers](https://github.com/Haustorium12/gold-402/blob/main/directory/mcp-servers.md) and [APIs](https://github.com/Haustorium12/gold-402/blob/main/directory/apis.md)
- [awesome-mcp-servers (Sagargupta16)](https://github.com/Sagargupta16/awesome-mcp-servers) — Finance
- [TensorBlock MCP Index](https://www.tensorblock.co/mcp/servers/mintrisk-netlify-app-2bb6e7c8) — Finance & Crypto (PR #14647 merged 02/01/2027)
- 402index.io, x402scan, x402-trust (verified provider), Stoa, Glama, Glimind, AgentServiceRanking

## Payment
- Networks: Base (`eip155:8453`) and Solana mainnet (`solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp`). Every 402 `accepts` array lists both.
- Base: USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` → pay to `0xfC9b2aDFa0105CB6B3DA8E5EFA51191a2458C008`
- Solana: USDC `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` → pay to `BKkiUb59rTc6UoJgQWfGnynPLEe2kDP8vwDr43VHu54g` (ATA `wXhsk5c3VsoDdTFMYweH5sPH7Uc7hdzXDR4AkZ9vU2o`)
- Facilitator: `https://facilitator.payai.network` (override with `X402_FACILITATOR`).
- Refund-safe: settlement happens only after the analysis is produced.

## Data sources (all free, no key)
- Solana public RPC — mint account: authorities, supply, program, Token-2022 extensions
- Jupiter lite API — holders count, top-holders %, dev balance/mints, liquidity, organic score, verification
- DexScreener — DEX pairs context

## Scoring
Heuristic 0-100 from authorities, Token-2022 extensions, top-holder concentration, dev holdings,
organic activity, liquidity, holder count. Mature verified tokens (>$1M liquidity, >5k holders)
get authority flags downgraded to `info` (centralization, not rug pattern).

## Ops
`./run.sh` restarts the server (and funnel if needed) using `public_base.txt`.
`state/used_tx.json` = burned payment hashes. Rate-limit state and the 3-minute report cache are in-process (reset on restart).
Operator: indieeduck — contact inviduck@proton.me
