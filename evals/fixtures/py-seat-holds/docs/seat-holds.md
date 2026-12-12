# Seat holds: design notes

Customers pick a seat, we hold it for them while they pay, and the hold turns into a booking
when payment succeeds. Several app servers handle requests at the same time against one
Postgres database.

1. A customer can hold a seat if the seat is not booked and has no live hold.
2. A hold lasts 5 minutes from when it was placed. After that it is expired and no longer
   counts as live.
3. When payment succeeds, the app confirms the hold, which books the seat for the customer
   who holds it.
4. A sweeper job runs every minute and deletes expired holds. It can fall behind when the
   database is busy.
5. A customer can cancel their own hold at any time before it is confirmed.
6. A seat must never be booked for two customers.
7. Every hold ends: it is confirmed, cancelled or swept.

Payment can take a while (card checks, 3-D Secure), so a confirm can arrive close to or after
the 5 minutes run out.
