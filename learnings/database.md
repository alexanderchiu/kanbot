# Database and ticket data

- A migration that rebuilds `tickets` must carry its `sqlite_sequence` value over, as `0004_reviews.py` does. Otherwise SQLite can hand a deleted ticket's ID out again (#1012).
- Treat tickets numbered below 1000 as unreliable history. Many were rebuilt from session logs after the old database was lost, with some titles missing and statuses only as last seen; check the code instead (#1001, #1002).
