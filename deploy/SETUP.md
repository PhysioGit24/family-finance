# Server setup (Ubuntu Server, shared machine)

About 30 minutes, once. Every step leaves your other services on the machine untouched.

## 1. Get the code

```bash
sudo git clone <this repository's address> /opt/finance-dashboard
cd /opt/finance-dashboard
```

Docker with the compose plugin must be installed (`docker compose version`).

## 2. Create the encrypted volume

The Ubuntu disk is not encrypted, so the app keeps its data in its own encrypted volume (a 2 GB LUKS file). Nothing else on the disk changes.

```bash
sudo ./deploy/setup-encrypted-volume.sh
```

Choose a strong passphrase and store it in your password manager. Without it the data cannot be recovered; with it, a stolen disk shows nothing.

**After a reboot** the volume is locked and the app stays down (it refuses to start rather than write unencrypted data). Unlock it over SSH, from your phone if needed:

```bash
sudo /opt/finance-dashboard/deploy/unlock.sh
```

**Automatic unlock (optional).** If `ls /dev/tpmrm0` shows a TPM chip, the machine can unlock the volume itself at boot. This protects against the disk being taken out of the machine, but not against the whole machine being stolen. `systemd-cryptenroll` can set it up.

## 3. Configure and start

```bash
sudo cp .env.example .env
sudo nano .env       # set FD_DATA and FD_DATA_MARKER (the two commented lines), and your tailnet name from step 4
sudo docker compose up -d
curl -s http://127.0.0.1:8080/healthz   # prints: ok
```

The app listens on 127.0.0.1 only. Nothing on your network or the internet can reach it directly.

## 4. Publish it to your tailnet

```bash
tailscale status --self          # shows your server name, e.g. myserver.tail1234.ts.net
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8080
```

Put that name in `.env`:

```
FD_RP_ID=myserver.tail1234.ts.net
FD_ORIGIN=https://myserver.tail1234.ts.net:8443
```

then `sudo docker compose up -d` again. The dashboard is now at `https://myserver.tail1234.ts.net:8443` from any device in your tailnet.

**Tailscale hardening** (admin console at login.tailscale.com):
- Your partner joins your tailnet with their own account (Users, Invite).
- Access controls: allow only your two accounts to reach port 8443 on the server; `deploy/tailscale-acl.example.hujson` shows the rule. Keep your existing rules for SSH and your other services.
- Settings: turn on device approval, and consider Tailnet Lock.
- Both of you: protect the account you sign in to Tailscale with (Google or GitHub) with a passkey or security key.

## 5. Create your passkeys

```bash
sudo docker compose exec app python -m app.cli invite <your name>
sudo docker compose exec app python -m app.cli invite <partner's name>
```

Each command prints a one-time link, valid 24 hours. Open it on your phone, tap **Create passkey**, and confirm with Face ID or a fingerprint. The app allows two people unless you raise `FD_MAX_USERS`; running `invite` again for an existing name adds a backup passkey (for example on a laptop).

On the phone, use the browser's **Add to Home Screen** to get an app icon.

## 6. Nightly backups

```bash
sudo apt-get install -y restic
sudo nano /etc/finance-backup.env   # see the top of deploy/backup.sh
sudo cp deploy/finance-backup.service deploy/finance-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now finance-backup.timer
```

restic is the encrypted copy kept off the server. The app's own daily copies in `data/backup` (see [Backups and restore](../README.md#backups-and-restore)) are not encrypted and stay on the same disk, so they don't replace it.

To hear on your phone when a backup fails, also set `FD_NTFY_URL` (optional, the same ntfy address as in step 8) in `/etc/finance-backup.env`.

Backups are encrypted by restic before they leave the machine. Test a restore once after setup and then each quarter.

## 7. Bring in your history (optional)

Make a CSV of your past balances with these columns:

```
date,account,bucket,balance,owner,institution,track
2026-09-30,Hishtalmut Alex,hishtalmut,150000,Alex,Example Broker,S&P 500
```

`bucket` is one of `emergency`, `short_term`, `long_term`, `hishtalmut`, `pension`. Then:

```bash
sudo cp history.csv /srv/finance/data/import/ && sudo chown 10001 /srv/finance/data/import/history.csv
sudo docker compose exec app python -m app.cli import-csv /data/import/history.csv
```

## 8. Daily estimates and alerts

Give each account its public data source on the **Accounts** page (Daily estimate):
- Hishtalmut or provident fund: **Gemel-Net** and the fund number from your statement.
- Pension: **Pensia-Net** and the fund number.
- Funds or ETFs with a ticker: **Market price**, the ticker (for example `CSPX.L`) and its quote currency.

Check that every source answers from your server:

```bash
sudo docker compose exec -T app python -m app.jobs check-sources
```

The `prices` container does this once a day, and retries hourly whatever failed. The job asks only for public prices, rates and fund returns; nothing about you is sent. If a source fails, the app keeps the last good value, and after three days says which fund's price is old.

**Phone notifications (optional).** Install the ntfy app, subscribe to a long random topic, and set `FD_NTFY_URL` in `.env`. Notifications say how many new alerts there are, or that price updates have stopped or slipped, never amounts or names.

## Firewall (optional, careful on a shared machine)

The app needs no firewall rule: it is bound to 127.0.0.1 and reached through Tailscale. If you also want a host firewall, list what your other services use first (`sudo ss -tlnp`), allow those, and allow SSH before enabling, or you may lock yourself out:

```bash
sudo ufw allow in on tailscale0
sudo ufw allow from 192.168.0.0/16 to any port 22 proto tcp   # adjust to your LAN, or drop once you SSH over Tailscale only
sudo ufw default deny incoming
sudo ufw enable
```

## Updating

```bash
cd /opt/finance-dashboard && sudo git pull && sudo docker compose pull && sudo docker compose up -d
```
