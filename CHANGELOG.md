# Changelog

Versions follow [Semantic Versioning](https://semver.org).

## Unreleased

### Release check

- After the upgrade, a mutual fund whose cost came from the old prices (100 times too high) no longer shows a false 99% loss
- A fund saved while the price site was down gets its value once a price arrives, and prices refresh even if the app only runs before 05:00 UTC
- Pressing Save twice saves once, and going back to the split step no longer replaces the saved split
- "Today" is the Israel date in the Docker image, not the UTC one
- One slow price site no longer freezes the server, and saving while the database is locked, full or read-only gives a plain message
- A night when the price site is down no longer erases known fund fees, and a cut-off answer no longer replaces the fund list
- An address with a trailing slash or `:443` no longer refuses every sign-in, and a Hebrew app name no longer stops phone alerts
- New checks: an upgrade and rollback rehearsal, a smoke test, a load test, and browser checks of the server and phone versions
- Test suite: 1057 tests

### Backups, restore and export

- A checked copy of the database every day, without any setup: 7 daily, 4 weekly and 12 monthly copies are kept (`FD_BACKUP_DIR` puts them elsewhere)
- Alerts when the last good backup is more than 2 days old, a copy fails or the disk is almost full
- Settings: the last good backup date, and downloads of all your data as CSV files or as the full database, after signing in with a passkey again
- `python -m app.cli restore` loads a backup into an empty app, after checking it
- The `backup` command now checks its copy before it replaces the file
- Test suite: 890 tests

### New look

- A darker green-grey palette with a matching light theme, new self-hosted fonts, a banner with the last update date on every page, and redesigned pages for phone and desktop, including sign-in, setup and the phone version
- Text and control borders meet contrast targets, every control shows a focus ring, tap targets on phones are at least 44px tall, and reduced-motion settings are respected
- Test suite: 813 tests

### Hebrew from the first screen

- Sign-in, new passkey and the phone version's first screens are in Hebrew until someone picks English, whatever the browser's language
- An English / עברית switch on those screens and on the first setup step; the pick becomes the new account's language
- The phone version's unlock, first-start, backup and update screens are translated too
- People who already have an account keep the language saved in Settings

### On a phone, without a server

- The app can run inside the phone's browser, offline, with its data encrypted on that phone (`web/`).
- With a price relay (`relay/`, `FD_RELAY_URL` at build time), funds are added by number or ticker and prices, fund returns and exchange rates update once a day on opening, without the relay seeing which funds; offline the last prices stay with their date
- Without one, funds are kept by their balance: no prices or names are looked up, and the pages say so

### More reliable prices

- TASE-listed stocks and ETFs have a backup when the exchange's site doesn't answer, and a price that is 100 times off (agorot read as shekels) is refused
- The `prices` service now runs hourly: the first run from 05:00 UTC does everything, the others retry only what failed. Existing installs should change `sleep 86400` to `sleep 3600` in their docker-compose.yml
- With phone notifications on, one push when the updater stops finishing runs, and one when fewer than 98% of prices had been fetched by noon UTC over the last 30 days; `check-sources` prints that rate
- The Data sources box on the Tracks page is gone, and alerts name the fund and the date of its price instead of a provider or an error
- Still open: trying the new `prices` loop in Docker, and checking the price providers' terms

### Pension and Hishtalmut by hand

- Pick a track by company and name from Pensia-Net and Gemel-Net, in setup or when adding a fund, with no paid report needed; a number the list doesn't have is looked up in both
- An optional monthly deposit per pension and Hishtalmut fund, used for the projection in place of the total in Settings
- Each track shows its past returns (12 months, and 3 and 5-year totals) in the search and on the Pension page; 12 months only when there are 12 months in a row
- The first track list fetch doesn't hold up other requests, waits 15 minutes after a failed or empty answer, and a half-arrived list doesn't replace the stored one

### New name and logo

- The app is now called Alloc (`FD_APP_NAME` still overrides it), with a new green logo and matching accent colors
- The repository and image moved to PhysioGit24/Alloc and ghcr.io/physiogit24/alloc; existing installs should change the image line in their docker-compose.yml

### RiseUp (optional, off until connected)

- Connect RiseUp under Settings, and "Suggest from RiseUp" on the monthly session's amount step works out how much can be put aside, with each line shown. Nothing is saved until you confirm
- A safety cushion to leave in the bank; empty means one month of living expenses
- The code is stored encrypted, connecting needs a passkey sign-in, and you're told before the code expires

### Open audit items

- The other person can be invited from Settings, Your passkeys, instead of a terminal
- The retirement chart moved into the What if? card and follows the sliders
- The new-goal form opens when asked for; the Overview chart drops the 1-week button; the activity log shows the last 50 entries

### First-time setup and day one

- First-time setup: a broker import from inside it returns to setup and lists the imported funds without adding them twice, funds can be searched by name, a refused split stays in its boxes, and a skipped setup can be reopened while nothing is entered
- Day one reads better: prices "arrive overnight" for a new fund, no band lines before the first approved month, no alerts or year review for time before the app was used, and the split step has a Continue button
- The other person gets a one-time welcome, a dead invite link says what to do, and a negative free cash from a broker file is left unticked with the reason

### Monthly session

- One approval now locks a month; it no longer takes both of you

### Tax estimate fixes

- A fund's tax index (CPI or a currency) is set on its screen; suggested for TASE 1159250 and 1183441. A dollar-linked fund quoted in shekels now gets its currency adjustment
- The CPI used is the last one published before the day, and older index bases are linked to the latest, so inflation across a base change is no longer lost. The stored index is only corrected once the daily job has run after deploying
- Surtax is 3% on all income plus 2% on capital income above the threshold, and needs each person's other taxable income for the year (Settings). The saved threshold is kept
- The net worth page warns when the year is past the one the tax rules were checked for
- The exchange rate of the purchase day is fetched from the Bank of Israel (on save, and by the daily job). Without one the fund shows "rate missing" and is listed as not counted, instead of using another day's rate
- Surtax nets each person's losses against their gains, and isn't estimated for an owner who isn't a user
- Test suite: 552 tests

### Passkeys and advice

- Passkeys can be listed, renamed and removed (removing one signs that device out), added on another device with a one-time link, and recovered by the other member of the household
- A "not investment, tax or pension advice" disclaimer: ticked once in setup, and shown on the split, buy, add-fund and Settings screens

### Money taken out

- The monthly amount step can record money you took out of a bucket. It locks with the month, shows in the decision log, and lowers returns' net money in and your recent saving average

### Import from a broker file

- Import funds and every purchase from an Excellence export file (transactions, and optionally holdings). Nothing is saved until you confirm the preview; the files and your account number are never stored
- Units the history doesn't explain become one estimated, older purchase at the broker's average cost. Gain and tax use the imported cost
- Psagot's History export is supported. It has no units, so they are estimated from each day's price range for you to check and correct in the preview, and balances are worked out from the latest price
- Psagot funds are only matched to Psagot accounts or ones with no institution. Price lookups during an upload no longer hold up the rest of the app, and give up after a time limit
- Excellence sells are read as `מ/רצף`, which is unconfirmed against a real file

### Find a fund by name

- On the add-fund form, typing part of a fund's name (Hebrew or English), number or symbol opens a dropdown of matching TASE funds, ETFs and stocks; picking one fills in its number and runs the usual lookup. The list is kept on the server and refreshed by the daily job. Old manager names still work: Psagot and Excellence find the IBI, Phoenix and KSM funds that replaced them
- Search results are ranked by estimated yearly cost, cheapest first (management, trustee and variable fees plus dividend tax drag, with an exact fund-number match still first). Israeli funds' fees come from Maya in the daily job; Irish ETFs use a dated table of TERs. Funds with no known cost, and stocks, come last. No cost is shown

### Pounds and euros

- Funds priced in pounds or euros convert to shekels correctly. London funds quoted in pence (GBp) are turned into pounds, and agorot and cents into shekels and dollars or euros, before any conversion, so prices are no longer 100 times too high
- Pound is a choice for a fund's exposure currency, and a currency typed as pence on an account is saved as pounds

### Easier to read and get around

- Funds and today's map show each fund's name; its TASE number or ticker is the grey line under it. Long names wrap to two lines
- The daily job fills in the real name of a fund that was saved under its number or ticker ("1183441", "TASE 1183441", "IVOV") because the lookup failed when it was added. A name someone typed is never changed
- A fifth tab, More, with icons on all five tabs; the More page no longer repeats the tabs
- Funds table columns are Share and Target (were Port and Goal)
- No text smaller than 12px (13px for the tabs and the line under each fund), and labels, buttons and tabs are in sentence case instead of spaced-out capitals

### Motion

- A fund page slides in when you open it (not when it reloads after a save), and on a phone you can drag from the screen edge to go back
- The monthly session's confirm step is a sheet that rises over your orders; drag it down, press Escape or tap Cancel to go back. Without JavaScript it is the same sheet with a working Cancel
- Both stay still with reduced motion turned on

### Trading-style layout

- Dark by default, square corners, two signal colors (up green, down red), Heebo for Hebrew and English alike; a light theme stays one tap away
- Four bottom tabs, Overview, Goals, Funds and Month, hidden during the monthly session
- Overview: price date and currency strip, savings with today's change, a chart with the ₪ scale on the right that moves the big amount as you drag, 1W to All ranges, today's map (each fund sized by value and shaded by its price move, filtered by bucket) and goal meters
- Funds tab: one table of price, change, share and target per fund, with a week's sparkline and ▲▼ only outside the band
- A fund's page shows its price chart with your ticked purchases ringed, units, value, cost, gain and tax estimate, and its purchase history
- Monthly session: Exit, Draft · saved, Step n of 5, a Copy for broker button and a confirm step that names the orders before approving

### Hebrew, step 4b: every page

- Settings, calculator, goals, returns, net worth, tracks, exposure (with every country, sector and currency), pension, year-end, both logs, setup and sign-in are in Hebrew
- Settings starts with two one-tap language buttons, English and עברית
- Before sign-in, the sign-in and passkey pages follow the browser's language

### Hebrew, step 4a: the fund pages

- Edit funds, a fund's own page, the broker view, add a fund and add several are in Hebrew, including what the number lookup says while you type
- Error pages use the signed-in person's language

### Hebrew, step 3: the monthly pages

- The overview, the monthly session and the Accounts page are in Hebrew, including alerts, notes, purchase lists, dates and month names
- The session's five steps fit on one row (the fifth used to wrap to a second line)

### Hebrew, step 2: the language setting

- Each person picks English or Hebrew in Settings. Hebrew pages are set right to left
- The menus, footer and language setting are in Hebrew. Text without a translation yet stays in English, and a test lists it

### Hebrew, step 1: the layout

- The stylesheet uses start and end instead of left and right, so pages mirror for right-to-left languages. English pages look the same
- Hebrew text is set in Heebo, which replaces Noto Sans Hebrew and is also used for the ₪ sign
- Amounts and percentage changes keep their sign on the left in a right-to-left sentence, and negative amounts read −₪500 instead of ₪-500

### Changed

- The database now refuses every change to an approved month's split, approvals and transfers, except ticking a transfer on or off
- Opening a page never writes to the database
- The app stops with a clear message when `FD_SECRET_KEY_FILE` points to a missing or empty file, or when `FD_ORIGIN` and `FD_RP_ID` don't match
- The image no longer sets `FD_SECRET_KEY_FILE`. If you mount your own key file, set it in `.env`
- Back up before updating: v1.0.0 can't tick off purchases on a database this version has opened

### Fixed

- Recording the same calculator plan twice asks first, so units aren't counted twice
- A ticker with no known price gets no money in the calculator, makes no other fund trade, and shows an alert
- A plan that buys nothing no longer shows up as a purchase
- Amounts with unclear separators are refused instead of guessed, and settings mistakes name the field
- European funds count as Europe, and the after-tax figure leaves the pension out

## v1.0.0

The first release.

### The app

- First-time setup, then a guided monthly session that the household approves together and that locks once approved
- Accounts and funds valued daily from public prices and fund returns, with estimates always labelled
- Calculator for splitting new money between funds, goals, net worth after estimated tax, returns next to the S&P 500, exposure, retirement projection and a year-end summary
- A demo-data script for trying the app with made-up numbers

### Security

- Passkey sign-in with no passwords, one-time invites, and server-side sessions stored only as hashes that expire after 12 hours
- Read-only containers with no Linux capabilities, running as a user that isn't root
- Balances, approved months and the activity log protected from changes by the database itself
- Setup guide for a LUKS-encrypted data volume, Tailscale-only access and encrypted restic backups
- Dependencies locked by hash, GitHub Actions and the base image pinned, with `pip-audit`, CodeQL and Dependabot
- A threat model in the README and a security policy for private reports
