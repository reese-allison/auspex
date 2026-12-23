//! Trace helper for Auspex's conform stage. Copy this file into the project (`mod auspex_trace;`).
//!
//! Call `step` at each point in the code that matches a spec action, right after the change takes
//! effect and inside the lock that guards it:
//!
//! ```ignore
//! step("Grant", &[("w", worker.into())], &[("holder", worker.into()), ("token", token.into())]);
//! ```
//!
//! It does nothing unless AUSPEX_TRACE names a file or AUSPEX_TRACE_DIR a folder. Tests start each
//! history with `new_trace(name)`; run traced tests with `cargo test -- --test-threads=1`.
//! Format 1: see FORMAT.md beside the helpers. Standard library only.
#![allow(dead_code)]

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::Mutex;

/// What a trace can hold. TLA+ has no null and no fractions, so neither does this.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Value {
    Bool(bool),
    Int(i64),
    Text(String),
    List(Vec<Value>),
    Set(BTreeSet<Value>),
    Map(BTreeMap<String, Value>),
}

struct State {
    current: Option<PathBuf>,
    used: Option<HashSet<String>>,
}

static STATE: Mutex<State> = Mutex::new(State { current: None, used: None });

/// Start a fresh trace file in AUSPEX_TRACE_DIR. Returns its path, or None when that isn't set.
pub fn new_trace(name: &str) -> Option<PathBuf> {
    let mut state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    state.current = None;
    let folder = PathBuf::from(var("AUSPEX_TRACE_DIR")?);
    let mut safe = String::new();
    for c in name.chars() {
        if c.is_ascii_alphanumeric() || "_.-".contains(c) {
            safe.push(c);
        } else if !safe.ends_with('\0') {
            safe.push('\0'); // a run of other characters becomes one _
        }
    }
    let safe = safe.replace('\0', "_");
    let safe = safe.trim_matches(|c| c == '.' || c == '_');
    let safe = if safe.is_empty() { "trace" } else { safe };
    let used = state.used.get_or_insert_with(HashSet::new);
    let (mut unique, mut n) = (safe.to_string(), 1);
    while !used.insert(unique.clone()) {
        n += 1;
        unique = format!("{safe}-{n}");
    }
    fs::create_dir_all(&folder).expect("auspex_trace: can't make the trace folder");
    let path = folder.join(format!("{unique}.ndjson"));
    fs::write(&path, header(name)).expect("auspex_trace: can't write the trace");
    state.current = Some(path.clone());
    Some(path)
}

/// Log one spec action: its parameters, and the spec variables the code can see after it.
pub fn step(action: &str, args: &[(&str, Value)], vars: &[(&str, Value)]) {
    let state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let Some(path) = state.current.clone().or_else(|| var("AUSPEX_TRACE").map(PathBuf::from)) else {
        return;
    };
    let mut f = OpenOptions::new().append(true).create(true).open(path).expect("auspex_trace: can't open the trace");
    let mut out = if f.metadata().map(|m| m.len() == 0).unwrap_or(false) { header("") } else { String::new() };
    let object = |pairs: &[(&str, Value)]| {
        json(&Value::Map(pairs.iter().map(|(k, v)| (k.to_string(), v.clone())).collect()))
    };
    out += &format!("{{\"action\": {}, \"args\": {}, \"vars\": {}}}\n", quote(action), object(args), object(vars));
    f.write_all(out.as_bytes()).expect("auspex_trace: can't write the trace");
}

fn var(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.is_empty())
}

fn header(name: &str) -> String {
    let run = var("AUSPEX_TRACE_RUN").unwrap_or_default();
    format!("{{\"auspex_trace\": 1, \"helper\": \"rust\", \"name\": {}, \"run\": {}}}\n", quote(name), quote(&run))
}

fn json(v: &Value) -> String {
    let join = |items: Vec<String>| items.join(", ");
    match v {
        Value::Bool(b) => b.to_string(),
        Value::Int(i) => i.to_string(),
        Value::Text(s) => quote(s),
        Value::List(l) => format!("[{}]", join(l.iter().map(json).collect())),
        Value::Set(s) => format!("[{}]", join(s.iter().map(json).collect())),
        Value::Map(m) => format!("{{{}}}", join(m.iter().map(|(k, v)| format!("{}: {}", quote(k), json(v))).collect())),
    }
}

fn quote(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out += "\\\"",
            '\\' => out += "\\\\",
            c if (c as u32) < 0x20 => out += &format!("\\u{:04x}", c as u32),
            c => out.push(c),
        }
    }
    out + "\""
}

macro_rules! from {
    ($($t:ty => $v:ident as $e:expr),* $(,)?) => { $(impl From<$t> for Value { fn from($v: $t) -> Self { $e } })* };
}
from! {
    bool => x as Value::Bool(x), &str => x as Value::Text(x.into()), String => x as Value::Text(x),
    i32 => x as Value::Int(x.into()), i64 => x as Value::Int(x), u32 => x as Value::Int(x.into()),
    u64 => x as Value::Int(x.try_into().expect("auspex_trace: number too big")),
    usize => x as Value::Int(x.try_into().expect("auspex_trace: number too big")),
}
impl<T: Into<Value>> From<Vec<T>> for Value {
    fn from(x: Vec<T>) -> Self {
        Value::List(x.into_iter().map(Into::into).collect())
    }
}
impl<T: Into<Value>> From<BTreeSet<T>> for Value {
    fn from(x: BTreeSet<T>) -> Self {
        Value::Set(x.into_iter().map(Into::into).collect())
    }
}
impl<T: Into<Value>> From<BTreeMap<String, T>> for Value {
    fn from(x: BTreeMap<String, T>) -> Self {
        Value::Map(x.into_iter().map(|(k, v)| (k, v.into())).collect())
    }
}
