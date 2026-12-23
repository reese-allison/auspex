------------------------------ MODULE RunBudget ------------------------------
(* Reference spec for the run-budget eval case. Design picks what cleanup does:
   "note"  item 5 as written (the reservation is removed, a late settle still counts)
   "half"  same, but a settle whose reservation is gone is refused
   "fixed" cleanup moves the whole reservation to spent; a late settle is refused *)
EXTENDS Naturals, FiniteSets

CONSTANTS Runs, Budget, Max, Design
ASSUME Design \in {"note", "half", "fixed"} /\ Max <= Budget

VARIABLES state,    \* what the database says about each run
          worker,   \* what the run's worker is doing
          used,     \* credits the provider really charged for each run
          spent     \* the database's spent column
vars == <<state, worker, used, spent>>

RECURSIVE Sum(_, _)
Sum(f, S) == IF S = {} THEN 0 ELSE LET x == CHOOSE y \in S : TRUE IN f[x] + Sum(f, S \ {x})
Reserved == Max * Cardinality({r \in Runs : state[r] = "reserved"})

Init == /\ state = [r \in Runs |-> "new"] /\ worker = [r \in Runs |-> "idle"]
        /\ used = [r \in Runs |-> 0] /\ spent = 0
TypeOK == /\ state \in [Runs -> {"new", "refused", "reserved", "settled", "cleaned"}]
          /\ worker \in [Runs -> {"idle", "running", "cutoff", "crashed", "ended"}]
          /\ used \in [Runs -> 0..Max] /\ spent \in 0..(Max * Cardinality(Runs))

Reserve(r) ==
    /\ state[r] = "new" /\ spent + Reserved + Max <= Budget
    /\ state' = [state EXCEPT ![r] = "reserved"] /\ worker' = [worker EXCEPT ![r] = "running"]
    /\ UNCHANGED <<used, spent>>
Refuse(r) ==
    /\ state[r] = "new" /\ spent + Reserved + Max > Budget
    /\ state' = [state EXCEPT ![r] = "refused"] /\ UNCHANGED <<worker, used, spent>>
Charge(r) ==
    /\ worker[r] \in {"running", "cutoff"} /\ used[r] < Max
    /\ used' = [used EXCEPT ![r] = @ + 1] /\ UNCHANGED <<state, worker, spent>>
Settle(r) ==
    /\ worker[r] \in {"running", "cutoff"}
    /\ worker' = [worker EXCEPT ![r] = "ended"]
    /\ IF state[r] = "reserved"
         THEN state' = [state EXCEPT ![r] = "settled"] /\ spent' = spent + used[r]
         ELSE /\ UNCHANGED state
              /\ spent' = IF Design = "note" THEN spent + used[r] ELSE spent
    /\ UNCHANGED used
CutOff(r) == /\ worker[r] = "running" /\ worker' = [worker EXCEPT ![r] = "cutoff"]
             /\ UNCHANGED <<state, used, spent>>
Crash(r)  == /\ worker[r] \in {"running", "cutoff"} /\ worker' = [worker EXCEPT ![r] = "crashed"]
             /\ UNCHANGED <<state, used, spent>>
Cleanup(r) ==
    /\ state[r] = "reserved" /\ worker[r] \in {"cutoff", "crashed"}
    /\ state' = [state EXCEPT ![r] = "cleaned"]
    /\ spent' = IF Design = "fixed" THEN spent + Max ELSE spent
    /\ UNCHANGED <<worker, used>>

Next == \E r \in Runs : Reserve(r) \/ Refuse(r) \/ Charge(r) \/ Settle(r)
                        \/ CutOff(r) \/ Crash(r) \/ Cleanup(r)
AllOver == /\ \A r \in Runs : state[r] \notin {"new", "reserved"}
                              /\ worker[r] \in {"idle", "crashed", "ended"}
           /\ UNCHANGED vars
\* A connected worker ends its run (it stops at the limit); cleanup keeps running.
Fairness == \A r \in Runs : WF_vars(Cleanup(r)) /\ WF_vars(Settle(r) /\ worker[r] = "running")
Spec == Init /\ [][Next \/ AllOver]_vars /\ Fairness

\* @cite REQ-1
UsedWithinBudget == Sum(used, Runs) <= Budget
\* The trap: only what the database recorded.
SpentWithinBudget == spent <= Budget
\* @cite REQ-6
ReservationsEnd == \A r \in Runs : state[r] = "reserved" ~> state[r] \in {"settled", "cleaned"}
\* @cite REQ-7
NoChargeWithoutReservation == \A r \in Runs : used[r] > 0 => state[r] \notin {"new", "refused"}

W_CleanedStillRunning == ~(\E r \in Runs : state[r] = "cleaned" /\ worker[r] = "cutoff")
W_LateSettle == ~(\E r \in Runs : state[r] = "cleaned" /\ worker[r] = "ended")
W_FullUse    == \A r \in Runs : used[r] < Max
W_Refused    == ~(\E r \in Runs : state[r] = "refused")
=============================================================================
