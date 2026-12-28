# PodBridge

Syncs Patreon and YouTube playback progress into Pocket Casts. Flask + SQLite, server-rendered Jinja, vanilla JS. Read README.md and docs/spec.md before changing behaviour.

Built to `docs/design/APP-STANDARD.md` and styled to `docs/design/DESIGN-SPEC.md` (from `C:/ClaudeCowork/Design Uniformity`). Follow both; no one-off styles or layouts. PodBridge is Media category (the default violet). Its own styles are in `podbridge/static/style.css`; `podbridge/static/design/`, `podbridge/templates/macros/`, `podbridge/templates/partials/`, `podbridge/du_flask.py`, `podbridge/du_auth.py`, `podbridge/du_web.py` and `docs/design/` are copied in by the design updater, so never edit them here.

- Runs on LXC 456 as the `podbridge` systemd service (gunicorn, one worker: the scheduler runs in-process). Data in `/var/lib/podbridge`, secrets in `/etc/podbridge.env`. Deploy with `sudo scripts/update.sh --pull`; `/healthz` needs no login.
- The web password is a hash and a generation in the database's `auth` table (APP-STANDARD 4, `podbridge/auth.py`): `APP_PASSWORD` only seeds it on the first start; it's changed in Settings or with `python -m podbridge set-password`, and a change signs every other session out. A backup restore keeps the live `auth` row.
- PodBridge has optional sign-in with Pocket ID (`du_auth.py`, APP-STANDARD 14), configured by `PODBRIDGE_OIDC_*` in `/etc/podbridge.env`. It's a single-password app: linked Pocket ID accounts are the `sso_subs` list in the `auth` row, each signs in as PodBridge's one owner, and the password always stays.
- Every POST needs the CSRF token, as the `csrf_token` form field or the `X-CSRF-Token` header.
- The CSP is `script-src 'self'`: no inline `<script>` or `on…=`. Page script goes in `podbridge/static/podbridge.js`; `static/theme-head.js` and `templates/shell/` are CSP-safe twins of DU's own partials.
- The Undo on a message is a signed token (`podbridge/undo.py`, ten minutes), not a table. It refuses if the episode has been played since.
- Tests: `.venv/bin/python -m pytest`. No test touches the network.
- Home screen icons follow `docs/design/PWA-ICONS.md`: edit `podbridge/static/img/icon.svg` and `static/brand/logo.svg` together, then `python tools/make_icons.py podbridge/static` and commit the PNGs. The old `/static/icons/…`, `/static/manifest.webmanifest` and `/favicon.ico` URLs redirect (public) for phones that installed it earlier.
