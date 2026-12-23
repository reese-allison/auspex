// What trace_conformance.py runs for the TypeScript helper.
import { newTrace, step } from "./auspex_trace.ts";

for (let i = 0; i < 2; i++) {
  newTrace("first test/é");
  step("Open", {}, { state: "open", count: 1 });
  step("Enter", { who: "ann" }, {
    inside: new Set(["bob", "ann"]), log: [1, 1, 2], ok: true, seats: new Map([["a1", { by: 'ann "A"\n<é>' }]]),
  });
}
newTrace("many at once");
await Promise.all([...Array(8).keys()].map(async (thread) => {
  for (let n = 0; n < 25; n++) {
    step("Tick", { thread, n });
    await new Promise((done) => setImmediate(done));
  }
}));
for (const bad of [null, undefined, 1.5]) {
  let refused = !(process.env.AUSPEX_TRACE || process.env.AUSPEX_TRACE_DIR);
  try {
    step("Bad", {}, { value: bad as never });
  } catch {
    refused = true;
  }
  if (!refused) throw new Error(`step accepted ${bad}`);
}
