# p2poolv2ctl-tray

A KDE tray app for running a testnet5 [P2Poolv2](https://github.com/p2poolv2/p2poolv2) node and the Bitcoin Core node it depends on.

- Start, stop and restart both nodes (systemd user services `bitcoind` and `p2poolv2`)
- Start at boot
- Edit `p2poolv2.toml` and `bitcoin.conf` (TOML is validated; a `.bak` is kept)
- Live logs from journald
- Detects new P2Pool releases and new commits on the testnet5 Bitcoin Core branch, with one-click install (sha256-verified, automatic rollback if the new version doesn't come up)

## Run

Needs Python 3.11+, PySide6 (system package, so it links the same Qt as KDE), and KDE Plasma for the window blur.

```sh
python3 p2poolv2ctl.py            # window + tray
python3 p2poolv2ctl.py --hidden   # tray only (for autostart)
python3 p2poolv2ctl.py update p2pool|bitcoind
python3 p2poolv2ctl.py --selftest
```

Paths are set at the top of `p2poolv2ctl.py`. It expects to sit next to the `p2poolv2_node-*` folder and a `bitcoin-t5` git clone.

## Credits

Logo from [p2poolv2.org](https://p2poolv2.org). Fonts: [Inter](https://rsms.me/inter/) and [JetBrains Mono](https://www.jetbrains.com/lp/mono/), both under the SIL Open Font License (see `assets/`).
