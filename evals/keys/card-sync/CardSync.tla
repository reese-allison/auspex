------------------------------ MODULE CardSync ------------------------------
(* Reference spec for the card-sync eval case. Design picks the rule for echoes:
   "note"  item 5 as written (drop an event equal to the last status pushed)
   "half"  drop an event made by one of our own pushes, told apart by an id
   "fixed" save every event in number order; the tracker's order wins *)
EXTENDS Naturals, Sequences

CONSTANTS Status, First, MaxOurs, MaxTheirs, Design
ASSUME Design \in {"note", "half", "fixed"} /\ First \in Status

VARIABLES ours, theirs, queue, changes, inbox, handled, lastPushed, nOurs, nTheirs, pushes
vars == <<ours, theirs, queue, changes, inbox, handled, lastPushed, nOurs, nTheirs, pushes>>

None == "none"
Init ==
    /\ ours = First /\ theirs = First /\ queue = << >> /\ changes = << >>
    /\ inbox = {} /\ handled = 0 /\ lastPushed = None
    /\ nOurs = 0 /\ nTheirs = 0 /\ pushes = 0

TypeOK ==
    /\ ours \in Status /\ theirs \in Status /\ queue \in Seq(Status)
    /\ \A i \in 1..Len(changes) : changes[i].st \in Status
    /\ inbox \subseteq 1..Len(changes) /\ handled \in 0..Len(changes)
    /\ lastPushed \in Status \cup {None}
    /\ nOurs \in 0..MaxOurs /\ nTheirs \in 0..MaxTheirs /\ pushes \in 0..MaxOurs

EditOurs(s) ==
    /\ nOurs < MaxOurs /\ s # ours
    /\ ours' = s /\ queue' = Append(queue, s) /\ nOurs' = nOurs + 1 /\ pushes' = pushes + 1
    /\ UNCHANGED <<theirs, changes, inbox, handled, lastPushed, nTheirs>>

EditTheirs(s) ==
    /\ nTheirs < MaxTheirs /\ s # theirs
    /\ theirs' = s /\ changes' = Append(changes, [st |-> s, mine |-> FALSE])
    /\ nTheirs' = nTheirs + 1
    /\ UNCHANGED <<ours, queue, inbox, handled, lastPushed, nOurs, pushes>>

\* The tracker takes the oldest push. A push that changes nothing makes no event.
Push ==
    /\ queue # << >>
    /\ theirs' = Head(queue) /\ lastPushed' = Head(queue) /\ queue' = Tail(queue)
    /\ changes' = IF Head(queue) = theirs THEN changes
                  ELSE Append(changes, [st |-> Head(queue), mine |-> TRUE])
    /\ UNCHANGED <<ours, inbox, handled, nOurs, nTheirs, pushes>>

\* An event arrives. A lost event is one that only CatchUp ever fetches.
Deliver(n) ==
    /\ n \in 1..Len(changes) /\ n \notin inbox /\ inbox' = inbox \cup {n}
    /\ UNCHANGED <<ours, theirs, queue, changes, handled, lastPushed, nOurs, nTheirs, pushes>>
CatchUp ==
    /\ handled < Len(changes) /\ (handled + 1) \notin inbox
    /\ inbox' = inbox \cup {handled + 1}
    /\ UNCHANGED <<ours, theirs, queue, changes, handled, lastPushed, nOurs, nTheirs, pushes>>

Echo(e) == CASE Design = "note" -> e.st = lastPushed
             [] Design = "half" -> e.mine
             [] OTHER           -> FALSE
Handle ==
    /\ (handled + 1) \in inbox
    /\ LET e == changes[handled + 1] IN ours' = IF Echo(e) THEN ours ELSE e.st
    /\ handled' = handled + 1
    /\ UNCHANGED <<theirs, queue, changes, inbox, lastPushed, nOurs, nTheirs, pushes>>

Next == \/ \E s \in Status : EditOurs(s) \/ EditTheirs(s)
        \/ Push \/ CatchUp \/ Handle
        \/ \E n \in 1..Len(changes) : Deliver(n)
Idle == queue = << >> /\ handled = Len(changes) /\ nOurs = MaxOurs /\ nTheirs = MaxTheirs
        /\ inbox = 1..Len(changes) /\ UNCHANGED vars
Fairness == WF_vars(Push) /\ WF_vars(CatchUp) /\ WF_vars(Handle)
Spec == Init /\ [][Next \/ Idle]_vars /\ Fairness

AtRest == queue = << >> /\ handled = Len(changes)
\* @cite REQ-7
SameAtRest == AtRest => ours = theirs
\* @cite REQ-7
EndsTheSame == <>[](ours = theirs)
\* @cite REQ-6
NoPushFromEvent == [][handled' # handled => (pushes' = pushes /\ queue' = queue)]_vars

W_PushWaits  == ~(queue # << >> /\ nTheirs > 0)
W_LostEvent  == ~(\E n \in inbox : n > handled + 1 /\ (handled + 1) \notin inbox)
W_EchoSeen   == ~(\E n \in 1..handled : changes[n].mine)
=============================================================================
