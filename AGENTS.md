# AGENTS.md

Guidance for AI coding agents working in this repo. `CLAUDE.md` is a symlink to this file. Edit `AGENTS.md`, not the link.

## What this is

**p2poolv2ctl** is a KDE Plasma tray app plus a CLI. It runs, configures and updates two things on one desktop:

- a **testnet5 Bitcoin Core** node, built from source (Bitcoin Core PR #35861, branch `fjahr/bitcoin:2026-07-t5-draft`; no release supports testnet5 yet)
- a **P2Poolv2** node (release binaries from `github.com/p2poolv2/p2poolv2`)

Expected load: **one person on one machine**. Don't add multi-user, server or scale machinery.

## Files

```
p2poolv2ctl.py   core + CLI, no Qt: paths, systemctl, status, setup, updates, config saving, self-test
ui.py            Qt (PySide6): layer-shell popup, tray icon, animations, styling
assets/          bundled fonts (Inter, JetBrains Mono, OFL licences), logo mark.svg (also the app icon), switch and chevron SVGs
data/            .desktop file and AppStream metainfo (app id io.github.numycode.p2poolv2ctl)
Makefile         install/uninstall with PREFIX and DESTDIR (used by the RPM and for hand installs)
p2poolv2ctl.spec RPM spec (noarch); .copr/Makefile builds the SRPM for COPR
README.md        user-facing summary (notes the project is 100% AI-written)
LICENSE          MIT (code only; fonts are OFL, logo is p2poolv2.org's)
```

`ui.py` imports `p2poolv2ctl as core`. `p2poolv2ctl.py` imports `ui` only when run with no arguments or `--hidden`.

## Run and test

```sh
python3 p2poolv2ctl.py --selftest            # must pass before every commit
python3 p2poolv2ctl.py                       # tray + popup open
python3 p2poolv2ctl.py --hidden              # tray only (what autostart runs)
python3 p2poolv2ctl.py update p2pool [--yes] # CLI update; prints release notes and asks first
python3 p2poolv2ctl.py update bitcoind       # fetch, rebuild, install, restart (10-20 min)
python3 p2poolv2ctl.py setup <address>       # first run, what the Set up panel runs
```

- The self-test (`selftest()`, `_test_p2pool_rollback()`, `_test_setup_pieces()`) covers version compare, sha256, TOML/API-URL parsing, safe config save, both P2Poolv2 rollback paths (failed health check, failed file swap), the Tools form, `paths.toml`, the setup config templates, unit texts and `setup_needed()`. The RPM's `%check` runs it too. It runs on fake files in a temp dir and never touches the real node. Add a case there when you change risky logic. There is no pytest; keep it stdlib-only.
- **UI check without the desktop:** render offscreen and look at the PNG.
  `QT_QPA_PLATFORM=offscreen` + `App(qapp, hidden=False)` + `app.win.grab().save(...)`. Offscreen has no blur, no layer-shell and no icon theme, so `make_popup` and `enable_blur` return False there. That's expected.
- **The user's tray app is the installed COPR package** (`/usr/bin/p2poolv2ctl` → `/usr/bin/python3 /usr/share/p2poolv2ctl/p2poolv2ctl.py --hidden`), not this checkout. Only one copy runs per user (see *Single instance*), so a checkout launched while it runs just opens the installed one. To try checkout changes: `pkill -f "^/usr/bin/python3 /usr/share/p2poolv2ctl/"`, run `setsid -f python3 p2poolv2ctl.py --hidden`, and when done kill it the same way and start `setsid -f /usr/bin/p2poolv2ctl --hidden` again. Anchor `pkill -f` patterns with `^`. An unanchored one also matches the shell running it.
- **Don't toggle *Show in the tray at login* from a checkout** on the user's machine: `set_autostart` writes the `Exec` of whichever copy runs it, so autostart would point at the checkout.
- **Test scripts that build `App()` are live apps.** Each one adds a real tray icon and acts on the real systemd units, so the user's clicks can land in your copy instead of the real app. Patch the `core` functions they call, keep them short-lived, and kill them when you're done.

## Paths, setup and services

Paths come from `~/.config/p2poolv2ctl/paths.toml` (`load_paths()`), so the code doesn't care where it's installed. Keys, with the defaults used when unset:

```
node_dir     ~/.local/share/p2poolv2ctl/p2poolv2      NODE_DIR: p2poolv2, p2poolv2_cli, p2poolv2.toml, store.db, logs/, static/
btc_src      ~/.local/share/p2poolv2ctl/bitcoin-src   BTC_SRC: shallow git clone of the testnet5 branch
btc_bin      ~/.local/share/p2poolv2ctl/bitcoin/bin   BTC_BIN: bitcoind, bitcoin-cli, REV (installed commit)
btc_conf     ~/.bitcoin/bitcoin.conf                  BTC_CONF (testnet5 section; RPC 127.0.0.1:38333, ZMQ hashblock 28332)
peer_script  (unset)                                  opt-in peer data script; its Settings row only shows when set
```

The original machine (set up by hand before packaging, now running the COPR package) points every key at its old folders under `~/Downloads/p2poolv2ctl` and `~/.local/opt/bitcoin-t5/bin`. Don't move them.

**First-run setup** (`setup()`, the Overview *Set up* panel while `setup_needed()`): config templates (`bitcoin_conf_text`, `p2pool_toml_text`, fresh RPC password, mode 0600, written only if absent) → P2Poolv2 release via `fetch_release()` (shared with `update_p2pool`) → `build_bitcoind()` + `install_bitcoin_bins()` (shared with `update_bitcoind`) → unit files → `set_boot(True)` → start, wait for `/health`. Every step skips what's already there, so a failed setup is fixed by running it again. It never edits an existing config or unit.

**Units** (`~/.config/systemd/user/`), texts in `bitcoind_unit_text()` / `p2poolv2_unit_text()`:
- `bitcoind.service`: `TimeoutStopSec=600` (a clean shutdown flushes the chainstate), `Restart=on-failure`, `WantedBy=default.target`.
- `p2poolv2.service`: `Requires=`/`After=bitcoind.service`, `WorkingDirectory=<NODE_DIR>`, `Environment="P2POOL_STATIC_DIR=<NODE_DIR>/static"` and `ExecStart` quoted, because paths may contain spaces.
- `peer-data.service` (`peer_unit_text()`), written when the user turns on *Peer data collection*. It runs the script with `python3 -u` (unbuffered, so output reaches journald live), `WorkingDirectory` = the script's folder (its `peer_logs.db` lands there), `PartOf=` + `WantedBy=p2poolv2.service`, so once enabled it starts, stops and restarts with P2Poolv2.
- *Start at boot* (`set_boot`) enables both units and turns on lingering (`loginctl enable-linger`), so they start before login.
- *Show in the tray at login* (`set_autostart`) writes `~/.config/autostart/<app id>.desktop`, whose `Exec` points at the running install. It also removes the old hand-made `p2poolv2ctl.desktop`.

**Peer data collection is opt-in.** `peer_data.py` was written by someone else, lives outside the repo (named by `peer_script`), is never packaged, and must not be committed, edited or enabled without the user asking. It only queries the local node and writes a local SQLite file. It queries the API at `127.0.0.1:46885` (`api_nodes`). Until 2026-12-06 it had no port and saved the placeholder `0x61000073`, so rows from before then hold no data.

`Requires=` matters: starting `p2poolv2` also starts `bitcoind`, and stopping or restarting `bitcoind` also stops or restarts `p2poolv2`. Code relies on this. For example, "Restart Bitcoin Core" only restarts `bitcoind`.

## Safety rules (don't weaken these)

These protect a running mining node. Keep each of them when you refactor:

- **Updates verify before they touch anything.** P2Poolv2 assets are checked against the GitHub API `digest` (`sha256:...`). A missing digest is an error, not a skip. Tarballs are extracted with `filter="data"`.
- **Bitcoin Core builds before it stops anything.** A failed build costs no downtime.
- **Genesis guard:** `update_bitcoind` refuses to install if `GENESIS` is no longer in `src/kernel/chainparams.cpp`. An upstream chain swap must never deploy silently.
- **Rollback** (both updaters): if the file swap throws, or the new version doesn't come up (P2Poolv2 `/health` within 60 s; bitcoind RPC within 180 s), restore and restart. `restore()` only puts back what *this run* saved (the `saved` list or the `moved` flag), never a stale `.prev`.
- **Config saves** (`save_config`): validate TOML before writing, keep `<file>.bak`, write via temp file + `os.replace`. The temp file gets the original's mode (new files 0600), so a save never makes the RPC password world-readable. `bitcoin.conf` is not validated.
- The Bitcoin branch is **force-pushed** on rebases. Use `git fetch --depth 1 origin <branch>` + `reset --hard FETCH_HEAD`, never `git pull`. Compare the remote head against `BTC_BIN/REV` (the installed commit), not against the source checkout.
- Never print or commit `p2poolv2.toml` / `bitcoin.conf` contents. They hold the RPC password.

## UI architecture (`ui.py`)

- **Threads:** blocking work (systemctl, bitcoin-cli, HTTP, git, builds, `journalctl -f`) runs in `threading.Thread`. Results come back to the UI thread **only** through `Bus` signals (`status`, `versions`, `job_log`, `job_done`, `follow_line`, `boot_done`, `tool_done`). Never touch widgets from a worker thread.
- **Polling:** `status()` every 5 s, guarded by `poll_lock` so polls never overlap. Version check every 30 min (GitHub allows 60 unauthenticated calls an hour).
- **Jobs:** `App.run_job(title, fn)` runs one action at a time. `fn(log)` receives a line logger, and `self.busy` disables action buttons. A job title starting with `"Installing <Name>"` drives the banner progress state, so keep that prefix.
- **Popup, not window:** `make_popup()` turns the window into a **layer-shell** surface (LayerShellQt via `ctypes`, anchored bottom-right, exclusive zone 0 so it sits above the panel, keyboard OnDemand). It must run after `winId()` and **before the first show**. It closes on Escape, on a tray click, or when activation moves to another app (`_dismiss_if_elsewhere`). It stays open while one of our own modal dialogs is active. `dismissed_at` stops the tray click that dismissed it from reopening it.
- **Blur:** `enable_blur()` calls `KWindowEffects::enableBlurBehind` from `libKF6WindowSystem` via `ctypes`, with the rounded window shape as the region. Re-apply it on show.
- **ctypes + C++ mangled symbols:** this only works because PySide6 is **Fedora's RPM** (`python3-pyside6`), linked against the same system Qt as KDE. A pip PySide6 bundles its own Qt and would crash here. Both helpers return False instead of raising, and the app still works without blur or layer-shell (for example offscreen or on X11).
- **Single instance:** a `QLocalServer` named `p2poolv2ctl-<uid>`. A second launch sends `show` (or `hidden`) to the first and exits.
- **Tools tab:** a menu for `p2poolv2_cli`, driven by `core.CLI_TOOLS` (group, title, description, base args, form fields). `cli_argv()` turns a form into arguments (validated, positionals after `--` so a value can't pose as an option; covered by the self-test), and `run_cli()` runs it with `--config` in a thread (60 s timeout, output capped at 2 MB). To add a command, add an entry to `CLI_TOOLS`; the form builds itself. `db` commands are left out on purpose: they need the node stopped, and one rewrites the share database.
- **Settings tab:** start-at-boot and peer data collection toggles (`setting_row`). While collection is on, Overview shows a third `ServicePanel` (records saved, last and next save; the popup grows to fit) and the Logs page shows a *Peer data* tab. `status()` reports the collector's systemd state under the unit name (`"peer-data"`), like the other services. `LOG_KEYS` is the order of the log tabs.
- **Status colours:** dots are GREEN = running, YELLOW = starting, stopping, restarting, or "active" while RPC/API is still warming up (bitcoind error `-28`/Loading/Verifying, P2Poolv2 API not answering), RED = stopped or failed. The header and tray logo dots are orange (lit) or grey. Left pair = Bitcoin Core, right pair = P2Poolv2. Fully lit, it is exactly the p2poolv2.org mark.
- The Start/Stop button decides by its own label (`toggle.text() == "Stop"`), because systemd reports a crash-looping unit as `activating`.

## Design system (keep it consistent)

- **Brand:** p2poolv2.org. Orange `#F7931A` marks "lit/primary" (logo dots, primary buttons, the toggle, highlights), never decoration. Text is white at 0.92 / 0.55 / 0.32. Secondary status lines (such as the peer-data line in Settings) use `QLabel#faint`. A status dot sits 2 px from its label.
- **Glass:** window tint `GLASS` over KWin blur, or `GLASS_NO_BLUR` when blur is unavailable. Hairline rules (`QFrame#rule`) separate sections. No cards with drop shadows.
- **Type:** Inter for UI, JetBrains Mono only for real data (heights, hashes, versions, config, logs). Both are loaded from `assets/` with `QFontDatabase`. Don't depend on system fonts.
- **Copy:** sentence case, plain verbs, no all-caps labels, no "→" in buttons. The product is always **P2Poolv2**, never "P2Pool", in UI text, docs and messages. A button says what happens ("Install update", "Save and restart"), and the result message reuses the same verb.
- **Styling** lives in `qss()` and is applied to the window only, not the app. Dialogs (`QMessageBox`) stay native Breeze. `QMenu` inside the window has an explicit solid style, because the window's `background: transparent` would otherwise leak into menus.
- **Motion** responds to something the user did or the nodes did: sliding tab `Pill`, page `rise_in`, `StatusDot` colour fade and pulse, `flash` on a new block or share, banner `reveal`, logo pulse during installs. All durations go through `ms()`, which scales by KDE's `AnimationDurationFactor` (0 turns animations off). Don't add ambient or looping decoration.
- Focus rings are for keyboard users only: `button()` sets `Qt.TabFocus`.
- **Header:** logo `Mark` (46 px), then the title over the subtitle `self.sub`, a `Subtitle` label that hides itself while empty. With both nodes running the subtitle says nothing ("all good says nothing"), and the empty label used to keep its line, so the title sat above the logo's centre (fixed in 0.1.1). Any new status line that can be empty should hide the same way.
- **Checking alignment:** render offscreen, crop the region with `win.grab(QRect(...))`, scale it 2-3x, and measure the ink box of each element by pixel lightness against the background. Centres should match to within a descender ("p" in p2poolv2ctl pulls the ink box ~4 px low).

## Packaging and releases

- **Format:** an RPM in the COPR repo `numycode/p2poolv2ctl`. Not Flatpak: the app runs `systemctl --user`, `journalctl` and compilers on the host, and calls system KDE libraries through ctypes, which needs Fedora's own PySide6. Not pip, for the same reason.
- `p2poolv2ctl.spec`: `Requires` the libraries `ui.py` loads (`python3-pyside6`, `kf6-kwindowsystem`, `layer-shell-qt`), `Recommends` the Bitcoin Core build dependencies. Keep both lists in step with the code.
- **COPR project** `numycode/p2poolv2ctl` (id 276722), chroots fedora-44, fedora-45 and fedora-rawhide, each x86_64 and aarch64. One SCM package, `p2poolv2ctl`: clone URL `https://github.com/numycode/p2poolv2ctl-tray`, method `make_srpm` (`.copr/Makefile`: `git archive HEAD` + `rpmbuild -bs`), webhook rebuild on. The SRPM step fails if the spec `Version` differs from `__version__`. The RPM's `%check` runs the self-test, `desktop-file-validate` and `appstream-util validate-relax`.
- **Webhook:** a GitHub repo hook sends only `create` events (new tags) to COPR's GitHub webhook URL with `/p2poolv2ctl/` appended (needed because the tags are `vX.Y.Z`, not `p2poolv2ctl-X.Y.Z`). Branch pushes, docs-only commits included, do **not** build, and nothing is published until a tag. The URL holds a secret: never print or commit it; it's on the COPR project's *Integrations* page.
- **copr-cli** uses the token in `~/.config/copr` (keep it 0600; it expires, renew it at copr.fedorainfracloud.org/api). Manual build of the default branch: `copr-cli build-package p2poolv2ctl --name p2poolv2ctl`, then `copr-cli watch-build <id>`.
- **Release routine:** bump `__version__` in `p2poolv2ctl.py`, `Version` and `%changelog` in the spec, and add a `<release>` in the metainfo, with today's date. Run `--selftest`, commit and push. Then `git tag -a vX.Y.Z -m "p2poolv2ctl X.Y.Z"` and `git push origin vX.Y.Z`; that starts the COPR build. When it's green, dnf and Discover offer the update. On this machine: `sudo dnf upgrade p2poolv2ctl`, then restart the tray app.
- **Test a build locally** in a clean container: `podman run --rm -v <dir>:/work:Z registry.fedoraproject.org/fedora:45`, then `dnf builddep` + `rpmbuild -ba` on a tarball of `git ls-files`.

## Conventions

- Smallest change that fully works. Stdlib + PySide6 only, no new dependencies.
- Keep `p2poolv2ctl.py` free of Qt imports, so the CLI and self-test run headless.
- Comments explain *why* in one line. A known limit gets `# shortcut: <limit>, <when to upgrade>`.
- Run `--selftest` and an offscreen render before committing UI changes. For popup or blur behaviour, check on the real Wayland session.
- Commits: imperative subject, body explains why, ending with a `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` trailer. Commit, push, tag or release only when the user asks.
- Keep the user's email and other personal details out of commits, docs and requests to outside services. Author email is the GitHub no-reply address. The repo is public: check a diff for secrets (RPC passwords, the COPR webhook URL, tokens, LAN IPs) before every push.

## Machine layout and project state

The original machine keeps everything in `~/Downloads/p2poolv2ctl/`:

```
p2poolv2ctl-tray/                           this repo (development checkout)
p2poolv2_node-x86_64-unknown-linux-gnu/     NODE_DIR: P2Poolv2 binaries, p2poolv2.toml, store.db
bitcoin-t5/                                 BTC_SRC: the testnet5 Bitcoin Core checkout the updater builds
bitcoin-2026-07-t5-draft/                   older copy of the same branch, not used by the app
peer_data.py, peer_logs.db                  someone else's peer data script and its database (not ours, see above)
```

Bitcoin Core binaries are in `~/.local/opt/bitcoin-t5/bin`, chain data in `~/.bitcoin`, units in `~/.config/systemd/user/`. All of this predates packaging and is wired up through `paths.toml`.

State as of 2026-12-07:
- Released 0.1.0 (first packaged release) and 0.1.1 (header centring). Both built green on all six COPR chroots. The machine runs the installed 0.1.1 package from COPR, with autostart `~/.config/autostart/io.github.numycode.p2poolv2ctl.desktop`. The old hand-made menu entry, icon and autostart file are removed.
- Verified: an RPM built and installed in a clean `fedora:45` container, and `setup <address>` as a fresh user there downloaded and verified P2Poolv2, built Bitcoin Core, and wrote configs and units, stopping at `systemctl --user` as a container must.
- Not verified: a complete first run, including starting the services, on a fresh real account. It needs the running nodes stopped first, because the ports clash.
- Open question: the logo (`assets/mark.svg`, also the app icon) is p2poolv2.org's, and its licence for redistribution isn't stated. Ask the P2Poolv2 project, or replace the icon, before anyone packages this further.
- History: no config file or RPC password has ever been committed (checked before the repo went public).

## Domain notes

- **Testnet5:** BIP 95, final genesis mined 2026-11-14. P2P port 18353, peers `lapis.erisian.com.au:18353`. P2Poolv2 share addresses use testnet4 formats (`tb1...`, `tp2pool1...`).
- **P2Poolv2 API** (`[api]` in `p2poolv2.toml`, default 127.0.0.1:46885): `/health`, `/chain_info`, `/peers`, `/found_blocks`, `/metrics`, and `/dashboard` (needs `P2POOL_STATIC_DIR`).
- P2Poolv2 releases can **reset the share chain** (v0.18.0 did). The UI shows release notes before installing and warns when they mention "reset". Never auto-install P2Poolv2 updates.
- `p2poolv2_cli` is useful for debugging: `--config p2poolv2.toml info|peers info|shares ...`.
