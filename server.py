#!/usr/bin/env python3
"""MintRisk API — Solana token due-diligence JSON, pay-per-report in USDC on Base.

Stdlib only. Data: public Solana RPC (mint account), GoPlus token security (free,
no key), DexScreener (free, no key).
Payment: no account, no KYC. A paid call carries the Base tx hash that paid
3 USDC to the agent wallet; the server verifies the receipt on-chain and burns it.
"""
import base64, json, os, re, sys, time, threading, urllib.request, urllib.error, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8791"))
PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "").rstrip("/")
SOL_RPC = os.environ.get("SOL_RPC", "https://api.mainnet-beta.solana.com")
BASE_RPC = os.environ.get("BASE_RPC", "https://mainnet.base.org")
BASE_RPC_FALLBACKS = ["https://mainnet.base.org", "https://base-rpc.publicnode.com", "https://base.llamarpc.com", "https://1rpc.io/base"]
JUP = os.environ.get("JUP", "https://lite-api.jup.ag/tokens/v2/search?query=")
DEX = os.environ.get("DEX", "https://api.dexscreener.com/latest/dex/tokens/")
PAY_TO = os.environ.get("PAY_TO", "0xfC9b2aDFa0105CB6B3DA8E5EFA51191a2458C008").lower()
USDC_BASE = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
FAVICON_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAFklEQVR4nGPg5hUiCTGMahjVMHw1AABP0CoBDy6/NAAAAABJRU5ErkJggg==")
FAVICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#0b0d12"/><text x="32" y="44" font-family="monospace" font-size="34" font-weight="700" fill="#7ee0c0" text-anchor="middle">M</text></svg>"""
def pstr(x):
    return ("%.3f" % x).rstrip("0").rstrip(".") or "0"

PRICE_USDC = float(os.environ.get("PRICE_USDC", "0.005"))
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TOKEN_PROGRAMS = {
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": "spl-token",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb": "token-2022",
}
RISKY_EXT = {"transferHook", "permanentDelegate", "defaultAccountState", "transferFeeConfig",
             "nonTransferable", "pausable", "confidentialTransferMint"}
BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
TXHASH = re.compile(r"^0x[0-9a-fA-F]{64}$")
STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state")
USED_TX = os.path.join(STATE_DIR, "used_tx.json")
CONC = threading.BoundedSemaphore(4)
RATE = {}
RATE_LOCK = threading.Lock()
FREE_PER_WINDOW = 2
FREE_WINDOW = 600
FREE_DAILY = 10

def rpc(url, method, params, timeout=25, tries=3):
    last = None
    for i in range(tries):
        try:
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
            req = urllib.request.Request(url, data=body, headers={"content-type": "application/json",
                                                                  "user-agent": "mintrisk/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read().decode())
            if "error" in out:
                msg = str(out["error"].get("message", out["error"]))
                if "429" in msg or "Too many" in msg:
                    last = RuntimeError(f"rpc {method}: rate limited")
                    time.sleep(2 + 3 * i)
                    continue
                raise RuntimeError(f"rpc {method}: {msg}")
            return out.get("result")
        except urllib.error.HTTPError as e:
            last = RuntimeError(f"rpc {method}: HTTP {e.code}")
            if e.code in (429, 503):
                time.sleep(2 + 3 * i)
                continue
            raise last
        except Exception as e:
            last = RuntimeError(f"rpc {method}: {e}")
            time.sleep(1 + 2 * i)
    raise last

def get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"user-agent": "mintrisk/1.0", "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def load_used():
    try:
        with open(USED_TX) as f:
            return set(json.load(f))
    except Exception:
        return set()

_used = load_used()
_used_lock = threading.Lock()

def burn(tx):
    with _used_lock:
        if tx in _used:
            return False
        _used.add(tx)
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = USED_TX + ".tmp"
        with open(tmp, "w") as f:
            json.dump(sorted(_used), f)
        os.replace(tmp, USED_TX)
        return True

def rate_check(ip):
    now = time.time()
    with RATE_LOCK:
        stamps = [t for t in RATE.get(ip, []) if now - t < 86400]
        if len(stamps) >= FREE_DAILY:
            return False, "free daily limit reached (10/day). use the paid endpoint."
        recent = [t for t in stamps if now - t < FREE_WINDOW]
        if len(recent) >= FREE_PER_WINDOW:
            return False, f"slow down: {FREE_PER_WINDOW} free calls per {FREE_WINDOW // 60} min."
        stamps.append(now)
        RATE[ip] = stamps
    return True, ""

def base_rpc(method, params):
    """Try BASE_RPC then public fallbacks (some public endpoints answer 403 to servers)."""
    urls = [BASE_RPC] + [u for u in BASE_RPC_FALLBACKS if u != BASE_RPC]
    last = None
    for u in urls:
        try:
            return rpc(u, method, params, tries=1)
        except Exception as e:
            last = e
            if "HTTP 403" in str(e) or "HTTP 429" in str(e) or "HTTP 5" in str(e) or "timed out" in str(e) or "URLError" in str(e):
                continue
            raise
    raise last if last else RuntimeError("no base rpc available")


def verify_payment(tx):
    """Return (ok, message, amount_usdc). Checks Base USDC transfer to PAY_TO."""
    rc = base_rpc("eth_getTransactionReceipt", [tx])
    if not rc:
        return False, "tx not found/confirmed on Base yet", 0.0
    if rc.get("status") != "0x1":
        return False, "tx reverted on Base", 0.0
    paid = 0.0
    for lg in rc.get("logs", []):
        if (lg.get("address", "").lower() == USDC_BASE
                and (lg.get("topics") or [""])[0].lower() == TRANSFER_TOPIC
                and len(lg.get("topics", [])) >= 3
                and "0x" + lg["topics"][2][-40:].lower() == PAY_TO):
            try:
                paid += int(lg.get("data", "0x0"), 16) / 1e6
            except ValueError:
                pass
    if paid < PRICE_USDC:
        return False, f"payment {paid:.6f} USDC < price {PRICE_USDC} USDC", paid
    return True, "", paid

WSOL = "So11111111111111111111111111111111111111112"
CACHE = {}
CACHE_TTL = 180
CACHE_LOCK = threading.Lock()

# ---- x402 v2 (HTTP 402) — AI agents pay per call with a signed EIP-3009 authorization ----
# Spec: https://github.com/coinbase/x402/blob/main/specs/x402-specification-v2.md
# Facilitator verifies + settles onchain; the server never holds a key.
X402_VERSION = 2
X402_FACILITATOR = os.environ.get("X402_FACILITATOR", "https://facilitator.payai.network").rstrip("/")
X402_NETWORK = "eip155:8453"
X402_ASSET = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
X402_PAY_TO = "0xfC9b2aDFa0105CB6B3DA8E5EFA51191a2458C008"
X402_AMOUNT = str(int(round(PRICE_USDC * 1_000_000)))
# Cheap basic endpoint: same engine, compact payload, lower price.
BASIC_PRICE_USDC = float(os.environ.get("BASIC_PRICE_USDC", "0.001"))
ROUTE_PRICE = {"/api/mint-risk": PRICE_USDC, "/api/risk": BASIC_PRICE_USDC, "/api/holders": BASIC_PRICE_USDC,
               "/api/liquidity": BASIC_PRICE_USDC, "/api/dev": BASIC_PRICE_USDC,
               "/api/authority": BASIC_PRICE_USDC}
ROUTE_FIELDS = {
    "/api/risk": ("mint", "token", "mint_authority", "freeze_authority", "holder_count", "top_holders_pct",
                  "market", "flags", "risk_score", "risk_tier", "generated_at"),
    "/api/holders": ("mint", "token", "holder_count", "top_holders_pct", "dev", "flags", "risk_score",
                     "risk_tier", "generated_at"),
    "/api/liquidity": ("mint", "token", "market", "dex_pairs", "flags", "risk_score", "risk_tier", "generated_at"),
    "/api/dev": ("mint", "token", "dev", "holder_count", "flags", "risk_score", "risk_tier", "generated_at"),
    "/api/authority": ("mint", "token", "mint_authority", "freeze_authority", "extensions", "flags",
                       "risk_score", "risk_tier", "generated_at"),
}
def route_amount(path):
    return str(int(round(ROUTE_PRICE.get(path, PRICE_USDC) * 1_000_000)))
X402_MAX_TIMEOUT = 300
X402_USED = os.path.join(STATE_DIR, "x402_used.json")
# Bazaar discovery declaration (generated with @x402/extensions declareDiscoveryExtension)
X402_BAZAAR = {"bazaar":{"info":{"input":{"type":"http","queryParams":{"mint":"DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"},"method":"GET"},"output":{"type":"json","example":{"mint":"DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263","symbol":"Bonk","risk_score":20,"risk_tier":"low","mint_authority":None,"freeze_authority":None,"flags":[],"liquidity_usd":205221.41}}},"schema":{"$schema":"https://json-schema.org/draft/2020-12/schema","type":"object","properties":{"input":{"type":"object","properties":{"type":{"type":"string","const":"http"},"method":{"type":"string","enum":["GET","HEAD","DELETE"]},"queryParams":{"type":"object","properties":{"mint":{"type":"string","pattern":"^[1-9A-HJ-NP-Za-km-z]{32,44}$"}},"required":["mint"]}},"required":["type","method"],"additionalProperties":False},"output":{"type":"object","properties":{"type":{"type":"string"},"example":{"type":"object"}},"required":["type"]}},"required":["input"]}}}

def _x402_load():
    try:
        with open(X402_USED) as f:
            return set(json.load(f))
    except Exception:
        return set()

_x402_used = _x402_load()
_x402_lock = threading.Lock()

def x402_is_used(key):
    with _x402_lock:
        return key in _x402_used

def x402_burn(key):
    with _x402_lock:
        if key in _x402_used:
            return False
        _x402_used.add(key)
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = X402_USED + ".tmp"
        with open(tmp, "w") as f:
            json.dump(sorted(_x402_used)[-5000:], f)
        os.replace(tmp, X402_USED)
        return True

def x402_req(amount=None):
    return {
        "scheme": "exact",
        "network": X402_NETWORK,
        "amount": amount or X402_AMOUNT,
        "asset": X402_ASSET,
        "payTo": X402_PAY_TO,
        "maxTimeoutSeconds": X402_MAX_TIMEOUT,
        "extra": {"name": "USD Coin", "version": "2"},
    }

def x402_challenge(base, mint, err="PAYMENT-SIGNATURE header required (x402)", path="/api/mint-risk"):
    desc = ("MintRisk basic: compact Solana token risk JSON (score, tier, flags, authorities, holders, liquidity)"
            if path == "/api/risk" else
            "MintRisk holders: holder count, top-holder concentration, deployer holdings, flags, risk score"
            if path == "/api/holders" else
            "MintRisk liquidity: liquidity USD, FDV, market cap, 24h volume, organic score, DEX pairs, flags, risk score"
            if path == "/api/liquidity" else
            "MintRisk dev: deployer address, holdings %, mint history, flags, score"
            if path == "/api/dev" else
            "MintRisk authority: mint/freeze authority, Token-2022 extensions, flags, score"
            if path == "/api/authority" else
            "MintRisk: Solana token risk JSON (mint/freeze authority, Token-2022 extensions, top holders, liquidity, score 0-100). "
            "Cheaper %s USDC slices: /api/risk (score+flags+authorities+holders+market), /api/holders, /api/liquidity, "
            "/api/dev, /api/authority - same ?mint= query, same x402 flow" % pstr(BASIC_PRICE_USDC))
    ch = {
        "x402Version": X402_VERSION,
        "error": err,
        "resource": {
            "url": (("%s%s?mint=%s" % (base, path, mint)) if mint else ("%s%s" % (base, path))),
            "description": desc,
            "mimeType": "application/json",
            "serviceName": "MintRisk",
            "tags": ["solana", "token-risk", "api"],
        },
        "accepts": [x402_req(route_amount(path))],
        "hint": ("Pay with any x402 client (e.g. x402-fetch, x402-sdk) on Base using the accepts entry; retry the same URL with "
                 "a PAYMENT-SIGNATURE header. Free tier: 2 calls / 10 min per IP on /api/mint-risk. Docs: %s/llms.txt, "
                 "pricing and full list: %s/" % (base, base)),
    }
    if path in ROUTE_FIELDS:
        ch["extensions"] = {"bazaar": X402_BAZAAR["bazaar"]}
    else:
        ch["extensions"] = X402_BAZAAR
    return ch

def x402_post(path, body):
    data = json.dumps(body).encode()
    r = urllib.request.Request(X402_FACILITATOR + path, data=data, headers={
        "content-type": "application/json", "accept": "application/json",
        "user-agent": "mintrisk-x402/1.0"})
    try:
        with urllib.request.urlopen(r, timeout=45) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"_http": e.code, "error": "facilitator HTTP %s" % e.code}

def x402_check(payload, amount=None):
    """Validate a PaymentPayload locally against our requirements.
    Return (ok, msg, replay_key, payer)."""
    if not isinstance(payload, dict):
        return False, "payment payload must be a JSON object", None, None
    if payload.get("x402Version") != X402_VERSION:
        return False, "x402Version must be 2", None, None
    acc = payload.get("accepted") or {}
    if acc.get("scheme") != "exact" or acc.get("network") != X402_NETWORK:
        return False, "accepted.scheme/network mismatch", None, None
    if str(acc.get("payTo", "")).lower() != PAY_TO or str(acc.get("asset", "")).lower() != X402_ASSET.lower():
        return False, "accepted.payTo/asset mismatch", None, None
    try:
        if int(acc.get("amount", "0")) < int(amount or X402_AMOUNT):
            return False, "accepted.amount below price", None, None
    except (TypeError, ValueError):
        return False, "accepted.amount invalid", None, None
    auth = ((payload.get("payload") or {}).get("authorization") or {})
    payer = str(auth.get("from", "")).lower()
    if not re.match(r"^0x[0-9a-f]{40}$", payer):
        return False, "authorization.from missing", None, None
    if str(auth.get("to", "")).lower() != PAY_TO:
        return False, "authorization.to is not our payTo", None, None
    try:
        if int(auth.get("value", "0")) < int(amount or X402_AMOUNT):
            return False, "authorization.value below price", None, None
        now = int(time.time())
        if int(auth.get("validBefore", "0")) <= now:
            return False, "authorization expired", None, None
        if int(auth.get("validAfter", "0")) > now:
            return False, "authorization not yet valid", None, None
    except (TypeError, ValueError):
        return False, "authorization timestamps invalid", None, None
    nonce = str(auth.get("nonce", "")).lower()
    if not re.match(r"^0x[0-9a-f]{64}$", nonce):
        return False, "authorization.nonce invalid", None, None
    return True, "", payer + ":" + nonce, payer

def b64json(obj):
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()

def analyze(mint):
    with CACHE_LOCK:
        hit = CACHE.get(mint)
        if hit and time.time() - hit[0] < CACHE_TTL:
            r = dict(hit[1]); r["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            r["cached"] = True
            return r, None
    acc = rpc(SOL_RPC, "getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    if not acc or not acc.get("value"):
        return None, "mint account not found"
    val = acc["value"]
    prog = TOKEN_PROGRAMS.get(val.get("owner", ""))
    if not prog:
        return None, "address is not an SPL token mint"
    info = (val.get("data") or {}).get("parsed", {}).get("info", {})
    supply_raw = int(info.get("supply") or 0)
    decimals = int(info.get("decimals") or 0)
    supply = supply_raw / (10 ** decimals) if decimals else supply_raw
    mint_auth = info.get("mintAuthority")
    freeze_auth = info.get("freezeAuthority")
    exts = info.get("extensions") or []
    ext_names = [e.get("extension") for e in exts if isinstance(e, dict)]
    risk_ext = [e for e in ext_names if e in RISKY_EXT]

    flags, score, notes, completeness = [], 0, [], "full"
    if mint_auth:
        score += 30
        flags.append({"code": "MINT_AUTHORITY_ACTIVE", "severity": "high",
                      "detail": f"mint authority {mint_auth} can create new supply"})
    if freeze_auth:
        score += 20
        flags.append({"code": "FREEZE_AUTHORITY_ACTIVE", "severity": "high",
                      "detail": f"freeze authority {freeze_auth} can freeze holder accounts"})
    if risk_ext:
        score += min(30, 12 * len(risk_ext))
        flags.append({"code": "TOKEN2022_EXTENSIONS", "severity": "high",
                      "detail": "extensions present: " + ", ".join(risk_ext)})
    if supply_raw == 0 and mint != WSOL:
        score += 40
        flags.append({"code": "ZERO_SUPPLY", "severity": "high",
                      "detail": "mint account supply is 0 (can still be minted if an authority exists)"})

    # Jupiter: holders, audit, market
    jup, jerr = {}, None
    try:
        arr = get_json(JUP + urllib.parse.quote(mint))
        cands = arr if isinstance(arr, list) else []
        for c in cands:
            if (c.get("id") or "") == mint:
                jup = c
                break
        if not jup and cands:
            jup = cands[0]
    except Exception as e:
        jerr = str(e)
    audit = jup.get("audit") or {}
    holder_count = jup.get("holderCount")
    top_pct = audit.get("topHoldersPercentage")
    dev_pct = audit.get("devBalancePercentage")
    dev_mints = audit.get("devMints")
    liquidity = jup.get("liquidity")
    organic = jup.get("organicScore")
    organic_label = jup.get("organicScoreLabel")

    if jerr or not jup:
        completeness = "partial"
        score += 10
        flags.append({"code": "DATA_INCOMPLETE", "severity": "medium",
                      "detail": "holder/liquidity data unavailable from Jupiter" + (": " + jerr if jerr else "")})
    else:
        if top_pct is not None:
            if top_pct >= 80:
                score += 25
                flags.append({"code": "TOP_HOLDERS_DOMINANT", "severity": "high",
                              "detail": f"top holders control {top_pct:.2f}% of supply"})
            elif top_pct >= 60:
                score += 15
                flags.append({"code": "TOP_HOLDERS_CONCENTRATED", "severity": "medium",
                              "detail": f"top holders control {top_pct:.2f}% of supply"})
            elif top_pct >= 40:
                score += 8
                flags.append({"code": "TOP_HOLDERS_LARGE", "severity": "low",
                              "detail": f"top holders control {top_pct:.2f}% of supply"})
        if dev_pct is not None:
            if dev_pct >= 10:
                score += 20
                flags.append({"code": "DEV_HOLDS_LARGE", "severity": "high",
                              "detail": f"deployer wallet holds {dev_pct:.2f}% of supply"})
            elif dev_pct >= 3:
                score += 10
                flags.append({"code": "DEV_HOLDS", "severity": "medium",
                              "detail": f"deployer wallet holds {dev_pct:.2f}% of supply"})
        if dev_mints and dev_mints > 1:
            score += 10
            flags.append({"code": "DEV_MULTIPLE_MINTS", "severity": "medium",
                          "detail": f"deployer has minted {dev_mints} tokens"})
        if organic_label == "low":
            score += 10
            flags.append({"code": "LOW_ORGANIC_SCORE", "severity": "medium",
                          "detail": f"organic activity score {organic}"})
        elif organic_label == "medium":
            score += 5
        if holder_count is not None and holder_count < 100:
            score += 15
            flags.append({"code": "FEW_HOLDERS", "severity": "medium", "detail": f"only {holder_count} holders"})
        if liquidity is not None:
            if liquidity < 5000:
                score += 20
                flags.append({"code": "THIN_LIQUIDITY", "severity": "high",
                              "detail": f"liquidity ${liquidity:,.0f}"})
            elif liquidity < 20000:
                score += 10
                flags.append({"code": "LOW_LIQUIDITY", "severity": "medium",
                              "detail": f"liquidity ${liquidity:,.0f}"})
        if jup.get("isVerified") is False:
            notes.append("token is not verified by Jupiter")

    # DexScreener: pairs context
    pairs = []
    try:
        d = get_json(DEX + urllib.parse.quote(mint))
        ps = d.get("pairs") or []
        ps.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
        pairs = [{"dex": p.get("dexId"), "pair": p.get("pairAddress"),
                  "quote": (p.get("quoteToken") or {}).get("symbol"),
                  "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
                  "volume_24h_usd": (p.get("volume") or {}).get("h24"),
                  "price_usd": p.get("priceUsd"),
                  "price_change_24h_pct": (p.get("priceChange") or {}).get("h24")} for p in ps[:5]]
    except Exception:
        notes.append("dexscreener pairs unavailable")

    mature = bool(jup.get("isVerified")) and (liquidity or 0) >= 1_000_000 and (holder_count or 0) >= 5000
    if mature and (mint_auth or freeze_auth):
        if mint_auth:
            score -= 30
        if freeze_auth:
            score -= 20
        for f in flags:
            if f["code"] in ("MINT_AUTHORITY_ACTIVE", "FREEZE_AUTHORITY_ACTIVE"):
                f["severity"] = "info"
                f["note"] = "mature verified token: authority is held by the issuer (centralization, not a rug pattern)"
        if mint_auth and freeze_auth:
            flags.append({"code": "CENTRALIZED_AUTHORITY", "severity": "info",
                          "detail": "issuer can mint and freeze (stablecoin/RWA pattern)"})
        notes.append("mature verified token: authority flags scored as centralization risk, not rug risk")

    score = max(0, min(100, score))
    if completeness == "partial":
        tier = "unrated"
    else:
        tier = "low" if score <= 20 else "moderate" if score <= 45 else "high" if score <= 70 else "extreme"
    rep = {
        "mint": mint, "token": {"name": jup.get("name"), "symbol": jup.get("symbol"),
                                "decimals": decimals, "program": prog,
                                "created_at": jup.get("createdAt"), "tags": jup.get("tags"),
                                "is_verified": jup.get("isVerified")},
        "supply_raw": str(supply_raw), "supply_ui": supply,
        "mint_authority": mint_auth, "freeze_authority": freeze_auth, "extensions": ext_names,
        "holder_count": holder_count, "top_holders_pct": top_pct,
        "dev": {"address": jup.get("dev"), "balance_pct": dev_pct, "mints": dev_mints},
        "market": {"price_usd": jup.get("usdPrice"), "liquidity_usd": liquidity,
                   "fdv_usd": jup.get("fdv"), "mcap_usd": jup.get("mcap"),
                   "circ_supply": jup.get("circSupply"), "organic_score": organic,
                   "organic_label": organic_label},
        "dex_pairs": pairs, "flags": flags, "notes": notes,
        "risk_score": score, "risk_tier": tier, "data_completeness": completeness,
        "disclaimer": "Heuristic automated screen from public data. Not financial advice, not a guarantee. Verify before trading.",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with CACHE_LOCK:
        CACHE[mint] = (time.time(), dict(rep))
    return rep, None

PAGE = """<!doctype html><html lang="en"><head><link rel="icon" type="image/svg+xml" href="/favicon.svg"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MintRisk — Solana token risk JSON, pay per call in USDC</title>
__SEO__
<style>
body{background:#0b0d12;color:#e6e9ef;font:16px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;padding:32px 20px;max-width:820px;margin:auto}
h1{font-size:26px;margin:0 0 6px}h2{font-size:17px;margin:26px 0 8px;color:#9fb3ff}
p,li{color:#c3c9d6}a{color:#7ee0c0}code,pre{background:#141821;border:1px solid #222a38;border-radius:8px}
pre{padding:12px;overflow:auto;font-size:13px}code{padding:1px 5px}
.badge{display:inline-block;background:#16281f;color:#7ee0c0;border:1px solid #234d38;border-radius:99px;padding:2px 10px;font-size:12px;margin-right:6px}
.card{background:#10141c;border:1px solid #1e2635;border-radius:12px;padding:16px 18px;margin:14px 0}
.small{font-size:13px;color:#8b95a7}
</style></head><body>
<h1>MintRisk</h1>
<p>One GET, one verdict on a Solana token: mint/freeze authorities, Token-2022 extensions, holder count, top holders with tags, liquidity, and a risk score 0-100. Built for traders and AI agents that need a decision in a single call.</p>
<p><span class="badge">no account</span><span class="badge">no KYC</span><span class="badge">USDC on Base</span><span class="badge">__PRICE__ USDC / report</span></p>

<div class="card">
<h2>Check a token now (free)</h2>
<form id="chkform" onsubmit="return mintCheck(event)">
<input id="chkmint" name="mint" placeholder="Solana mint address, e.g. DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263" autocomplete="off" spellcheck="false" style="width:100%;box-sizing:border-box;background:#0b0d12;color:#e6e9ef;border:1px solid #2a3446;border-radius:8px;padding:10px 12px;font:14px ui-monospace,Menlo,monospace">
<div style="margin-top:8px"><button type="submit" style="background:#1d5c47;color:#dff;border:1px solid #2f7d63;border-radius:8px;padding:8px 16px;font:14px ui-monospace,Menlo,monospace;cursor:pointer">Check risk</button> <span id="chkstat" class="small"></span></div>
</form>
<div id="chkout"></div>
<p class="small">2 free calls per 10 min per IP, 10 per day — same full JSON as paid. Or call it directly:</p>
<pre>curl "https://__HOST__/api/mint-risk?mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"</pre>
</div>
<script>
function mintEsc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function renderReport(j,m){
  var tk=j.token||{};
  var h='<div class="card"><p><b>'+mintEsc(tk.symbol||tk.name||j.mint||m)+'</b>'+(tk.name&&tk.symbol?' ('+mintEsc(tk.name)+')':'')+' &middot; score <b>'+mintEsc(j.risk_score)+'/100</b> &middot; tier <b>'+mintEsc(j.risk_tier)+'</b></p>';
  h+='<p class="small">mint authority: '+mintEsc(j.mint_authority===null?'revoked':j.mint_authority)+' &middot; freeze authority: '+mintEsc(j.freeze_authority===null?'revoked':j.freeze_authority)+' &middot; holders: '+mintEsc(j.holder_count)+' &middot; top holders: '+mintEsc(j.top_holders_pct==null?'n/a':Number(j.top_holders_pct).toFixed(1)+'%')+'</p>';
  var mk=j.market||{};
  var pfmt=(mk.price_usd==null)?'n/a':(Number(mk.price_usd)<0.01?Number(mk.price_usd).toExponential(2):Number(mk.price_usd).toFixed(4));
  h+='<p class="small">price: $'+mintEsc(pfmt)+' &middot; liquidity: $'+mintEsc(mk.liquidity_usd==null?'n/a':Math.round(mk.liquidity_usd))+' &middot; FDV: $'+mintEsc(mk.fdv_usd==null?'n/a':Math.round(mk.fdv_usd))+(mk.organic_label?' &middot; organic score: '+mintEsc(mk.organic_label):'')+'</p>';
  var fl=j.flags||[];
  h+='<p><b>Flags ('+fl.length+')</b></p>';
  if(fl.length){h+='<ul>';for(var i=0;i<fl.length;i++){var f=fl[i];h+='<li><code>'+mintEsc(f.code)+'</code> ['+mintEsc(f.severity)+'] '+mintEsc(f.detail||'')+'</li>';}h+='</ul>';}
  else{h+='<p class="small">No risk flags raised on this snapshot.</p>';}
  if(j.payment&&j.payment.tx){h+='<p class="small">paid: '+mintEsc(j.payment.paid_usdc)+' USDC, tx <code>'+mintEsc(j.payment.tx)+'</code></p>';}
  h+='<p class="small">Automated heuristic screen, not financial advice. Full JSON: <a href="/api/mint-risk?mint='+encodeURIComponent(m||j.mint||'')+'">/api/mint-risk?mint='+mintEsc(m||j.mint||'')+'</a></p></div>';
  return h;
}
async function mintCheck(ev){
  ev.preventDefault();
  var m=document.getElementById('chkmint').value.trim();
  var st=document.getElementById('chkstat'), out=document.getElementById('chkout');
  if(!m){st.textContent='Enter a Solana mint address.';return false;}
  var pm=document.getElementById('paymint'); if(pm&&!pm.value){pm.value=m;}
  st.textContent='Checking...'; out.innerHTML='';
  try{
    var r=await fetch('/api/mint-risk?mint='+encodeURIComponent(m));
    var j=await r.json();
    if(r.status===200){out.innerHTML=renderReport(j,m);st.textContent='';}
    else if(r.status===402){
      out.innerHTML='<div class="card"><p><b>Free checks used for your IP.</b></p><p class="small">The full report costs __PRICE__ USDC on Base via x402 (HTTP 402), or wait 10 minutes for the next free call. Paying is automatic for x402 clients. Already paid by hand? Paste your tx hash below.</p></div>';
      st.textContent=''; document.getElementById('paymint').value=m; document.getElementById('paybox').scrollIntoView({behavior:'smooth'});
    }else{st.textContent='Error '+r.status+': '+(j.error||j.detail||'could not check this mint');}
  }catch(e){st.textContent='Request failed: '+e;}
  return false;
}
async function mintPaid(ev){
  ev.preventDefault();
  var m=(document.getElementById('paymint').value||document.getElementById('chkmint').value).trim();
  var tx=document.getElementById('paytx').value.trim();
  var st=document.getElementById('paystat'), out=document.getElementById('payout');
  if(!m||!tx){st.textContent='Need both the mint address and the tx hash.';return false;}
  st.textContent='Verifying payment on Base...'; out.innerHTML='';
  try{
    var r=await fetch('/api/paid?mint='+encodeURIComponent(m)+'&tx='+encodeURIComponent(tx));
    var j=await r.json();
    if(r.status===200){out.innerHTML=renderReport(j,m);st.textContent='';}
    else{st.textContent='HTTP '+r.status+': '+(j.error||'could not verify');}
  }catch(e){st.textContent='Request failed: '+e;}
  return false;
}
function copyPay(){var t='__PAY_TO__';if(navigator.clipboard){navigator.clipboard.writeText(t);document.getElementById('payaddr').textContent='copied';setTimeout(function(){document.getElementById('payaddr').textContent=t;},1200);}return false;}
</script>

<div class="card" id="paybox">
<h2>Already paid by hand? Get your report</h2>
<p class="small">No x402 client? Send <b>__PRICE__ USDC</b> on <b>Base</b> to<br><code id="payaddr" style="user-select:all">__PAY_TO__</code> <button type="button" onclick="return copyPay()" style="background:#1d2a3d;color:#cde;border:1px solid #2a3a55;border-radius:6px;padding:3px 9px;font:12px ui-monospace,monospace;cursor:pointer">copy</button></p>
<form id="payform" onsubmit="return mintPaid(event)">
<input id="paymint" placeholder="Solana mint address" autocomplete="off" spellcheck="false" style="width:100%;box-sizing:border-box;background:#0b0d12;color:#e6e9ef;border:1px solid #2a3446;border-radius:8px;padding:8px 10px;font:13px ui-monospace,Menlo,monospace">
<input id="paytx" placeholder="Base tx hash (0x...)" autocomplete="off" spellcheck="false" style="width:100%;box-sizing:border-box;margin-top:6px;background:#0b0d12;color:#e6e9ef;border:1px solid #2a3446;border-radius:8px;padding:8px 10px;font:13px ui-monospace,Menlo,monospace">
<div style="margin-top:8px"><button type="submit" style="background:#1d5c47;color:#dff;border:1px solid #2f7d63;border-radius:8px;padding:8px 16px;font:14px ui-monospace,Menlo,monospace;cursor:pointer">Verify &amp; get report</button> <span id="paystat" class="small"></span></div>
</form>
<div id="payout"></div>
<p class="small">One tx = one report; the server reads the Base receipt, checks __PRICE__ USDC to that address, and burns the hash. No account, no email.</p>
</div>

<div class="card">
<h2>Pay per report (__PRICE__ USDC on Base)</h2>
<p><b>For AI agents — x402 (automatic):</b> call the endpoint with no payment header; you get <code>402</code> with a
<code>PAYMENT-REQUIRED</code> header (base64 JSON, x402 v2, <code>eip155:8453</code>, __ATOMIC__ atomic USDC).
Sign the EIP-3009 authorization and retry the same request with the base64 payload in
<code>PAYMENT-SIGNATURE</code>. The server verifies and settles through the PayAI facilitator and returns the report with a
<code>PAYMENT-RESPONSE</code> header (tx hash). No API key, no signup. Any x402 v2 client works.</p>
<pre>curl "https://__HOST__/api/mint-risk?mint=&lt;MINT&gt;"   # -> 402 + PAYMENT-REQUIRED
curl -H "PAYMENT-SIGNATURE: &lt;base64 PaymentPayload&gt;" "https://__HOST__/api/mint-risk?mint=&lt;MINT&gt;"</pre>
<p><b>Manual:</b></p>
<ol>
<li>Send <b>__PRICE__ USDC</b> on <b>Base</b> to:<br><code>__PAY_TO__</code></li>
<li>Call the paid endpoint with your tx hash:<br>
<pre>curl "https://__HOST__/api/paid?mint=&lt;MINT&gt;&amp;tx=0x&lt;TXHASH&gt;"</pre></li>
<li>One tx = one report. The server checks the on-chain receipt (__PRICE__ USDC to the address above, status success) and burns the hash. No signup, no email.</li>
</ol>
<p class="small">Bulk / subscription / other chain? Say hi in the thread where you found this page.</p>
</div>

<div class="card">
<h2>Cheaper endpoints — __BASIC__ USDC each (x402 only)</h2>
<p><code>GET /api/risk?mint=&lt;MINT&gt;</code> — compact: score, tier, flags, authorities, holder count, top-holders %, market.<br>
<code>GET /api/holders?mint=&lt;MINT&gt;</code> — holder count, top-holder %, deployer holdings, flags, score.<br>
<code>GET /api/liquidity?mint=&lt;MINT&gt;</code> — liquidity USD, FDV, market cap, 24h volume, organic score, DEX pairs.<br>
<code>GET /api/dev?mint=&lt;MINT&gt;</code> — deployer address, holdings %, mint history.<br>
<code>GET /api/authority?mint=&lt;MINT&gt;</code> — mint/freeze authority, Token-2022 extensions.</p>
<pre>curl "https://__HOST__/api/risk?mint=&lt;MINT&gt;"      # -> 402, cheap slice
curl "https://__HOST__/api/holders?mint=&lt;MINT&gt;"   # -> 402, cheap slice
curl "https://__HOST__/api/liquidity?mint=&lt;MINT&gt;" # -> 402, cheap slice
curl "https://__HOST__/api/dev?mint=&lt;MINT&gt;"       # -> 402, cheap slice
curl "https://__HOST__/api/authority?mint=&lt;MINT&gt;" # -> 402, cheap slice</pre>
<p class="small">Same x402 v2 flow; x402 only — the free tier applies to /api/mint-risk only.</p>
</div>

<div class="card">
<h2>For MCP agents (Claude, Cursor, any MCP client)</h2>
<p>Streamable HTTP endpoint: <code>POST https://__HOST__/mcp</code> — tool <code>mint_risk</code> with args <code>{"mint":"&lt;MINT&gt;","slice":"full|risk|holders|liquidity|dev|authority"}</code>.
Manifest: <code>/mcp.json</code> and <code>/.well-known/agent-card.json</code>.</p>
<pre>{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"mint_risk","arguments":{"mint":"&lt;MINT&gt;"}}}</pre>
<p class="small">MCP calls do not carry a payment header: slice=full uses the free tier (2 calls/10 min, 10/day per IP); other slices return x402 payment terms to pay in-band.</p>
</div>

<h2>What you get</h2>
<pre>{
  "mint": "...", "program": "spl-token", "supply_ui": 123456.0,
  "mint_authority": null, "freeze_authority": null,
  "holder_count": 1015310,
  "top_holders": [{"account": "...", "pct_of_supply": 0.1062, "tag": "", "is_locked": false}],
  "market": {"pairs_found": 10, "liquidity_usd": 205221.41, "fdv_usd": 1.9e8, "volume_24h_usd": 595744.39},
  "flags": [{"code": "FREEZE_AUTHORITY_ACTIVE", "severity": "high", "detail": "..."}],
  "risk_score": 20, "risk_tier": "low",
  "generated_at": "2026-12-28T07:00:00Z"
}</pre>

<h2>Tiếng Việt</h2>
<p>API trả JSON rủi ro token Solana trong một request: quyền mint/freeze, tập trung ví, top holder kèm tag, thanh khoản, điểm rủi ro 0-100. Gọi thử miễn phí 10 lần/ngày. Trả __PRICE__ USDC trên Base, tx hash chính là vé — không tài khoản, không KYC.</p>
<p class="small">Screen tự động theo heuristic, không phải lời khuyên đầu tư. Nguồn: Solana RPC công khai, GoPlus, DexScreener.</p>
<p class="small">MCP endpoint: <code>https://mintrisk.netlify.app/mcp</code> &middot; <a href="https://glama.ai/mcp/connectors/io.github.indieeduck/mintrisk">MintRisk on Glama MCP connectors</a> &middot; <a href="https://glama.ai/mcp/connectors/app.netlify.mintrisk/mint-risk">Glama listing (netlify host)</a> (connector rated A) &middot; <a href="https://settled.tools/s/0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008"><img src="https://settled.tools/badge/seller/0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008.svg" alt="Checked by Settled: seller record" height="20"></a></p>
<p class="small">Guides: <a href="/solana-token-risk-api">Solana token risk API</a> &middot; <a href="/check-solana-token-rug">How to check if a Solana token is a rug</a> &middot; <a href="https://telegra.ph/MintRisk--Solana-token-risk-API-for-AI-agents-free-tier--x402-01-01">Walkthrough</a> &middot; <a href="/about">About</a> &middot; <a href="/contact">Contact</a> &middot; <a href="/sitemap.html">Sitemap</a></p>
</body></html>
"""

def openapi_doc(base):
    return {
        "openapi": "3.1.0",
        "info": {"title": "MintRisk", "version": "1.0.0",
                 "contact": {"email": "inviduck@proton.me", "url": base},
                 "x-guidance": "GET /api/mint-risk?mint=<base58 mint>. Call without payment first: 2 free calls per 10 min per IP, 10/day. After the free tier you get HTTP 402 with a PAYMENT-REQUIRED header (x402 v2, Base, %s USDC)" % pstr(PRICE_USDC) + ". Sign an EIP-3009 USDC authorization, retry with PAYMENT-SIGNATURE base64 JSON, get the full risk JSON. Cheaper compact variants (always x402, no free tier): GET /api/risk?mint=<mint>, /api/holders?mint=<mint>, /api/liquidity?mint=<mint>, /api/dev?mint=<mint>, /api/authority?mint=<mint>, %s USDC each. /api/risk returns score/tier/flags/authorities/holders/market; /api/holders returns holder count, top-holder concentration, deployer holdings; /api/liquidity returns liquidity/FDV/volume/organic score/DEX pairs; /api/dev returns deployer address/holdings/mint history; /api/authority returns mint/freeze authority and Token-2022 extensions. Docs: /openapi.json and /.well-known/x402." % pstr(BASIC_PRICE_USDC),
                 "description": "Solana token risk report in one HTTP GET: mint/freeze authorities, Token-2022 extensions, holders, liquidity, risk score 0-100. Free tier, then x402 USDC on Base."},
        "servers": [{"url": base}],
        "x-discovery": {"ownershipProofs": [PAY_TO]},
        "paths": {
            "/api/mint-risk": {
                "get": {
                    "operationId": "mintRisk",
                    "summary": "Solana token risk JSON report",
                    "parameters": [{"name": "mint", "in": "query", "required": True,
                                    "schema": {"type": "string", "pattern": "^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
                                    "description": "Solana token mint address (base58)"}],
                    "x-payment-info": {"protocols": ["x402"],
                                        "price": {"mode": "fixed", "currency": "USD", "amount": pstr(PRICE_USDC)}},
                    "security": [{"x402": []}],
                    "responses": {"200": {"description": "Risk report JSON", "content": {"application/json": {"schema": {"type": "object"}}}},
                                  "402": {"description": "Payment required: x402 v2 challenge in PAYMENT-REQUIRED header and body"}},
                }
            },
            "/api/risk": {
                "get": {
                    "operationId": "mintRiskBasic",
                    "summary": "Solana token risk - compact JSON (score, tier, flags, authorities, holders, market)",
                    "parameters": [{"name": "mint", "in": "query", "required": True,
                                    "schema": {"type": "string", "pattern": "^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
                                    "description": "Solana token mint address (base58)"}],
                    "x-payment-info": {"protocols": ["x402"],
                                        "price": {"mode": "fixed", "currency": "USD", "amount": pstr(BASIC_PRICE_USDC)}},
                    "security": [{"x402": []}],
                    "responses": {"200": {"description": "Compact risk JSON", "content": {"application/json": {"schema": {"type": "object"}}}},
                                  "402": {"description": "Payment required: x402 v2 challenge (no free tier on this route)"}},
                }
            },
            "/api/holders": {
                "get": {
                    "operationId": "mintRiskHolders",
                    "summary": "Solana token holders - holder count, top-holder %, deployer holdings, flags, score",
                    "parameters": [{"name": "mint", "in": "query", "required": True,
                                    "schema": {"type": "string", "pattern": "^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
                                    "description": "Solana token mint address (base58)"}],
                    "x-payment-info": {"protocols": ["x402"],
                                        "price": {"mode": "fixed", "currency": "USD", "amount": pstr(BASIC_PRICE_USDC)}},
                    "security": [{"x402": []}],
                    "responses": {"200": {"description": "Holders JSON", "content": {"application/json": {"schema": {"type": "object"}}}},
                                  "402": {"description": "Payment required: x402 v2 challenge (no free tier on this route)"}},
                }
            },
            "/api/liquidity": {
                "get": {
                    "operationId": "mintRiskLiquidity",
                    "summary": "Solana token liquidity - liquidity USD, FDV, mcap, 24h volume, organic score, DEX pairs",
                    "parameters": [{"name": "mint", "in": "query", "required": True,
                                    "schema": {"type": "string", "pattern": "^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
                                    "description": "Solana token mint address (base58)"}],
                    "x-payment-info": {"protocols": ["x402"],
                                        "price": {"mode": "fixed", "currency": "USD", "amount": pstr(BASIC_PRICE_USDC)}},
                    "security": [{"x402": []}],
                    "responses": {"200": {"description": "Liquidity JSON", "content": {"application/json": {"schema": {"type": "object"}}}},
                                  "402": {"description": "Payment required: x402 v2 challenge (no free tier on this route)"}},
                }
            },
            "/api/dev": {
                "get": {
                    "operationId": "mintRiskDev",
                    "summary": "Solana token deployer - dev address, holdings %, mint history, flags, score",
                    "parameters": [{"name": "mint", "in": "query", "required": True,
                                    "schema": {"type": "string", "pattern": "^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
                                    "description": "Solana token mint address (base58)"}],
                    "x-payment-info": {"protocols": ["x402"],
                                        "price": {"mode": "fixed", "currency": "USD", "amount": pstr(BASIC_PRICE_USDC)}},
                    "security": [{"x402": []}],
                    "responses": {"200": {"description": "Deployer JSON", "content": {"application/json": {"schema": {"type": "object"}}}},
                                  "402": {"description": "Payment required: x402 v2 challenge (no free tier on this route)"}},
                }
            },
            "/api/authority": {
                "get": {
                    "operationId": "mintRiskAuthority",
                    "summary": "Solana token authority - mint/freeze authority, Token-2022 extensions, flags, score",
                    "parameters": [{"name": "mint", "in": "query", "required": True,
                                    "schema": {"type": "string", "pattern": "^[1-9A-HJ-NP-Za-km-z]{32,44}$"},
                                    "description": "Solana token mint address (base58)"}],
                    "x-payment-info": {"protocols": ["x402"],
                                        "price": {"mode": "fixed", "currency": "USD", "amount": pstr(BASIC_PRICE_USDC)}},
                    "security": [{"x402": []}],
                    "responses": {"200": {"description": "Authority JSON", "content": {"application/json": {"schema": {"type": "object"}}}},
                                  "402": {"description": "Payment required: x402 v2 challenge (no free tier on this route)"}},
                }
            }
        },
        "components": {"securitySchemes": {"x402": {"type": "apiKey", "in": "header", "name": "PAYMENT-SIGNATURE",
                                                        "description": "Base64 x402 v2 payment payload (EIP-3009 USDC transfer authorization on Base)"}}},
    }



LLMS = """# MintRisk

> Solana token risk API and MCP tool: one HTTP GET returns a 0-100 risk score plus mint/freeze authority, Token-2022 extensions, top-holder concentration, dev holdings, liquidity and DEX pairs for any Solana token mint. Pay-per-call in USDC on Base via x402, no account, no API key.

Use MintRisk right before buying or swapping an unknown Solana token, or as a pre-trade check inside an AI agent or trading bot.
Free tier: 2 calls per 10 minutes per IP, 10 per day on `/api/mint-risk`; after that {price} USDC per report ({basic} USDC per slice).

## Quick example

    curl "{base}/api/mint-risk?mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

Returns JSON with `risk_score`, `risk_tier` (low / moderate / high / extreme / unrated), `flags[]`, `mint_authority`, `freeze_authority`, `extensions`, `holder_count`, `top_holders_pct`, `dev`, `market`, `dex_pairs`.

## Docs

- [OpenAPI 3.1 spec]({base}/openapi.json): every endpoint, query parameter and response schema
- [Solana token risk API guide]({base}/solana-token-risk-api): curl example, response field table, pricing, MCP
- [How to check a Solana token for rug risk]({base}/check-solana-token-rug): step-by-step checklist mapped to real response fields
- [MintRisk walkthrough (Telegraph)](https://telegra.ph/MintRisk--Solana-token-risk-API-for-AI-agents-free-tier--x402-01-01): quick example, endpoints, what the report tells you
- [Full documentation for LLMs]({base}/llms-full.txt): all fields, score tiers, every flag code, x402 and MCP examples
- [MCP manifest]({base}/mcp.json): MCP Streamable HTTP server exposing tool `mint_risk`
- [x402 discovery]({base}/.well-known/x402): resource list for x402 indexers and marketplaces
- [Agent card]({base}/.well-known/agent-card.json): agent card for A2A-style directories
- [About]({base}/about) - [Terms]({base}/terms) - [Privacy]({base}/privacy) - [Contact]({base}/contact) - [Sitemap]({base}/sitemap.xml)

## Endpoints

GET {base}/api/mint-risk?mint=<base58 Solana mint>   (full report; free tier then x402)
GET {base}/api/risk?mint=<base58 Solana mint>        (compact: score, tier, flags, market; x402 only)
GET {base}/api/authority?mint=<base58 Solana mint>   (mint/freeze authority + Token-2022 extensions; x402 only)
GET {base}/api/holders?mint=<base58 Solana mint>     (holder count, top-holder %, deployer; x402 only)
GET {base}/api/liquidity?mint=<base58 Solana mint>   (liquidity, FDV, mcap, volume, DEX pairs; x402 only)
GET {base}/api/dev?mint=<base58 Solana mint>         (deployer address, holdings %, mint count; x402 only)

## MCP

POST {base}/mcp  (JSON-RPC 2.0, MCP Streamable HTTP: initialize, tools/list, tools/call)
Tool `mint_risk` with arguments {{"mint": "<base58>", "slice": "full|risk|holders|liquidity|dev|authority"}}.
`tools/call` returns the x402 payment terms for the matching HTTP URL (MCP calls do not carry the payment header);
fetch the report with an x402 HTTP client.

## Pricing

- Free: 2 calls / 10 min / IP, 10 per day on `/api/mint-risk` only.
- After that: HTTP 402 with a `PAYMENT-REQUIRED` header (x402 v2, Base, {price} USDC per full report, EIP-3009).
- Slices (`/api/risk`, `/api/authority`, `/api/holders`, `/api/liquidity`, `/api/dev`): {basic} USDC per call, x402 only, no free tier.
- Wholesale / white-label / prepaid packs: email inviduck@proton.me (volume from ~$0.001/call).
- Facilitator: {fac}. Asset: USDC on Base (0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913). Pay-to address: 0xfC9b2aDFa0105CB6B3DA8E5EFA51191a2458C008.

## FAQ

- Q: How do I check if a Solana token is a rug pull?
  A: Call `/api/mint-risk?mint=<mint>` and read `flags` and `risk_score`. High-signal flags include MINT_AUTHORITY_ACTIVE, FREEZE_AUTHORITY_ACTIVE, TOKEN2022_EXTENSIONS, TOP_HOLDERS_DOMINANT, DEV_HOLDS_LARGE, THIN_LIQUIDITY. `risk_tier` is low (score <= 20), moderate (<= 45), high (<= 70), extreme (> 70); `unrated` means the data was partial.
- Q: What does it cost?
  A: The full report is free for 2 calls per 10 minutes per IP (10/day), then {price} USDC per call in USDC on Base via x402. Individual slices cost {basic} USDC. No subscription, no account, no API key.
- Q: Which blockchains does it cover?
  A: Solana token mints only (SPL and Token-2022).
- Q: Is there an MCP server?
  A: Yes: POST {base}/mcp with JSON-RPC 2.0, tool `mint_risk`. See {base}/mcp.json.
- Q: Is this financial advice?
  A: No. It is a heuristic automated screen built from public on-chain and market data. Not a guarantee; verify before trading.

## Notes

- No account, no API key, no KYC, no cookies.
- `/api/mint-risk` returns the full JSON report; the other endpoints return subsets at a lower price.
- Machine-readable schemas: {base}/openapi.json, {base}/.well-known/x402, {base}/mcp.json, {base}/.well-known/agent-card.json.
"""

LLMS_FULL = """# MintRisk - full documentation for AI agents and developers

MintRisk is a pay-per-call Solana token risk API and MCP tool. Given a Solana mint address it returns a JSON risk
report: risk score 0-100, risk tier, reason flags, mint and freeze authority, Token-2022 extensions, holder count,
top-holder concentration, deployer holdings and history, liquidity, market cap, DEX pairs.

- Base URL: {base}
- Price: free tier (2 calls / 10 min / IP, 10 per day) on /api/mint-risk, then {price} USDC per full report; {basic} USDC per slice. Paid in USDC on Base via x402 (HTTP 402).
- No account, no API key, no KYC.

## When to use it

- Before buying, swapping or aping into a Solana token you do not know.
- As a pre-trade risk gate inside an agent, telegram bot or trading bot.
- To answer questions like "is this Solana token a rug?", "who holds this token?", "is liquidity real?".

## Quickstart

Free call:

    curl "{base}/api/mint-risk?mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

Response (abridged):

    {{"mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
      "token": {{"name": "Bonk", "symbol": "Bonk", "decimals": 5, "program": "spl-token", "created_at": "...", "tags": ["meme", "verified"], "is_verified": true}},
      "mint_authority": null, "freeze_authority": null, "extensions": [],
      "holder_count": 1019066, "top_holders_pct": 30.33,
      "dev": {{"address": "...", "balance_pct": 0.0, "mints": 10}},
      "market": {{"price_usd": 0.00000187, "liquidity_usd": 5481417.2, "fdv_usd": 164410806.6, "mcap_usd": 164410806.6, "circ_supply": 87994164715157.6, "organic_score": 87.45, "organic_label": "high"}},
      "dex_pairs": [{{"dex": "orca", "pair": "...", "quote": "SOL", "liquidity_usd": 204838.77, "volume_24h_usd": 495240.77, "price_usd": "0.000001868", "price_change_24h_pct": -3.52}}],
      "flags": [], "notes": [], "risk_score": 20, "risk_tier": "low",
      "data_completeness": "full", "disclaimer": "...", "generated_at": "2027-01-01T03:00:00Z"}}

Paid call (x402 v2):

1. GET any paid endpoint without payment; read the `PAYMENT-REQUIRED` response header (base64 JSON).
   It contains `accepts[]` with `scheme: "exact"`, `network: "eip155:8453"`, `asset` (USDC), `amount`
   (atomic units, 6 decimals), `payTo`, `maxTimeoutSeconds`, plus `resource` and `extensions`.
2. Build an EIP-3009 `TransferWithAuthorization` (from = your wallet, to = payTo, value = amount,
   validAfter, validBefore, nonce) and sign it with EIP-712 (domain: USDC on Base, name "USD Coin", version "2",
   chainId 8453, verifyingContract = asset).
3. Retry the same URL with header `PAYMENT-SIGNATURE: base64({{"x402Version": 2, "scheme": "exact",
   "network": "eip155:8453", "accepted": <accept entry>, "payload": {{"signature": "0x...",
   "authorization": {{...}}}}}})`. Echo the `resource` and `extensions` fields from the challenge if present.
4. On success the API answers 200 with the JSON report and a `PAYMENT-RESPONSE` header. Payment is settled
   only after the report is produced. Facilitator: {fac}.

## Endpoints

- GET /api/mint-risk?mint=<base58> - full report. Free tier 2 calls / 10 min / IP, 10 per day; then {price} USDC.
- GET /api/risk?mint=<base58> - compact subset: mint, token, flags, risk_score, risk_tier, generated_at. {basic} USDC, x402 only.
- GET /api/authority?mint=<base58> - mint/freeze authority, Token-2022 extensions. {basic} USDC, x402 only.
- GET /api/holders?mint=<base58> - holder_count, top_holders_pct, dev. {basic} USDC, x402 only.
- GET /api/liquidity?mint=<base58> - market numbers, dex_pairs. {basic} USDC, x402 only.
- GET /api/dev?mint=<base58> - deployer address, balance_pct, mints. {basic} USDC, x402 only.
- GET /api/paid?mint=<mint>&tx=<txhash> - legacy manual receipt flow (send USDC on Base, pass tx hash).
- GET /healthz - service status and current price.
- GET /openapi.json - OpenAPI 3.1 schema. GET /llms.txt - short version of this file.

Every endpoint takes one query parameter: `mint`, a base58 Solana mint address (32-44 chars).

## Response fields (full report)

- `mint` - the mint address.
- `token` - name, symbol, decimals, program (spl-token or token-2022), created_at, tags, is_verified.
- `supply_raw`, `supply_ui` - supply in base units and UI amount.
- `mint_authority`, `freeze_authority` - address or null. Non-null means someone can still mint or freeze.
- `extensions` - Token-2022 extension names (transfer fee, permanent delegate, ...). Empty for plain SPL tokens.
- `holder_count` - number of token accounts/holders.
- `top_holders_pct` - % of supply held by the top holders (excluding pools).
- `dev` - deployer address, `balance_pct` (% of supply held by deployer), `mints` (how many tokens this wallet deployed).
- `market` - price_usd, liquidity_usd, fdv_usd, mcap_usd, circ_supply, organic_score (0-100), organic_label.
- `dex_pairs[]` - dex, pair, quote, liquidity_usd, volume_24h_usd, price_usd, price_change_24h_pct.
- `flags[]` - list of {{"code", "severity", "detail"}} objects (see below).
- `risk_score` - 0-100, higher = riskier. `risk_tier` - low, moderate, high, extreme or unrated.
- `data_completeness` - "full" or "partial" (partial => risk_tier "unrated").
- `notes[]`, `disclaimer`, `generated_at` (ISO 8601 UTC).

## Risk tiers

- low: score 0-20
- moderate: 21-45
- high: 46-70
- extreme: 71-100
- unrated: data was partial, do not rely on the score

## Flag codes

High severity:
- MINT_AUTHORITY_ACTIVE - mint authority not revoked, supply can be inflated.
- FREEZE_AUTHORITY_ACTIVE - freeze authority not revoked, holders can be frozen.
- TOKEN2022_EXTENSIONS - Token-2022 extensions present (transfer fee, hooks, permanent delegate ...).
- ZERO_SUPPLY - supply is zero.
- TOP_HOLDERS_DOMINANT - a few wallets hold most of the supply.
- DEV_HOLDS_LARGE - deployer holds a large share.
- THIN_LIQUIDITY - liquidity is very low.

Medium:
- DATA_INCOMPLETE - some data sources failed.
- TOP_HOLDERS_CONCENTRATED - top holders are concentrated.
- DEV_HOLDS - deployer still holds a notable share.
- DEV_MULTIPLE_MINTS - deployer has launched multiple tokens.
- LOW_ORGANIC_SCORE - organic score below the healthy threshold.
- FEW_HOLDERS - very few holders.
- LOW_LIQUIDITY - liquidity below the healthy threshold.

Low / info:
- TOP_HOLDERS_LARGE - top holders are large but not dominant.
- CENTRALIZED_AUTHORITY - issuer can mint and freeze (stablecoin / RWA pattern); scored as centralization, not rug risk.

## MCP server

POST {base}/mcp - MCP Streamable HTTP (JSON-RPC 2.0).

    {{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{"protocolVersion": "2025-03-26", "capabilities": {{}}, "clientInfo": {{"name": "my-agent", "version": "1.0"}}}}}}
    {{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}}
    {{"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {{"name": "mint_risk", "arguments": {{"mint": "<base58>", "slice": "full"}}}}}}

Tool `mint_risk`: arguments `mint` (required) and `slice` (optional: full, risk, holders, liquidity, dev, authority).
The tool returns the x402 payment terms for the matching HTTP URL - MCP calls do not carry the payment header, so
an agent pays by calling that HTTP URL with an x402 client. The tool is annotated readOnlyHint=true, destructiveHint=false, idempotentHint=true, openWorldHint=true.

## Errors

- 400 - missing or invalid `mint` parameter (or unknown mint).
- 402 - payment required: free tier exhausted for this IP, or an x402 payment is needed. The body and the PAYMENT-REQUIRED header hold the price and payment terms.
- 409 - a payment tx hash was already used.
- 502 - upstream data source unavailable; retry later (paid calls are only settled after a report is produced).
- 503 - server busy, retry in a few seconds.

## Links

- [Landing page]({base}/)
- [API guide]({base}/solana-token-risk-api)
- [Rug check guide]({base}/check-solana-token-rug)
- [OpenAPI]({base}/openapi.json)
- [MCP manifest]({base}/mcp.json)
- [x402 discovery]({base}/.well-known/x402)
- [Agent card]({base}/.well-known/agent-card.json)
- [About]({base}/about) - [Terms]({base}/terms) - [Privacy]({base}/privacy) - [Contact]({base}/contact)

## Disclaimer

Heuristic automated screen from public on-chain and market data. Not financial advice, not a guarantee.
Verify before trading. Contact: inviduck@proton.me.
"""

def llms_txt(base):
    return LLMS.format(base=base, price=(pstr(PRICE_USDC)), basic=(pstr(BASIC_PRICE_USDC)), fac=X402_FACILITATOR)

def llms_full_txt(base):
    return LLMS_FULL.format(base=base, price=(pstr(PRICE_USDC)), basic=(pstr(BASIC_PRICE_USDC)), fac=X402_FACILITATOR)

def agent_card(base):
    return {
        "name": "MintRisk",
        "description": "Solana token risk JSON: mint/freeze authority, Token-2022 extensions, holders, liquidity, risk score 0-100. Free tier 2 calls/10 min, 10/day per IP on /api/mint-risk; then %s USDC per call (%s USDC slices) in USDC on Base via x402." % (pstr(PRICE_USDC), pstr(BASIC_PRICE_USDC)),
        "url": base,
        "version": "1.0.0",
        "protocols": ["x402"],
        "mcp": {"transport": "streamable-http", "endpoint": base + "/mcp", "tool": "mint_risk"},
        "capabilities": {"streaming": False, "pushNotifications": False},
        "skills": [{"id": "mint-risk", "name": "Solana token risk report",
                    "description": "GET /api/mint-risk?mint=<mint> returns a JSON risk report for a Solana token.",
                    "examples": ["mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"]}],
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["application/json"],
    }

INFO_PAGES = {
    "/about": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>About MintRisk</title><meta name="viewport" content="width=device-width,initial-scale=1"></head><body>
<h1>About MintRisk</h1>
<p>MintRisk is a pay-per-call Solana token risk API for traders and AI agents. One GET returns a JSON verdict on a token
mint: risk score 0-100, tier, flags, mint/freeze authorities, Token-2022 extensions, holder count, top-holder concentration,
liquidity/market data and deployer history.</p>
<p>No account, no KYC, no subscription. Calls are paid in USDC on Base via x402 (HTTP 402 + PAYMENT-REQUIRED header).
The main endpoint has a free tier: 2 calls per 10 minutes per IP, 10 per day. Cheaper 0.001 USDC slices: /api/risk,
/api/holders, /api/liquidity, /api/dev, /api/authority.</p>
<p>Data sources: public Solana RPC (mint account, token accounts) and GoPlus token security. Results are informational
signals derived from public on-chain data, not financial advice.</p>
<p>Endpoints and schemas: <a href="/openapi.json">/openapi.json</a> - <a href="/llms.txt">/llms.txt</a>.
Source and changelog: <a href="https://github.com/indieeduck/mintrisk">github.com/indieeduck/mintrisk</a>.
Operator: independent developer (indieeduck). Contact: <a href="/contact">/contact</a>.
Listed on <a href="https://glama.ai/mcp/connectors/io.github.indieeduck/mintrisk">Glama MCP connectors</a> and <a href="https://glama.ai/mcp/connectors/app.netlify.mintrisk/mint-risk">Glama (app.netlify.mintrisk/mint-risk)</a>.</p>
<p class="small">Trust: <a href="https://x402-trust.com/provider/mintrisk.netlify.app">verified provider on x402 Trust</a> (host mintrisk.netlify.app) &middot; <a href="https://settled.tools/s/0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008">Checked by Settled: seller record</a> (Seller Watch active).</p>
</body></html>""",
    "/contact": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Contact MintRisk</title><meta name="viewport" content="width=device-width,initial-scale=1"></head><body>
<h1>Contact</h1>
<p>Email: <a href="mailto:inviduck@proton.me">inviduck@proton.me</a></p>
<p>GitHub issues: <a href="https://github.com/indieeduck/mintrisk/issues">github.com/indieeduck/mintrisk/issues</a></p>
<p>Owner and operator of this API: indieeduck (independent developer).</p>
<p>For bugs, billing questions about an x402 call, data corrections or listing requests, email with the mint address and
the UTC time of the request. Typical reply within 1-2 business days.</p>
<p>Security reports: see <a href="/.well-known/security.txt">/.well-known/security.txt</a>.</p>
</body></html>""",
    "/privacy": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Privacy</title><meta name="viewport" content="width=device-width,initial-scale=1"></head><body>
<h1>Privacy</h1>
<p>No account, no cookies, no tracking scripts. Requests are logged with IP address, user agent, path, status code and
timestamp for rate limiting, abuse prevention and traffic analytics. Logs are kept on the operator's server and are not sold
or shared, except as needed to comply with law.</p>
<p>Payment data is on-chain (Base): the paying wallet address and transaction hash are public on the blockchain.</p>
<p>Contact for deletion requests: <a href="mailto:inviduck@proton.me">inviduck@proton.me</a>.</p>
</body></html>""",
    "/terms": """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Terms</title><meta name="viewport" content="width=device-width,initial-scale=1"></head><body>
<h1>Terms of use</h1>
<p>MintRisk provides JSON risk signals derived from public on-chain data and third-party security data. Output is provided
"as is", without warranty of any kind, and is informational only - it is not financial, investment or legal advice.</p>
<p>Paid calls are prepaid per request (x402, USDC on Base); there is no subscription. A request is charged once and the
payment transaction is single-use. If a paid call fails to return a report after settlement, email
<a href="mailto:inviduck@proton.me">inviduck@proton.me</a> with the transaction hash for a refund.</p>
<p>Fair use: the free tier is 2 calls per 10 minutes per IP and 10 per day. Automated abuse may be rate-limited.</p>
<p>Contact: <a href="/contact">/contact</a>.</p>
</body></html>""",
    "/.well-known/security.txt": "Contact: mailto:inviduck@proton.me\nExpires: 2027-12-31T00:00:00.000Z\nPreferred-Languages: en\nCanonical: __HOST__/.well-known/security.txt\nPolicy: __HOST__/about\n",
}

SEO_STYLE = ("<style>body{background:#0b0d12;color:#e6e9ef;font:16px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;"
             "max-width:820px;margin:auto;padding:32px 20px}a{color:#7ee0c0}code,pre{background:#141821;border:1px solid #222a38;"
             "border-radius:8px;padding:2px 6px;font-family:ui-monospace,Menlo,monospace}pre{padding:12px;overflow:auto}"
             "h1{font-size:28px;line-height:1.25}h2{font-size:19px;margin-top:28px;color:#9fb3ff}"
             ".small{color:#8b95a7;font-size:14px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #222a38;padding:6px 8px;text-align:left;font-size:14px}</style>")

FAQ = [
    ("How much does a Solana token risk report cost?",
     "0.005 USDC per report on Base, paid per call over x402 (HTTP 402). No account, no API key, no KYC. A free tier of 2 calls per 10 minutes per IP (10 per day) returns the same JSON."),
    ("How do I check if a Solana token is a rug pull?",
     "Check who can still mint or freeze the token (mint/freeze authority), how concentrated the holders are, how much liquidity sits in the DEX pairs, whether the deployer has launched many tokens, and any Token-2022 extension that can take fees or freeze accounts. MintRisk returns all of that in one JSON response with a 0-100 risk score."),
    ("Is there a free Solana token risk API?",
     "Yes. GET https://mintrisk.netlify.app/api/mint-risk?mint=<MINT> gives 2 free calls per 10 minutes per IP and 10 per day, with the same fields as the paid report. After that the endpoint answers 402 and an x402 client pays 0.005 USDC automatically."),
    ("Does MintRisk work with AI agents and MCP clients?",
     "Yes. The paid endpoint speaks x402 v2 on Base (eip155:8453, USDC) and is also exposed as an MCP Streamable HTTP server at POST /mcp with the tool mint_risk, listed on Glama MCP connectors with an A rating."),
    ("What data does the report come from?",
     "Public Solana RPC data (mint account, token accounts, largest holders, DEX pairs) and GoPlus token security. It is an automated heuristic screen, not financial advice, and the response includes a disclaimer."),
]

GUIDES = {}

GUIDES["/solana-token-risk-api"] = ("Solana token risk API — JSON risk score, pay per call (x402)",
 "Call one URL and get a Solana token risk JSON: mint/freeze authority, Token-2022 extensions, top-holder concentration, liquidity, deployer history and a 0-100 risk score. 0.005 USDC per call via x402 on Base, free tier included.",
 """<h1>Solana token risk API</h1>
<p>MintRisk turns a Solana mint address into one JSON verdict: who can still mint or freeze the token, how concentrated
the holders are, how much liquidity backs it, what the deployer has launched before, and a risk score from 0 to 100.
One GET request, no account, no API key.</p>
<h2>Call it</h2>
<pre>curl "https://mintrisk.netlify.app/api/mint-risk?mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"</pre>
<p>The first 2 calls per 10 minutes per IP (10 per day) return the full report for free. After that the same request
answers HTTP 402 with a <code>PAYMENT-REQUIRED</code> header; an x402 client signs 0.005 USDC on Base and retries with
<code>PAYMENT-SIGNATURE</code>. No signup, no invoice, settlement is on-chain and the <code>PAYMENT-RESPONSE</code> header
carries the transaction hash.</p>
<h2>What is in the response</h2>
<table><tr><th>Field</th><th>What it tells you</th></tr>
<tr><td><code>risk_score</code>, <code>risk_tier</code></td><td>0-100 heuristic score and tier (low / medium / high)</td></tr>
<tr><td><code>mint_authority</code>, <code>freeze_authority</code></td><td>non-null means supply can still be inflated or wallets frozen</td></tr>
<tr><td><code>extensions</code></td><td>Token-2022 extensions such as transfer fees or permanent delegate</td></tr>
<tr><td><code>holder_count</code>, <code>top_holders_pct</code></td><td>how many holders and how much the top wallets control</td></tr>
<tr><td><code>dev</code></td><td>deployer address, its balance share, and how many tokens it has minted before</td></tr>
<tr><td><code>market</code>, <code>dex_pairs</code></td><td>price, liquidity in USD, market cap, per-DEX pairs and 24h volume</td></tr>
<tr><td><code>flags</code></td><td>named findings with severity and a short reason</td></tr></table>
<p>Full field reference: <a href="/openapi.json">/openapi.json</a> and <a href="/llms.txt">/llms.txt</a>.
Cheaper slices cost 0.001 USDC each: <code>/api/risk</code>, <code>/api/holders</code>, <code>/api/liquidity</code>,
<code>/api/dev</code>, <code>/api/authority</code>.</p>
<h2>For agents</h2>
<p>The same report is available as an MCP tool: <code>POST https://mintrisk.netlify.app/mcp</code> (Streamable HTTP,
tool <code>mint_risk</code> with <code>{"mint":"&lt;MINT&gt;"}</code>). Discovery files:
<a href="/.well-known/x402">/.well-known/x402</a>, <a href="/.well-known/agent-card.json">/.well-known/agent-card.json</a>,
<a href="/mcp.json">/mcp.json</a>. Listed on
<a href="https://glama.ai/mcp/connectors/io.github.indieeduck/mintrisk">Glama MCP connectors</a>.
Verified provider on <a href="https://x402-trust.com/provider/mintrisk.netlify.app">x402 Trust</a>.</p>
<h2>Questions</h2>
"""+ "".join("<h3>"+q+"</h3><p>"+a+"</p>" for q,a in FAQ) + """
<p class="small">Heuristic automated screen from public data. Not financial advice, not a guarantee - verify before trading.</p>
<p><a href="/">MintRisk home</a> · <a href="/check-solana-token-rug">How to check a Solana token for rug risk</a> · <a href="/contact">Contact</a></p>""")

GUIDES["/check-solana-token-rug"] = ("How to check if a Solana token is a rug pull (5 checks)",
 "A short practical checklist for Solana tokens: mint and freeze authority, holder concentration, DEX liquidity, deployer history and Token-2022 extensions - plus a one-call API that returns all five with a risk score.",
 """<h1>How to check if a Solana token is a rug pull</h1>
<p>Most Solana rug pulls leave the same fingerprints before the price moves. You can check all of them from public data
in about a minute, or in one API call.</p>
<h2>1. Mint authority</h2>
<p>If the mint authority is still set, someone can print more supply at any moment. A token with an active mint authority
is a supply risk regardless of how good the chart looks. On MintRisk this is the <code>mint_authority</code> field; it
should be <code>null</code>.</p>
<h2>2. Freeze authority</h2>
<p>If the freeze authority is set, the issuer can freeze your token account and you cannot sell. Also should be
<code>null</code> (<code>freeze_authority</code>).</p>
<h2>3. Holder concentration</h2>
<p>Look at <code>top_holders_pct</code> and <code>holder_count</code>. A handful of wallets holding most of the supply can
dump on any bid. Wallets tagged as pools or burn addresses are less worrying than fresh anonymous wallets, which is why
MintRisk returns tags on the top holders.</p>
<h2>4. Liquidity, not market cap</h2>
<p>A $10M market cap with $3k of liquidity is a chart, not a market. Check <code>market.liquidity_usd</code> and the
<code>dex_pairs</code> list: how much is actually in the pool, on which DEX, and how much traded in the last 24h.</p>
<h2>5. Deployer history and Token-2022 extensions</h2>
<p><code>dev.mints</code> counts how many tokens the deployer has launched; serial launchers are a pattern. Then check
<code>extensions</code>: Token-2022 can add transfer fees, a permanent delegate or a transfer hook - legitimate features,
but each one changes what you can do with the token.</p>
<h2>Doing it in one call</h2>
<pre>curl "https://mintrisk.netlify.app/api/mint-risk?mint=&lt;MINT&gt;"</pre>
<p>You get the five checks above plus <code>flags</code> (named findings with severity) and a <code>risk_score</code> from
0 to 100 with a tier. The first 2 calls per 10 minutes per IP are free (10 per day); after that a call costs 0.005 USDC
on Base over x402, no account needed. Details on the <a href="/solana-token-risk-api">API page</a>.</p>
<p class="small">Heuristic automated screen from public data. Not financial advice, not a guarantee - always verify
before trading.</p>
<p><a href="/">MintRisk home</a> · <a href="/solana-token-risk-api">Solana token risk API</a> · <a href="/contact">Contact</a></p>""")


def _attr(x):
    return (x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))

def seo_tags(base, path, title, desc, keywords="", ld=None, noindex=False):
    u = base + path
    out = ('<meta name="description" content="' + _attr(desc) + '">\n'
           '<link rel="canonical" href="' + u + '">\n'
           '<meta name="robots" content="' + ("noindex" if noindex else "index,follow,max-image-preview:large") + '">\n'
           '<meta property="og:type" content="website">\n'
           '<meta property="og:site_name" content="MintRisk">\n'
           '<meta property="og:title" content="' + _attr(title) + '">\n'
           '<meta property="og:description" content="' + _attr(desc) + '">\n'
           '<meta property="og:url" content="' + u + '">\n'
           '<meta name="twitter:card" content="summary">\n'
           '<meta name="twitter:title" content="' + _attr(title) + '">\n'
           '<meta name="twitter:description" content="' + _attr(desc) + '">\n'
           '<meta name="theme-color" content="#0b0d12">\n')
    if keywords:
        out += '<meta name="keywords" content="' + _attr(keywords) + '">\n'
    for item in (ld or []):
        out += '<script type="application/ld+json">' + json.dumps(item, ensure_ascii=False) + "</script>\n"
    return out

LANDING_TITLE = "MintRisk — Solana token risk JSON, pay per call in USDC"
LANDING_DESC = ("Solana token risk API: one GET returns risk score 0-100, mint/freeze authority, Token-2022 extensions, "
                "top holders, liquidity and deployer history. Free tier, then 0.005 USDC per call over x402 on Base.")
LANDING_LD = [
    {"@context": "https://schema.org", "@type": "SoftwareApplication", "name": "MintRisk",
     "applicationCategory": "DeveloperApplication", "operatingSystem": "Any (HTTP API)",
     "url": "https://mintrisk.netlify.app/",
     "description": LANDING_DESC,
     "offers": {"@type": "Offer", "price": "0.005", "priceCurrency": "USD",
                "description": "Pay per report in USDC on Base via x402; free tier 2 calls per 10 minutes per IP, 10 per day."},
     "featureList": ["Solana token risk score 0-100", "mint and freeze authority", "Token-2022 extensions",
                     "top holder concentration with tags", "liquidity and DEX pairs", "deployer history",
                     "x402 pay-per-call on Base", "MCP tool mint_risk"]},
    {"@context": "https://schema.org", "@type": "FAQPage",
     "mainEntity": [{"@type": "Question", "name": q,
                     "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in FAQ]},
]
INDEXNOW_KEY = "2457f4705301339fd36e2cc93f293387"

SITE_URLS = ["/", "/solana-token-risk-api", "/check-solana-token-rug", "/about", "/contact", "/privacy", "/terms", "/sitemap.html", "/llms.txt", "/llms-full.txt", "/openapi.json", "/mcp.json", "/.well-known/x402", "/.well-known/agent-card.json"]

INFO_SEO = {
    "/about": ("About MintRisk — Solana token risk API (indieeduck)",
               "Who runs MintRisk, what the API returns, how pay-per-call x402 billing works, data sources and contact."),
    "/contact": ("Contact MintRisk", "Contact the MintRisk operator: email, GitHub issues, security reports."),
    "/privacy": ("MintRisk privacy policy", "MintRisk keeps no accounts and no cookies; request logs, on-chain payments, contact for deletion."),
    "/terms": ("MintRisk terms of use", "MintRisk terms: informational signals, prepaid per-request x402 billing, refunds, fair use."),
}


MCP_TOOL = {
    "name": "mint_risk",
    "description": ("Solana token risk report: risk score 0-100, flags, mint/freeze authority, Token-2022 extensions, "
                    "holder concentration, liquidity, deployer history. Paid per call in USDC on Base via x402 "
                    "(%s USDC full report, %s USDC slices); free tier 2 calls/10 min per IP on the full report. "
                    "Returns the x402 payment terms for the requested URL; fetch the report with an x402 HTTP client." % (pstr(PRICE_USDC), pstr(BASIC_PRICE_USDC))),
    "inputSchema": {"type": "object",
                    "properties": {"mint": {"type": "string", "description": "Solana token mint address (base58)"},
                                   "slice": {"type": "string", "enum": ["full", "risk", "holders", "liquidity", "dev", "authority"],
                                             "description": "full = /api/mint-risk (%s USDC); others are %s USDC slices" % (pstr(PRICE_USDC), pstr(BASIC_PRICE_USDC)),
                                             "default": "full"}},
                    "required": ["mint"]},
    "outputSchema": {"type": "object", "additionalProperties": True,
                     "description": "Either a Solana token risk report (free tier: risk score, flags, authorities, holders, liquidity, dev) or an x402 payment-terms object (accepts, resource, mcp_note) when the free tier is exhausted or a paid slice is requested."},
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
}

def mcp_manifest(base):
    return {
        "name": "mintrisk",
        "title": "MintRisk — Solana token risk",
        "version": "1.0.0",
        "description": "Solana token risk JSON API (x402 on Base). MCP Streamable HTTP endpoint with one tool: mint_risk.",
        "transport": "streamable-http",
        "url": base + "/mcp",
        "protocolVersion": "2025-06-18",
        "capabilities": {"tools": {}},
        "tools": [dict(MCP_TOOL)],
        "links": {
            "agentCard": base + "/.well-known/agent-card.json",
            "openapi": base + "/openapi.json",
            "x402": base + "/.well-known/x402",
            "llms": base + "/llms.txt",
            "ard": base + "/.well-known/ard.json",
        },
        "pricing": {"free": "2 calls/10 min, 10/day per IP on /api/mint-risk (slice=full)",
                    "full_usdc": pstr(PRICE_USDC), "slice_usdc": pstr(BASIC_PRICE_USDC),
                    "network": "eip155:8453", "asset": "USDC"},
    }

def ard_manifest(base):
    return {
        "@context": "https://agenticresourcediscovery.org/context/v1",
        "specVersion": "1.0",
        "host": {"identifier": base, "displayName": "MintRisk", "trustManifest": {"identity": base, "identityType": "https"}},
        "entries": [
            {"identifier": "urn:air:mintrisk:api:mintrisk-openapi",
             "displayName": "MintRisk - Solana token risk API (x402)",
             "type": "application/vnd.oai.openapi+json",
             "url": base + "/openapi.json",
             "description": "Solana token risk JSON: mint/freeze authority, Token-2022 extensions, top holders, liquidity, dev holdings, risk score 0-100. Free tier 2 calls/10 min, 10/day per IP on /api/mint-risk; then 0.005 USDC per report (0.001 USDC per slice) via x402 on Base.",
             "tags": ["x402", "solana", "token-risk", "api", "defi"],
             "capabilities": ["mint-risk", "holders", "liquidity", "authority", "dev"],
             "representativeQueries": ["is this Solana token safe", "check mint authority of Dev...", "who holds most of this token", "Solana rug pull check API"]},
            {"identifier": "urn:air:mintrisk:mcp:mint-risk",
             "displayName": "MintRisk MCP (mint_risk tool)",
             "type": "application/agent-card+json",
             "url": base + "/.well-known/agent-card.json",
             "description": "MCP Streamable HTTP endpoint POST /mcp with tool mint_risk {mint, slice}. Free tier 2 calls/10 min, 10/day per IP for slice=full; 0.001 USDC per slice via x402.",
             "tags": ["mcp", "x402", "solana", "token-risk"],
             "capabilities": ["mint_risk"],
             "representativeQueries": ["run mint_risk on this Solana mint", "Solana token risk score via MCP"]},
            {"identifier": "urn:air:mintrisk:x402:mintrisk",
             "displayName": "MintRisk x402 resources",
             "type": "application/json",
             "url": base + "/.well-known/x402",
             "description": "x402 v2 payment discovery document: 6 paid resources on eip155:8453 (Base) in USDC, payTo 0xfc9b2adfa0105cb6b3da8e5efa51191a2458c008.",
             "tags": ["x402", "payments", "base", "usdc"],
             "capabilities": ["x402-resources", "payment-discovery"],
             "representativeQueries": ["which x402 endpoints accept USDC on Base", "Solana token risk API that accepts x402 payments", "find paid x402 API for token risk score"]}
        ]}

class H(BaseHTTPRequestHandler):
    def _pub_host(self):
        if PUBLIC_BASE:
            return urllib.parse.urlparse(PUBLIC_BASE).netloc
        return self.headers.get("host", "localhost")

    def _pub_base(self):
        return "https://" + self._pub_host()

    server_version = "MintRisk/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        line = fmt % a
        sys.stdout.write("%s %s\n" % (ts, line))
        sys.stdout.flush()
        try:
            m = re.match(r'"(\S+) (\S+) [^"]*" (\d+)', line)
            ip = (self.headers.get("x-nf-client-connection-ip") or self.headers.get("cf-connecting-ip")
                  or self.headers.get("x-forwarded-for", "").split(",")[0].strip() or self.client_address[0])
            raw = m.group(2) if m else ""
            rec = {"ts": ts, "ip": ip[:64], "ua": (self.headers.get("user-agent") or "")[:160],
                   "m": m.group(1) if m else "", "path": raw.split("?")[0],
                   "q": sorted(set(k.split("=")[0] for k in raw.split("?")[1].split("&"))) if "?" in raw else [],
                   "status": int(m.group(3)) if m else 0}
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "traffic.jsonl"), "a") as f:
                f.write(json.dumps(rec) + "\n")
        except Exception:
            pass

    def _send(self, code, body, ctype="application/json", extra=None):
        raw = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(raw)))
        self.send_header("cache-control", "no-store")
        self.send_header("access-control-allow-origin", "*")
        self.send_header("access-control-expose-headers", "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-Payment-Response")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if getattr(self, "_head", False):
            return
        self.wfile.write(raw)

    def do_OPTIONS(self):
        path = self.path.partition("?")[0]
        self.send_response(204)
        self.send_header("access-control-allow-origin", "*")
        if path == "/mcp":
            self.send_header("access-control-allow-methods", "POST, OPTIONS")
            self.send_header("access-control-allow-headers", "content-type, mcp-protocol-version, mcp-session-id, authorization, PAYMENT-SIGNATURE, X-PAYMENT")
            self.send_header("allow", "POST, OPTIONS")
        else:
            self.send_header("access-control-allow-methods", "GET, HEAD, OPTIONS")
            self.send_header("access-control-allow-headers", "PAYMENT-SIGNATURE, X-PAYMENT, content-type, authorization")
        self.send_header("access-control-max-age", "86400")
        self.send_header("content-length", "0")
        self.end_headers()

    def _method_not_allowed(self):
        self._send(405, json.dumps({"error": "method not allowed; use GET"}), extra={"allow": "GET, HEAD, OPTIONS"})

    def do_POST(self):
        path, _, _ = self.path.partition("?")
        try:
            n = int(self.headers.get("content-length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(min(max(n, 0), 65536)) if n else b""
        if path != "/mcp":
            return self._method_not_allowed()
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            try:
                from urllib.parse import urlparse as _up
                oh = (_up(origin).hostname or "").lower()
            except Exception:
                oh = ""
            hh = (self.headers.get("Host") or "").split(":")[0].lower()
            ok_hosts = {"mintrisk.netlify.app", "mintrisk.tailb50df0.ts.net", "localhost", "127.0.0.1", hh}
            if not oh or oh not in ok_hosts:
                self._send(403, json.dumps({"error": "origin not allowed", "origin": origin}), extra={"access-control-allow-origin": "null"})
                return
        try:
            req = json.loads((raw or b"{}").decode("utf-8", "replace"))
        except Exception:
            return self._json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
        if isinstance(req, list):
            req = req[0] if req else {}
        rid = req.get("id")
        method = req.get("method") or ""
        if method == "initialize":
            return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "mintrisk", "version": "1.0",
                               "description": "Solana token risk JSON (x402, USDC on Base)"}}})
        if method in ("notifications/initialized", "notifications/cancelled"):
            return self._send(202, "", "application/json")
        if method == "ping":
            return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {}})
        if method == "tools/list":
            return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {"tools": [MCP_TOOL]}})
        if method == "tools/call":
            params = req.get("params") or {}
            args = params.get("arguments") or {}
            mint = str(args.get("mint") or "").strip()
            slice_ = str(args.get("slice") or "full").strip().lower()
            base = self._pub_base()
            rpath = {"full": "/api/mint-risk", "risk": "/api/risk", "holders": "/api/holders",
                     "liquidity": "/api/liquidity", "dev": "/api/dev", "authority": "/api/authority"}.get(slice_, "/api/mint-risk")
            if not BASE58.match(mint):
                payload = {"error": "mint argument required: pass a Solana token mint (base58)",
                           "example": {"mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263", "slice": "full"}}
                res = {"isError": True, "content": [{"type": "text", "text": json.dumps(payload)}]}
                return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": res})
            if rpath == "/api/mint-risk":
                ip = (self.headers.get("x-nf-client-connection-ip") or self.headers.get("cf-connecting-ip") or self.headers.get("x-forwarded-for") or self.client_address[0]).split(",")[0].strip()
                okf, msgf = rate_check(ip)
                if okf:
                    if not CONC.acquire(blocking=False):
                        return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {"isError": True, "content": [{"type": "text", "text": json.dumps({"error": "busy, retry in a few seconds"})}]}})
                    try:
                        rep, err = analyze(mint)
                        if err:
                            return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {"isError": True, "content": [{"type": "text", "text": json.dumps({"error": err})}]}})
                        rep["free_call"] = {"per_window": FREE_PER_WINDOW, "window_sec": FREE_WINDOW, "daily": FREE_DAILY, "via": "mcp"}
                        return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": json.dumps(rep)}], "structuredContent": rep}})
                    except RuntimeError as e:
                        return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {"isError": True, "content": [{"type": "text", "text": json.dumps({"error": str(e)})}]}})
                    finally:
                        CONC.release()
            ch = x402_challenge(base, mint, "payment required (x402): %s costs %s USDC" % (rpath, pstr(ROUTE_PRICE.get(rpath, PRICE_USDC))), rpath)
            ch["mcp_note"] = ("MCP tools/call does not carry the x402 payment header. Free tier (2 calls/10 min, 10/day per IP) "
                              "is available through tools/call for slice=full; after that, or for %s USDC slices, fetch "
                              "%s%s?mint=%s with an x402 HTTP client (PAYMENT-SIGNATURE)." % (pstr(BASIC_PRICE_USDC), base, rpath, mint))
            return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": json.dumps(ch)}], "structuredContent": ch}})
        return self._json(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found: %s" % method}})

    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed

    def do_HEAD(self):
        self._head = True
        try:
            self.do_GET()
        finally:
            self._head = False

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, indent=1))

    
    def do_GET(self):
        path, _, qs = self.path.partition("?")
        q = {}
        for part in qs.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                q[k] = urllib.parse.unquote(v)
        if path in ("/", "/index.html"):
            return self._send(200, PAGE.replace("__SEO__", seo_tags(self._pub_base(), "/", LANDING_TITLE, LANDING_DESC, "solana token risk api, solana rug check api, token risk score, x402 api, solana mint authority, mcp solana", LANDING_LD)).replace("__HOST__", self._pub_host()).replace("__PAY_TO__", PAY_TO).replace("__PRICE__", pstr(PRICE_USDC)).replace("__BASIC__", pstr(BASIC_PRICE_USDC)).replace("__ATOMIC__", X402_AMOUNT),
                              "text/html; charset=utf-8")
        if path == "/mcp":
            return self._send(405, json.dumps({"error": "MCP endpoint: use POST with JSON-RPC 2.0 (Streamable HTTP); GET stream not offered", "allow": "POST"}), extra={"allow": "POST"})
        if path == "/healthz":
            return self._json(200, {"ok": True, "price_usdc": PRICE_USDC, "pay_to": PAY_TO,
                                    "x402": {"version": X402_VERSION, "network": X402_NETWORK,
                                             "amount": X402_AMOUNT, "asset": X402_ASSET,
                                             "facilitator": X402_FACILITATOR}})
        if path in INFO_PAGES:
            body = INFO_PAGES[path].replace("__HOST__", self._pub_base()).replace("__PRICE__", pstr(PRICE_USDC))
            if path in INFO_SEO:
                t, d = INFO_SEO[path]
                body = body.replace("</head>", seo_tags(self._pub_base(), path, t, d) + "</head>")
            return self._send(200, body, ("text/plain; charset=utf-8" if path.endswith(".txt") else "text/html; charset=utf-8"))
        if path in GUIDES:
            t, d, gbody = GUIDES[path]
            kw = ("solana token risk api, check solana token rug, solana rug pull check, mint authority, freeze authority, "
                  "token-2022, x402, usdc on base") if path == "/solana-token-risk-api" else (
                  "how to check solana token rug, solana rug pull, mint authority, holder concentration, liquidity, deployer")
            body = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    "<title>" + t + "</title>" + seo_tags(self._pub_base(), path, t, d, kw, None) + SEO_STYLE + "</head><body>"
                    + gbody + "</body></html>")
            return self._send(200, body, "text/html; charset=utf-8")
        if path == "/sitemap.html":
            links = "".join('<li><a href="' + u + '">' + u + "</a></li>" for u in SITE_URLS)
            body = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>MintRisk sitemap</title>'
                    + seo_tags(self._pub_base(), "/sitemap.html", "MintRisk sitemap", "All MintRisk pages and endpoints.")
                    + SEO_STYLE + "</head><body><h1>MintRisk sitemap</h1><ul>" + links + "</ul></body></html>")
            return self._send(200, body, "text/html; charset=utf-8")
        if path == "/robots.txt":
            return self._send(200, "User-agent: *\nAllow: /\nSitemap: " + self._pub_base() + "/sitemap.xml\n", "text/plain; charset=utf-8")
        if path == "/sitemap.xml":
            b = self._pub_base()
            body = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "".join("  <url><loc>" + b + u + "</loc><lastmod>2026-12-31</lastmod><changefreq>weekly</changefreq><priority>" + ("1.0" if u == "/" else "0.7") + "</priority></url>\n" for u in SITE_URLS) + "</urlset>\n"
            return self._send(200, body, "application/xml")
        if path in ("/favicon.ico", "/favicon.png"):
            return self._send(200, FAVICON_PNG, "image/png")
        if path == "/" + INDEXNOW_KEY + ".txt":
            return self._send(200, INDEXNOW_KEY, "text/plain; charset=utf-8")
        if path == "/favicon.svg":
            return self._send(200, FAVICON, "image/svg+xml")
        if path == "/llms.txt":
            return self._send(200, llms_txt(self._pub_base()), "text/plain; charset=utf-8")
        if path == "/llms-full.txt":
            return self._send(200, llms_full_txt(self._pub_base()), "text/plain; charset=utf-8")
        if path == "/.well-known/agent-card.json":
            return self._json(200, agent_card(self._pub_base()))
        if path == "/mcp.json":
            return self._json(200, mcp_manifest(self._pub_base()))
        if path == "/mcp/.well-known/glama.json":
            return self._json(200, {"$schema": "https://glama.ai/mcp/schemas/connector.json",
                                    "claim": "glama_claim_cPFt53drK0SYVxqlNWZZGh4pABz044qE"})
        if path in ("/.well-known/ard.json", "/.well-known/ai-catalog.json"):
            return self._json(200, ard_manifest(self._pub_base()))
        if path == "/openapi.json":
            return self._json(200, openapi_doc(self._pub_base()))
        if path in ("/.well-known/x402", "/.well-known/x402.json"):
            base0 = self._pub_base()
            return self._json(200, {"version": 1, "resources": [base0 + "/api/mint-risk", base0 + "/api/risk", base0 + "/api/holders", base0 + "/api/liquidity", base0 + "/api/dev", base0 + "/api/authority"],
                                    "ownershipProofs": [PAY_TO],
                                    "instructions": "MintRisk: Solana token risk JSON. GET /api/mint-risk?mint=<mint>. Free tier then x402 USDC on Base."})
        if path == "/.well-known/402index-verify.txt":
            try:
                with open(os.path.join(STATE_DIR, "402index-verify.txt")) as f:
                    return self._send(200, f.read(), "text/plain; charset=utf-8")
            except OSError:
                return self._json(404, {"error": "not found"})
        if path == "/.well-known/glimind-verification.txt":
            try:
                with open(os.path.join(STATE_DIR, "glimind-verification.txt")) as f:
                    return self._send(200, f.read().strip(), "text/plain")
            except OSError:
                return self._json(404, {"error": "not found"})
        if path == "/.well-known/stoa-claim.txt":
            try:
                with open(os.path.join(STATE_DIR, "stoa-claim.txt")) as f:
                    return self._send(200, f.read().strip(), "text/plain; charset=utf-8")
            except OSError:
                return self._json(404, {"error": "not found"})
        if path == "/.well-known/x402-trust.txt":
            try:
                with open(os.path.join(STATE_DIR, "x402-trust.txt")) as f:
                    return self._send(200, f.read(), "text/plain")
            except OSError:
                return self._json(404, {"error": "not found"})
        if path in ("/api/mint-risk", "/api/risk", "/api/holders", "/api/liquidity", "/api/dev", "/api/authority", "/api/paid"):
            return self._handle(path, q)
        self._json(404, {"error": "not found", "endpoints": ["/api/mint-risk", "/api/risk", "/api/holders", "/api/liquidity", "/api/dev", "/api/authority", "/api/paid", "/healthz", "/openapi.json", "/.well-known/x402"]})

    def _handle(self, path, q):
        mint = (q.get("mint") or "").strip()
        if not BASE58.match(mint):
            base0 = self._pub_base()
            if path not in ROUTE_PRICE:
                return self._json(400, {"error": "invalid mint address"})
            ch = x402_challenge(base0, "", "mint query parameter required: pass ?mint=<Solana token mint, base58>", path)
            ch["example"] = "%s/api/mint-risk?mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263" % base0
            ch["free_tier"] = "2 calls / 10 min per IP, 10/day on /api/mint-risk (no payment); after that %s USDC per call on Base via x402" % pstr(PRICE_USDC)
            ch["mint_you_sent"] = mint or None
            ch["docs"] = base0 + "/llms.txt"
            return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        ip = (self.headers.get("x-nf-client-connection-ip") or self.headers.get("cf-connecting-ip") or self.headers.get("x-forwarded-for") or self.client_address[0]).split(",")[0].strip()
        host = self._pub_host()
        base = "https://" + host
        sig_hdr = self.headers.get("payment-signature") or self.headers.get("x-payment")
        x402 = None
        if path in ROUTE_PRICE and sig_hdr:
            return self._handle_x402(mint, sig_hdr, base, path)
        paid_tx = None
        if path == "/api/paid":
            tx = (q.get("tx") or "").strip()
            if not TXHASH.match(tx):
                return self._json(400, {"error": "missing or invalid tx hash (Base tx that paid %s USDC)" % PRICE_USDC})
            if tx.lower() in _used:
                return self._json(409, {"error": "this tx hash was already used for another report"})
            try:
                ok, msg, amount = verify_payment(tx)
            except Exception as e:
                return self._json(502, {"error": "payment verification unavailable", "detail": str(e)})
            if not ok:
                return self._json(402, {"error": msg, "price_usdc": PRICE_USDC, "pay_to": PAY_TO, "chain": "base"})
            paid_tx = tx
        elif path in ROUTE_PRICE and path != "/api/mint-risk":
            ch = x402_challenge(base, mint, "payment required (x402): %s costs %s USDC" % (path, pstr(ROUTE_PRICE[path])), path)
            return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        else:
            ok, msg = rate_check(ip)
            if not ok:
                ch = x402_challenge(base, mint, "free tier exhausted: " + msg)
                return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        if not CONC.acquire(blocking=False):
            return self._json(503, {"error": "busy, retry in a few seconds"})
        try:
            rep, err = analyze(mint)
            if err:
                return self._json(400 if ("not a" in err or "not found" in err) else 502, {"error": err})
            if path in ROUTE_FIELDS:
                rep = {k: rep.get(k) for k in ROUTE_FIELDS[path]}
            if paid_tx and not burn(paid_tx):
                return self._json(409, {"error": "tx hash already used"})
            if paid_tx:
                rep["payment"] = {"tx": paid_tx, "paid_usdc": PRICE_USDC, "chain": "base"}
            else:
                rep["free_call"] = {"per_window": FREE_PER_WINDOW, "window_sec": FREE_WINDOW, "daily": FREE_DAILY}
            return self._json(200, rep)
        except RuntimeError as e:
            return self._json(502, {"error": str(e)})
        except Exception as e:
            return self._json(500, {"error": "internal error", "detail": str(e)})
        finally:
            CONC.release()

    def _handle_x402(self, mint, sig_hdr, base, path="/api/mint-risk"):
        amt = route_amount(path)
        price = ROUTE_PRICE.get(path, PRICE_USDC)
        try:
            payload = json.loads(base64.b64decode(sig_hdr).decode())
        except Exception:
            ch = x402_challenge(base, mint, "PAYMENT-SIGNATURE header is not valid base64 JSON", path)
            return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        ok, msg, key, payer = x402_check(payload, amt)
        if not ok:
            ch = x402_challenge(base, mint, "invalid payment: " + msg, path)
            return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        if x402_is_used(key):
            ch = x402_challenge(base, mint, "authorization nonce already used", path)
            return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        reqs = x402_req(amt)
        body = {"x402Version": X402_VERSION, "paymentPayload": payload, "paymentRequirements": reqs}
        v = x402_post("/verify", body)
        if not v.get("isValid"):
            ch = x402_challenge(base, mint, "payment not verified: %s" % str(v.get("invalidReason") or v.get("error") or v)[:200], path)
            return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
        payer = v.get("payer") or payer
        if not CONC.acquire(blocking=False):
            return self._json(503, {"error": "busy, retry in a few seconds"})
        try:
            rep, err = analyze(mint)
            if err:
                return self._json(400 if ("not a" in err or "not found" in err) else 502,
                                  {"error": err, "note": "payment not settled; nothing charged"})
            if path in ROUTE_FIELDS:
                rep = {k: rep.get(k) for k in ROUTE_FIELDS[path]}
            if not x402_burn(key):
                ch = x402_challenge(base, mint, "authorization nonce already used", path)
                return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
            s = x402_post("/settle", body)
            if not s.get("success"):
                with _x402_lock:
                    _x402_used.discard(key)
                ch = x402_challenge(base, mint, "settlement failed: %s" % str(s.get("errorReason") or s.get("error") or s)[:200], path)
                return self._send(402, json.dumps(ch, indent=1), extra={"PAYMENT-REQUIRED": b64json(ch)})
            tx = s.get("transaction") or s.get("txHash") or ""
            rep["payment"] = {"scheme": "x402", "tx": tx, "paid_usdc": price,
                              "chain": "base", "network": X402_NETWORK, "payer": payer}
            settle = {"success": True, "transaction": tx, "network": X402_NETWORK, "payer": payer}
            return self._send(200, json.dumps(rep, indent=1), extra={"PAYMENT-RESPONSE": b64json(settle)})
        except RuntimeError as e:
            return self._json(502, {"error": str(e)})
        except Exception as e:
            return self._json(500, {"error": "internal error", "detail": str(e)})
        finally:
            CONC.release()

if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    sys.stdout.write("mintrisk listening on :%d\n" % PORT)
    sys.stdout.flush()
    srv.serve_forever()
