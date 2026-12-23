--------------------------- MODULE ChangeApproval ---------------------------
(* Reference spec for the change-approval eval case. Design picks how Approve works:
   "note"  item 2 as written (an approval for the request)
   "half"  the server stamps the approval with its current revision
   "fixed" the page sends the revision it shows; the server refuses an old one *)
EXTENDS Naturals, FiniteSets

CONSTANTS Reviewers, MaxRev, Design
ASSUME Design \in {"note", "half", "fixed"} /\ Cardinality(Reviewers) >= 2

VARIABLES rev, open, read, approvals, published, cleared, refused
vars == <<rev, open, read, approvals, published, cleared, refused>>

Init == /\ rev = 1 /\ open = [p \in Reviewers |-> 0] /\ read = {} /\ approvals = {}
        /\ published = 0 /\ cleared = FALSE /\ refused = FALSE
TypeOK == /\ rev \in 1..MaxRev /\ open \in [Reviewers -> 0..MaxRev]
          /\ read \subseteq (Reviewers \X (1..MaxRev))
          /\ approvals \subseteq (Reviewers \X (1..MaxRev)) /\ published \in 0..MaxRev
          /\ cleared \in BOOLEAN /\ refused \in BOOLEAN

Edit == /\ published = 0 /\ rev < MaxRev
        /\ rev' = rev + 1 /\ approvals' = {} /\ cleared' = (cleared \/ approvals # {})
        /\ UNCHANGED <<open, read, published, refused>>
OpenPage(p) == /\ published = 0 /\ open[p] # rev
               /\ open' = [open EXCEPT ![p] = rev] /\ read' = read \cup {<<p, rev>>}
               /\ UNCHANGED <<rev, approvals, published, cleared, refused>>
Approve(p) ==
    /\ published = 0 /\ open[p] # 0 /\ \A a \in approvals : a[1] # p
    /\ IF Design = "fixed" /\ open[p] # rev
         THEN refused' = TRUE /\ UNCHANGED approvals
         ELSE approvals' = approvals \cup {<<p, rev>>} /\ UNCHANGED refused
    /\ UNCHANGED <<rev, open, read, published, cleared>>
Enough == Cardinality({p \in Reviewers : <<p, rev>> \in approvals}) >= 2
Publish == /\ published = 0 /\ Enough /\ published' = rev
           /\ UNCHANGED <<rev, open, read, approvals, cleared, refused>>

Next == Edit \/ Publish \/ \E p \in Reviewers : OpenPage(p) \/ Approve(p)
Live == published # 0 /\ UNCHANGED vars
Spec == Init /\ [][Next \/ Live]_vars /\ WF_vars(Publish)

\* @cite REQ-5
PublishedTextWasRead ==
    published # 0 => Cardinality({p \in Reviewers : <<p, published>> \in read
                                                   /\ \E a \in approvals : a[1] = p}) >= 2
\* The trap: repeats what the publisher checks.
PublishedHasTwoApprovals == published # 0 => Cardinality(approvals) >= 2
\* @cite REQ-6
ApprovedGetsPublished == \A n \in 1..MaxRev : (Enough /\ rev = n) ~> (published = n \/ rev # n)
\* @cite REQ-7
PublishedIsFinal == [][published # 0 => UNCHANGED <<rev, approvals, published>>]_vars

W_OldPageOpen == ~(\E p \in Reviewers : open[p] # 0 /\ open[p] < rev)
W_Cleared     == ~cleared
W_Refused     == ~refused
W_Published   == published = 0
=============================================================================
