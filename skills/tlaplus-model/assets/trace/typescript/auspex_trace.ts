/**
 * Trace helper for Auspex's conform stage. Copy this file into the project.
 *
 * Call step() at each point in the code that matches a spec action, right after the change takes
 * effect and before the next await:
 *
 *   step("Grant", { w: worker }, { holder: worker, token });
 *
 * It does nothing unless AUSPEX_TRACE names a file or AUSPEX_TRACE_DIR a folder. Tests start each
 * history with newTrace(testName), and run one at a time. A Set is written as a sorted list and a
 * Map as an object. Format 1: see FORMAT.md beside the helpers. Node 18 or newer, no packages.
 */
import { appendFileSync, existsSync, mkdirSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export type Value = string | number | bigint | boolean | Value[] | Set<Value> | Map<string, Value> | { [key: string]: Value };

let current = "";
const used = new Set<string>();

/** Start a fresh trace file in AUSPEX_TRACE_DIR. Returns its path, or "" when that isn't set. */
export function newTrace(name: string): string {
  current = "";
  const folder = process.env.AUSPEX_TRACE_DIR;
  if (!folder) return "";
  const safe = name.replace(/[^A-Za-z0-9_.-]+/g, "_").replace(/^[._]+|[._]+$/g, "") || "trace";
  let unique = safe;
  for (let n = 2; used.has(unique); n++) unique = `${safe}-${n}`;
  used.add(unique);
  mkdirSync(folder, { recursive: true });
  current = join(folder, `${unique}.ndjson`);
  writeFileSync(current, header(name));
  return current;
}

/** Log one spec action: its parameters, and the spec variables the code can see after it. */
export function step(action: string, args: Record<string, Value> = {}, vars: Record<string, Value> = {}): void {
  const path = current || process.env.AUSPEX_TRACE;
  if (!path) return;
  const line = JSON.stringify({ action, args: plain(args), vars: plain(vars) }) + "\n";
  const empty = !existsSync(path) || statSync(path).size === 0;
  appendFileSync(path, empty ? header("") + line : line);
}

function header(name: string): string {
  return JSON.stringify({ auspex_trace: 1, helper: "typescript", name, run: process.env.AUSPEX_TRACE_RUN ?? "" }) + "\n";
}

/** The value as JSON can hold it. TLA+ has no null and no fractions, so those are refused. */
function plain(value: Value): unknown {
  if (typeof value === "string" || typeof value === "boolean") return value;
  if ((typeof value === "number" && Number.isSafeInteger(value)) || typeof value === "bigint") {
    if (Number.isSafeInteger(Number(value))) return Number(value);
  }
  if (Array.isArray(value)) return value.map(plain);
  if (value instanceof Set) {
    return [...value].map(plain).sort((a, b) =>
      typeof a === "number" && typeof b === "number" ? a - b : JSON.stringify(a) < JSON.stringify(b) ? -1 : 1);
  }
  if (value !== null && typeof value === "object") {
    const entries = value instanceof Map ? [...value.entries()] : Object.entries(value);
    return Object.fromEntries(entries.map(([k, v]) => [k, plain(v)]));
  }
  throw new TypeError(`auspex_trace can't write ${String(value)}: use a string or a whole number`);
}
