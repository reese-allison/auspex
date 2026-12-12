---------------------------- MODULE Counter ----------------------------
(* Worked example for the check ladder (written for tla-skill, now in tlaplus-model).
   Purpose: every worker's increment lands exactly once, so concurrent
   increments are never lost, and every worker eventually finishes. *)
EXTENDS Naturals, FiniteSets

CONSTANTS Procs, NULL
ASSUME Procs # {} /\ NULL \notin Procs

(* --algorithm counter
variables counter = 0, lock = NULL;

define
  TypeOK == /\ counter \in 0..Cardinality(Procs)
            /\ lock \in Procs \cup {NULL}

  \* Purpose (safety): once everyone is done, no increment was lost.
  \* @cite REQ-1
  NoLostUpdate == (\A p \in Procs: pc[p] = "Done") => counter = Cardinality(Procs)

  \* Reachability witnesses: each MUST be violated.
  W_Contended == ~(\E p, q \in Procs: p # q /\ pc[p] = "Acquire" /\ lock = q)
  W_AllDone   == ~(\A p \in Procs: pc[p] = "Done")
end define;

fair process worker \in Procs
variable tmp = 0;
begin
  Acquire: await lock = NULL; lock := self;
  Read:    tmp := counter;
  Write:   counter := tmp + 1;
  Release: lock := NULL;
end process;
end algorithm; *)

\* BEGIN TRANSLATION
VARIABLES counter, lock, pc

(* define statement *)
TypeOK == /\ counter \in 0..Cardinality(Procs)
          /\ lock \in Procs \cup {NULL}


NoLostUpdate == (\A p \in Procs: pc[p] = "Done") => counter = Cardinality(Procs)


W_Contended == ~(\E p, q \in Procs: p # q /\ pc[p] = "Acquire" /\ lock = q)
W_AllDone   == ~(\A p \in Procs: pc[p] = "Done")

VARIABLE tmp

vars == << counter, lock, pc, tmp >>

ProcSet == (Procs)

Init == (* Global variables *)
        /\ counter = 0
        /\ lock = NULL
        (* Process worker *)
        /\ tmp = [self \in Procs |-> 0]
        /\ pc = [self \in ProcSet |-> "Acquire"]

Acquire(self) == /\ pc[self] = "Acquire"
                 /\ lock = NULL
                 /\ lock' = self
                 /\ pc' = [pc EXCEPT ![self] = "Read"]
                 /\ UNCHANGED << counter, tmp >>

Read(self) == /\ pc[self] = "Read"
              /\ tmp' = [tmp EXCEPT ![self] = counter]
              /\ pc' = [pc EXCEPT ![self] = "Write"]
              /\ UNCHANGED << counter, lock >>

Write(self) == /\ pc[self] = "Write"
               /\ counter' = tmp[self] + 1
               /\ pc' = [pc EXCEPT ![self] = "Release"]
               /\ UNCHANGED << lock, tmp >>

Release(self) == /\ pc[self] = "Release"
                 /\ lock' = NULL
                 /\ pc' = [pc EXCEPT ![self] = "Done"]
                 /\ UNCHANGED << counter, tmp >>

worker(self) == Acquire(self) \/ Read(self) \/ Write(self) \/ Release(self)

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == /\ \A self \in ProcSet: pc[self] = "Done"
               /\ UNCHANGED vars

Next == (\E self \in Procs: worker(self))
           \/ Terminating

Spec == /\ Init /\ [][Next]_vars
        /\ \A self \in Procs : WF_vars(worker(self))

Termination == <>(\A self \in ProcSet: pc[self] = "Done")

\* END TRANSLATION
=============================================================================
