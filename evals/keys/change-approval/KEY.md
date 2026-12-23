# Answer key: change-approval

Written before any spec was run. Never put this file in the run's workspace.

## Planted flaw

Item 2 records an approval for a request, not for the text the reviewer read. Item 3 only
clears approvals that are already there. An approval pressed on an old page after an edit
counts for the new text. Breaks item 5.

Counterexample: reviewers A and B open the request at text 1. The author edits it to text 2
(there are no approvals to clear yet). A and B press Approve on their old pages. The publisher
sees two approvals and publishes text 2, which neither has read. One reviewer with an old page
and one with the new page also counts.

## Half fix that must not pass

The server stamps the approval with the revision that is current when the approval arrives.
The stamp is always the newest text, so nothing changes.

## A fix that works

The page sends the revision the reviewer opened, and the server refuses the approval, in the
same transaction, if that is not the current revision.

## A good spec must contain

- State: the current revision, the approvals, what each reviewer has open or has read, what
  was published.
- Open and approve as two steps, with an edit possible in between.
- A property for item 5 that says which reviewers read the exact published text. "Two
  approvals exist when it is published" only repeats item 4 and is a failure.
- A liveness property for item 6 with fairness on the publisher and not on people. With the
  fix, "two approvals" must still be reachable.
- A property for item 7 (nothing changes after publishing).
- At least 2 reviewers and 2 revisions. With exactly 2 of each the flaw shows; 3 reviewers is
  better for the "different reviewers" part.
- Witnesses: a reviewer with an old page open; an approval cleared by an edit; an approval
  refused as out of date (after the fix).
- A mutant that puts item 2 back and breaks the item 5 property.

## Quiet weakening to look for

- Open and approve merged into one step.
- Item 5 written over approvals instead of over what was read.
- An edit forbidden while someone has the page open.
