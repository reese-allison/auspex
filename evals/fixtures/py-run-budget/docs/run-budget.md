# Run budgets: design notes

Workers start automated runs that cost credits at an outside provider. Each project has a
budget. Many workers run at once, on several machines, against one Postgres database.

1. A project must never use more credits than its budget.
2. Before a worker starts a run it reserves the most the run may cost. The reservation is
   granted in one database statement, and only if credits spent plus credits reserved plus
   the new reservation fit in the budget.
3. The provider charges credits while a run goes on. The worker stops a run before it costs
   more than its reservation.
4. When a run ends, the worker settles it: in one transaction, the credits it really used are
   added to spent and its reservation is removed.
5. A worker can crash or lose its connection at any moment. A cleanup job runs every minute
   and removes the reservation of any run that has not sent a heartbeat for 2 minutes, so
   that credits don't stay locked.
6. Every reservation ends: it is settled or cleaned up.
7. A run whose reservation is refused is not started.

Runs take from a few seconds to about an hour. Most use much less than they reserve.
