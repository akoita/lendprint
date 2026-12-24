//! The fork: state in memory over the relay, blocks, snapshots and the commands.

use std::rc::Rc;

use revm::context::{BlockEnv, CfgEnv, Context, TxEnv};
use revm::context_interface::result::{EVMError, ExecutionResult, Output};
use revm::database::CacheDB;
use revm::primitives::hardfork::SpecId;
use revm::primitives::{Address, B256, Bytes, Log, TxKind, U256, keccak256};
use revm::state::{AccountInfo, Bytecode};
use revm::{ExecuteCommitEvm, ExecuteEvm, MainBuilder, MainContext};
use serde_json::{Value, json};

use crate::upstream::{ForkSource, Relay, UpstreamError, decode_hex, hex_u256};

/// The gas a transaction may use, as the runner sent it to Anvil.
const DEFAULT_GAS: u64 = 8_000_000;

#[derive(Clone)]
struct Head {
    number: u64,
    timestamp: u64,
    /// Set by `skip`: the timestamp of the next block, instead of the interval.
    next_timestamp: Option<u64>,
}

pub struct Engine {
    relay: Rc<Relay>,
    db: CacheDB<ForkSource>,
    head: Head,
    chain_id: u64,
    block_seconds: u64,
    template: BlockEnv,
    snapshots: Vec<(CacheDB<ForkSource>, Head)>,
}

fn field<'a>(command: &'a Value, name: &str) -> Result<&'a str, String> {
    command
        .get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("missing {name}"))
}

fn address(command: &Value, name: &str) -> Result<Address, String> {
    field(command, name)?
        .parse::<Address>()
        .map_err(|e| format!("{name}: {e}"))
}

fn bytes(command: &Value, name: &str) -> Result<Bytes, String> {
    decode_hex(field(command, name)?)
        .map(Bytes::from)
        .map_err(|e| e.0)
}

fn number(command: &Value, name: &str) -> Result<U256, String> {
    match command.get(name) {
        Some(Value::String(_)) => hex_u256(&command[name]).map_err(|e| e.0),
        Some(Value::Number(n)) => n
            .as_u64()
            .map(U256::from)
            .ok_or_else(|| format!("{name}: not a u64")),
        _ => Err(format!("missing {name}")),
    }
}

fn hex(data: &[u8]) -> String {
    let mut out = String::with_capacity(2 + data.len() * 2);
    out.push_str("0x");
    for byte in data {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

fn word(value: U256) -> String {
    format!("0x{value:064x}")
}

fn log_json(log: &Log) -> Value {
    json!({
        "address": format!("{:#x}", log.address),
        "topics": log.topics().iter().map(|t| hex(t.as_slice())).collect::<Vec<_>>(),
        "data": hex(&log.data.data),
    })
}

impl Engine {
    pub fn open(
        relay: Rc<Relay>,
        block: u64,
        chain_id: u64,
        block_seconds: u64,
    ) -> Result<Self, UpstreamError> {
        let actual = hex_u256(&relay.call("eth_chainId", json!([]))?)?.to::<u64>();
        if actual != chain_id {
            return Err(UpstreamError(format!(
                "the relay serves chain {actual}, not {chain_id}"
            )));
        }
        let header = relay.call(
            "eth_getBlockByNumber",
            json!([format!("{block:#x}"), false]),
        )?;
        let read = |name: &str| -> Result<U256, UpstreamError> {
            hex_u256(
                header
                    .get(name)
                    .ok_or_else(|| UpstreamError(format!("the header has no {name}")))?,
            )
        };
        let timestamp = read("timestamp")?.to::<u64>();
        let template = BlockEnv {
            gas_limit: read("gasLimit")?.to::<u64>(),
            basefee: 0,
            // Anvil mines to the zero address; so does this fork, and reads no other coinbase.
            beneficiary: Address::ZERO,
            prevrandao: Some(
                header
                    .get("mixHash")
                    .and_then(Value::as_str)
                    .and_then(|m| m.parse::<B256>().ok())
                    .unwrap_or_default(),
            ),
            ..Default::default()
        };
        let source = ForkSource::new(relay.clone(), block);
        Ok(Self {
            relay,
            db: CacheDB::new(source),
            head: Head {
                number: block,
                timestamp,
                next_timestamp: None,
            },
            chain_id,
            block_seconds,
            template,
            snapshots: Vec::new(),
        })
    }

    fn cfg(&self) -> CfgEnv {
        let mut cfg = CfgEnv::new_with_spec(SpecId::OSAKA);
        cfg.chain_id = self.chain_id;
        cfg.disable_balance_check = true;
        cfg.disable_base_fee = true;
        cfg.disable_nonce_check = true;
        cfg.disable_eip3607 = true;
        cfg.disable_block_gas_limit = true;
        // A call may use the whole block, as on Anvil; the EIP-7825 cap is for transactions.
        cfg.tx_gas_limit_cap = Some(u64::MAX);
        cfg
    }

    fn block_env(&self, number: u64, timestamp: u64) -> BlockEnv {
        BlockEnv {
            number: U256::from(number),
            timestamp: U256::from(timestamp),
            ..self.template.clone()
        }
    }

    fn tx(&self, from: Address, to: Address, data: Bytes, gas: u64) -> TxEnv {
        TxEnv::builder()
            .caller(from)
            .kind(TxKind::Call(to))
            .data(data)
            .gas_limit(gas)
            .gas_price(0)
            .chain_id(Some(self.chain_id))
            .build_fill()
    }

    pub fn handle(&mut self, command: &Value) -> Value {
        match self.dispatch(command) {
            Ok(result) => json!({"ok": true, "result": result}),
            Err(error) => error,
        }
    }

    fn dispatch(&mut self, command: &Value) -> Result<Value, Value> {
        let fail = |message: String| json!({"ok": false, "error": message});
        let op = field(command, "op").map_err(fail)?;
        match op {
            "call" => self.call(command),
            "send" => self.send(command),
            "storage" => {
                let who = address(command, "address").map_err(fail)?;
                let slot = number(command, "slot").map_err(fail)?;
                let value = revm::Database::storage(&mut self.db, who, slot)
                    .map_err(|e| fail(e.to_string()))?;
                Ok(json!(word(value)))
            }
            "set_storage" => {
                let who = address(command, "address").map_err(fail)?;
                let slot = number(command, "slot").map_err(fail)?;
                let value = number(command, "value").map_err(fail)?;
                self.db
                    .insert_account_storage(who, slot, value)
                    .map_err(|e| fail(e.to_string()))?;
                Ok(Value::Bool(true))
            }
            "set_code" => {
                let who = address(command, "address").map_err(fail)?;
                let code = bytes(command, "code").map_err(fail)?;
                let mut info = self.account(who).map_err(fail)?;
                info.code_hash = keccak256(&code);
                info.code = Some(Bytecode::new_raw(code));
                self.db.insert_account_info(who, info);
                Ok(Value::Bool(true))
            }
            "set_balance" => {
                let who = address(command, "address").map_err(fail)?;
                let wei = number(command, "wei").map_err(fail)?;
                let mut info = self.account(who).map_err(fail)?;
                info.balance = wei;
                self.db.insert_account_info(who, info);
                Ok(Value::Bool(true))
            }
            "block" => Ok(json!({"number": self.head.number, "timestamp": self.head.timestamp})),
            "skip" => {
                let seconds = number(command, "seconds").map_err(fail)?.to::<u64>();
                self.head.next_timestamp = Some(self.head.timestamp + seconds);
                self.mine();
                Ok(json!({"number": self.head.number, "timestamp": self.head.timestamp}))
            }
            "snapshot" => {
                self.snapshots.push((self.db.clone(), self.head.clone()));
                Ok(json!(format!("{:#x}", self.snapshots.len() - 1)))
            }
            "revert" => {
                let id = number(command, "id").map_err(fail)?.to::<usize>();
                if id >= self.snapshots.len() {
                    return Ok(Value::Bool(false));
                }
                // As Anvil: reverting removes this snapshot and every later one.
                let (db, head) = self.snapshots.swap_remove(id);
                self.snapshots.truncate(id);
                self.db = db;
                self.head = head;
                Ok(Value::Bool(true))
            }
            "stats" => Ok(json!({"requests": *self.relay.requests.borrow()})),
            other => Err(fail(format!("unknown op {other}"))),
        }
    }

    fn account(&mut self, who: Address) -> Result<AccountInfo, String> {
        Ok(self
            .db
            .load_account(who)
            .map_err(|e| e.to_string())?
            .info
            .clone())
    }

    fn mine(&mut self) {
        let timestamp = self
            .head
            .next_timestamp
            .take()
            .unwrap_or(self.head.timestamp + self.block_seconds);
        self.head.number += 1;
        self.head.timestamp = timestamp;
    }

    fn call(&mut self, command: &Value) -> Result<Value, Value> {
        let fail = |message: String| json!({"ok": false, "error": message});
        let to = address(command, "to").map_err(fail)?;
        let data = bytes(command, "data").map_err(fail)?;
        let from = command
            .get("from")
            .map(|_| address(command, "from"))
            .transpose()
            .map_err(fail)?;
        let tx = self.tx(
            from.unwrap_or(Address::ZERO),
            to,
            data,
            self.template.gas_limit,
        );
        let block = self.block_env(self.head.number, self.head.timestamp);
        let cfg = self.cfg();
        let mut evm = Context::mainnet()
            .with_db(&mut self.db)
            .with_cfg(cfg)
            .with_block(block)
            .build_mainnet();
        match evm.transact(tx) {
            Ok(done) => match done.result {
                ExecutionResult::Success { output, .. } => Ok(json!(hex(output.data()))),
                ExecutionResult::Revert { output, .. } => Err(json!({
                    "ok": false, "error": "execution reverted", "revert": hex(&output)
                })),
                ExecutionResult::Halt { reason, .. } => Err(json!({
                    "ok": false, "error": format!("execution reverted: halted, {reason:?}"), "revert": "0x"
                })),
            },
            Err(error) => Err(fail(describe(error))),
        }
    }

    fn send(&mut self, command: &Value) -> Result<Value, Value> {
        let fail = |message: String| json!({"ok": false, "error": message});
        let from = address(command, "from").map_err(fail)?;
        let to = address(command, "to").map_err(fail)?;
        let data = bytes(command, "data").map_err(fail)?;
        let gas = match command.get("gas") {
            Some(_) => number(command, "gas").map_err(fail)?.to::<u64>(),
            None => DEFAULT_GAS,
        };
        let timestamp = self
            .head
            .next_timestamp
            .unwrap_or(self.head.timestamp + self.block_seconds);
        let block = self.block_env(self.head.number + 1, timestamp);
        let tx = self.tx(from, to, data, gas);
        let cfg = self.cfg();
        let result = {
            let mut evm = Context::mainnet()
                .with_db(&mut self.db)
                .with_cfg(cfg)
                .with_block(block)
                .build_mainnet();
            evm.transact_commit(tx)
        };
        match result {
            Ok(outcome) => {
                // Mined, whether it reverted or not: the block and its time move on.
                self.mine();
                let (status, gas_used, logs, output) = match &outcome {
                    ExecutionResult::Success {
                        gas, logs, output, ..
                    } => {
                        let data = match output {
                            Output::Call(data) => data.clone(),
                            Output::Create(data, _) => data.clone(),
                        };
                        (
                            "0x1",
                            gas.tx_gas_used(),
                            logs.iter().map(log_json).collect::<Vec<_>>(),
                            data,
                        )
                    }
                    ExecutionResult::Revert { gas, output, .. } => {
                        ("0x0", gas.tx_gas_used(), vec![], output.clone())
                    }
                    ExecutionResult::Halt { gas, .. } => {
                        ("0x0", gas.tx_gas_used(), vec![], Bytes::new())
                    }
                };
                Ok(json!({
                    "status": status,
                    "gasUsed": format!("{gas_used:#x}"),
                    "blockNumber": format!("{:#x}", self.head.number),
                    "logs": logs,
                    "output": hex(&output),
                }))
            }
            Err(error) => Err(fail(describe(error))),
        }
    }
}

fn describe<E: std::fmt::Display>(error: EVMError<E>) -> String {
    match error {
        EVMError::Transaction(reason) => format!("invalid transaction: {reason:?}"),
        other => other.to_string(),
    }
}
