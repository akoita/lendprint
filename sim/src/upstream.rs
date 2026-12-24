//! Chain state at the fork block, read through the local relay.
//!
//! The relay is the only place this program reads from. It listens on 127.0.0.1, forwards
//! read methods only, and answers from a recording in tests. Every request names the fork
//! block, so the state never moves under a run.

use std::cell::RefCell;
use std::collections::HashMap;
use std::fmt;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::rc::Rc;

use revm::bytecode::Bytecode;
use revm::database_interface::{DBErrorMarker, DatabaseRef};
use revm::primitives::{
    Address, B256, Bytes, KECCAK_EMPTY, StorageKey, StorageValue, U256, keccak256,
};
use revm::state::AccountInfo;
use serde_json::{Value, json};

#[derive(Debug, Clone)]
pub struct UpstreamError(pub String);

impl fmt::Display for UpstreamError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for UpstreamError {}
impl DBErrorMarker for UpstreamError {}

/// A JSON-RPC client for `http://127.0.0.1:<port>`, and nothing else.
pub struct Relay {
    port: u16,
    next_id: RefCell<u64>,
    /// Requests sent, for the run's cost.
    pub requests: RefCell<u64>,
}

impl Relay {
    pub fn new(url: &str) -> Result<Self, UpstreamError> {
        let rest = url.strip_prefix("http://127.0.0.1:").ok_or_else(|| {
            UpstreamError(format!("the upstream must be the local relay, not {url}"))
        })?;
        let port = rest
            .trim_end_matches('/')
            .parse::<u16>()
            .map_err(|_| UpstreamError(format!("no port in {url}")))?;
        Ok(Self {
            port,
            next_id: RefCell::new(1),
            requests: RefCell::new(0),
        })
    }

    fn post(&self, body: &Value) -> Result<Value, UpstreamError> {
        let payload = body.to_string();
        let mut stream = TcpStream::connect(("127.0.0.1", self.port))
            .map_err(|e| UpstreamError(format!("cannot reach the relay: {e}")))?;
        let head = format!(
            "POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n\
             Content-Length: {}\r\nConnection: close\r\n\r\n",
            payload.len()
        );
        stream
            .write_all(head.as_bytes())
            .and_then(|_| stream.write_all(payload.as_bytes()))
            .map_err(|e| UpstreamError(format!("cannot write to the relay: {e}")))?;
        let mut raw = Vec::new();
        stream
            .read_to_end(&mut raw)
            .map_err(|e| UpstreamError(format!("cannot read from the relay: {e}")))?;
        let split = raw
            .windows(4)
            .position(|w| w == b"\r\n\r\n")
            .ok_or_else(|| UpstreamError("the relay sent no HTTP header".into()))?;
        serde_json::from_slice(&raw[split + 4..])
            .map_err(|e| UpstreamError(format!("the relay sent something that is not JSON: {e}")))
    }

    /// One call per request, sent together; the results in the same order.
    pub fn batch(&self, calls: &[(&str, Value)]) -> Result<Vec<Value>, UpstreamError> {
        let mut body = Vec::new();
        let mut ids = Vec::new();
        for (method, params) in calls {
            let mut id = self.next_id.borrow_mut();
            body.push(json!({"jsonrpc": "2.0", "id": *id, "method": method, "params": params}));
            ids.push(*id);
            *id += 1;
        }
        *self.requests.borrow_mut() += calls.len() as u64;
        let answer = self.post(&Value::Array(body))?;
        let items = answer.as_array().ok_or_else(|| {
            UpstreamError("the relay did not answer the batch with a list".into())
        })?;
        let mut by_id: HashMap<u64, &Value> = HashMap::new();
        for item in items {
            if let Some(id) = item.get("id").and_then(Value::as_u64) {
                by_id.insert(id, item);
            }
        }
        ids.iter()
            .zip(calls)
            .map(|(id, (method, _))| {
                let item = by_id
                    .get(id)
                    .ok_or_else(|| UpstreamError(format!("no answer for {method}")))?;
                if let Some(error) = item.get("error") {
                    return Err(UpstreamError(format!("{method}: {error}")));
                }
                Ok(item.get("result").cloned().unwrap_or(Value::Null))
            })
            .collect()
    }

    pub fn call(&self, method: &str, params: Value) -> Result<Value, UpstreamError> {
        Ok(self.batch(&[(method, params)])?.remove(0))
    }
}

pub fn hex_u256(value: &Value) -> Result<U256, UpstreamError> {
    let text = value
        .as_str()
        .ok_or_else(|| UpstreamError(format!("not a hex string: {value}")))?;
    U256::from_str_radix(text.trim_start_matches("0x"), 16)
        .map_err(|_| UpstreamError(format!("not a hex number: {text}")))
}

pub fn hex_bytes(value: &Value) -> Result<Bytes, UpstreamError> {
    let text = value
        .as_str()
        .ok_or_else(|| UpstreamError(format!("not a hex string: {value}")))?;
    decode_hex(text).map(Bytes::from)
}

pub fn decode_hex(text: &str) -> Result<Vec<u8>, UpstreamError> {
    let digits = text.trim_start_matches("0x");
    if !digits.len().is_multiple_of(2) {
        return Err(UpstreamError(format!("odd hex length: {text}")));
    }
    (0..digits.len())
        .step_by(2)
        .map(|i| {
            u8::from_str_radix(&digits[i..i + 2], 16)
                .map_err(|_| UpstreamError(format!("not hex: {text}")))
        })
        .collect()
}

/// What was read at the fork block. It never changes, so every snapshot shares it: a
/// revert drops writes, never reads.
#[derive(Default)]
struct Reads {
    accounts: HashMap<Address, AccountInfo>,
    storage: HashMap<(Address, StorageKey), StorageValue>,
}

/// The chain at one block, as revm reads it. Shared by every snapshot of a run.
#[derive(Clone)]
pub struct ForkSource {
    relay: Rc<Relay>,
    block: String,
    reads: Rc<RefCell<Reads>>,
}

impl ForkSource {
    pub fn new(relay: Rc<Relay>, block: u64) -> Self {
        Self {
            relay,
            block: format!("{block:#x}"),
            reads: Rc::default(),
        }
    }
}

fn address_hex(address: &Address) -> String {
    format!("{address:#x}")
}

impl DatabaseRef for ForkSource {
    type Error = UpstreamError;

    fn basic_ref(&self, address: Address) -> Result<Option<AccountInfo>, Self::Error> {
        if let Some(info) = self.reads.borrow().accounts.get(&address) {
            return Ok(Some(info.clone()));
        }
        let who = address_hex(&address);
        let answers = self.relay.batch(&[
            ("eth_getBalance", json!([who, self.block])),
            ("eth_getTransactionCount", json!([who, self.block])),
            ("eth_getCode", json!([who, self.block])),
        ])?;
        let balance = hex_u256(&answers[0])?;
        let nonce = hex_u256(&answers[1])?.to::<u64>();
        let code = hex_bytes(&answers[2])?;
        let (hash, bytecode) = if code.is_empty() {
            (KECCAK_EMPTY, Bytecode::default())
        } else {
            (keccak256(&code), Bytecode::new_raw(code))
        };
        let info = AccountInfo::new(balance, nonce, hash, bytecode);
        self.reads
            .borrow_mut()
            .accounts
            .insert(address, info.clone());
        Ok(Some(info))
    }

    fn code_by_hash_ref(&self, code_hash: B256) -> Result<Bytecode, Self::Error> {
        Err(UpstreamError(format!(
            "code {code_hash} was asked for by hash only"
        )))
    }

    fn storage_ref(
        &self,
        address: Address,
        index: StorageKey,
    ) -> Result<StorageValue, Self::Error> {
        if let Some(value) = self.reads.borrow().storage.get(&(address, index)) {
            return Ok(*value);
        }
        // As Anvil asks: minimal hex, so a recording of an Anvil run answers this engine too.
        let slot = format!("{index:#x}");
        let value = hex_u256(&self.relay.call(
            "eth_getStorageAt",
            json!([address_hex(&address), slot, self.block]),
        )?)?;
        self.reads
            .borrow_mut()
            .storage
            .insert((address, index), value);
        Ok(value)
    }

    fn block_hash_ref(&self, number: u64) -> Result<B256, Self::Error> {
        // The runner never asks; a fixed answer keeps a run repeatable.
        Ok(keccak256(number.to_be_bytes()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_local_relay_is_accepted() {
        assert!(Relay::new("http://127.0.0.1:8545").is_ok());
        for url in [
            "https://eth.example",
            "http://10.0.0.1:8545",
            "http://127.0.0.1",
            "127.0.0.1:1",
        ] {
            assert!(Relay::new(url).is_err(), "{url}");
        }
    }

    #[test]
    fn hex_round_trips() {
        assert_eq!(decode_hex("0x00ff10").unwrap(), vec![0, 255, 16]);
        assert!(decode_hex("0x0").is_err());
        assert_eq!(
            hex_u256(&json!("0x1944a9a")).unwrap(),
            U256::from(26_495_642u64)
        );
    }
}
