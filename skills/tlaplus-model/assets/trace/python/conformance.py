"""What trace_conformance.py runs for the Python helper. Every helper's program does the same."""
import threading

from auspex_trace import enabled, new_trace, step

for _ in range(2):  # the same name twice: two files
    new_trace("first test/é")
    step("Open", {}, state="open", count=1)
    step("Enter", {"who": "ann"}, inside={"bob", "ann"}, log=[1, 1, 2], ok=True,
         seats={"a1": {"by": "ann \"A\"\n<é>"}})


def ticks(thread: int) -> None:
    for n in range(25):
        step("Tick", {"thread": thread, "n": n})


new_trace("many at once")
threads = [threading.Thread(target=ticks, args=(t,)) for t in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
for bad in (None, 1.5):
    try:
        step("Bad", {}, value=bad)
    except TypeError:
        continue
    if enabled():
        raise SystemExit(f"step accepted {bad!r}")
