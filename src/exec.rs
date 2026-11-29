//! Real-money orders for the bots (bots.rs decides; this places). Only ever called when a bot is
//! switched to Real on the Bots page. Every order is a LIMIT order that either fills now or is
//! cancelled (Polymarket FAK/FOK, Kalshi fill_or_kill / immediate_or_cancel): nothing rests.
//!
//! Polymarket: CLOB `POST /order`, the order signed EIP-712 with the trading key (pmacct.rs
//! `private_key`) for the CTF Exchange (or the Neg-Risk exchange for neg-risk markets), body sent
//! with L2 HMAC headers. Fee rate, tick size and neg-risk flag are read from the CLOB per token.
//! Amounts: whole shares, cent prices, so USDC amounts have at most 2 decimals.
//!
//! Kalshi: `POST /trade-api/v2/portfolio/orders`, signed as kalacct.rs signs reads.
//!
//! NOT exercised against the live venues while this was written (no real orders were placed);
//! the signing is unit-tested against known vectors. Start with small caps.

use crate::kalacct::KalshiCreds;
use crate::pmacct::PmCreds;
use anyhow::{bail, Context, Result};
use k256::ecdsa::SigningKey;
use serde_json::{json, Value};
use sha3::{Digest, Keccak256};

const CLOB: &str = "https://clob.polymarket.com";

/// The exchange's address. Always Polymarket's, except in this crate's own tests, which point the
/// resting-order calls at a pretend exchange on this machine (maker.rs).
fn clob() -> String {
    #[cfg(test)]
    if let Some(u) = TEST_CLOB.lock().clone() {
        return u;
    }
    CLOB.to_string()
}

#[cfg(test)]
pub(crate) static TEST_CLOB: std::sync::LazyLock<parking_lot::Mutex<Option<String>>> = std::sync::LazyLock::new(Default::default);
const KALSHI: &str = "https://api.elections.kalshi.com";
const CHAIN_ID: u64 = 137;
/// Exchange contracts and their EIP-712 domain versions (docs.polymarket.com, create-order, Nov 2026):
/// CTF markets: version "2", standard / neg-risk exchange; Protocol V2 markets (book `version: v2`):
/// version "3".
const EXCHANGE: &str = "0xE111180000d2663C0091e4f400237545B87B996B";
const NEG_RISK_EXCHANGE: &str = "0xe2222d279d744050d28e00520010520000310F59";
const V2_EXCHANGE: &str = "0xe3333700cA9d93003F00f0F71f8515005F6c00Aa";
const ORDER_TYPE: &str = "Order(uint256 salt,address maker,address signer,uint256 tokenId,uint256 makerAmount,uint256 takerAmount,uint8 side,uint8 signatureType,uint256 timestamp,bytes32 metadata,bytes32 builder)";

/// What came back from one order.
#[derive(Clone, Debug, Default, serde::Serialize)]
pub struct Fill {
    /// Shares / contracts filled.
    pub filled: f64,
    /// Average price per share / contract (0..1), fees not included.
    pub avg: f64,
    pub order_id: String,
    pub status: String,
    pub raw: Value,
    /// When the order request left (our clock, ms) and how long until the venue answered.
    pub sent_ms: crate::model::Ms,
    pub latency_ms: i64,
    /// Time spent before sending (market facts lookup), ms.
    pub prep_ms: i64,
    /// Polymarket holds some orders (live sports) before matching: how long from its first reply
    /// ("delayed") until the order's final state. 0 = matched at once.
    pub match_delay_ms: i64,
    /// A sale: how long it waited for bought shares to settle into the wallet first.
    pub settle_wait_ms: i64,
    /// Polymarket: the fee rate the venue recorded on the trades (bps), when it says.
    pub fee_bps: Option<f64>,
}

fn keccak(b: &[u8]) -> [u8; 32] {
    Keccak256::digest(b).into()
}

fn hex_bytes(s: &str) -> Result<Vec<u8>> {
    let s = s.trim().trim_start_matches("0x");
    if s.len() % 2 != 0 {
        bail!("odd-length hex");
    }
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).context("bad hex")).collect()
}

fn to_hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn signing_key(pk: &str) -> Result<SigningKey> {
    let b = hex_bytes(pk).context("trading key is not hex")?;
    if b.len() != 32 {
        bail!("trading key must be 32 bytes (64 hex characters)");
    }
    SigningKey::from_slice(&b).context("not a valid secp256k1 key")
}

/// The Ethereum address of a private key, "0x…" (checksum not applied).
pub fn signer_address(pk: &str) -> Result<String> {
    let k = signing_key(pk)?;
    let pubk = k.verifying_key().to_encoded_point(false);
    let h = keccak(&pubk.as_bytes()[1..]);
    Ok(format!("0x{}", to_hex(&h[12..])))
}

fn word_u64(v: u64) -> [u8; 32] {
    let mut w = [0u8; 32];
    w[24..].copy_from_slice(&v.to_be_bytes());
    w
}

/// A decimal string (up to 78 digits, e.g. a token id) as a 256-bit big-endian word.
fn word_dec(s: &str) -> Result<[u8; 32]> {
    let mut w = [0u8; 32];
    for ch in s.trim().chars() {
        let d = ch.to_digit(10).context("token id is not decimal")? as u16;
        let mut carry = d;
        for b in w.iter_mut().rev() {
            let v = (*b as u16) * 10 + carry;
            *b = (v & 0xff) as u8;
            carry = v >> 8;
        }
        if carry != 0 {
            bail!("number does not fit 256 bits");
        }
    }
    Ok(w)
}

fn word_addr(a: &str) -> Result<[u8; 32]> {
    let b = hex_bytes(a)?;
    if b.len() != 20 {
        bail!("address must be 20 bytes: {a}");
    }
    let mut w = [0u8; 32];
    w[12..].copy_from_slice(&b);
    Ok(w)
}

fn domain_separator(name: &str, version: &str, chain: u64, contract: &str) -> Result<[u8; 32]> {
    let th = keccak(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    let mut buf = Vec::with_capacity(32 * 5);
    buf.extend_from_slice(&th);
    buf.extend_from_slice(&keccak(name.as_bytes()));
    buf.extend_from_slice(&keccak(version.as_bytes()));
    buf.extend_from_slice(&word_u64(chain));
    buf.extend_from_slice(&word_addr(contract)?);
    Ok(keccak(&buf))
}

/// A Polymarket order, amounts in 6-decimal units.
#[derive(Clone, Debug)]
pub struct PmOrder {
    pub salt: u64,
    pub maker: String,
    pub signer: String,
    pub token_id: String,
    pub maker_amount: u64,
    pub taker_amount: u64,
    /// 0 = BUY, 1 = SELL
    pub side: u8,
    /// 0 EOA, 1 proxy, 2 Safe, 3 deposit wallet
    pub signature_type: u8,
    /// Unix ms.
    pub timestamp: u64,
}

/// (domain version, exchange) for a market.
fn exchange(neg_risk: bool, v2: bool) -> (&'static str, &'static str) {
    if v2 {
        ("3", V2_EXCHANGE)
    } else if neg_risk {
        ("2", NEG_RISK_EXCHANGE)
    } else {
        ("2", EXCHANGE)
    }
}

fn order_struct_hash(o: &PmOrder) -> Result<[u8; 32]> {
    let mut buf = Vec::with_capacity(32 * 12);
    buf.extend_from_slice(&keccak(ORDER_TYPE.as_bytes()));
    buf.extend_from_slice(&word_u64(o.salt));
    buf.extend_from_slice(&word_addr(&o.maker)?);
    buf.extend_from_slice(&word_addr(&o.signer)?);
    buf.extend_from_slice(&word_dec(&o.token_id)?);
    buf.extend_from_slice(&word_u64(o.maker_amount));
    buf.extend_from_slice(&word_u64(o.taker_amount));
    buf.extend_from_slice(&word_u64(o.side as u64));
    buf.extend_from_slice(&word_u64(o.signature_type as u64));
    buf.extend_from_slice(&word_u64(o.timestamp));
    buf.extend_from_slice(&[0u8; 32]); // metadata
    buf.extend_from_slice(&[0u8; 32]); // builder
    Ok(keccak(&buf))
}

/// The exchange domain separator for a market.
fn app_domain(neg_risk: bool, v2: bool) -> Result<[u8; 32]> {
    let (ver, contract) = exchange(neg_risk, v2);
    domain_separator("Polymarket CTF Exchange", ver, CHAIN_ID, contract)
}

/// Types 0-2: the Order signed directly under the exchange domain.
fn order_digest(o: &PmOrder, neg_risk: bool, v2: bool) -> Result<[u8; 32]> {
    let mut m = vec![0x19, 0x01];
    m.extend_from_slice(&app_domain(neg_risk, v2)?);
    m.extend_from_slice(&order_struct_hash(o)?);
    Ok(keccak(&m))
}

/// Type 3 (deposit wallet), ERC-7739: the Order is the `contents` of a TypedDataSign message
/// whose own fields are the deposit wallet's domain (name "DepositWallet", version "1", chain 137,
/// verifyingContract = the wallet, salt 0), signed under the exchange domain. The signature sent is
/// inner signature ++ exchange domain separator ++ Order hash ++ Order type string ++ its length
/// (2 bytes).
fn deposit_wallet_signature(pk: &str, o: &PmOrder, neg_risk: bool, v2: bool) -> Result<String> {
    let app = app_domain(neg_risk, v2)?;
    let contents = order_struct_hash(o)?;
    let tds_type = format!("TypedDataSign(Order contents,string name,string version,uint256 chainId,address verifyingContract,bytes32 salt){ORDER_TYPE}");
    let mut t = Vec::with_capacity(32 * 7);
    t.extend_from_slice(&keccak(tds_type.as_bytes()));
    t.extend_from_slice(&contents);
    t.extend_from_slice(&keccak(b"DepositWallet"));
    t.extend_from_slice(&keccak(b"1"));
    t.extend_from_slice(&word_u64(CHAIN_ID));
    t.extend_from_slice(&word_addr(&o.maker)?);
    t.extend_from_slice(&[0u8; 32]);
    let mut m = vec![0x19, 0x01];
    m.extend_from_slice(&app);
    m.extend_from_slice(&keccak(&t));
    let inner = hex_bytes(&sign_digest(pk, &keccak(&m))?)?;
    let mut out = inner;
    out.extend_from_slice(&app);
    out.extend_from_slice(&contents);
    out.extend_from_slice(ORDER_TYPE.as_bytes());
    out.extend_from_slice(&(ORDER_TYPE.len() as u16).to_be_bytes());
    Ok(format!("0x{}", to_hex(&out)))
}

fn sign_digest(pk: &str, d: &[u8; 32]) -> Result<String> {
    let k = signing_key(pk)?;
    let (sig, rec) = k.sign_prehash_recoverable(d).context("signing failed")?;
    let mut out = sig.to_bytes().to_vec();
    out.push(27 + rec.to_byte());
    Ok(format!("0x{}", to_hex(&out)))
}

/// Per-token trading facts from the CLOB, cached 10 minutes (they rarely change and each lookup
/// costs a round trip before the order).
#[derive(Clone, Copy, Debug, serde::Serialize)]
pub struct Facts {
    pub fee_bps: u64,
    pub tick: f64,
    pub neg_risk: bool,
    /// Smallest order in shares.
    pub min_size: f64,
    /// A Protocol V2 market (signed with the V2 exchange domain).
    pub v2: bool,
}

static FACTS: std::sync::LazyLock<parking_lot::Mutex<std::collections::HashMap<String, (crate::model::Ms, Facts)>>> = std::sync::LazyLock::new(Default::default);

pub async fn token_facts(http: &reqwest::Client, token: &str) -> Result<Facts> {
    let now = crate::model::now_ms();
    if let Some((t, f)) = FACTS.lock().get(token) {
        if now - t < 600_000 {
            return Ok(*f);
        }
    }
    let get = |path: String| async move {
        let r = http.get(format!("{}{path}", clob())).send().await?;
        let s = r.status();
        let t = r.text().await?;
        if !s.is_success() {
            bail!("{path}: HTTP {s}: {}", t.chars().take(200).collect::<String>());
        }
        Ok::<Value, anyhow::Error>(serde_json::from_str(&t).unwrap_or(Value::Null))
    };
    let (fee, book, neg) = tokio::join!(get(format!("/fee-rate?token_id={token}")), get(format!("/book?token_id={token}")), get(format!("/neg-risk?token_id={token}")));
    let book = book?;
    let f = Facts {
        fee_bps: fee.ok().and_then(|v| v["base_fee"].as_u64().or_else(|| v["fee_rate_bps"].as_u64())).unwrap_or(0),
        tick: crate::books::num(&book["tick_size"]).unwrap_or(0.01),
        neg_risk: neg.ok().and_then(|v| v["neg_risk"].as_bool()).or_else(|| book["neg_risk"].as_bool()).unwrap_or(false),
        min_size: crate::books::num(&book["min_order_size"]).unwrap_or(5.0),
        v2: book["version"].as_str().is_some_and(|v| v.eq_ignore_ascii_case("v2")),
    };
    FACTS.lock().insert(token.to_string(), (now, f));
    Ok(f)
}

/// Shares of a token the account can sell now (CLOB balance, L2 auth).
pub async fn pm_shares(http: &reqwest::Client, c: &PmCreds, token: &str) -> Result<f64> {
    let path = "/balance-allowance";
    let mut req = http.get(format!("{CLOB}{path}?asset_type=CONDITIONAL&token_id={token}&signature_type={}", c.signature_type));
    for (k, v) in crate::pmacct::l2_headers(c, "GET", path, "")? {
        req = req.header(k, v);
    }
    let v: Value = req.send().await?.json().await?;
    Ok(crate::books::num(&v["balance"]).unwrap_or(0.0) / 1e6)
}

/// Buy or sell `shares` (whole) of a Polymarket token at a limit `price`, fill-and-kill (or
/// fill-or-kill when `all_or_none`). Returns what filled. A sale right after a buy waits (up to
/// 30 s) for the bought shares to settle into the wallet: Polymarket refuses to sell them before.
pub async fn pm_order(http: &reqwest::Client, c: &PmCreds, token: &str, buy: bool, price: f64, shares: f64, all_or_none: bool) -> Result<Fill> {
    let mut waited = 0;
    if !buy {
        let t0 = crate::model::now_ms();
        let mut tries = 0;
        loop {
            let have = pm_shares(http, c, token).await.unwrap_or(0.0);
            if have + 1e-6 >= shares.floor() || crate::model::now_ms() - t0 > 30_000 {
                break;
            }
            tries += 1;
            tokio::time::sleep(std::time::Duration::from_millis(if tries < 10 { 500 } else { 1_000 })).await;
        }
        waited = crate::model::now_ms() - t0;
    }
    let mut f = pm_order_once(http, c, token, buy, price, shares, all_or_none).await?;
    f.settle_wait_ms = waited;
    Ok(f)
}

async fn pm_order_once(http: &reqwest::Client, c: &PmCreds, token: &str, buy: bool, price: f64, shares: f64, all_or_none: bool) -> Result<Fill> {
    let signer = signer_address(&c.private_key).context("Polymarket trading key")?;
    if c.api_key.trim().is_empty() || c.api_secret.trim().is_empty() || c.passphrase.trim().is_empty() {
        bail!("Polymarket API key / secret / passphrase missing (Settings)");
    }
    let wallet = if c.wallet.trim().is_empty() { signer.clone() } else { c.wallet.trim().to_lowercase() };
    // Who makes the order: the EOA (0), its proxy / Safe with the EOA as signer (1, 2), or the
    // deposit wallet as both (3).
    let sig_type = if wallet == signer { 0 } else { c.signature_type };
    let (maker, order_signer) = match sig_type {
        0 => (signer.clone(), signer.clone()),
        3 => (wallet.clone(), wallet.clone()),
        _ => (wallet.clone(), signer.clone()),
    };
    let t_prep = crate::model::now_ms();
    let Facts { tick, neg_risk: neg, v2, .. } = token_facts(http, token).await?;
    let prep_ms = crate::model::now_ms() - t_prep;
    let px = if buy { (price / tick).floor() * tick } else { (price / tick).ceil() * tick };
    let px = (px * 100.0).round() / 100.0; // cent prices: amounts keep 2 decimals
    // Buys: whole shares. Sales: hundredths of a share, so everything bought can be sold (a buy
    // filled under its limit returns a fraction more shares than ordered).
    let n = if buy { shares.floor() } else { (shares * 100.0 + 1e-6).floor() / 100.0 };
    if n < 1.0 || !(0.01..=0.99).contains(&px) {
        bail!("order too small or price out of range ({n} @ {px})");
    }
    // Dollars: cents on a buy; a sale of hundredths at a cent price needs 4 decimals.
    let usdc = if buy { ((n * px) * 100.0).round() / 100.0 } else { ((n * px) * 1e4).round() / 1e4 };
    let (maker_amount, taker_amount) = if buy { ((usdc * 1e6).round() as u64, (n * 1e6).round() as u64) } else { ((n * 1e6).round() as u64, (usdc * 1e6).round() as u64) };
    let o = PmOrder {
        salt: rand::random::<u32>() as u64,
        maker,
        signer: order_signer,
        token_id: token.to_string(),
        maker_amount,
        taker_amount,
        side: if buy { 0 } else { 1 },
        signature_type: sig_type,
        timestamp: crate::model::now_ms() as u64,
    };
    let sig = if sig_type == 3 { deposit_wallet_signature(&c.private_key, &o, neg, v2)? } else { sign_digest(&c.private_key, &order_digest(&o, neg, v2)?)? };
    let zero32 = format!("0x{}", "0".repeat(64));
    let body = json!({
        "deferExec": false,
        "order": {
            "builder": zero32, "expiration": "0", "maker": o.maker, "makerAmount": o.maker_amount.to_string(),
            "metadata": zero32, "salt": o.salt, "side": if buy { "BUY" } else { "SELL" }, "signature": sig,
            "signatureType": o.signature_type, "signer": o.signer, "takerAmount": o.taker_amount.to_string(),
            "timestamp": o.timestamp.to_string(), "tokenId": o.token_id,
        },
        "orderType": if all_or_none { "FOK" } else { "FAK" },
        "owner": c.api_key.trim(),
        "postOnly": false,
    })
    .to_string();
    let mut req = http.post(format!("{CLOB}/order")).header("Content-Type", "application/json").body(body.clone());
    for (k, v) in crate::pmacct::l2_headers(c, "POST", "/order", &body)? {
        req = req.header(k, v);
    }
    let sent_ms = crate::model::now_ms();
    let r = req.send().await?;
    let status = r.status();
    let text = r.text().await?;
    let latency_ms = crate::model::now_ms() - sent_ms;
    let v: Value = serde_json::from_str(&text).unwrap_or(json!({"text": text}));
    if !status.is_success() || v["success"].as_bool() == Some(false) {
        bail!("Polymarket order refused (HTTP {status}): {}", v["errorMsg"].as_str().or(v["error"].as_str()).unwrap_or(&text.chars().take(200).collect::<String>()));
    }
    // Buy: making = USDC paid, taking = shares got. Sell: making = shares sold, taking = USDC got.
    let making = crate::books::num(&v["makingAmount"]).unwrap_or(0.0);
    let taking = crate::books::num(&v["takingAmount"]).unwrap_or(0.0);
    let (mut filled, usd) = if buy { (taking, making) } else { (making, taking) };
    let mut avg = if filled > 0.0 { usd / filled } else { 0.0 };
    let mut status: String = v["status"].as_str().unwrap_or("").into();
    let id: String = v["orderID"].as_str().unwrap_or("").into();
    let mut match_delay_ms = 0;
    let mut fee_seen: Option<f64> = None;
    // Live sports: Polymarket answers "delayed" and matches a few seconds later. Wait for the
    // order's final state (up to 15 s) and take the fill from it.
    if status.eq_ignore_ascii_case("delayed") && !id.is_empty() {
        let t0 = crate::model::now_ms();
        let path = format!("/data/order/{id}");
        loop {
            tokio::time::sleep(std::time::Duration::from_millis(400)).await;
            let mut req = http.get(format!("{CLOB}{path}"));
            for (k, h) in crate::pmacct::l2_headers(c, "GET", &path, "")? {
                req = req.header(k, h);
            }
            let o: Value = match req.send().await {
                Ok(r) => r.json().await.unwrap_or(Value::Null),
                Err(_) => Value::Null,
            };
            let st = o["status"].as_str().unwrap_or("").to_uppercase();
            let done = matches!(st.as_str(), "MATCHED" | "CANCELED" | "CANCELLED" | "UNMATCHED" | "INVALID");
            if done || crate::model::now_ms() - t0 > 15_000 {
                filled = crate::books::num(&o["size_matched"]).unwrap_or(filled);
                if filled > 0.0 && avg == 0.0 {
                    // The order record only has the limit price: take the real execution price
                    // from its trades (each maker's price, flipped when the maker traded the
                    // complementary token).
                    let (mut n, mut usd) = (0.0, 0.0);
                    for tid in o["associate_trades"].as_array().into_iter().flatten().filter_map(|x| x.as_str()) {
                        let tpath = "/data/trades";
                        let mut req = http.get(format!("{CLOB}{tpath}?id={tid}"));
                        for (k, h) in crate::pmacct::l2_headers(c, "GET", tpath, "")? {
                            req = req.header(k, h);
                        }
                        let Ok(r) = req.send().await else { continue };
                        let tv: Value = r.json().await.unwrap_or(Value::Null);
                        let t = tv["data"].as_array().and_then(|a| a.first().cloned()).unwrap_or(tv);
                        if fee_seen.is_none() {
                            fee_seen = crate::books::num(&t["fee_rate_bps"]);
                        }
                        for m in t["maker_orders"].as_array().into_iter().flatten() {
                            let (Some(q), Some(p)) = (crate::books::num(&m["matched_amount"]), crate::books::num(&m["price"])) else { continue };
                            let p = if m["asset_id"].as_str() == Some(token) { p } else { 1.0 - p };
                            n += q;
                            usd += q * p;
                        }
                    }
                    avg = if n > 0.0 { usd / n } else { crate::books::num(&o["price"]).unwrap_or(px) };
                }
                status = if done { st.to_lowercase() } else { format!("still {} after 15 s", if st.is_empty() { "unknown" } else { &st }) };
                match_delay_ms = crate::model::now_ms() - t0;
                break;
            }
        }
    }
    Ok(Fill { filled, avg, order_id: id, status, raw: v, sent_ms, latency_ms, prep_ms, match_delay_ms, settle_wait_ms: 0, fee_bps: fee_seen })
}

/// Buy or sell `count` Kalshi contracts on `ticker`, side "yes"/"no", at a limit price (0..1)
/// for that side; fill-or-kill when `all_or_none`, else immediate-or-cancel.
pub async fn kalshi_order(http: &reqwest::Client, c: &KalshiCreds, ticker: &str, buy: bool, yes_side: bool, price: f64, count: f64, all_or_none: bool) -> Result<Fill> {
    if !crate::kalacct::has_key(c) {
        bail!("Kalshi API key missing (Kalshi page)");
    }
    let cents = (price * 100.0).round().clamp(1.0, 99.0) as i64;
    let n = count.floor() as i64;
    if n < 1 {
        bail!("order too small");
    }
    let path = "/trade-api/v2/portfolio/orders";
    let mut body = json!({
        "ticker": ticker, "action": if buy { "buy" } else { "sell" }, "side": if yes_side { "yes" } else { "no" },
        "count": n, "type": "limit", "time_in_force": if all_or_none { "fill_or_kill" } else { "immediate_or_cancel" },
        "client_order_id": format!("swifteye-{}-{}", crate::clock::now_ms(), rand::random::<u32>()),
    });
    body[if yes_side { "yes_price" } else { "no_price" }] = json!(cents);
    let body = body.to_string();
    let mut req = http.post(format!("{KALSHI}{path}")).header("Content-Type", "application/json").body(body);
    for (k, v) in crate::kalacct::headers(c, "POST", path)? {
        req = req.header(k, v);
    }
    let sent_ms = crate::model::now_ms();
    let r = req.send().await?;
    let status = r.status();
    let text = r.text().await?;
    let latency_ms = crate::model::now_ms() - sent_ms;
    let v: Value = serde_json::from_str(&text).unwrap_or(json!({"text": text}));
    if !status.is_success() {
        bail!("Kalshi order refused (HTTP {status}): {}", text.chars().take(300).collect::<String>());
    }
    let o = &v["order"];
    let filled = crate::books::num(&o["fill_count_fp"]).or_else(|| crate::books::num(&o["fill_count"])).unwrap_or_else(|| {
        // Older shape: count - remaining.
        crate::books::num(&o["count"]).unwrap_or(0.0) - crate::books::num(&o["remaining_count"]).unwrap_or(0.0)
    });
    let paid = crate::books::num(&o["taker_fill_cost_dollars"]).or_else(|| crate::books::num(&o["taker_fill_cost"]).map(|c| c / 100.0));
    let avg = match paid {
        Some(p) if filled > 0.0 => p / filled,
        _ => cents as f64 / 100.0,
    };
    Ok(Fill { filled: filled.max(0.0), avg, order_id: o["order_id"].as_str().unwrap_or("").into(), status: o["status"].as_str().unwrap_or("").into(), raw: v, sent_ms, latency_ms, prep_ms: 0, match_delay_ms: 0, settle_wait_ms: 0, fee_bps: None })
}

// ---------------------------------------------------------------- API credentials from the key

/// Polymarket's L1 proof: an EIP-712 "ClobAuth" message signed by the trading key.
fn clob_auth_headers(pk: &str, ts: &str) -> Result<Vec<(&'static str, String)>> {
    let addr = signer_address(pk)?;
    let dt = keccak(b"EIP712Domain(string name,string version,uint256 chainId)");
    let mut d = Vec::new();
    d.extend_from_slice(&dt);
    d.extend_from_slice(&keccak(b"ClobAuthDomain"));
    d.extend_from_slice(&keccak(b"1"));
    d.extend_from_slice(&word_u64(CHAIN_ID));
    let ds = keccak(&d);
    let th = keccak(b"ClobAuth(address address,string timestamp,uint256 nonce,string message)");
    let mut m = Vec::new();
    m.extend_from_slice(&th);
    m.extend_from_slice(&word_addr(&addr)?);
    m.extend_from_slice(&keccak(ts.as_bytes()));
    m.extend_from_slice(&word_u64(0));
    m.extend_from_slice(&keccak(b"This message attests that I control the given wallet"));
    let sh = keccak(&m);
    let mut x = vec![0x19, 0x01];
    x.extend_from_slice(&ds);
    x.extend_from_slice(&sh);
    let sig = sign_digest(pk, &keccak(&x))?;
    Ok(vec![("POLY_ADDRESS", addr), ("POLY_SIGNATURE", sig), ("POLY_TIMESTAMP", ts.to_string()), ("POLY_NONCE", "0".to_string())])
}

/// The API key, secret and passphrase belonging to the trading key: the existing ones if the key
/// already has them (derive), else new ones (create). Returns (key, secret, passphrase).
pub async fn pm_api_from_key(http: &reqwest::Client, pk: &str) -> Result<(String, String, String)> {
    let parse = |v: &Value| -> Option<(String, String, String)> {
        Some((v["apiKey"].as_str()?.to_string(), v["secret"].as_str()?.to_string(), v["passphrase"].as_str()?.to_string()))
    };
    let ts = (crate::model::now_ms() / 1000).to_string();
    let mut req = http.get(format!("{CLOB}/auth/derive-api-key"));
    for (k, v) in clob_auth_headers(pk, &ts)? {
        req = req.header(k, v);
    }
    let r = req.send().await?;
    if r.status().is_success() {
        if let Some(x) = parse(&r.json::<Value>().await?) {
            return Ok(x);
        }
    }
    let ts = (crate::model::now_ms() / 1000).to_string();
    let mut req = http.post(format!("{CLOB}/auth/api-key"));
    for (k, v) in clob_auth_headers(pk, &ts)? {
        req = req.header(k, v);
    }
    let r = req.send().await?;
    let st = r.status();
    let t = r.text().await?;
    if !st.is_success() {
        bail!("Polymarket refused (HTTP {st}): {}", t.chars().take(200).collect::<String>());
    }
    parse(&serde_json::from_str(&t)?).context("no credentials in Polymarket's reply")
}

// ---------------------------------------------------------------- resting (maker) orders
//
// Used only by maker.rs, and only while its Real switch is on. A resting order is a GTC limit
// order sent post-only: the venue refuses it if it would trade at once, so it can only ever be the
// resting side of a trade (no fee). Facts from docs.polymarket.com, read 24 Nov 2026:
// `POST /order` with `"orderType": "GTC", "postOnly": true`; a post-only order that would cross
// is refused with "invalid post-only order: order crosses book"; `DELETE /orders` takes a JSON
// array of order ids and answers `{"canceled": [...], "not_canceled": {id: reason}}`;
// `GET /data/orders` lists the key's open orders (`size_matched` = shares filled so far);
// `POST /v1/heartbeats` arms the venue's own dead-man switch (see `pm_heartbeat`).
// NOT exercised against the live venue while this was written: the first real call is the owner's
// test (maker.rs `test`), which places one order far from the price and cancels it.

/// What the venue answered to one resting order.
#[derive(Clone, Debug, serde::Serialize)]
pub struct RestAck {
    pub order_id: String,
    /// "live" = resting. Anything else is unexpected for a post-only order and is reported as is.
    pub status: String,
    pub price: f64,
    pub shares: f64,
    pub sent_ms: crate::model::Ms,
    pub latency_ms: i64,
    pub prep_ms: i64,
}

/// Price and size of a resting order as they go on the wire: the price to the cent (it must also
/// sit on the market's own tick), the size in hundredths of a share, cut down.
pub fn rest_px_size(price: f64, shares: f64, tick: f64) -> Result<(f64, f64)> {
    let px = (price * 100.0).round() / 100.0;
    if (px - price).abs() > 1e-6 {
        bail!("a resting order's price must be whole cents ({price})");
    }
    if !(0.01..=0.99).contains(&px) {
        bail!("price out of range ({px})");
    }
    let steps = px / tick.max(1e-6);
    if (steps - steps.round()).abs() > 1e-6 {
        bail!("price {px} is not on this market's tick ({tick})");
    }
    let n = (shares * 100.0 + 1e-6).floor() / 100.0;
    if n <= 0.0 {
        bail!("no shares");
    }
    Ok((px, n))
}

/// (makerAmount, takerAmount) in 6-decimal units. Buy: dollars given, shares got. Sell: shares
/// given, dollars got. Dollars keep 4 decimals (hundredths of a share at a cent price).
fn rest_amounts(buy: bool, px: f64, n: f64) -> (u64, u64) {
    let usdc = ((n * px) * 1e4).round() / 1e4;
    if buy {
        ((usdc * 1e6).round() as u64, (n * 1e6).round() as u64)
    } else {
        ((n * 1e6).round() as u64, (usdc * 1e6).round() as u64)
    }
}

/// Who makes and who signs an order for these credentials: (maker, signer, signature type).
fn pm_parties(c: &PmCreds) -> Result<(String, String, u8)> {
    let signer = signer_address(&c.private_key).context("Polymarket trading key")?;
    if c.api_key.trim().is_empty() || c.api_secret.trim().is_empty() || c.passphrase.trim().is_empty() {
        bail!("Polymarket API key / secret / passphrase missing (Settings)");
    }
    let wallet = if c.wallet.trim().is_empty() { signer.clone() } else { c.wallet.trim().to_lowercase() };
    let sig_type = if wallet == signer { 0 } else { c.signature_type };
    Ok(match sig_type {
        0 => (signer.clone(), signer, 0),
        3 => (wallet.clone(), wallet, 3),
        t => (wallet, signer, t),
    })
}

/// The signed JSON body of one resting order (GTC, post-only). No network: unit-tested.
fn rest_order_body(c: &PmCreds, token: &str, buy: bool, px: f64, n: f64, neg: bool, v2: bool, salt: u64, ts_ms: u64) -> Result<String> {
    let (maker, order_signer, sig_type) = pm_parties(c)?;
    let (maker_amount, taker_amount) = rest_amounts(buy, px, n);
    let o = PmOrder { salt, maker, signer: order_signer, token_id: token.to_string(), maker_amount, taker_amount, side: if buy { 0 } else { 1 }, signature_type: sig_type, timestamp: ts_ms };
    let sig = if sig_type == 3 { deposit_wallet_signature(&c.private_key, &o, neg, v2)? } else { sign_digest(&c.private_key, &order_digest(&o, neg, v2)?)? };
    let zero32 = format!("0x{}", "0".repeat(64));
    Ok(json!({
        "deferExec": false,
        "order": {
            "builder": zero32, "expiration": "0", "maker": o.maker, "makerAmount": o.maker_amount.to_string(),
            "metadata": zero32, "salt": o.salt, "side": if buy { "BUY" } else { "SELL" }, "signature": sig,
            "signatureType": o.signature_type, "signer": o.signer, "takerAmount": o.taker_amount.to_string(),
            "timestamp": o.timestamp.to_string(), "tokenId": o.token_id,
        },
        "orderType": "GTC",
        "owner": c.api_key.trim(),
        "postOnly": true,
    })
    .to_string())
}

async fn l2_send(http: &reqwest::Client, c: &PmCreds, method: reqwest::Method, path: &str, query: &str, body: Option<String>) -> Result<(reqwest::StatusCode, Value, String)> {
    let b = body.clone().unwrap_or_default();
    let mut req = http.request(method.clone(), format!("{}{path}{query}", clob()));
    if let Some(b) = body {
        req = req.header("Content-Type", "application/json").body(b);
    }
    for (k, v) in crate::pmacct::l2_headers(c, method.as_str(), path, &b)? {
        req = req.header(k, v);
    }
    let r = req.send().await?;
    let st = r.status();
    let text = r.text().await?;
    let v: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
    Ok((st, v, text))
}

/// Place one resting order: `shares` of `token` at `price`, buy or sell, post-only.
pub async fn pm_rest_place(http: &reqwest::Client, c: &PmCreds, token: &str, buy: bool, price: f64, shares: f64) -> Result<RestAck> {
    let t_prep = crate::model::now_ms();
    let Facts { tick, neg_risk: neg, v2, min_size, .. } = token_facts(http, token).await?;
    let prep_ms = crate::model::now_ms() - t_prep;
    let (px, n) = rest_px_size(price, shares, tick)?;
    if n + 1e-9 < min_size {
        bail!("under this market's smallest order ({n} < {min_size} shares)");
    }
    let body = rest_order_body(c, token, buy, px, n, neg, v2, rand::random::<u32>() as u64, crate::model::now_ms() as u64)?;
    let sent_ms = crate::model::now_ms();
    let (status, v, text) = l2_send(http, c, reqwest::Method::POST, "/order", "", Some(body)).await?;
    let latency_ms = crate::model::now_ms() - sent_ms;
    if !status.is_success() || v["success"].as_bool() == Some(false) {
        bail!("Polymarket refused the resting order (HTTP {status}): {}", v["errorMsg"].as_str().or(v["error"].as_str()).unwrap_or(&text.chars().take(200).collect::<String>()));
    }
    let id = v["orderID"].as_str().unwrap_or("").to_string();
    if id.is_empty() {
        bail!("Polymarket accepted the order but gave no order id: {}", text.chars().take(200).collect::<String>());
    }
    Ok(RestAck { order_id: id, status: v["status"].as_str().unwrap_or("").to_lowercase(), price: px, shares: n, sent_ms, latency_ms, prep_ms })
}

/// Cancel resting orders by id. Returns (cancelled ids, [(id, the venue's reason it was not)]).
pub async fn pm_cancel(http: &reqwest::Client, c: &PmCreds, ids: &[String]) -> Result<(Vec<String>, Vec<(String, String)>)> {
    if ids.is_empty() {
        return Ok((Vec::new(), Vec::new()));
    }
    let (status, v, text) = l2_send(http, c, reqwest::Method::DELETE, "/orders", "", Some(serde_json::to_string(ids)?)).await?;
    if !status.is_success() {
        bail!("Polymarket cancel: HTTP {status}: {}", text.chars().take(200).collect::<String>());
    }
    let done = v["canceled"].as_array().into_iter().flatten().filter_map(|x| x.as_str().map(str::to_string)).collect();
    let not = v["not_canceled"].as_object().into_iter().flatten().map(|(k, r)| (k.clone(), r.as_str().map(str::to_string).unwrap_or_else(|| r.to_string()))).collect();
    Ok((done, not))
}

/// The API key's open orders, every page: order id -> (shares filled so far, status).
pub async fn pm_open_orders(http: &reqwest::Client, c: &PmCreds) -> Result<std::collections::HashMap<String, (f64, String)>> {
    let mut out = std::collections::HashMap::new();
    let mut cursor = String::new();
    for _ in 0..20 {
        let q = if cursor.is_empty() { String::new() } else { format!("?next_cursor={cursor}") };
        let (status, v, text) = l2_send(http, c, reqwest::Method::GET, "/data/orders", &q, None).await?;
        if !status.is_success() {
            bail!("Polymarket open orders: HTTP {status}: {}", text.chars().take(200).collect::<String>());
        }
        let rows = v["data"].as_array().or_else(|| v.as_array()).cloned().unwrap_or_default();
        for r in &rows {
            if let Some(id) = r["id"].as_str() {
                out.insert(id.to_string(), (crate::books::num(&r["size_matched"]).unwrap_or(0.0), r["status"].as_str().unwrap_or("").to_uppercase()));
            }
        }
        cursor = v["next_cursor"].as_str().unwrap_or("").to_string();
        if rows.is_empty() || cursor.is_empty() || cursor == "LTE=" {
            break;
        }
    }
    Ok(out)
}

/// One order by id: (shares filled, status in capitals: LIVE, MATCHED, CANCELED, ...).
pub async fn pm_order_state(http: &reqwest::Client, c: &PmCreds, id: &str) -> Result<(f64, String)> {
    let path = format!("/data/order/{id}");
    let (status, v, text) = l2_send(http, c, reqwest::Method::GET, &path, "", None).await?;
    if !status.is_success() || v.is_null() {
        bail!("Polymarket order {id}: HTTP {status}: {}", text.chars().take(200).collect::<String>());
    }
    Ok((crate::books::num(&v["size_matched"]).unwrap_or(0.0), v["status"].as_str().unwrap_or("").to_uppercase()))
}

/// Polymarket's own dead-man switch. The first accepted heartbeat ARMS it for this API key: from
/// then on, 10 s without one makes the venue cancel EVERY open order of the key (all markets, all
/// programs). Send every 5 s with the id the last reply gave ("" the first time); a wrong id is
/// answered with the expected one, which is sent again once. Returns the id for the next call.
pub async fn pm_heartbeat(http: &reqwest::Client, c: &PmCreds, id: &str) -> Result<String> {
    let mut id = id.to_string();
    for _ in 0..2 {
        let (status, v, text) = l2_send(http, c, reqwest::Method::POST, "/v1/heartbeats", "", Some(json!({"heartbeat_id": id}).to_string())).await?;
        let next = v["heartbeat_id"].as_str().unwrap_or("").to_string();
        if status.is_success() && !next.is_empty() {
            return Ok(next);
        }
        if next.is_empty() || next == id {
            bail!("Polymarket heartbeat: HTTP {status}: {}", text.chars().take(200).collect::<String>());
        }
        id = next;
    }
    bail!("Polymarket heartbeat: the id was refused twice")
}

/// What the Polymarket account is worth now: free cash + its positions at Polymarket's own marks.
pub async fn pm_equity(http: &reqwest::Client, c: &PmCreds) -> Result<f64> {
    let cash = pm_cash(http, c).await?;
    let w = c.wallet.trim().to_lowercase();
    if w.is_empty() {
        bail!("no Polymarket wallet saved");
    }
    let v: Value = http.get(format!("https://data-api.polymarket.com/v2/value?user={w}")).send().await?.json().await?;
    let val = value_of(&v).context("no value in the reply")?;
    Ok(cash + val)
}

/// The positions' value in Polymarket's /v2/value reply: `[{"value": ..}]`, `{"value": ..}`, or (seen 26 Nov 2026:
/// the maker's loss guard could not read the account) `{"data": {"proxy_wallet": .., "value": ..}}` / `{"data": [..]}`.
fn value_of(v: &Value) -> Option<f64> {
    [v.get(0).map(|x| &x["value"]), Some(&v["data"]["value"]), v["data"].get(0).map(|x| &x["value"]), Some(&v["value"])]
        .into_iter()
        .flatten()
        .find_map(crate::books::num)
}

#[cfg(test)]
mod value_reply_tests {
    use super::*;
    #[test]
    fn every_shape_of_the_value_reply_is_read() {
        assert_eq!(value_of(&json!({"data": {"proxy_wallet": "0xabc", "value": 0.0}})), Some(0.0));
        assert_eq!(value_of(&json!({"data": {"value": "12.5"}})), Some(12.5));
        assert_eq!(value_of(&json!({"data": [{"value": 3.25}]})), Some(3.25));
        assert_eq!(value_of(&json!([{"user": "0xabc", "value": 7.0}])), Some(7.0));
        assert_eq!(value_of(&json!({"value": 1.5})), Some(1.5));
        assert_eq!(value_of(&json!({"data": {}})), None);
        assert_eq!(value_of(&json!([])), None);
    }

    #[test]
    fn both_shapes_of_the_positions_reply_are_read() {
        let new = json!({"data": [{"token_id": "111", "current_size": 5.0, "status": "OPEN"}, {"token_id": "222", "current_size": "0.004"}, {"token_id": "333", "current_size": "19.2"}], "pagination": {}});
        let h = held_of(&new);
        assert_eq!((h.get("111").copied(), h.get("222"), h.get("333").copied()), (Some(5.0), None, Some(19.2)));
        let old = json!([{"asset": "444", "size": 10.0}]);
        assert_eq!(held_of(&old).get("444").copied(), Some(10.0));
        assert!(held_of(&json!({"data": []})).is_empty());
        let mixed = json!({"data": [{"token_id": "111", "current_size": 5.0, "status": "OPEN", "redeemable": false}, {"token_id": "555", "current_size": 5.0, "status": "REDEEMABLE", "redeemable": true}]});
        let open = held_open(&mixed);
        assert_eq!((open.get("111").copied(), open.get("555")), (Some(5.0), None));
    }
}

// ---------------------------------------------------------------- one account, two bots

/// Free cash on one venue account as this process knows it: the last balance read, minus what was
/// bought since (the balance is re-read when older than 5 s).
pub struct Wallet {
    pub cash: f64,
    pub at: crate::model::Ms,
    pub spent: f64,
}

static PM_WALLET: std::sync::LazyLock<tokio::sync::Mutex<Wallet>> = std::sync::LazyLock::new(|| tokio::sync::Mutex::new(Wallet { cash: 0.0, at: 0, spent: 0.0 }));
static K_WALLET: std::sync::LazyLock<tokio::sync::Mutex<Wallet>> = std::sync::LazyLock::new(|| tokio::sync::Mutex::new(Wallet { cash: 0.0, at: 0, spent: 0.0 }));

/// USDC free on the Polymarket account (CLOB balance-allowance, L2 auth).
pub async fn pm_cash(http: &reqwest::Client, c: &PmCreds) -> Result<f64> {
    let path = "/balance-allowance";
    let mut req = http.get(format!("{CLOB}{path}?asset_type=COLLATERAL&signature_type={}", c.signature_type));
    for (k, v) in crate::pmacct::l2_headers(c, "GET", path, "")? {
        req = req.header(k, v);
    }
    let r = req.send().await?;
    let st = r.status();
    let t = r.text().await?;
    if !st.is_success() {
        bail!("Polymarket balance: HTTP {st}: {}", t.chars().take(200).collect::<String>());
    }
    let v: Value = serde_json::from_str(&t)?;
    Ok(crate::books::num(&v["balance"]).context("no balance in the reply")? / 1e6)
}

/// Dollars free on the Kalshi account.
pub async fn kalshi_cash(http: &reqwest::Client, c: &KalshiCreds) -> Result<f64> {
    let path = "/trade-api/v2/portfolio/balance";
    let mut req = http.get(format!("{KALSHI}{path}"));
    for (k, v) in crate::kalacct::headers(c, "GET", path)? {
        req = req.header(k, v);
    }
    let r = req.send().await?;
    let st = r.status();
    let t = r.text().await?;
    if !st.is_success() {
        bail!("Kalshi balance: HTTP {st}: {}", t.chars().take(200).collect::<String>());
    }
    let v: Value = serde_json::from_str(&t)?;
    crate::books::num(&v["balance_dollars"]).or_else(|| crate::books::num(&v["balance"]).map(|c| c / 100.0)).context("no balance in the reply")
}

/// Both bots trade the same accounts. Every real BUY goes through this: one order at a time per
/// venue (across both bots), and only when the account's free cash, after the venue reserve and
/// what was just bought, covers `amount`. Hold the returned guard while the order is sent, then
/// add what it cost to `guard.spent`.
pub async fn claim(venue: crate::venue::V, db: &std::path::Path, http: &reqwest::Client, amount: f64) -> Result<tokio::sync::MutexGuard<'static, Wallet>> {
    let s = crate::bots::settings();
    let (lock, reserve) = match venue {
        crate::venue::V::Pm => (&*PM_WALLET, s.pm_reserve),
        crate::venue::V::Kalshi => (&*K_WALLET, s.kalshi_reserve),
    };
    let mut w = lock.lock().await;
    let now = crate::model::now_ms();
    if now - w.at > 5_000 {
        w.cash = match venue {
            crate::venue::V::Pm => pm_cash(http, &crate::pmacct::load(db)).await?,
            crate::venue::V::Kalshi => kalshi_cash(http, &crate::kalacct::load(db)).await?,
        };
        w.at = now;
        w.spent = 0.0;
    }
    let free = w.cash - w.spent - reserve;
    if free < amount {
        bail!("{:?} account: ${free:.2} free after the ${reserve:.0} reserve, ${amount:.2} needed", venue);
    }
    Ok(w)
}

/// Token -> shares held, from Polymarket's /v2/positions reply in either shape seen: rows `[{"asset", "size"}]` (older) or
/// `{"data": [{"token_id", "current_size", ...}], "pagination": ..}` (26 Nov 2026). Shares under 0.01 are left out.
pub fn held_of(v: &Value) -> std::collections::HashMap<String, f64> {
    let rows = v.as_array().cloned().or_else(|| v["data"].as_array().cloned()).or_else(|| v["positions"].as_array().cloned()).unwrap_or_default();
    rows.iter()
        .filter_map(|r| {
            let t = r["token_id"].as_str().or_else(|| r["asset"].as_str())?.to_string();
            let n = crate::books::num(&r["current_size"]).or_else(|| crate::books::num(&r["size"]))?;
            (n >= 0.01).then_some((t, n))
        })
        .collect()
}

/// What the Polymarket account holds now: token -> shares.
pub async fn pm_positions(http: &reqwest::Client, c: &PmCreds) -> Result<std::collections::HashMap<String, f64>> {
    #[cfg(test)]
    if TEST_CLOB.lock().is_some() {
        bail!("the pretend exchange of a test: the account's positions are not read");
    }
    let w = c.wallet.trim().to_lowercase();
    if w.is_empty() {
        bail!("no Polymarket wallet saved");
    }
    let v: Value = http.get(format!("https://data-api.polymarket.com/v2/positions?user={w}&limit=500&sizeThreshold=0.01")).send().await?.json().await?;
    Ok(held_open(&v))
}

/// Like held_of, without the positions of markets already RESOLVED ("redeemable": true or status REDEEMABLE): their game
/// is over, they are paid (or worth nothing) at redemption and no longer trade. 26 Nov 2026: 5 shares of a lost match stayed
/// on the account as redeemable and kept the keeper's books apart from the bot's.
pub fn held_open(v: &Value) -> std::collections::HashMap<String, f64> {
    let rows = v.as_array().cloned().or_else(|| v["data"].as_array().cloned()).or_else(|| v["positions"].as_array().cloned()).unwrap_or_default();
    let done: std::collections::HashSet<String> = rows
        .iter()
        .filter(|r| r["redeemable"].as_bool() == Some(true) || r["status"].as_str().is_some_and(|x| x.eq_ignore_ascii_case("REDEEMABLE")))
        .filter_map(|r| r["token_id"].as_str().or_else(|| r["asset"].as_str()).map(String::from))
        .collect();
    held_of(v).into_iter().filter(|(t, _)| !done.contains(t)).collect()
}

/// Positions the accounts actually hold: Polymarket token -> shares, Kalshi ticker -> contracts
/// (+ Yes, - No).
pub async fn holdings(http: &reqwest::Client, pm: &PmCreds, k: &KalshiCreds) -> (Result<std::collections::HashMap<String, f64>>, Result<std::collections::HashMap<String, f64>>) {
    let pmh = async {
        let w = pm.wallet.trim().to_lowercase();
        if w.is_empty() {
            bail!("no Polymarket wallet saved");
        }
        let v: Value = http.get(format!("https://data-api.polymarket.com/v2/positions?user={w}&limit=500&sizeThreshold=0.01")).send().await?.json().await?;
        Ok(held_of(&v))
    };
    let kh = async {
        if !crate::kalacct::has_key(k) {
            bail!("no Kalshi key saved");
        }
        let path = "/trade-api/v2/portfolio/positions";
        let mut req = http.get(format!("{KALSHI}{path}?limit=1000&count_filter=position"));
        for (a, b) in crate::kalacct::headers(k, "GET", path)? {
            req = req.header(a, b);
        }
        let v: Value = req.send().await?.json().await?;
        Ok(v["market_positions"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|r| Some((r["ticker"].as_str()?.to_string(), crate::books::num(&r["position_fp"]).or_else(|| crate::books::num(&r["position"]))?)))
            .filter(|x| x.1 != 0.0)
            .collect())
    };
    tokio::join!(pmh, kh)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keccak_and_address_known_vectors() {
        assert_eq!(to_hex(&keccak(b"")), "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470");
        // Private key 1 -> the well-known address 0x7E5F…5Bdf.
        let pk = format!("{:064x}", 1);
        assert_eq!(signer_address(&pk).unwrap(), "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf");
    }

    #[test]
    fn eip712_domain_matches_the_spec_example() {
        // EIP-712 "Ether Mail" example domain separator.
        let d = domain_separator("Ether Mail", "1", 1, "0xCcCCccccCCCCcCCCCCCcCcCccCcCCCcCcccccccC").unwrap();
        assert_eq!(to_hex(&d), "f2cee375fa42b42143804025fc449deafd50cc031ca257e0b194a650a912090f");
    }

    #[test]
    fn deposit_wallet_signature_layout() {
        let pk = format!("{:064x}", 11);
        let w = "0x277892b3097439c4d0779163bc143455762f97c7";
        let o = PmOrder { salt: 5, maker: w.into(), signer: w.into(), token_id: "42".into(), maker_amount: 1_000_000, taker_amount: 2_000_000, side: 0, signature_type: 3, timestamp: 1_795_000_000_000 };
        let s = hex_bytes(&deposit_wallet_signature(&pk, &o, false, false).unwrap()).unwrap();
        // 65 inner + 32 app domain + 32 contents + type string + 2-byte length.
        assert_eq!(s.len(), 65 + 32 + 32 + ORDER_TYPE.len() + 2);
        assert_eq!(&s[65..97], &app_domain(false, false).unwrap());
        assert_eq!(&s[97..129], &order_struct_hash(&o).unwrap());
        let n = s.len();
        assert_eq!(u16::from_be_bytes([s[n - 2], s[n - 1]]) as usize, ORDER_TYPE.len());
    }

    #[test]
    fn clob_auth_signature_recovers_to_the_signer() {
        let pk = format!("{:064x}", 9);
        let h = clob_auth_headers(&pk, "1700000000").unwrap();
        assert_eq!(h[0].1, signer_address(&pk).unwrap());
        assert_eq!(hex_bytes(&h[1].1).unwrap().len(), 65);
    }

    #[test]
    fn big_decimal_words() {
        assert_eq!(word_dec("255").unwrap()[31], 255);
        assert_eq!(word_dec("256").unwrap()[30..], [1, 0]);
        let w = word_dec("29498536440894343989369031289293084556573417799065103660169559734904616858853").unwrap();
        assert_ne!(w, [0u8; 32]);
    }

    #[test]
    fn resting_order_prices_sizes_and_amounts() {
        assert_eq!(rest_px_size(0.49, 20.0, 0.01).unwrap(), (0.49, 20.0));
        assert_eq!(rest_px_size(0.49, 9.929, 0.001).unwrap(), (0.49, 9.92));
        assert_eq!(rest_px_size(0.50, 5.0, 0.0025).unwrap(), (0.5, 5.0));
        assert!(rest_px_size(0.495, 20.0, 0.001).is_err(), "half cents are refused");
        assert!(rest_px_size(0.49, 20.0, 0.1).is_err(), "off the market's tick");
        assert!(rest_px_size(1.0, 20.0, 0.01).is_err());
        assert!(rest_px_size(0.5, 0.0, 0.01).is_err());
        // Buy 20 at 51c: give $10.20, get 20 shares. Sell 9.92 at 49c: give 9.92 shares, get $4.8608.
        assert_eq!(rest_amounts(true, 0.51, 20.0), (10_200_000, 20_000_000));
        assert_eq!(rest_amounts(false, 0.49, 9.92), (9_920_000, 4_860_800));
    }

    #[test]
    fn resting_order_body_is_post_only_gtc_and_signed_by_the_key() {
        use k256::ecdsa::{RecoveryId, Signature, VerifyingKey};
        let pk = format!("{:064x}", 7);
        let me = signer_address(&pk).unwrap();
        let c = PmCreds { wallet: me.clone(), api_key: "key-1".into(), api_secret: "c2VjcmV0".into(), passphrase: "p".into(), private_key: pk.clone(), ..Default::default() };
        let v: Value = serde_json::from_str(&rest_order_body(&c, "123", false, 0.49, 9.92, false, false, 77, 1_795_000_000_000).unwrap()).unwrap();
        assert_eq!(v["orderType"], "GTC");
        assert_eq!(v["postOnly"], true);
        assert_eq!(v["owner"], "key-1");
        assert_eq!(v["order"]["side"], "SELL");
        assert_eq!(v["order"]["makerAmount"], "9920000");
        assert_eq!(v["order"]["takerAmount"], "4860800");
        assert_eq!(v["order"]["expiration"], "0");
        assert_eq!(v["order"]["maker"], me.as_str());
        // The signature is over exactly the order the body carries.
        let o = PmOrder { salt: 77, maker: me.clone(), signer: me.clone(), token_id: "123".into(), maker_amount: 9_920_000, taker_amount: 4_860_800, side: 1, signature_type: 0, timestamp: 1_795_000_000_000 };
        let d = order_digest(&o, false, false).unwrap();
        let s = hex_bytes(v["order"]["signature"].as_str().unwrap()).unwrap();
        let vk = VerifyingKey::recover_from_prehash(&d, &Signature::from_slice(&s[..64]).unwrap(), RecoveryId::from_byte(s[64] - 27).unwrap()).unwrap();
        assert_eq!(vk, *signing_key(&pk).unwrap().verifying_key());
        // No trading key, no order.
        assert!(rest_order_body(&PmCreds::default(), "123", true, 0.5, 5.0, false, false, 1, 1).is_err());
    }

    #[test]
    fn signatures_recover_to_the_signer() {
        use k256::ecdsa::{RecoveryId, Signature, VerifyingKey};
        let pk = format!("{:064x}", 7);
        let o = PmOrder { salt: 1, maker: signer_address(&pk).unwrap(), signer: signer_address(&pk).unwrap(), token_id: "123".into(), maker_amount: 5_000_000, taker_amount: 10_000_000, side: 0, signature_type: 0, timestamp: 1_795_000_000_000 };
        let d = order_digest(&o, false, false).unwrap();
        let s = hex_bytes(&sign_digest(&pk, &d).unwrap()).unwrap();
        assert_eq!(s.len(), 65);
        let sig = Signature::from_slice(&s[..64]).unwrap();
        let vk = VerifyingKey::recover_from_prehash(&d, &sig, RecoveryId::from_byte(s[64] - 27).unwrap()).unwrap();
        assert_eq!(vk, *signing_key(&pk).unwrap().verifying_key());
    }
}
