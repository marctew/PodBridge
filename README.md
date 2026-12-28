# PodBridge

PodBridge syncs your viewing progress from **Patreon** and **YouTube** into **Pocket Casts**. If you watch 20 minutes of a show's video, its podcast episode in Pocket Casts picks up at 20:00. Finish it, and Pocket Casts marks it played.

It also goes the other way: **Continue** links open Patreon or YouTube at the further of your two positions.

It's self-hosted, for one user, and has a Plex-style web interface.

- [What it does](#what-it-does)
- [Deploy](#deploy)
- [First-time setup](#first-time-setup)
- [Getting your logins](#getting-your-logins)
- [Day to day](#day-to-day)
- [Updating](#updating)
- [Backups](#backups)
- [Troubleshooting](#troubleshooting)
- [How syncing decides](#how-syncing-decides)
- [Development](#development)

---

## What it does

- **Sources:**
  - Patreon campaigns, whole or one collection.
  - YouTube channels, or a single playlist (for a podcast that lives on someone else's channel).

  Each is linked to one or more Pocket Casts podcasts. One YouTube channel can feed two shows (for example The News Agents and The News Agents USA): videos are routed by the "| Show name" at the end of their titles.
- **Matching:** pairs each source episode with its Pocket Casts episode.
  - Patreon: by exact title, or date plus length.
  - YouTube: by title, date and similarity.

  Anything unclear is left for you to match by hand on the **Matching** page. It never guesses.
- **Syncing:** runs every 15 minutes (adjustable), and **Sync now** runs one immediately and restarts the countdown.
  - It never rewinds Pocket Casts.
  - It never overrides "played" in Pocket Casts.
  - It marks played only when you're within the last minute.
- **Library, Home and History:**
  - **Library:** show grid with series art, and search.
  - **Home:** one **Next** list (what's part-played, then My List, then the next episode of each show you follow), and **How long have you got?** to see only what you could finish in 15 minutes, 30 minutes or an hour.
  - **History:** what you watched or listened to, by day.
- **On your phone:**
  - **Bottom tab bar:** it's laid out for phones.
  - **Open with:** tapping a thumbnail asks whether to watch the video or listen in Pocket Casts. On iPhone both open the apps directly.
  - **Home Screen:** add it to your Home Screen for a full-screen app with its own icon.
- **Housekeeping:**
  - **Mark played/unplayed:** per episode, with **Undo**.
  - **Catch-up:** marks an episode and everything older played, with undo.
  - **Hide:** hides episodes you don't care about, with **Undo**.
  - **Problem banner:** appears when a login expires.
  - **Backup and restore:** of the whole database.

## Deploy

PodBridge runs as a systemd service on a Linux host (for example an Ubuntu LXC on Proxmox), built to
the homelab app standard (`docs/design/APP-STANDARD.md`).

```bash
git clone https://github.com/marctew/PodBridge.git /opt/podbridge
cd /opt/podbridge
sudo bash deploy/install.sh        # first run writes /etc/podbridge.env from the example
sudo nano /etc/podbridge.env
sudo bash deploy/install.sh        # second run starts it
```

In `/etc/podbridge.env`, set:

| Setting | What it is |
|---|---|
| `APP_PASSWORD` | The web interface's first password, used once: the first start stores a hash of it in the database, and after that this line is ignored (change the password in Settings) and can be deleted. Or leave it out and run `sudo -u podbridge /opt/podbridge/.venv/bin/python -m podbridge set-password`. |
| `SECRET_KEY` | Random, 32+ characters. Generate with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `ENCRYPTION_KEY` | Encrypts your stored logins. Generate with `python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`. **Keep a copy somewhere safe**; see [Backups](#backups). |
| `TZ` | Your time zone, for example `Europe/London`. |
| `SESSION_COOKIE_SECURE` | `true` if you only reach PodBridge over HTTPS. |
| `PODBRIDGE_TUNNEL_PEER` | Optional. The address cloudflared connects from (default `192.168.4.122`): only its `CF-Connecting-IP` is believed for the login lockout. |

PodBridge listens on port **7330**. Put it behind your reverse proxy, or open `http://<host>:7330`.

The service runs as the `podbridge` user, with its data in `/var/lib/podbridge`. The LXC has had intermittent DNS failures, so every request retries on network errors.

## First-time setup

1. **Log in** with `APP_PASSWORD`, then change it under **Settings → Password** and delete the `APP_PASSWORD=` line.
2. **Settings:** enter your Patreon cookie and Pocket Casts login, then press **Save & test** for each. The YouTube cookies are only needed for YouTube sources. See [Getting your logins](#getting-your-logins).
3. **Sources:**
   - The Button Boys Patreon is set up as an example. Use **Widen to all posts** to cover the whole campaign, or add your own source.
   - For YouTube, use **Add a YouTube channel or playlist**: a handle (for example `@TheNewsAgents`), a channel URL, or a playlist URL (`…/playlist?list=PL…`) when the show is one playlist on a bigger channel.
   - For each source, **Link podcast** and tick the Pocket Casts podcasts it feeds.
4. **Matching:** press **Refresh**, then check the **Unmatched** filter. Fix anything with the Match link: there's a filter box, and **Move here** steals a wrong match.
5. **Dry run** is on to start with. Press **Sync now** and read **Activity**: it lists what each sync *would* do. When that looks right, untick **Dry run** in Settings.
6. **Optional:** on your iPhone, open PodBridge in Safari, then Share → **Add to Home Screen**.

## Getting your logins

### Patreon cookie

1. On a computer, log in at patreon.com.
2. Open the developer tools (F12), go to **Application** (Chrome or Edge) or **Storage** (Firefox), then **Cookies** → `https://www.patreon.com`.
3. Copy the value of `session_id` into Settings → Patreon. Pasting `session_id=…` also works.

The cookie lasts about a year, but logging out of Patreon or changing your password kills it. PodBridge shows a red banner when that happens.

### YouTube cookies

YouTube's API can't read watch progress, so PodBridge reads your watch history using your login cookies.

1. **Use Firefox.** Chrome on Windows ties Google logins to the PC, so cookies exported from it stop working elsewhere within hours.
2. Open a **private window** (Ctrl+Shift+P), sign in to YouTube and play a few seconds of any video.
3. Export youtube.com's cookies in `cookies.txt` format with a cookies.txt extension. Allow it to run in private windows.
4. **Close the private window without signing out.**
5. Paste the file's contents into Settings → YouTube, then **Save & test**.

Don't use that login anywhere else (another tool, a script, a cron job). Google rotates the cookies, and two copies knock each other out. PodBridge saves each rotation, and Settings shows how long the current login has lasted.

Publish dates are read from public watch pages, without your login.

### Pocket Casts

Your normal email and password. PodBridge keeps a refresh token, so it doesn't log in every time.

## Day to day

- **Home:**
  - **Next:** what you started in the last month (latest first), then My List in your order, then the next episode of each show you follow. Anything part-played but untouched for a month comes last.
  - **How long have you got?** 15 min, 30 min or 1 hour shows only what you could finish in that time, going by what's left.
  - **✓** marks an episode played. **Undo** is on the message for a few moments, and puts back the exact place you were at.
  - **New this week** and **Recently watched** are below, and the last line says when it last synced and whether a login needs you.
- **Library:** shows and search. On a show page:
  - **Filters:** All, In progress, Unwatched, Played and Hidden.
  - **Per episode:**
    - **My List:** save it for later (and star it in Pocket Casts).
    - **Mark played** or **Mark unplayed:** writes to Pocket Casts immediately, with **Undo**. An episode with no Pocket Casts match is marked in PodBridge only.
    - **⋯** has the rest: open it, change its match, **Sync now** (fresh progress from both sides, then the normal rules), **Played up to here** (catch-up for backlogs, with **Undo**) and **Hide**.
  - **Hide N unmatched:** clears out posts that will never be in the podcast.
- **Episode pages:** tap an episode's title. Shows the Patreon post text or YouTube description, plus Pocket Casts show notes when they differ, fetched on first view and cached (**Refresh notes** fetches them again). Timestamps like 12:30 open the episode at that point, with the usual "Open with…" choice.
- **My List** (from Home or Library): episodes saved for later. Drag to reorder, or use the arrows. Stars sync both ways with Pocket Casts: starring there adds an episode here, unstarring removes it. The star write uses an unofficial API field, so if it fails PodBridge keeps the episode in My List and says so.
- **Matching:** every episode with its match. Click the Match column to change one.
- **Activity:** every sync run, and what it did to each episode.
- **History:** day by day, what you watched or listened to, and how far.
- **`/go/latest`:** bookmark it, or use it from an iOS Shortcut. It opens the most recently touched in-progress episode at the right point.
- **API** (for Home Assistant, Docket, Vital Signs and displays): make a token in **Settings → API tokens**. Status, feeds (Next, Continue watching, new episodes, Up next, My List, history, syncs), actions (sync now, mark played or unplayed, My List), live events, webhooks and a Continue watching display page. See [docs/API.md](docs/API.md).

## Updating

```bash
sudo /opt/podbridge/scripts/update.sh --pull
```

It installs any new dependencies, checks the code compiles, restarts and waits for `/healthz`. It won't restart in the middle of a sync unless you add `--force`. Database changes are applied automatically on start.

## Backups

- **Database:** Settings → **Download backup** saves your sources, matches, progress, history and settings as one `.db` file. **Restore** in the same place swaps one back in.
- **`ENCRYPTION_KEY`:** your logins inside the backup are encrypted with it, so keep a copy of `/etc/podbridge.env` (or just that line) somewhere safe.
  - **Key lost:** a restore can still bring everything back **without credentials**, and you re-enter them.
- **Artwork:** not backed up. It's downloaded again as needed.

The live database is `/var/lib/podbridge/podbridge.db`. To copy it safely while the app runs:

```bash
sudo python3 -c "import sqlite3; sqlite3.connect('/var/lib/podbridge/podbridge.db').backup(sqlite3.connect('/root/podbridge-copy.db'))"
```

## Troubleshooting

| Symptom | What to do |
|---|---|
| Red banner: "Patreon session has expired" | Paste a fresh `session_id` cookie. |
| Red banner: "YouTube login has expired" | Export fresh cookies from a Firefox private window. If it keeps happening after a few hours, check nothing else uses that login. |
| Red banner: "The last 3 syncs failed" | Open **Activity** for the error. Usually a temporary block (HTTP 429), which clears up on its own. |
| Episodes unmatched | **Matching → Unmatched**, then click **Unmatched** to match by hand. Hide ones that aren't in the podcast. |
| YouTube shows "publish date not fetched yet" | Dates fill in on scheduled syncs, or press **Fetch missing dates now** on the Sources page. |
| Positions in Pocket Casts don't line up with the video | Podcasts with inserted ads are longer than the video, so positions drift by the ad length. |
| iPhone shows old styling after an update | Pull down to reload once. |
| "A sync is already running" | Wait a minute. Only one sync runs at a time. |

`/healthz` needs no login and reports whether the app is up, whether a sync is running (`busy`), and whether each login was valid at the last check. You can point an uptime monitor at it.

## How syncing decides

For each matched episode whose source progress changed since the last run:

1. **Played in Pocket Casts already:** left alone.
2. **Within the last minute on the source:** marked played. Patreon's own "watched" flag fires early (around 85%), so it isn't trusted alone.
3. **Source ahead of Pocket Casts by more than 15 seconds:** Pocket Casts is set to that position.
4. **Otherwise:** skipped, because PodBridge never rewinds.

The full design is in [docs/spec.md](docs/spec.md), and what was learned about the APIs is in [docs/phase0-findings.md](docs/phase0-findings.md) and [docs/pocketcasts-api.md](docs/pocketcasts-api.md).

## Development

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest                      # no test touches the network
.venv/bin/python scripts/dev_server.py          # http://127.0.0.1:7330
```

**The dev server:**
- **Data:** uses `./data/` with throwaway keys.
- **Password:** `PODBRIDGE_DEV_PASSWORD`, which defaults to `dev-password`.
- **Scheduler:** it doesn't run one.

**Scripts:**

| Script | Purpose |
|---|---|
| `scripts/probe_*.py` | Read-only checks against the real services (see `docs/phase0-findings.md`). |
| `scripts/probe_youtube.py` | Tests YouTube parsing with PodBridge's stored login. Run it on the server as the service's user; the command is in the script. |
| `tools/make_icons.py` | Regenerates the home screen icons and `favicon.ico` from `podbridge/static/brand/logo.svg`: `python tools/make_icons.py podbridge/static` (needs cairosvg and Pillow; Design Uniformity PWA-ICONS.md). |
