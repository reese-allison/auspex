//! What trace_conformance.py builds and runs for the Rust helper.
mod auspex_trace;
use auspex_trace::{new_trace, step};
use std::collections::{BTreeMap, BTreeSet};

fn main() {
    for _ in 0..2 {
        new_trace("first test/é");
        step("Open", &[], &[("state", "open".into()), ("count", 1.into())]);
        let by = BTreeMap::from([("by".to_string(), "ann \"A\"\n<é>")]);
        step("Enter", &[("who", "ann".into())], &[
            ("inside", BTreeSet::from(["bob", "ann"]).into()),
            ("log", vec![1, 1, 2].into()),
            ("ok", true.into()),
            ("seats", BTreeMap::from([("a1".to_string(), by)]).into()),
        ]);
    }
    new_trace("many at once");
    let threads: Vec<_> = (0..8)
        .map(|t| std::thread::spawn(move || (0..25).for_each(|n| step("Tick", &[("thread", t.into()), ("n", n.into())], &[]))))
        .collect();
    threads.into_iter().for_each(|t| t.join().unwrap());
}
