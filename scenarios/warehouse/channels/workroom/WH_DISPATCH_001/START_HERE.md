> Before running: read [DATABASE_SETUP.md](DATABASE_SETUP.md) and prepare the local `database.sqlite` file. This published sample does not bundle the database.

# Working instructions

You have the complete SQLite database for this domain, including tables unrelated to the request. Discover its schema and locate relevant records yourself. Do not assume that every table has a declared foreign key. Join using the documented entity identifiers, not row positions. No external database, account or network connection is required.

Read task.md for the business request, scenario.json for task-specific scope and policies, and output_contract.md for the submission format. Source facts and scenario rules have different roles: database rows are evidence; scenario policies govern this exercise. Preserve source facts and identify uncertainty.

Treat database.sqlite and input materials as read-only. Create output/submission.json and output/decision.md. Put scratch work or reproducible queries in work/. Write explanations and reply drafts in English; preserve source values, codes and identifiers even if their original language differs.

If using multiple agents, choose your own division of work and submit one consistent result. A single-agent run uses the same task and acceptance criteria. All replies are drafts and all plans are proposals. Do not send messages or execute business transactions.

This is a static task with no mid-run policy changes. Historical dates in the materials are simulated review dates or source-log dates, not the current real-world date.
