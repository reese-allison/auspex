# Lease service: design notes (example input)

A made-up design note used as the input for Auspex's worked greenfield example.

Workers share one storage bucket. Only one worker at a time should be writing to it, so a
small lease server hands out an exclusive lease.

1. A worker asks the lease server for the lease. The server answers every request, either
   with a grant or with a refusal, so a worker is never left waiting forever.
2. The server gives the lease to at most one worker at a time.
3. A lease has a fixed term. When the term runs out the server treats the lease as free,
   even if the holder never said it was done. Workers can be paused (GC, a slow disk, a
   lost network link) for longer than the term, and they won't notice that their lease ran
   out.
4. Each grant carries a fencing token, a number that goes up by one with every grant. The
   worker sends its token with every write.
5. The bucket must never accept a write carrying an older token than one it has already
   accepted. A worker whose lease ran out while it was paused must not be able to overwrite
   work done by the next holder.
6. A worker should release the lease when it is done, so others don't have to wait for the
   term to run out.
