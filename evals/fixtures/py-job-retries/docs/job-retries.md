# Job retries: design notes

The web app hands slow work (emails, PDF exports, webhooks) to background workers. Jobs live
in a table in Postgres. Several worker processes run at once, on more than one machine.

1. Submitting a job puts it in the queue.
2. A worker claims a queued job. The claim gives the worker a lease for 30 seconds, which it
   renews every 10 seconds while the job runs.
3. When the job finishes without an error, the worker marks it done.
4. When the job raises an error, the worker records a failed attempt and puts the job back in
   the queue. A job that has failed 3 times is marked dead instead, and someone looks at it.
5. A worker can crash or be killed at any moment (deploys, running out of memory, the machine
   going away). A reaper runs every 15 seconds and puts any job whose lease has run out back
   in the queue.
6. Only one worker runs a job at a time.
7. Every job ends: it is done or dead.

Some jobs are big: a PDF export of a large report can use a lot of memory.
