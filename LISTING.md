# MintRisk — distribution copy

## One-liner
Solana token due diligence in one JSON call: mint/freeze authorities, top-holder concentration, dev holdings, liquidity, risk score 0-100. No signup, no KYC, pay 0.05 USDC on Base per report, or try it free (10/day). Also speaks x402 v2 (HTTP 402 + EIP-3009) so AI agents can pay per call automatically.

## Directory listing (short)
MintRisk API — GET one URL, get a structured risk report for any Solana SPL mint:
authorities, Token-2022 extensions, holder count, top-holders %, deployer holdings,
organic score, liquidity, DEX pairs, flags, 0-100 risk score + tier.
Free tier: 2 calls / 10 min / IP. Paid: 0.05 USDC on Base per report, tx hash is the ticket
(`/api/paid?mint=...&tx=0x...`), verified on-chain, no account.
HOST: see tunnel_url.txt

## Post (EN)
Every new Solana mint I check, I end up opening 4 tabs: Solscan for authorities, a holder
explorer for concentration, DexScreener for liquidity, and a deployer check. Then I still
have to eyeball it.

I packaged that into one GET that returns a single JSON verdict:

- mint / freeze authority + Token-2022 extensions (transfer hook, transfer fee, permanent delegate...)
- holder count, top-holders % of supply, deployer balance % and how many tokens that deployer already minted
- liquidity, fdv, organic activity score, DEX pairs
- flags with severity + risk score 0-100 and tier

No account, no KYC, no API key. Free: 10 calls/day. Paid: 0.05 USDC on Base per report, the
tx hash is the ticket — server checks the receipt on-chain and burns the hash.

<HOST>/api/mint-risk?mint=<MINT>

It is a heuristic screen built on public data, not a guarantee and not financial advice.
If you want a field I don't return, or bulk/subscription pricing, tell me and I'll add it.

## Post (VN)
Mỗi lần soi một token Solana mới tôi phải mở 4 tab: Solscan xem mint/freeze authority, chỗ
xem tập trung ví, DexScreener xem thanh khoản, rồi tự kiểm tra ví deployer. Xong vẫn phải tự
đọc rồi tự kết luận.

Tôi gói lại thành 1 lệnh GET, trả về 1 JSON duy nhất: quyền mint/freeze + extension của
Token-2022, số holder, % top holder, % deployer đang giữ và deployer đã mint bao nhiêu token,
thanh khoản, fdv, organic score, các cặp DEX, cờ rủi ro có mức độ, điểm rủi ro 0-100.

Không tài khoản, không KYC, không API key. Miễn phí 10 lượt/ngày. Trả 0.05 USDC trên Base cho
mỗi báo cáo — tx hash là vé, server kiểm tra receipt on-chain rồi đốt hash.

<HOST>/api/mint-risk?mint=<MINT>

Đây là bộ lọc heuristic từ dữ liệu công khai, không phải cam kết, không phải lời khuyên đầu tư.
Cần field khác hay mua gói bulk thì nhắn tôi, tôi thêm.

## DM / reply template (when someone asks for details)
Short version: "It's one GET: `<HOST>/api/mint-risk?mint=<MINT>` — free 10/day.
Returns authorities, top-holder %, deployer holdings, liquidity, flags, score 0-100.
Paid report is 0.05 USDC on Base to 0xfC9b2aDFa0105CB6B3DA8E5EFA51191a2458C008, then
`<HOST>/api/paid?mint=<MINT>&tx=<your tx>` — no signup. Want a specific field added? Say which
mint you're checking and I'll look."

## Honest status
No listing posted yet: needs a channel (GitHub account for x402/awesome-list PRs, or an X/Reddit
account to post from). Both are owner-gated.
