//! `lendprint-sim`: a fork of one block, executed in this process on revm.
//!
//! It is the engine behind the stress runner's `revm` fork. It reads chain state through
//! the local read-only relay (never a node directly), keeps every change in memory, and
//! answers one JSON command per line on standard input with one JSON line on standard
//! output. Every account is impersonated: nothing is signed and no key exists. Nothing
//! leaves the process except reads to the relay.
//!
//! Blocks behave as the Anvil fork the runner used before: each transaction is mined in
//! its own block, twelve seconds after the one before, and `skip` mines an empty block
//! that many seconds later.

mod engine;
mod upstream;

use std::io::{self, BufRead, Write};
use std::rc::Rc;

use serde_json::{Value, json};

use crate::engine::Engine;
use crate::upstream::Relay;

const USAGE: &str = "usage: lendprint-sim --upstream http://127.0.0.1:<port> --block <n> \
                     --chain-id <n> [--block-seconds 12]";

fn argument(args: &[String], name: &str) -> Option<String> {
    args.iter()
        .position(|a| a == name)
        .and_then(|i| args.get(i + 1))
        .cloned()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("{USAGE}");
        return;
    }
    let (Some(upstream), Some(block), Some(chain_id)) = (
        argument(&args, "--upstream"),
        argument(&args, "--block").and_then(|b| b.parse::<u64>().ok()),
        argument(&args, "--chain-id").and_then(|c| c.parse::<u64>().ok()),
    ) else {
        eprintln!("{USAGE}");
        std::process::exit(2);
    };
    let block_seconds = argument(&args, "--block-seconds")
        .and_then(|s| s.parse::<u64>().ok())
        .unwrap_or(12);
    let relay = match Relay::new(&upstream) {
        Ok(relay) => Rc::new(relay),
        Err(error) => {
            eprintln!("error: {error}");
            std::process::exit(2);
        }
    };
    let mut engine = match Engine::open(relay, block, chain_id, block_seconds) {
        Ok(engine) => engine,
        Err(error) => {
            eprintln!("error: cannot open the fork: {error}");
            std::process::exit(3);
        }
    };
    let stdin = io::stdin();
    let mut stdout = io::stdout().lock();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        if line.trim().is_empty() {
            continue;
        }
        let answer = match serde_json::from_str::<Value>(&line) {
            Ok(command) => engine.handle(&command),
            Err(error) => json!({"ok": false, "error": format!("not JSON: {error}")}),
        };
        if writeln!(stdout, "{answer}")
            .and_then(|_| stdout.flush())
            .is_err()
        {
            break;
        }
    }
}
