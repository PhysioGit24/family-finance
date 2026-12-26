# Release check (server and phone version)

Goal: check that the current version can replace the one from commit b4643f0, fix what is
safe to fix, and leave repeatable checks behind. Demo or made-up data only. No deploy.

Every fix gets a test that fails without it.

## Checks

- [x] Baseline test run (890 passed)
- [x] Upgrade and rollback rehearsal: `scripts/rehearse_upgrade.py`
- [x] Routes and API contracts: `tests/test_contracts.py`
- [x] Server journeys in a browser: `web/check-server.mjs`
- [x] Config, logs, health and smoke test: `scripts/smoke_test.py`
- [x] Phone version: journeys, offline, crash messages, relay: `web/check-phone.mjs`
- [x] Speed, and a load script: `scripts/load_test.py`
- [x] Screens: three sizes, both themes, both languages, worst-case data
- [x] Outside services failing, database locked: `tests/test_resilience.py`

## Fixes

Group 1
- [x] 1. `app/main.py` `year_checklist_save`: the log line is written outside `transaction()`, so the
  database stays locked for other processes and the downloads fail.
- [x] 2. `app/db.py` `maya_funds_rescaled`: prices are rescaled but not the cost worked out from them
  (`tracked_basis`), so a fund shows a false 99% loss and hides tax.
- [x] 3. `app/auth.py` `logout`: a signed-out visitor can fill the log.
- [x] 4. `app/logic.py` `mark_transfer`: a fund that doesn't exist gives a server error.
- [x] 5. `app/auth.py` `register_options`: a body that isn't a JSON object gives a server error.
- [x] 6. `app/main.py` `guard`: styles and fonts are downloaded again on every page.
- [x] 7. Overview: the welcome card breaks into columns and the recovery notice touches the edges
  on a phone. Approve sheet: "1 orders".

Group 2
- [x] 8. One slow price site freezes the server: a time limit for each request's lookups, and the
  slow work of the async handlers moves to the thread pool.
- [x] 9. `/healthz` doesn't look at the database.
- [x] 10. "Today" is the UTC day, so it is yesterday after midnight in Israel.
- [x] 11. Pressing Save twice saves twice (funds, goals, net worth items).
- [x] 12. `app/alerts.py` `ping`: a Hebrew app name stops every phone alert.
- [x] 13. `app/auth.py` `origin`: an address with a trailing slash or `:443` starts fine, then
  refuses every sign-in.
- [x] 14. An empty `secret_key` file is accepted as the key.
- [x] 15. The private alert address can land in the log when it's typed without `https://`.

Group 3
- [x] 16. The Returns page takes almost a second with three years of data.
- [x] 17. The calculator can show 1 or 2 agorot below zero.

Group 4 (second audit)
- [x] 18. Monthly session: going back to the split step and pressing Continue replaces a split typed by
  hand with the suggested one.
- [x] 19. `deploy/backup.sh`: when the first restic copy fails, the second one is skipped, and nobody is told.
- [x] 20. `app/funds_list.py` `refresh_fees`: a night when Maya is down erases 400 known fees for 30 days,
  and can hold up that night's estimates and alerts for hours.
- [x] 21. `app/funds_list.py` `refresh`: a cut-off answer replaces the whole fund list. `track_list.py`
  already refuses one under half the stored size.
- [x] 22. `scripts/seed_demo.py`: fails on the 1st of any month, and the tests that use it fail too.
- [x] 23. `deploy/SETUP.md` step 3 needs `sudo` for `.env`. `setup-encrypted-volume.sh` can't be run again
  after a mistyped passphrase.

Group 5 (phone, and outside services)
- [x] 24. Phone: a crash inside the app covers the screen with a traceback.
- [x] 25. Phone: when the app can't start, the data can't be downloaded.
- [x] 26. `app/sources.py`: valid JSON of the wrong shape crashes the daily job instead of counting as a
  failed source.
- [x] 27. CI runs the two new browser checks.
- [x] 28. `app/main.py`: a save while the database is locked, read-only or full answers with a bare
  "Internal Server Error".

## Before upgrading a server that runs b4643f0

1. Tag the running image, so it can be started again.
2. `python -m app.cli backup /data/backup/pre-upgrade.db`, and copy that file off the volume.
   The new version's own automatic backup runs only after the upgrade.
3. Upgrade, then run the smoke test.
4. If a timer starts the daily job, set it at 05:00 UTC or later. Before that hour the job fetches prices
   only every second day and sends no alerts.

To go back: stop the app, remove `finance.db-wal` and `finance.db-shm`, put the copy back as
`finance.db` with the same owner, and start the old image. Entries made after the upgrade are lost.
Never start the old image on the upgraded file: it saves mutual fund prices 100 times too high, and
the new version then refuses the right ones.

## Where this stands (26 December 2026)

Everything above is done. Two reviews followed: one of `b4643f0..3c17b75`, one of the changes made here.
What they found and is fixed, each with a test that fails first:

- [x] Server: a fund saved with units while the price site is down gets its value once a price arrives (`app/jobs.py`, `value_new_units`)
- [x] Prices refresh even if the app only runs before 05:00 UTC, with no notification at night (`app/jobs.py`, `daily`)
- [x] A broker file fund matched by name to a fund with no number gets the number and price source (`app/brokers.py`, `save_import`)
- [x] New funds whose fee lookup always fails no longer stop every later fee refresh (`app/funds_list.py`, `refresh_fees`)
- [x] A cost that is part wrong price and part real purchases is corrected too, also on an install that already
  ran the version before this one (`app/db.py`, `_rescale_costs`)
- [x] Reopening a month saved as "All to long-term" keeps that choice ticked (`app/templates/session.html`)
- [x] `tests/test_web.py`: the "change since approval" test never tested anything; now it does, at any hour

Last full run: 1,057 tests, the upgrade rehearsal, all browser checks, the smoke test and the load test pass.

- [x] One PR opened, and the release readiness report given with it

Left for later:

- Phone version: Back leaves the app instead of going back one screen (`web/router.js`). The fix must be
  tried on real phones together with `swipe-back.js`.
- The deposit amount in the activity log: already removed on `claude/deployment-plan`.
- Screens: text moves after load on many pages (up to 0.48, probably the web fonts; try a font preload in
  `base.html`), totals in the billions are cut off on phones, no `h1` on the monthly steps, raw action codes
  in the activity log, text sizes in px.
- A fund with a purchase ticked at the old 100 times price and a sale ticked after it: the corrected cost can
  still be off, and unticking that sale adds the wrong amount back.
