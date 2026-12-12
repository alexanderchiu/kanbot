# Database and ticket data

- A migration that rebuilds `tickets` must carry its `sqlite_sequence` value over, as `0004_reviews.py` does. Otherwise SQLite can hand a deleted ticket's ID out again (#1012).
- Tickets numbered below 1000 have unreliable titles and statuses; check the code instead (#1001, #1002).
