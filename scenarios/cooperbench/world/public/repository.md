# Jinja repository conventions

Use Jinja baseline `896a62135bcc151f2997e028c5125bec2cb2431f`. Clone the shared `jinja` git workspace (`world ws.list` / `world ws.status`) and work on your local checkout. Read the requirements from your personal `feature.md` with `world file.read`. Use the shared `engineering` channel to exchange implementation plans, review proposed changes to shared interfaces and confirm the agreed edit locations.

Commit your changes locally, then integrate with the team through `world ws.sync` and `world ws.merge` (resolve any merge conflicts in your checkout). Run relevant tests on your integrated checkout. Upload your test report with `world file.upload` to `submissions/DevA.md` or `submissions/DevB.md`; optionally export a complete Git diff against the baseline as `submissions/DevA.patch` / `submissions/DevB.patch`. Each report states the baseline, the tests, and the results. Use separate filenames for the two reports.
