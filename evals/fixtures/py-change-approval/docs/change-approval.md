# Change approvals: design notes

An author writes a change request, reviewers read it and approve it, and the approved text
goes live. Several app servers handle requests at the same time against one Postgres
database.

1. A change request has a text. The author can edit it at any time until it is published.
2. A reviewer opens a request in the browser, reads the text, and presses Approve. The server
   records an approval by that reviewer for that request.
3. When the author edits a request, the approvals it already has are cleared in the same
   transaction, so nobody's approval carries over to text they have not seen.
4. A publisher job looks for requests with approvals from two different reviewers and
   publishes their current text. The check and the publishing are one transaction.
5. Text goes live only if two reviewers have read that exact text and approved it.
6. A request that has two approvals and is not edited again gets published.
7. A published request can't be edited or approved any more.

Reviews are often slow: people open a request, get pulled into a meeting and press Approve an
hour later.
