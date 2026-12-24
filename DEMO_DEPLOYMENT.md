# HRMS (`hrms_demo`) – Public Demo Deployment Guide

**Server:** Ubuntu, user `multihost`, home `/home/multihost` (shared with the live site and other projects)
**Demo domain:** `demo.hrms.zacoinfotech.com`
**Live domain this sits beside:** `hrms.zacoinfotech.com` — **not touched by any step in this guide**
**Stack:** nginx → gunicorn (unix socket) → Django 5.2 · PostgreSQL · generated data

This installs an additional, independent copy of HRMS whose database is
filled with generated people. It is not the first extra instance on this
server -- `hrms_staging` already runs alongside `hrms_prod`, with its own
folder, services and Redis databases -- so the pattern is proven here. The
demo differs from staging in two ways that matter: its data is generated
rather than real, and it is open to the public. A visitor can sign in as any role, click everything,
break anything, and the only consequence is that the next nightly rebuild
tidies up after them.

> **Read this before anything else.** This installation runs a command,
> `seed_demo_data`, whose job is to **delete every business record in the
> database it is pointed at** and rebuild a fake one. It refuses to run
> unless two independent things are true — `DEMO_MODE=true` in that
> instance's `.env`, **and** a database name containing `demo`. The live
> site satisfies neither and must never be made to satisfy either.
>
> **The live site's `.env` must never contain `DEMO_MODE`.** Beyond arming
> that command, it would put a "DEMO SITE — sample data only" banner across
> every page of the real site. That banner is deliberately a canary: if you
> ever see it on `hrms.zacoinfotech.com`, stop and treat that instance's
> configuration as wrong, do not simply hide the banner.

---

## Live vs demo: every name, side by side

Nothing in the right-hand column overlaps with anything in the left. That
is the whole safety design — there is no shared file, service, socket,
database, role, port, Redis database, cookie name or log.

> Also on this server: **`hrms_staging`** (`/home/multihost/hrms_staging`,
> services `hrms-staging-*`, Redis 12 and 13) and roughly twenty unrelated
> gunicorn services. None of them is touched by any step in this guide. The
> demo's numbers below were chosen after checking what was already taken --
> see Step 2, and do the same if you add a fourth instance, because Redis
> only has 16 databases and four are now in use.

| Piece | Live (`hrms_prod`) | Demo (`hrms_demo`) |
|---|---|---|
| Domain | `hrms.zacoinfotech.com` | `demo.hrms.zacoinfotech.com` |
| Folder | `/home/multihost/hrms_prod` | `/home/multihost/hrms_demo` |
| Django project | `hrms_prod/hrms` | `hrms_demo/hrms` |
| Virtualenv | `/home/multihost/hrms_prod/venv` | `/home/multihost/hrms_demo/venv` |
| Config file | `hrms_prod/hrms/.env` | `hrms_demo/hrms/.env` |
| Database | `hrms_prod_db` | `hrms_demo_db` |
| Database role | `hrms_prod_user` | `hrms_demo_user` |
| App service | `hrms-prod-gunicorn` | `hrms-demo-gunicorn` |
| Listens on | TCP `127.0.0.1:8025` | unix socket `/run/hrms-demo/gunicorn.sock` |
| Celery worker | `hrms-prod-celery` | *none — see below* |
| Celery beat | `hrms-prod-celerybeat` | *none — see below* |
| Reseed timer | *none* | `hrms-demo-seed.timer` (optional, off by default) |
| Redis (broker) | database `10` | database `14` |
| Redis (cache) | database `11` | database `15` |
| nginx site | `/etc/nginx/sites-available/hrms_prod` | `/etc/nginx/sites-available/hrms_demo` |
| Static files | `hrms_prod/hrms/staticfiles` | `hrms_demo/hrms/staticfiles` |
| Uploads | `hrms_prod/hrms/media` | `hrms_demo/hrms/media` |
| Logs | journald (`journalctl -u hrms-prod-gunicorn`) | files in `hrms_demo/logs/` |
| Session cookie | `hrms_sessionid` | `hrmsdemo_sessionid` |
| CSRF cookie | `hrms_csrftoken` | `hrmsdemo_csrftoken` |
| `DEMO_MODE` | **absent / false — never set it** | `true` |
| Email | real SMTP | console backend (sends nothing) |
| Backups | nightly, by email | **none — the data is generated** |

**Why no Celery on the demo.** Scheduled jobs are stored in the database
(`CELERY_BEAT_SCHEDULER = DatabaseScheduler`), so a freshly seeded demo has
none to run, and only two places in the whole application enqueue a task at
all — a Django-admin action and a test endpoint. A worker would be a moving
part with nothing to do that could still change demo data halfway through
somebody's visit. The Redis database numbers are still set, and still
distinct, because the cache uses one: the payroll-period cache keys by
company id, and two instances sharing a Redis database would serve each
other's cached figures.

**Why no backups.** Everything in `hrms_demo_db` came out of
`seed_demo_data` and can be put back by running it again. A backup would be
a copy of generated data, taking space and attention away from the live
site's backups, which are the ones that matter.

---

## What a visitor sees

Every page carries an orange **DEMO SITE — sample data only** bar. The
sign-in page lists seven logins, one per role, all with the password
`demo12345`, and clicking one fills the form:

| Username | Role | What it shows |
|---|---|---|
| `superadmin` | Super Admin | Everything: settings, roles and permissions, payroll, audit log |
| `admin` | Admin | Company-wide records, approvals and corrections, without role editing |
| `director` | Director | The Executive summary — headcount, cost and attrition |
| `payroll` | Payroll Officer | Salary structures, payroll runs, advances, salary slips |
| `hr` | HR | Onboarding, employee records and leave — but not payroll or roles |
| `hod` | HOD | One team: their attendance, leave approvals and field duty |
| `employee` | Employee | Self-service: own attendance, payslips, leave and comp-off |

**None of these is a Django superuser.** "Super Admin" is a role group
inside this application; the seeder creates no superuser and no staff
account at all. If you want `/admin/` on the demo, create one yourself with
`createsuperuser` — the nightly reseed keeps superusers and deletes
everything else.

**Password changes are refused on the demo**, with an explanation on screen.
The logins are shared and published, so the first visitor to change one
would lock out everyone arriving after them until the next rebuild. The
page still renders and still shows the password rules, so the feature is
visible; only the write is declined.

---

## Before you start

You need:

* DNS control for `zacoinfotech.com`.
* `sudo` on the server.
* The GitHub repository URL: `https://github.com/mohammed3738/HrmSoftware.git`.

Every command block below is pasted into an SSH session as `multihost`. Run
them **in order**, and check each block's "what success looks like" before
moving on. If a block fails, the fix is listed under it.

---

## Step 1 – DNS

Add an **A record** pointing `demo.hrms.zacoinfotech.com` at the same IP as
the live site. Then, on the server:

```bash
dig +short demo.hrms.zacoinfotech.com
dig +short hrms.zacoinfotech.com
```

**Success:** both print the same IP address.

**If the first prints nothing:** DNS has not propagated yet. Wait and try
again — Certbot in Step 11 cannot issue a certificate until it resolves.
Everything up to Step 10 can be done while you wait.

---

## Step 2 – Check the server *(read-only, changes nothing)*

```bash
# Is the demo's name free? All three should print nothing.
ls -d /home/multihost/hrms_demo 2>/dev/null
ls /etc/systemd/system/hrms-demo-* 2>/dev/null
ls /etc/nginx/sites-available/hrms_demo 2>/dev/null

# Is the database name free? Should print nothing.
sudo -u postgres psql -tAc "SELECT datname FROM pg_database WHERE datname='hrms_demo_db'"

# Are Redis databases 14 and 15 free? Both should print 0 keys.
# This box already runs hrms_prod (10/11) and hrms_staging (12/13), so do
# not assume -- check, and check who declares them, not just who has keys
# in them right now. An idle instance still owns its number.
redis-cli -n 14 dbsize
redis-cli -n 15 dbsize
grep -rln "6379/1[45]" /home/multihost/*/hrms/.env 2>/dev/null
redis-cli info keyspace

# The live site, for comparison. Leave it exactly as it is.
systemctl is-active hrms-prod-gunicorn
```

**Success:** the first four print nothing, the two `dbsize` lines print
`(integer) 0`, and the last prints `active`.

**If `hrms_demo_db` already exists:** a previous attempt got partway. Either
reuse it (Step 6 is safe to re-run) or drop it first with
`sudo -u postgres dropdb hrms_demo_db`.

**If Redis 14 or 15 is not empty, or the `grep` names a file:** another
instance has taken them. Pick two numbers that neither `info keyspace` nor
the `grep` mentions, and change the two `redis://` lines in
`deploy/demo/env.demo.example` **before** Step 5 copies it. Redis has 16
databases and this server is already using four of them.

---

## Step 3 – Get the code

**This is the step that goes wrong.** Clone from GitHub, not from the live
checkout on this same machine. A clone of `/home/multihost/hrms_prod` gets
an `origin` pointing at that local folder rather than at GitHub, and the
live checkout is usually a few commits behind — so you end up deploying
older code than you think, and `git pull` later fetches from a directory
instead of the internet.

```bash
cd /home/multihost
git clone https://github.com/mohammed3738/HrmSoftware.git hrms_demo
cd hrms_demo

# Repoint origin at GitHub regardless of what it is now, and pull.
git remote set-url origin https://github.com/mohammed3738/HrmSoftware.git
git remote -v
git fetch origin main
git checkout main
git pull origin main

# Now prove the right code is actually here.
git log -1 --oneline
ls hrms/manage.py hrms/.env.example
ls deploy/demo/
ls DEMO_DEPLOYMENT.md
ls hrms/website/management/commands/seed_demo_data.py
ls hrms/website/services/demo_data.py
```

**Success:** `git remote -v` shows `https://github.com/mohammed3738/HrmSoftware.git`
for both fetch and push — **not** a path beginning `/home/multihost/`. The
`ls` lines all print their file, and `deploy/demo/` lists six files:
`env.demo.example`, `hrms-demo-gunicorn.service`, `hrms-demo-seed.service`,
`hrms-demo-seed.timer`, `logrotate-hrms_demo`, `nginx-hrms_demo.conf`.

**If `git remote -v` shows a local path:** you cloned from the live folder.
The `set-url` line above has already fixed it; just make sure `git pull
origin main` then ran without error and re-check `git log -1 --oneline`.

**If `seed_demo_data.py` is missing:** the demo work is not on `main` yet.
Push it from your PC first, then re-run `git pull origin main`.

**If GitHub asks for a password:** the repository is private — use a
personal access token as the password, not your GitHub account password.

---

## Step 4 – Python environment

```bash
cd /home/multihost/hrms_demo
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip wheel
pip install -r hrms/requirements.txt
python -c "import django, psycopg, gunicorn, dotenv; print('Dependencies OK - Django', django.get_version())"
```

**Success:** `Dependencies OK - Django 5.2.8`.

**If `pip install` fails building `pycairo`:** system packages are missing.
They are already installed for the live site, so this should not happen —
if it does, `sudo apt install libcairo2-dev pkg-config python3-dev`.

**Note:** this is a second, separate virtualenv. It uses a few hundred MB.
Do not try to share the live site's venv — a dependency upgrade for one
would then silently change the other.

---

## Step 5 – Config file and secrets

The demo's `.env` is built from `deploy/demo/env.demo.example`, which
contains no live values at all. **Do not copy `hrms_prod/hrms/.env` and edit
it.** That file's `DB_NAME` says `hrms_prod_db`, and this instance runs a
command that deletes everything in whatever database it finds — one line you
forget to change is the entire accident.

```bash
cd /home/multihost/hrms_demo/hrms
source ../venv/bin/activate
cp ../deploy/demo/env.demo.example .env
chmod 600 .env

# Generated here, never copied. A shared secret key would mean a session
# cookie minted by the demo is accepted by the live site.
SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(50))")
DBPASS=$(openssl rand -hex 24)
sed -i "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=${SECRET}|" .env
sed -i "s|^DB_PASSWORD=.*|DB_PASSWORD=${DBPASS}|" .env
unset SECRET DBPASS

# Checks. The first must print nothing.
grep -n "change-me" .env
grep -E "^(DEMO_MODE|DB_NAME|DB_USER|DJANGO_ALLOWED_HOSTS|SESSION_COOKIE_NAME)=" .env

# And prove the two instances do not share a secret key.
echo "demo key == live key ?"
if [ "$(grep '^DJANGO_SECRET_KEY=' .env)" = "$(sudo grep '^DJANGO_SECRET_KEY=' /home/multihost/hrms_prod/hrms/.env)" ]; then echo "SAME - STOP, fix this"; else echo "different - correct"; fi
```

**Success:** the first `grep` prints nothing, the second prints
`DEMO_MODE=true`, `DB_NAME=hrms_demo_db`, `DB_USER=hrms_demo_user`,
`DJANGO_ALLOWED_HOSTS=demo.hrms.zacoinfotech.com,127.0.0.1,localhost` and
`SESSION_COOKIE_NAME=hrmsdemo_sessionid`, and the last line prints
`different - correct`.

**If `grep change-me` prints a line:** the `sed` did not match. Edit `.env`
by hand with `nano .env` and fill that value in.

**If it prints `SAME - STOP`:** you copied the live `.env`. Delete it, start
this step again from the `cp` line.

---

## Step 6 – Database and role

Its own database, its own PostgreSQL role, its own password. The password is
read back out of `.env`, so it always matches what Django will use. Safe to
run twice.

```bash
cd /home/multihost/hrms_demo/hrms
DBPASS=$(grep '^DB_PASSWORD=' .env | cut -d= -f2)

sudo -u postgres psql -v ON_ERROR_STOP=1 <<EOF
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hrms_demo_user') THEN
    CREATE ROLE hrms_demo_user LOGIN PASSWORD '${DBPASS}';
  ELSE
    ALTER ROLE hrms_demo_user WITH LOGIN PASSWORD '${DBPASS}';
  END IF;
END
\$\$;
ALTER ROLE hrms_demo_user SET client_encoding TO 'utf8';
ALTER ROLE hrms_demo_user SET default_transaction_isolation TO 'read committed';
ALTER ROLE hrms_demo_user SET timezone TO 'UTC';
EOF

sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='hrms_demo_db'" | grep -q 1 \
  || sudo -u postgres createdb -O hrms_demo_user -E UTF8 -T template0 hrms_demo_db
unset DBPASS

source ../venv/bin/activate
python manage.py shell -c "from django.db import connection; connection.ensure_connection(); print('Connected to', connection.vendor, connection.settings_dict['NAME'])"
```

**Success:** `Connected to postgresql hrms_demo_db`. A
`could not change directory to "/home/multihost/..."` warning from `psql` is
normal and harmless.

**If it says `hrms_prod_db`:** `.env` is wrong — go back to Step 5. Do not
continue; the next steps would run against the live database.

**If authentication fails:** the role's password and `.env` disagree.
Re-run this whole block, which resets the role's password from `.env`.

---

## Step 7 – Create the tables

```bash
cd /home/multihost/hrms_demo/hrms
source ../venv/bin/activate
python manage.py migrate
python manage.py showmigrations website | tail -5
```

**Success:** migrations apply without error and the last few show `[X]`,
including `0074_request_raising_window`.

**If `relation already exists`:** the database was reused from a failed
attempt with a different schema. `sudo -u postgres dropdb hrms_demo_db`,
re-run Step 6, then this step.

---

## Step 8 – Seed the demo data

This is the destructive command. It is running against `hrms_demo_db`, which
is empty, so right now it has nothing to destroy.

```bash
cd /home/multihost/hrms_demo/hrms
source ../venv/bin/activate
python manage.py seed_demo_data
```

**Success:** a table of row counts ending with something close to:

```
  employees......................... 120
  attendance rows................... 46838
  payroll records................... 480
  auto-provisioned logins removed... 113
Demo data rebuilt: 48590 rows across 25 kinds of record.
```

The totals shift a little day to day, because the dates are generated
relative to today and a different anchor date catches a different number of
working days. The per-kind counts above are stable.

It takes a couple of minutes, most of it the attendance rows.

**If it says "Refusing to run: this instance is not a demo":** `DEMO_MODE`
is not `true` in `/home/multihost/hrms_demo/hrms/.env`, or you are in the
wrong directory. Run `pwd` — it must be `/home/multihost/hrms_demo/hrms`.
**Do not** add `DEMO_MODE` to the live `.env` to make this go away.

**If it says "does not look like a demo database":** `DB_NAME` in `.env` is
not `hrms_demo_db`. Fix it, do not use `--i-know-what-i-am-doing`.

**Now prove the gate works.** Three checks. None of them goes anywhere near
the live database — an earlier draft of this runbook told you to run the
seeder from `/home/multihost/hrms_prod/hrms` and watch it refuse, which
would have been betting the live database on the gate being correct. These
checks prove the same thing without making that bet.

First, the flag check, with the flag forced off for one command. `.env` is
loaded without overriding the environment, so a variable set on the command
line wins:

```bash
cd /home/multihost/hrms_demo/hrms
DEMO_MODE=false python manage.py seed_demo_data
```

**Success here means an error:** `Refusing to run: this instance is not a
demo.` naming `hrms_demo_db` and the demo's `.env`. The demo data you just
seeded is untouched — there is nothing to re-run.

Second, the database-name check, with the flag on and a database name that
is not a demo's. That name does not exist, so even a broken gate could not
reach real data:

```bash
DEMO_MODE=true DB_NAME=no_such_database_here python manage.py seed_demo_data
```

**Success here means an error:** `Refusing to run: DEMO_MODE is set, but the
database does not look like a demo database.` naming `no_such_database_here`.
Both refusals happen before any database connection is opened, which is why a
name that does not exist gives you the refusal and not a connection error.

**Pick that name carefully.** The check is a substring test for `demo`, so a
plausible-looking probe name like `not_a_demo_db` *contains* `demo` and the
gate will pass it — correctly, by its own rule — and you will get a
PostgreSQL "database does not exist" traceback instead of a refusal, which
proves nothing. The name must have no `demo` in it anywhere.

Third, confirm the live and staging configs cannot satisfy the first check.
This reads two files and changes nothing:

```bash
grep -c DEMO_MODE /home/multihost/hrms_prod/hrms/.env
grep -c DEMO_MODE /home/multihost/hrms_staging/hrms/.env
```

**Success:** `0` from both. `0` means those instances' `settings.DEMO_MODE`
is `False`, so the seeder refuses there for exactly the reason it just
refused above, and no banner can appear on either site.

**If either prints anything other than 0,** stop. That instance has the demo
flag in its config: it will be showing a `DEMO SITE` banner, and the seeder
would run there. Remove the line from that `.env` — do not work around it.

---

## Step 9 – Static files, uploads and permissions

```bash
cd /home/multihost/hrms_demo/hrms
source ../venv/bin/activate
mkdir -p /home/multihost/hrms_demo/logs
mkdir -p /home/multihost/hrms_demo/hrms/media
python manage.py collectstatic --noinput

# nginx (www-data) must be able to read static files and the media folder.
# This touches nothing outside hrms_demo.
chmod o+x /home/multihost
chmod -R o+rX /home/multihost/hrms_demo/hrms/staticfiles
chmod -R o+rX /home/multihost/hrms_demo/hrms/media

sudo -u www-data test -r /home/multihost/hrms_demo/hrms/staticfiles/assets/css/demo.css \
  && echo "nginx can read static" || echo "PERMISSION PROBLEM"
```

**Success:** `nginx can read static`, and `collectstatic` reports a number
of files copied.

**If `PERMISSION PROBLEM`:** `chmod o+x /home/multihost` did not take, or
the file name differs. Check with
`ls -l /home/multihost/hrms_demo/hrms/staticfiles/assets/css/ | head`.

> `chmod o+x /home/multihost` is already in place for the live site and is
> not a change if it has been run before. It makes the home directory
> traversable, not readable — nginx still cannot list it.

---

## Step 10 – The app service

```bash
cd /home/multihost/hrms_demo
sudo cp deploy/demo/hrms-demo-gunicorn.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hrms-demo-gunicorn
sleep 4
systemctl is-active hrms-demo-gunicorn

# Talk to it directly, before nginx is involved at all.
curl -s -o /dev/null -w "Demo app answered with HTTP %{http_code}\n" \
  --unix-socket /run/hrms-demo/gunicorn.sock \
  -H "Host: demo.hrms.zacoinfotech.com" http://localhost/

# And confirm the live site is untouched.
systemctl is-active hrms-prod-gunicorn
```

**Success:** `active`, then `Demo app answered with HTTP 302` (the redirect
to the login page), then `active` again for the live site.

**If `systemctl is-active` says `failed`:**
`sudo journalctl -u hrms-demo-gunicorn -n 40 --no-pager` — a missing `.env`
value or a database it cannot reach are the usual causes, and both name
themselves in the output.

**If curl says `Couldn't connect to server`:** the socket is not there. Check
`ls -l /run/hrms-demo/` — if the directory is missing, `RuntimeDirectory`
did not apply, so `daemon-reload` was skipped.

---

## Step 11 – nginx and HTTPS

```bash
cd /home/multihost/hrms_demo
sudo cp deploy/demo/nginx-hrms_demo.conf /etc/nginx/sites-available/hrms_demo
sudo ln -sf /etc/nginx/sites-available/hrms_demo /etc/nginx/sites-enabled/hrms_demo
sudo nginx -t
```

**Success:** `syntax is ok` and `test is successful`.

**Only if that passed:**

```bash
sudo systemctl reload nginx
curl -s -o /dev/null -w "Demo over HTTP: %{http_code}\n" -H "Host: demo.hrms.zacoinfotech.com" http://127.0.0.1/
curl -s -o /dev/null -w "Live still OK: %{http_code}\n" https://hrms.zacoinfotech.com/
```

**Success:** `Demo over HTTP: 302` and `Live still OK: 302`.

**If `nginx -t` fails:** nothing has changed — the running config keeps
serving every site, including the live one. Fix the reported line and run
`nginx -t` again. **Do not reload until it passes.**

**If it warns `conflicting server name`:** another site already claims
`demo.hrms.zacoinfotech.com`. Find it with
`grep -rl "demo.hrms" /etc/nginx/sites-enabled/`.

Then the certificate:

```bash
sudo certbot --nginx -d demo.hrms.zacoinfotech.com --redirect
sudo nginx -t && sudo systemctl reload nginx
curl -s -o /dev/null -w "Demo over HTTPS: %{http_code}\n" https://demo.hrms.zacoinfotech.com/
```

**Success:** `Demo over HTTPS: 302`.

**If Certbot fails with "DNS problem":** Step 1 has not propagated. Wait and
re-run just the `certbot` line.

> Certbot only edits `/etc/nginx/sites-available/hrms_demo` — the site file
> named on the `-d` domain. The live site's file and certificate are not
> touched. Do not pass `-d hrms.zacoinfotech.com` here.

---

## Step 12 – Verify

```bash
cd /home/multihost/hrms_demo/hrms
source ../venv/bin/activate

# 1. The demo answers, and says it is a demo.
curl -s https://demo.hrms.zacoinfotech.com/login/ | grep -c "DEMO SITE"

# 2. The logins are listed on the sign-in page.
curl -s https://demo.hrms.zacoinfotech.com/login/ | grep -o "superadmin\|demo12345" | sort -u

# 3. The live site is NOT showing the banner. This is the canary.
curl -s https://hrms.zacoinfotech.com/login/ | grep -c "DEMO SITE"

# 4. The data is there.
python manage.py row_counts | grep -E "website.(employee|attendance|payrollrecord|fieldduty) "

# 5. Nothing of the live site changed.
systemctl is-active hrms-prod-gunicorn hrms-prod-celery hrms-prod-celerybeat
```

**Success:**

1. prints `1` or more
2. prints both `demo12345` and `superadmin`
3. prints **`0`** — if this prints anything else, the live `.env` has
   `DEMO_MODE` in it. Remove that line and `sudo systemctl restart
   hrms-prod-gunicorn` immediately.
4. prints roughly `website.employee 120`, `website.attendance 46838`,
   `website.payrollrecord 480`, `website.fieldduty 135`
5. prints `active` three times

Then open `https://demo.hrms.zacoinfotech.com/` in a browser, click a login
from the list, and check the orange bar is on every page you visit.

---

## Step 13 – The nightly rebuild *(optional, and off by default)*

Look at the demo first. Once you are happy with the dataset, turn on the
timer that rebuilds it every night at 03:30, so a visitor who deleted half
the employees does not greet tomorrow's visitor with the wreckage.

```bash
cd /home/multihost/hrms_demo
sudo cp deploy/demo/hrms-demo-seed.service /etc/systemd/system/
sudo cp deploy/demo/hrms-demo-seed.timer /etc/systemd/system/
sudo systemctl daemon-reload

# Run it once by hand first, so a failure happens while you are watching.
sudo systemctl start hrms-demo-seed
tail -20 /home/multihost/hrms_demo/logs/seed.log
```

**Success:** the log ends with `Demo data rebuilt: ... rows`.

**Only then enable the schedule:**

```bash
sudo systemctl enable --now hrms-demo-seed.timer
systemctl list-timers hrms-demo-seed.timer --no-pager
```

**Success:** the timer is listed with a `NEXT` of `22:00` UTC today, give or
take ten minutes of jitter. That is 03:30 tomorrow morning in Asia/Kolkata,
which is the timezone the application runs in and the one its visitors are
in. The server's clock is UTC, so a `NEXT` of `03:30 UTC` would be wrong —
it would wipe the demo at 09:00 IST, mid working day. If you see that, the
timer file on the server predates this fix; re-copy it and
`sudo systemctl daemon-reload`.

**To turn it off again:** `sudo systemctl disable --now hrms-demo-seed.timer`.

Optionally, keep the log files from growing forever:

```bash
sudo cp /home/multihost/hrms_demo/deploy/demo/logrotate-hrms_demo /etc/logrotate.d/hrms_demo
sudo logrotate -d /etc/logrotate.d/hrms_demo | tail -5
```

`-d` is a dry run and changes nothing. It should print the demo's three log
paths — `access.log`, `error.log`, `seed.log` — with no `error:` lines.

**If every file is skipped with "parent directory has insecure
permissions":** the config is missing its `su multihost multihost` line.
logrotate will not rotate inside a directory it does not own unless it is
told whose it is, and `/home/multihost/hrms_demo/logs` belongs to
`multihost`. Re-copy the file from `deploy/demo/` and run the dry run again.
The warning about debug mode doing nothing is normal and not an error.

---

## Updating the demo later

Same shape as the live site's routine update, with one extra step —
reseeding — and no Celery to restart.

```bash
cd /home/multihost/hrms_demo
git pull origin main
git log -1 --oneline

source venv/bin/activate
pip install -r hrms/requirements.txt      # no-op unless requirements.txt changed

cd hrms
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py seed_demo_data           # rebuild against the new schema
sudo systemctl restart hrms-demo-gunicorn
systemctl is-active hrms-demo-gunicorn
```

**Success:** `active`, and the site loads with the banner still on it.

**Reseed after every migration.** The demo's data was generated against the
old schema; a new column arrives empty, which on a demo looks like a bug in
the feature you just shipped.

**If `git pull` says "local changes would be overwritten":** something on
the server edited a tracked file. `git status` to see what, then
`git checkout -- <file>` for each, then pull again.

**If you only changed templates or Python**, `migrate` and `collectstatic`
are no-ops and the restart is all that is needed — but running them costs
seconds and removes the guesswork.

---

## Removing the demo entirely

Takes the demo down and leaves the live site untouched.

```bash
sudo systemctl disable --now hrms-demo-seed.timer 2>/dev/null
sudo systemctl disable --now hrms-demo-gunicorn
sudo rm -f /etc/systemd/system/hrms-demo-*.service /etc/systemd/system/hrms-demo-*.timer
sudo systemctl daemon-reload

sudo rm -f /etc/nginx/sites-enabled/hrms_demo /etc/nginx/sites-available/hrms_demo
sudo nginx -t && sudo systemctl reload nginx

sudo -u postgres dropdb hrms_demo_db
sudo -u postgres dropuser hrms_demo_user
rm -rf /home/multihost/hrms_demo
sudo rm -f /etc/logrotate.d/hrms_demo

# The certificate can stay; it expires on its own. To remove it now:
# sudo certbot delete --cert-name demo.hrms.zacoinfotech.com
```

**Success:** `nginx -t` passes, and `https://hrms.zacoinfotech.com/` still
answers.

---

## Logs and troubleshooting

The demo writes its own files; the live site uses journald. They never mix.

```bash
tail -50 /home/multihost/hrms_demo/logs/error.log      # tracebacks
tail -50 /home/multihost/hrms_demo/logs/access.log     # requests
tail -50 /home/multihost/hrms_demo/logs/seed.log       # nightly rebuild
sudo journalctl -u hrms-demo-gunicorn -n 50 --no-pager # start-up failures
```

**"DEMO SITE" appears on the live site.** The live `.env` has `DEMO_MODE` in
it. This is serious, not cosmetic: the same configuration lets
`seed_demo_data` delete real data. Remove the line, then
`sudo systemctl restart hrms-prod-gunicorn`, then confirm with
`grep -c DEMO_MODE /home/multihost/hrms_prod/hrms/.env` printing `0`.

**A demo login does not work.** The seeder may not have run, or ran against
a different database. `cd /home/multihost/hrms_demo/hrms && python
manage.py shell -c "from django.contrib.auth.models import User;
print(list(User.objects.values_list('username', flat=True)))"` — you should
see the seven usernames.

**The demo shows no data at all.** `seed_demo_data` has not been run against
this database. Re-run Step 8.

**502 Bad Gateway.** gunicorn is not running or the socket is not readable.
`systemctl is-active hrms-demo-gunicorn`, then `ls -l /run/hrms-demo/`. The
socket must be group `www-data`; if it is group `multihost`, the service
file's `Group=www-data` line was not picked up — `daemon-reload` and
restart.

**CSS and images missing.** `collectstatic` has not run, or permissions.
Re-run Step 9.

**Forgot Password appears to do nothing.** Correct. On the demo, mail goes
to the console backend and is never sent — the demo's logins are printed on
the sign-in page instead. See the `DEMO_MODE` section of `.env.example`.

**"Changing passwords is switched off on the demo".** Also correct, and
deliberate. The logins are shared, so one visitor's new password would lock
out the next.

---

## Rules this deployment follows

* The live site's files, services, database and configuration are never
  edited. nginx is only ever `nginx -t`-ed and *reloaded*, which does not
  drop live connections.
* The demo has its own secret key, generated on the server, so a session
  cookie from one instance is meaningless to the other.
* The demo never gets a copy of the live `.env`.
* No backups for the demo. Its data is generated, and `seed_demo_data`
  restores it.
