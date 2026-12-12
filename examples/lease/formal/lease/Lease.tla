---------------------------- MODULE Lease ----------------------------
(* Lease server with fencing tokens. Worked example for Auspex's greenfield
   stages; the requirements are in ../../req and the design note in ../../raw. *)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Workers,    \* the workers that ask for the lease
          None,       \* model value: no holder
          MaxToken,   \* model bound: grants stop after this many
          MaxWrites   \* model bound: the bucket takes this many writes

VARIABLES holder,     \* the worker the server records as holding the lease, or None
          token,      \* the newest fencing token the server has handed out
          owned,      \* owned[w]: the token w believes it holds, 0 for none
          pending,    \* workers waiting for an answer from the server
          log,        \* tokens of the writes the bucket accepted, in order
          lastToken,  \* the highest token the bucket has accepted
          lateWrite,  \* history: the bucket accepted a write whose lease had already run out
          ended       \* history: the last lease granted has expired or been released

vars == <<holder, token, owned, pending, log, lastToken, lateWrite, ended>>

TypeOK ==
    /\ holder \in Workers \cup {None}
    /\ token \in 0..MaxToken
    /\ owned \in [Workers -> 0..MaxToken]
    /\ pending \subseteq Workers
    /\ log \in Seq(1..MaxToken)
    /\ Len(log) <= MaxWrites
    /\ lastToken \in 0..MaxToken
    /\ lateWrite \in BOOLEAN
    /\ ended \in BOOLEAN

Init ==
    /\ holder = None
    /\ token = 0
    /\ owned = [w \in Workers |-> 0]
    /\ pending = {}
    /\ log = << >>
    /\ lastToken = 0
    /\ lateWrite = FALSE
    /\ ended = TRUE

\* A worker that holds nothing asks for the lease (REQ-3).
Request(w) ==
    /\ owned[w] = 0
    /\ w \notin pending
    /\ pending' = pending \cup {w}
    /\ UNCHANGED <<holder, token, owned, log, lastToken, lateWrite, ended>>

\* The server grants a free lease with the next fencing token (REQ-1, REQ-4).
Grant(w) ==
    /\ w \in pending
    /\ holder = None
    /\ token < MaxToken
    /\ holder' = w
    /\ token' = token + 1
    /\ owned' = [owned EXCEPT ![w] = token + 1]
    /\ pending' = pending \ {w}
    /\ ended' = FALSE
    /\ UNCHANGED <<log, lastToken, lateWrite>>

\* The server refuses: someone else holds the lease, or the model ran out of tokens (REQ-3).
Refuse(w) ==
    /\ w \in pending
    /\ (holder # None \/ token = MaxToken)
    /\ pending' = pending \ {w}
    /\ UNCHANGED <<holder, token, owned, log, lastToken, lateWrite, ended>>

\* The term runs out. The holder is not told (REQ-2).
Expire ==
    /\ holder # None
    /\ holder' = None
    /\ ended' = TRUE
    /\ UNCHANGED <<token, owned, pending, log, lastToken, lateWrite>>

\* A worker writes with the token it believes it holds. The bucket rejects an older
\* token than one it already accepted, and the worker then drops its token (REQ-5).
Write(w) ==
    /\ owned[w] # 0
    /\ Len(log) < MaxWrites
    /\ IF owned[w] >= lastToken
         THEN /\ log' = Append(log, owned[w])
              /\ lastToken' = owned[w]
              /\ lateWrite' = (lateWrite \/ owned[w] < token)
              /\ UNCHANGED owned
         ELSE /\ owned' = [owned EXCEPT ![w] = 0]
              /\ UNCHANGED <<log, lastToken, lateWrite>>
    /\ UNCHANGED <<holder, token, pending, ended>>

\* A worker is done and releases the lease (REQ-6).
Release(w) ==
    /\ owned[w] # 0
    /\ owned' = [owned EXCEPT ![w] = 0]
    /\ holder' = IF holder = w THEN None ELSE holder
    /\ ended' = (ended \/ holder = w)
    /\ UNCHANGED <<token, pending, log, lastToken, lateWrite>>

Next ==
    \/ \E w \in Workers : Request(w) \/ Grant(w) \/ Refuse(w) \/ Write(w) \/ Release(w)
    \/ Expire

\* The server keeps answering requests; nothing is assumed about workers or the clock.
Fairness == \A w \in Workers : WF_vars(Grant(w) \/ Refuse(w))

Spec == Init /\ [][Next]_vars /\ Fairness

----------------------------------------------------------------------
\* Properties (approved in SPEC.md)

\* A new lease is granted only after the last one expired or was released.
\* @cite REQ-1
OneHolder == [][token' > token => ended]_vars

\* Every grant hands one worker a new token, one above the last, and a worker
\* only ever gets the newest token.
\* @cite REQ-4
TokensIncrease ==
    [][/\ token' # token => (token' = token + 1 /\ \E w \in Workers : owned'[w] = token')
       /\ \A w \in Workers : owned'[w] > owned[w] => owned'[w] = token']_vars

\* @cite REQ-5
WritesInTokenOrder ==
    \A i \in 1..(Len(log) - 1) : log[i] <= log[i + 1]

\* @cite REQ-3
EveryRequestAnswered ==
    \A w \in Workers : (w \in pending) ~> (w \notin pending)

----------------------------------------------------------------------
\* Witnesses: each must be violated, to show the case is reachable.

\* A paused worker still believes it holds an expired lease (REQ-2).
W_StaleHolder == ~(\E w \in Workers : owned[w] # 0 /\ owned[w] < token)

\* The bucket accepted a write from a worker whose lease had already run out.
W_LateWriteAccepted == ~lateWrite

\* Two writes from different grants (the left side of WritesInTokenOrder).
W_TwoGrantsWrote == ~(Len(log) >= 2 /\ log[1] # log[Len(log)])
======================================================================
