# MintRisk — Solana token risk in one JSON call

`GET /api/mint-risk?mint=<SOLANA_MINT>` returns a single JSON verdict for any SPL token:

- mint / freeze authority, Token-2022 extensions (transfer hook, transfer fee, permanent delegate, ...)
- holder count, top-holders % of supply, deployer balance % and deployer mint history
- liquidity, FDV, organic activity score, DEX pairs
- flags with severity, risk score 0-100, tier

No account, no API key, no KYC.
Free: 2 calls / 10 min / IP, 10 / day.
Paid: 3 USDC on Base to `0x4D8719746878DADB2CFAc0517b23dcBd17C97aDb`, then
`GET /api/paid?mint=<MINT>&tx=0x<txhash>` — the server verifies the USDC transfer receipt on-chain and burns the hash.

Data: Solana public RPC, Jupiter lite API, DexScreener. Heuristic screen, not financial advice.

Run locally: `python3 server.py` (stdlib only, port 8791).
