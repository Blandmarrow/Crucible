# Server

This page covers starting the Crucible server, changing its ports, restarting or shutting down from the app, and automatic startup database backups. For job progress in the top bar, the **Logs** page, and the rest of the workspace shell, see [Workspace](workspace.md).

Available from: `manage start` in a terminal, double-clicking `Crucible.bat` on Windows (which opens the Crucible Launcher window), and the restart/shutdown buttons at the right of the top bar.

## Starting up

Running `manage start` (`.\manage.ps1 start`, `./manage.sh start`, or clicking **Start Crucible** in the `Crucible.bat` Windows launcher) opens `http://localhost:8000` immediately while the server starts. Until the server responds, the tab displays an animated Crucible mark over "Starting Crucible…" and loads the app automatically as soon as it is ready. A first launch — or the first launch after an update — also builds the frontend (on Git installs) and loads PyTorch, so taking a couple of minutes is normal; after one minute the page explains this and offers a manual **Reload now** button.

Only `start` opens the browser; `dev` leaves your browser untouched. Key startup options and behaviors:

- **Headless / no browser** — set `CRUCIBLE_NO_BROWSER=1` (`CRUCIBLE_NO_BROWSER=1 ./manage.sh start`, or `$env:CRUCIBLE_NO_BROWSER=1` before `.\manage.ps1 start` on Windows) to skip opening a browser tab and placeholder page.
- **Port already in use** — if another process (often an earlier Crucible instance) already holds port `8000`, the placeholder steps aside and no browser opens, so you see the server's own "address already in use" error.
- **Use `localhost:8000`, not `0.0.0.0:8000`** — when LAN access is enabled, uvicorn prints `http://0.0.0.0:8000` in the terminal. Because `0.0.0.0` is a bind address and browsers treat it as a non-secure origin, Crucible automatically redirects `0.0.0.0` visits to `localhost` with the same port, path, and query.
- **LAN access is off by default** — Crucible binds to localhost until you opt in with `start --lan` (`.\manage.ps1 start -Lan` or the **Allow LAN access** checkbox in `Crucible.bat` on Windows) or `CRUCIBLE_HOST=0.0.0.0` in `.env`. The launcher prints the LAN URL and reminds you that Crucible has no login. See [Access from other devices](../README.md#access-from-other-devices-lan) for hostnames and security trade-offs.
- **Browsing over a LAN IP** — a LAN address (for example, `http://192.168.1.5:8000`) is also a non-secure origin and is not redirected. Crucible works normally there, using an automatic fallback for clipboard copy buttons.

## Changing the ports

Crucible serves on port **8000**, and `dev` also runs the Vite frontend dev server on port **5173**. Override either in `.env` in the repo root or as an environment variable (environment variables take precedence over `.env`):

```
CRUCIBLE_PORT=8100
CRUCIBLE_VITE_PORT=5200
```

Both must be integers from `1` to `65535` (blank means default). Invalid values stop the launcher with an error instead of falling back silently. On Windows, the `Crucible.bat` launcher's **Port** box passes `CRUCIBLE_PORT` in the child environment, so any port you type there overrides `.env` for that run. Both `start` and `dev` apply the custom ports everywhere — backend, browser tab, startup placeholder, printed LAN addresses, and Vite's `/api` proxy. In `dev`, Vite refuses to start if its port is already in use rather than picking another port.

**Running two installs on one machine:** give each copy its own folder, `.env`, and port pair (for example, defaults for production and `CRUCIBLE_PORT=8100` / `CRUCIBLE_VITE_PORT=5200` for dev, opened at `http://localhost:5200`). Browser-stored settings are scoped per address and port, so the two installs stay isolated.

## Restarting & shutting down

Two buttons at the right of the top bar ask for confirmation before acting, and each is disabled while the other is running:

- **Restart** (circular arrow) — restarts the server in place without terminal access, interrupting running jobs. An overlay covers the app and reloads automatically once the server responds. After about 25 seconds, the overlay adds a manual **Reload now** button and keeps waiting rather than timing out, since cold PyTorch loads can take a while.
- **Shut down** (power icon) — stops the server process. On Windows, the terminal window closes automatically after a clean shutdown.

Restart and shutdown behavior depends on how you launched Crucible:

- **`manage start` (`manage.ps1 start`, `./manage.sh start`, `Crucible.bat`)** — runs the server inside a relaunch loop, so **Restart** brings the server back automatically and **Shut down** exits cleanly. The Windows launcher window also provides **Restart server** and **Stop server** buttons (which call `/api/v1/restart` and `/api/v1/shutdown`), and closing the window while running asks before stopping the server cleanly.
- **`manage dev`** — **Restart** reloads the backend via the dev reloader, and **Shut down** stops the backend only (the Vite dev server stays open until you press `Ctrl+C`). On Windows, `manage.ps1 dev` runs the backend in a minimized window titled **Crucible backend :8000** (or your custom port); pressing `Ctrl+C` in the main window closes both.
- **Manual `uvicorn`** — if you started `uvicorn` manually, **Restart** stops the server and you must launch it again yourself.

When you restart or shut down with active jobs, running jobs get about **10 seconds** to stop cleanly — or up to **2 minutes** for snapshot, restore, and branch-checkout jobs so datasets are not left half-changed. Queued jobs are not started.

Interrupted jobs do not auto-resume; they are marked failed with `"Interrupted by server shutdown or restart"` in [Logs](workspace.md#logs). Work completed before the stop is kept, and a stopped scoring job can be resumed with its **Retry** button in Logs. If the browser loses connection while a job finishes, the top bar and current page resync automatically when the server returns.

## Database backups

All Crucible metadata — captions, scores, detections, version history, and saved prompts — lives in one SQLite file (`dataset_manager.db`, beside `manage.ps1`/`manage.sh`). Shortly after startup, the server runs an integrity check in the background and, if healthy, saves a timestamped copy into `backups/`, keeping the **five most recent** backups.

- **15-minute cooldown** — starting within 15 minutes of the newest backup skips the check and copy so rapid restarts do not push out your older backups. For on-demand restore points, use [Dataset Versioning](versioning.md).
- **Pre-migration and relocation backups** — whenever an update adds new database migrations, Crucible takes an automatic integrity-checked copy at `backups/dataset_manager.pre-migration.db` before running them. Moving the installation folder to a new path similarly saves `backups/dataset_manager.pre-relocate.db` before rebasing dataset paths. These named backups stay outside the 5-slot rotation.
- **Corrupted databases are skipped** — if the integrity check fails, Crucible logs the failure to the console and does not copy the damaged file into `backups/`.
- **Same-disk copies only** — backups protect against bad edits or database corruption, not drive failure. Copy important backups to another drive.

To restore a backup, stop the server, replace `dataset_manager.db` with the backup file, and start Crucible again. Image files are not included in database backups; use [Dataset Versioning](versioning.md) for image history.

## Moving the install folder & update recovery

- **Moving the Crucible folder** — stop the server, move the folder anywhere on the same machine, and launch Crucible again. The launcher repairs `venv` in place (keeping PyTorch and installed packages rather than re-downloading them), and the server backs up the database and updates stored dataset paths automatically when every dataset folder and sample media file matches on disk.
- **Interrupted updates** — if power fails or an update is cancelled mid-way, launching `Crucible.bat` or running `manage start` restores any interrupted Windows portable file swap automatically. If an update stopped during Python or frontend package installation, the launcher shows an amber banner with a **Resume Update** button (and `manage start` prints a warning) until a clean update completes.
