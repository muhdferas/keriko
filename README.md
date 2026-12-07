# KERIKO V1

Kerala-first passenger bus information pilot, transformed in place from BUSMAP. The existing Python/SQLite application and its database were retained; additive startup migrations preserve current records. There is no passenger registration, authentication, payment, or booking.

## Run locally

Python 3.11+ is required. The app has a standard-library fallback for password hashing; installing the listed dependency enables bcrypt for administrator passwords.

```sh
python3 -m pip install -r requirements.txt
python3 app.py
```

Open http://localhost:8000. Stop the server with Control+C.

## Create the first administrator

There are no default credentials and no public registration. Stop the server, then run:

```sh
python3 app.py --create-admin
```

Choose a unique username and a password between 14 and 72 bytes. Restart with `python3 app.py`, then open http://localhost:8000/admin. The password is stored as bcrypt (when installed) or scrypt; the app does not print or seed an admin password.

Login is rate-limited per source address. Sessions are opaque, random, server-side, expire after 8 hours, use HttpOnly and SameSite=Strict cookies, and require a CSRF token for writes. Secure cookies are enabled when the trusted HTTPS proxy sets `X-Forwarded-Proto: https`. Keep the app behind a proxy that overwrites forwarded headers.

## Data and trust

The current Kasaragod corridor records are retained and marked synthetic. They are fictional examples, not verified live services. They remain visibly labeled in the public site. Synthetic sample fares are not presented as verified fares. The public API excludes inactive and unverified non-sample services. Admin forms support sources, verification, last-verified dates, and schedule/fare validity dates.

Add places and operators before creating routes, buses, and schedules. Use **Route stops** to set ordered intermediate stop IDs. The administration activity log records create, update, delete, stop reorder, login, and logout actions.

## Test

```sh
python3 -m unittest discover -s tests
python3 -m py_compile app.py tests/test_app.py
node --check app.js
python3 -m json.tool manifest.webmanifest
```

Tests cover synthetic-data trust labels, English and Malayalam search, directional route order, fare visibility, additive migration, relational constraints, password hashing, and idempotent seeding.

## Backup and restore

Stop the app before copying its SQLite database, or use SQLite's online backup API. A simple cold backup is:

```sh
cp busmap.sqlite3 busmap-backup-$(date +%F).sqlite3
```

Restore by stopping the app, saving a copy of the current database, copying the selected backup to `busmap.sqlite3`, and starting the app. Keep backups outside the web root with restricted file permissions and test restoration periodically.

## Public hosting on Render

The included `render.yaml` prepares this app as a Render Blueprint. It binds to Render's assigned port, serves on `0.0.0.0`, and stores SQLite at `/var/data/keriko.sqlite3` on a persistent 1 GB disk. Render supplies HTTPS and an `onrender.com` address. The service name `keriko` is a requested name; Render may require a different name if it is already taken.

To publish it, put this project in a **private GitHub repository**, sign in to Render, choose **New → Blueprint**, and connect that repository. Review the plan and storage charges in Render before creating the service. The current configuration uses Render's 0.5 CPU / 512 MB paid web plan plus a 1 GB persistent disk; Render currently lists these at about US$7/month for compute and US$0.25/month for disk. Prices can change. A free web service is not suitable for the current SQLite setup because its filesystem is temporary and it has no persistent disk.

After the first deployment is live, open the service's Shell in Render and run `python app.py --create-admin`. Choose a unique administrator name and a strong password when prompted. Then open `/admin` at the service's HTTPS address. Do not place an admin password in source code or environment files.

Before sharing the site publicly, configure database backups and confirm recovery, use only verified operator data, and review the pilot limitations below. Keep SQLite on the mounted disk. Render disks attach to one service instance and redeploys can briefly interrupt the site.

The included `ThreadingHTTPServer` is a small pilot server, not a hardened high-scale production server; load and security review are still required before a public launch.

The PWA caches static pages and successful public GET responses for basic offline reuse; administrative endpoints and sessions are never cached. No GPS tracking, ETA prediction, booking, verified transit feed, map, or actual operator timetable is included. The current sample schedule is only a UI/database demonstration.
