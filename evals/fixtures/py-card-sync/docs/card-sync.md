# Card sync: design notes

Teams use our board, and some of them keep the same cards in an outside tracker. We keep the
status of a card the same in both places. Several of our servers handle requests at once
against one Postgres database.

1. A card's status is open, doing or done. People can change it on our board or in the
   tracker at any time.
2. A change on our board is saved and then pushed to the tracker. A push is retried until the
   tracker takes it, and the pushes for one card go out in the order they were made.
3. The tracker sends us an event for every change to a card, including the changes our own
   pushes make. An event holds the new status and a number that goes up by one for each
   change to that card.
4. Events can arrive late, twice or not at all. We handle a card's events in number order and
   skip a number we have already handled. A job that runs every few minutes asks the tracker
   for any numbers we are missing and handles them the same way.
5. An event that holds the status we last pushed for that card is our own push coming back.
   We mark it handled and don't save it, so our users don't see the card flicker.
6. Saving a status that came from an event never causes a push.
7. Once people stop changing a card, both sides end up showing the same status.

A push usually takes under a second, but the tracker limits how fast we can send, so pushes
can sit in our queue for a minute or two on a busy morning.
