#!/usr/bin/env python3
"""Tray app + CLI to run and update a testnet5 bitcoind and p2poolv2 node.

  p2poolv2ctl.py [--hidden]          window + tray icon (--hidden: tray only, used at login)
  p2poolv2ctl.py setup <payout address>   first run: download, build and configure both nodes
  p2poolv2ctl.py update p2pool|bitcoind [--yes]
  p2poolv2ctl.py --selftest | --version

Paths come from ~/.config/p2poolv2ctl/paths.toml (keys: node_dir, btc_src, btc_bin, btc_conf, peer_script);
anything not set there lives under ~/.local/share/p2poolv2ctl.
"""
import hashlib, json, os, platform, re, secrets, shutil, sqlite3, subprocess, sys, tarfile, tempfile, time
import tomllib, urllib.request
from pathlib import Path

__version__ = "0.1.1"
APP_ID = "io.github.numycode.p2poolv2ctl"
CONF_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "p2poolv2ctl"
PATHS_FILE = CONF_HOME / "p2poolv2ctl/paths.toml"
UNIT_DIR = CONF_HOME / "systemd/user"
AUTOSTART = CONF_HOME / "autostart" / f"{APP_ID}.desktop"
LEGACY_AUTOSTART = CONF_HOME / "autostart/p2poolv2ctl.desktop"  # hand-made before packaging


def load_paths(file=PATHS_FILE):
    p = {"node_dir": DATA_DIR / "p2poolv2", "btc_src": DATA_DIR / "bitcoin-src", "btc_bin": DATA_DIR / "bitcoin/bin",
         "btc_conf": Path.home() / ".bitcoin/bitcoin.conf", "peer_script": None}
    if Path(file).exists():
        for k, v in tomllib.loads(Path(file).read_text()).items():
            if k not in p:
                raise SystemExit(f"{file}: unknown key {k!r} (known: {', '.join(p)})")
            p[k] = Path(v).expanduser()
    return p


_paths = load_paths()
NODE_DIR, BTC_SRC, BTC_BIN, BTC_CONF = (_paths[k] for k in ("node_dir", "btc_src", "btc_bin", "btc_conf"))
TOML = NODE_DIR / "p2poolv2.toml"
BTC_REPO, BTC_BRANCH = "https://github.com/fjahr/bitcoin.git", "2026-07-t5-draft"
GENESIS = "00000000000008c1637e7d3252dc1c333d4546fd6fff6a474b200d674a91d497"
GH_LATEST = "https://api.github.com/repos/p2poolv2/p2poolv2/releases/latest"
ARCH = {"aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine(), "x86_64")  # the two Linux release builds
P2POOL_ASSET = f"p2poolv2_node-{ARCH}-unknown-linux-gnu.tar.xz"
UNITS = ("bitcoind", "p2poolv2")
# opt-in data collection script, only offered when paths.toml names one (someone else's code, not shipped)
PEER_SCRIPT = _paths["peer_script"]
PEER_DB = PEER_SCRIPT.parent / "peer_logs.db" if PEER_SCRIPT else None
PEER_UNIT = "peer-data"
PEER_UNIT_FILE = UNIT_DIR / f"{PEER_UNIT}.service"


# ---------- core (no Qt) ----------

def run(cmd, log=print, cwd=None):
    """Run cmd, stream its output to log, raise on failure."""
    log("$ " + " ".join(map(str, cmd)))
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in p.stdout:
        log(line.rstrip())
    if p.wait():
        raise RuntimeError(f"{cmd[0]} exited with {p.returncode}")


def out(cmd, timeout=10):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()


def systemctl(*args, log=print):
    run(["systemctl", "--user", *args], log)


def unit_state(unit):
    return out(["systemctl", "--user", "is-active", unit]) or "unknown"


def api_url(toml_text):
    api = tomllib.loads(toml_text).get("api", {})
    host = str(api.get('hostname', '127.0.0.1'))
    host = f"[{host}]" if ":" in host else host  # IPv6 literals need brackets in a URL
    return f"http://{host}:{api.get('port', 46885)}"


def http_json(url, timeout=5):
    req = urllib.request.Request(url, headers={"User-Agent": "p2poolv2ctl"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def btc_cli(*args, timeout=10):
    r = subprocess.run([BTC_BIN / "bitcoin-cli", f"-conf={BTC_CONF}", *args],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        lines = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"bitcoin-cli exited with {r.returncode}")
    return json.loads(r.stdout) if r.stdout.strip()[:1] in "{[" else r.stdout.strip()


def ver_tuple(v):
    return tuple(int(x) for x in v.lstrip("v").split("."))


def digest_hex(d):
    assert d and d.startswith("sha256:"), f"no sha256 digest: {d!r}"
    return d.split(":", 1)[1]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def p2pool_installed():
    try:
        return out([NODE_DIR / "p2poolv2", "--version"]).split()[-1]
    except Exception:
        return "?"


def p2pool_latest():
    """Return the latest release JSON (tag_name, body, assets[].digest)."""
    return http_json(GH_LATEST, timeout=15)


def btc_installed_rev():
    f = BTC_BIN / "REV"
    return f.read_text().strip() if f.exists() else "?"


def btc_remote_rev():
    return out(["git", "ls-remote", BTC_REPO, f"refs/heads/{BTC_BRANCH}"], timeout=30).split()[0]


def wait_healthy(url, secs=60):
    end = time.time() + secs
    while time.time() < end:
        try:
            with urllib.request.urlopen(url + "/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


def fetch_release(release, tmp, log=print):
    """Download and sha256-verify a release into tmp. Returns ({binary: path}, static dir, CHANGELOG or None)."""
    tag = release["tag_name"]
    assets = {a["name"]: a for a in release["assets"]}
    files = {}
    for name in (P2POOL_ASSET, "dashboard.tar.gz"):
        a = assets[name]
        dest = tmp / name
        log(f"Downloading {name} ({tag})")
        req = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "p2poolv2ctl"})
        with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:  # timeout: a stall must not hang the job
            shutil.copyfileobj(r, f)
        got, want = sha256_file(dest), digest_hex(a.get("digest"))
        if got != want:
            raise RuntimeError(f"sha256 mismatch for {name}: {got} != {want}")
        log(f"  sha256 ok {got[:16]}…")
        files[name] = dest
    with tarfile.open(files[P2POOL_ASSET]) as t:
        t.extractall(tmp / "x", filter="data")
    with tarfile.open(files["dashboard.tar.gz"]) as t:
        t.extractall(tmp / "dash", filter="data")
    new = {b: next((tmp / "x").rglob(b)) for b in ("p2poolv2", "p2poolv2_cli")}
    return new, next((tmp / "dash").rglob("dashboard.html")).parent, next((tmp / "x").rglob("CHANGELOG.md"), None)


def update_p2pool(release, log=print):
    tmp = Path(tempfile.mkdtemp(prefix="p2pool-upd-"))
    try:
        new, static_new, changelog = fetch_release(release, tmp, log)

        saved, static, static_prev = [], NODE_DIR / "static", NODE_DIR / "static.prev"

        def restore():  # only what this run saved, never an older .prev
            for b in saved:
                if b != "static":
                    os.replace(NODE_DIR / (b + ".prev"), NODE_DIR / b)
            if "static" in saved:
                shutil.rmtree(static, ignore_errors=True)
                static_prev.rename(static)

        systemctl("stop", "p2poolv2", log=log)
        try:
            for b, src in new.items():
                cur = NODE_DIR / b
                if cur.exists():
                    shutil.copy2(cur, cur.with_name(b + ".prev"))
                    saved.append(b)
                shutil.copy2(src, cur.with_name(b + ".new"))
                os.replace(cur.with_name(b + ".new"), cur)
            if static.exists():
                shutil.rmtree(static_prev, ignore_errors=True)
                static.rename(static_prev)
                saved.append("static")
            shutil.copytree(static_new, static)
            if changelog:
                shutil.copy2(changelog, NODE_DIR / "CHANGELOG.md")
        except Exception:
            log("Install failed, putting the old version back")
            restore()
            systemctl("start", "p2poolv2", log=log)
            raise
        systemctl("start", "p2poolv2", log=log)

        url = api_url(TOML.read_text())
        log("Waiting for /health …")
        if wait_healthy(url):
            log(f"P2Poolv2 updated to {p2pool_installed()}")
            return
        log("Not healthy after 60 s, rolling back")
        systemctl("stop", "p2poolv2", log=log)
        restore()
        systemctl("start", "p2poolv2", log=log)
        raise RuntimeError("update rolled back; see journal for p2poolv2")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build_bitcoind(log=print, skip_rev=None):
    """Clone or fetch the testnet5 branch and build it. Returns the built commit, or None if it equals skip_rev."""
    if not (BTC_SRC / ".git").exists():
        if BTC_SRC.exists() and any(BTC_SRC.iterdir()):
            raise RuntimeError(f"{BTC_SRC} exists but is not a git clone")
        run(["git", "clone", "--depth", "1", "--branch", BTC_BRANCH, BTC_REPO, str(BTC_SRC)], log)
        rev = out(["git", "-C", BTC_SRC, "rev-parse", "HEAD"])
    else:
        run(["git", "fetch", "--depth", "1", "origin", BTC_BRANCH], log, cwd=BTC_SRC)
        rev = out(["git", "-C", BTC_SRC, "rev-parse", "FETCH_HEAD"])
        if rev == skip_rev:
            return None
        run(["git", "reset", "--hard", "FETCH_HEAD"], log, cwd=BTC_SRC)  # branch is force-pushed on rebase
    if GENESIS not in (BTC_SRC / "src/kernel/chainparams.cpp").read_text():
        raise RuntimeError("testnet5 genesis hash changed upstream; refusing to deploy (read the PR first)")
    # build before stopping anything: a failed build costs no downtime
    run(["cmake", "-B", "build", "-DWITH_ZMQ=ON", "-DENABLE_IPC=OFF", "-DBUILD_GUI=OFF",
         "-DBUILD_TESTS=OFF", "-DBUILD_BENCH=OFF", "-DCMAKE_BUILD_TYPE=Release"], log, cwd=BTC_SRC)
    run(["cmake", "--build", "build", "-j", str(os.cpu_count()), "--target", "bitcoind", "bitcoin-cli"],
        log, cwd=BTC_SRC)
    return rev


def install_bitcoin_bins(rev):
    BTC_BIN.mkdir(parents=True, exist_ok=True)
    for b in ("bitcoind", "bitcoin-cli"):
        shutil.copy2(BTC_SRC / "build/bin" / b, BTC_BIN / b)
    (BTC_BIN / "REV").write_text(rev + "\n")


def update_bitcoind(log=print):
    rev = build_bitcoind(log, skip_rev=btc_installed_rev())
    if rev is None:
        log(f"Bitcoin Core already at {btc_installed_rev()[:12]}")
        return

    prev, moved = BTC_BIN.with_name("bin.prev"), False

    def restore():  # only puts back what this run moved aside; a first install is removed
        shutil.rmtree(BTC_BIN, ignore_errors=True)
        if moved:
            prev.rename(BTC_BIN)

    systemctl("stop", "p2poolv2", "bitcoind", log=log)
    try:
        if BTC_BIN.exists():
            shutil.rmtree(prev, ignore_errors=True)
            BTC_BIN.rename(prev)
            moved = True
        install_bitcoin_bins(rev)
    except Exception:
        log("Install failed, putting the old build back")
        restore()
        systemctl("start", "p2poolv2", log=log)
        raise
    systemctl("start", "bitcoind", log=log)
    try:
        btc_cli("-rpcwait", "-rpcwaittimeout=180", "getblockchaininfo", timeout=200)
    except Exception as e:
        log(f"bitcoind did not answer RPC ({e}), rolling back")
        systemctl("stop", "bitcoind", log=log)
        restore()
        systemctl("start", "p2poolv2", log=log)
        raise RuntimeError("bitcoind update rolled back")
    systemctl("start", "p2poolv2", log=log)
    log(f"Bitcoin Core updated to {rev[:12]}")


def status():
    s = {u: unit_state(u) for u in UNITS}
    if s["bitcoind"] == "active":
        try:
            bi = btc_cli("getblockchaininfo", timeout=5)
            s.update(blocks=bi["blocks"], headers=bi["headers"], progress=bi["verificationprogress"],
                     chain=bi["chain"], btc_peers=int(btc_cli("getconnectioncount", timeout=5)))
        except Exception as e:
            s["btc_err"] = str(e)[:120]
    if s["p2poolv2"] == "active":
        try:
            url = api_url(TOML.read_text())
            ci, peers = http_json(url + "/chain_info"), http_json(url + "/peers")
            s.update(tip=ci.get("chain_tip_height"),
                     p2p_peers=len(peers) if isinstance(peers, list) else len(peers.get("peers", [])))
        except Exception as e:
            s["p2p_err"] = str(e)[:120]
    s.update(peer_status())
    return s


CONFIGS = {"p2poolv2": TOML, "bitcoind": BTC_CONF}


def save_config(unit, text):
    """Validate (TOML only), keep a .bak, write atomically. Raises ValueError on bad TOML."""
    path = CONFIGS[unit]
    if path.suffix == ".toml":
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f"Not saved: {e}") from e
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".tmp")
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600  # holds the RPC password
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w") as f:
        f.write(text)
    os.chmod(tmp, mode)  # umask may have narrowed it; never widen beyond the original
    os.replace(tmp, path)


def peer_unit_text():
    # PartOf + WantedBy p2poolv2: once enabled it starts, stops and restarts together with P2Poolv2
    return f"""[Unit]
Description=Peer data collection (opt-in, from p2poolv2ctl)
After=p2poolv2.service
PartOf=p2poolv2.service

[Service]
WorkingDirectory={PEER_SCRIPT.parent}
ExecStart=/usr/bin/python3 -u "{PEER_SCRIPT}"
Restart=on-failure
RestartSec=30

[Install]
WantedBy=p2poolv2.service
"""


def set_peer_data(on, log=print):
    if on:
        if not (PEER_SCRIPT and PEER_SCRIPT.exists()):
            raise RuntimeError(f"No peer data script: set peer_script in {PATHS_FILE}")
        PEER_UNIT_FILE.write_text(peer_unit_text())
        systemctl("daemon-reload", log=log)
        systemctl("enable", "--now", PEER_UNIT, log=log)
    else:
        systemctl("disable", "--now", PEER_UNIT, log=log)


def peer_status():
    s = {"peer_enabled": out(["systemctl", "--user", "is-enabled", PEER_UNIT]) == "enabled",
         PEER_UNIT: unit_state(PEER_UNIT)}
    if PEER_DB and PEER_DB.exists():
        try:
            with sqlite3.connect(f"{PEER_DB.as_uri()}?mode=ro", uri=True, timeout=1) as db:
                s["peer_records"], s["peer_last"] = db.execute("SELECT COUNT(*), MAX(time) FROM peer_logs").fetchone()
        except sqlite3.Error:
            pass
    return s


def boot_enabled():
    return all(out(["systemctl", "--user", "is-enabled", u]) == "enabled" for u in UNITS)


def set_boot(on, log=print):
    systemctl("enable" if on else "disable", *UNITS, log=log)
    if on:  # user services only start at boot, before login, with lingering on
        try:
            run(["loginctl", "enable-linger"], log)
        except Exception as e:
            log(f"Could not turn on lingering ({e}); the nodes will start when you log in instead")


def autostart_enabled():
    return AUTOSTART.exists() or LEGACY_AUTOSTART.exists()


def set_autostart(on):
    LEGACY_AUTOSTART.unlink(missing_ok=True)
    if not on:
        return AUTOSTART.unlink(missing_ok=True)
    AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
    # Exec points at this very install, whether packaged or a git checkout
    cmd = " ".join(f'"{a}"' if " " in a else a for a in (sys.executable, str(Path(__file__).resolve()), "--hidden"))
    AUTOSTART.write_text(f"[Desktop Entry]\nType=Application\nName=p2poolv2ctl\nComment=Tray icon for your nodes\n"
                         f"Exec={cmd}\nIcon={APP_ID}\nNoDisplay=true\nX-KDE-autostart-phase=2\n")


# ---------- first-run setup ----------

BUILD_TOOLS = ("git", "cmake", "g++", "make")
BUILD_DEPS = "git cmake gcc-c++ make boost-devel libevent-devel zeromq-devel sqlite-devel"
RPC_PORT, ZMQ_PORT, API_PORT = 38333, 28332, 46885


def bitcoind_unit_text():
    return f"""[Unit]
Description=Bitcoin Core (testnet5)

[Service]
ExecStart="{BTC_BIN / 'bitcoind'}" "-conf={BTC_CONF}"
# a clean shutdown flushes the chainstate
TimeoutStopSec=600
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def p2poolv2_unit_text():
    return f"""[Unit]
Description=P2Poolv2 node (testnet5)
Requires=bitcoind.service
After=bitcoind.service

[Service]
WorkingDirectory={NODE_DIR}
Environment="P2POOL_STATIC_DIR={NODE_DIR / 'static'}"
ExecStart="{NODE_DIR / 'p2poolv2'}" --config p2poolv2.toml
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def bitcoin_conf_text(user, password):
    return f"""# written by p2poolv2ctl setup
testnet5=1
[testnet5]
prune=550
server=1
rpcbind=127.0.0.1
rpcport={RPC_PORT}
rpcuser={user}
rpcpassword={password}
zmqpubhashblock=tcp://127.0.0.1:{ZMQ_PORT}
addnode=lapis.erisian.com.au:18353
blockreservedweight=104000
"""


def p2pool_toml_text(user, password, address):
    q = json.dumps  # TOML basic strings share JSON's escaping
    return f"""# written by p2poolv2ctl setup, from the release's config.sample.toml
[network]
listen_address = "/ip4/0.0.0.0/tcp/46884"
max_pending_incoming = 10
max_pending_outgoing = 10
max_established_incoming = 50
max_established_outgoing = 50
max_established_per_peer = 2
max_workbase_per_second = 10
max_userworkbase_per_second = 10
max_miningshare_per_second = 100
max_inventory_per_second = 100
max_transaction_per_second = 100
max_requests_per_second = 100
dial_timeout_secs = 30

[store]
path = "./store.db"
pplns_ttl_days = 7

[stratum]
hostname = "0.0.0.0"
port = 3333
start_difficulty = 10000
minimum_difficulty = 100
solo_address = {q(address)}
bootstrap_address = {q(address)}
zmqpubhashblock = "tcp://127.0.0.1:{ZMQ_PORT}"
network = "testnet5"
version_mask = "1fffe000"
pool_signature = "P2Poolv2"

[bitcoinrpc]
url = "http://127.0.0.1:{RPC_PORT}"
username = {q(user)}
password = {q(password)}

[logging]
file = "./logs/p2pool.log"
console = true
level = "info"
stats_dir = "./logs/stats"

[api]
hostname = "127.0.0.1"
port = {API_PORT}
"""


def write_private(path, text):
    """Create path with mode 0600; never overwrites (raises FileExistsError)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(text)


def rpc_creds(conf_text):
    """rpcuser/rpcpassword from bitcoin.conf, top level or [testnet5]; (None, None) if missing."""
    vals, section = {}, ""
    for line in conf_text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("["):
            section = line.strip("[]")
        elif "=" in line and section in ("", "testnet5"):
            k, v = (x.strip() for x in line.split("=", 1))
            if section or k not in vals:  # a [testnet5] value beats a top-level one
                vals[k] = v
    return vals.get("rpcuser"), vals.get("rpcpassword")


def setup_needed():
    return not ((NODE_DIR / "p2poolv2").exists() and (BTC_BIN / "bitcoind").exists()
                and all((UNIT_DIR / f"{u}.service").exists() for u in UNITS))


def setup(address, log=print):
    """First run. Every step is skipped when already done, so a failed setup can simply run again."""
    address = address.strip()
    if not TOML.exists() and not re.fullmatch(r"[A-Za-z0-9]{20,100}", address):
        raise ValueError("Enter the testnet address your mining rewards should go to (it starts with tb1).")
    if not (BTC_BIN / "bitcoind").exists():
        missing = [t for t in BUILD_TOOLS if not shutil.which(t)]
        if missing:
            raise RuntimeError(f"Missing {', '.join(missing)}. Install the build tools first:\n  sudo dnf install {BUILD_DEPS}")

    log("1/4  Configuration")
    if BTC_CONF.exists():
        text = BTC_CONF.read_text()
        if "testnet5" not in text:
            raise RuntimeError(f"{BTC_CONF} has no testnet5 settings. Add these lines to it, then run setup again:\n\n"
                               + bitcoin_conf_text("p2poolv2ctl", "choose-a-password"))
        user, password = rpc_creds(text)
        log(f"  keeping {BTC_CONF}")
    else:
        user, password = "p2poolv2ctl", secrets.token_urlsafe(24)
        write_private(BTC_CONF, bitcoin_conf_text(user, password))
        log(f"  wrote {BTC_CONF}")
    if TOML.exists():
        log(f"  keeping {TOML}")
    else:
        if not (user and password):
            raise RuntimeError(f"{BTC_CONF} has no rpcuser and rpcpassword, which P2Poolv2 needs. Add them, then run setup again.")
        write_private(TOML, p2pool_toml_text(user, password, address))
        log(f"  wrote {TOML}")

    log("2/4  P2Poolv2")
    if (NODE_DIR / "p2poolv2").exists():
        log(f"  already installed: {p2pool_installed()}")
    else:
        tmp = Path(tempfile.mkdtemp(prefix="p2pool-setup-"))
        try:
            new, static_new, changelog = fetch_release(p2pool_latest(), tmp, log)
            for b, src in new.items():
                shutil.copy2(src, NODE_DIR / b)
            shutil.rmtree(NODE_DIR / "static", ignore_errors=True)
            shutil.copytree(static_new, NODE_DIR / "static")
            if changelog:
                shutil.copy2(changelog, NODE_DIR / "CHANGELOG.md")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        log(f"  installed {p2pool_installed()}")

    log("3/4  Bitcoin Core (building from source takes 10 to 20 minutes)")
    if (BTC_BIN / "bitcoind").exists():
        log(f"  already installed: {btc_installed_rev()[:12]}")
    else:
        install_bitcoin_bins(build_bitcoind(log))
        log(f"  installed {btc_installed_rev()[:12]}")

    log("4/4  Services")
    for unit, text in (("bitcoind", bitcoind_unit_text()), ("p2poolv2", p2poolv2_unit_text())):
        f = UNIT_DIR / f"{unit}.service"
        if f.exists():
            log(f"  keeping {f}")
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            log(f"  wrote {f}")
    systemctl("daemon-reload", log=log)
    set_boot(True, log)
    systemctl("start", "p2poolv2", log=log)  # Requires= starts bitcoind first
    log("Waiting for P2Poolv2 to answer …")
    if not wait_healthy(api_url(TOML.read_text()), secs=180):
        raise RuntimeError("P2Poolv2 did not answer within 3 minutes. Check Logs for P2Poolv2 and Bitcoin Core.")
    log("Both nodes are running. Bitcoin Core now syncs testnet5, which can take a while.")


# ---------- p2poolv2_cli menu (Tools tab) ----------

# field: (key, label, flag or None for positional, kind, default, required)
# kind: int, text, flag (checkbox), or a tuple of choices; "since" is a choice turned into --start-time
SINCE = {"Last hour": 3600, "Last 24 hours": 86400, "Last 7 days": 7 * 86400, "All time": None}
TO = ("to", "Up to height", "--to", "int", "", False)
CLI_TOOLS = {
    "info": ("Share chain", "Chain info", "Tip height and hash, top candidate and total work.", ["info"], []),
    "shares": ("Share chain", "Confirmed shares", "Confirmed share headers, newest first.", ["shares"],
               [TO, ("num", "How many", "--num", "int", "10", True),
                ("tx", "Include transactions", "--share-block-transactions", "flag", False, False),
                ("merkle", "Include merkle branches", "--template-merkle-branches", "flag", False, False)]),
    "candidates": ("Share chain", "Candidates", "Candidate shares and their uncles.", ["candidates"],
                   [TO, ("num", "How many", "--num", "int", "10", True)]),
    "dag": ("Share chain", "DAG view", "Every share header at each height.", ["dag"],
            [TO, ("num", "How many heights", "--num", "int", "10", True)]),
    "share": ("Share chain", "Look up a share", "Find a share by its blockhash or height. Fill in one of the two.",
              ["share"], [("hash", "Blockhash", "--hash", "text", "", False),
                          ("height", "Height", "--height", "int", "", False),
                          ("full", "Include transactions", "--full", "flag", False, False)]),
    "pplns": ("Share chain", "PPLNS shares", "The shares that count toward payouts.", ["pplns-shares"],
              [("limit", "Limit", "--limit", "int", "100", True),
               ("since", "From", "--start-time", tuple(SINCE), "All time", False)]),
    "peers": ("Peers", "Connected peers", "Peers this node is connected to right now.", ["peers", "info"], []),
    "blocked": ("Peers", "Blocked IPs", "IP addresses this node refuses to talk to.", ["peers", "blocked"], []),
    "block": ("Peers", "Block an IP", "Stop talking to an IP address until P2Poolv2 restarts or you unblock it.",
              ["peers", "block"], [("ip", "IP address", None, "text", "", True)]),
    "unblock": ("Peers", "Unblock an IP", "Let a blocked IP address connect again.",
                ["peers", "unblock"], [("ip", "IP address", None, "text", "", True)]),
    "tx": ("Other", "Transaction", "Look up a transaction the node has stored.", ["transactions", "get"],
           [("txid", "Transaction id", None, "text", "", True), ("raw", "Raw hex", "--raw", "flag", False, False)]),
    "address": ("Other", "Share chain address", "Turn a taproot output key (the witness_program from "
                "bitcoin-cli getaddressinfo) into a share chain address.", ["address"],
                [("network", "Network", "--network", ("testnet4", "signet", "regtest", "main"), "testnet4", True),
                 ("key", "Taproot output key (hex)", None, "text", "", True)]),
    "auth": ("Other", "API credentials", "Make a username, password and HMAC for the P2Poolv2 API. "
             "Leave the password empty to generate one.", ["gen-auth"],
             [("user", "Username", None, "text", "", True), ("password", "Password", None, "text", "", False)]),
}
CLI_VERB = {"block": "Block", "unblock": "Unblock", "auth": "Generate"}


def cli_argv(key, values, now=None):
    """p2poolv2_cli arguments (without the binary and --config) for a Tools form. Raises ValueError."""
    _, _, _, base, fields = CLI_TOOLS[key]
    flags, positional = [], []
    for k, label, flag, kind, _, required in fields:
        v = values.get(k)
        if kind == "flag":
            flags += [flag] if v else []
            continue
        v = str(v or "").strip()
        if k == "since":
            if v not in SINCE:
                raise ValueError(f"Pick one of: {', '.join(SINCE)}.")
            secs = SINCE[v]
            flags += [] if secs is None else [flag, str(int((now or time.time()) - secs))]
            continue
        if not v:
            if required:
                raise ValueError(f"Fill in {label.lower()}.")
            continue
        if kind == "int" and not (v.isascii() and v.isdigit()):
            raise ValueError(f"{label} must be a whole number.")
        if flag:
            flags += [flag, v]
        else:
            positional.append(v)
    if key == "auth" and str(values.get("password", "")).strip() == "-":
        raise ValueError('A password of "-" means typing it in a terminal. Type it here, or leave it empty.')
    if key == "share" and bool(values.get("hash", "").strip()) == bool(str(values.get("height", "")).strip()):
        raise ValueError("Fill in either the blockhash or the height, not both.")
    return base + flags + (["--", *positional] if positional else [])  # "--": a value can't pose as an option


def run_cli(args, timeout=60, limit=2_000_000):
    """Run p2poolv2_cli against the node; returns (ok, output)."""
    # shortcut: a gen-auth password is visible in /proc while the CLI runs (a second or so); fine on a one-user desktop
    r = subprocess.run([NODE_DIR / "p2poolv2_cli", "--config", TOML, *args], cwd=NODE_DIR, capture_output=True,
                       text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    text = (r.stdout + ("\n" if r.stdout and r.stderr else "") + r.stderr).strip() or "(no output)"
    if len(text) > limit:
        text = text[:limit] + f"\n\n… cut at {limit:,} characters. Ask for fewer to see it all."
    return r.returncode == 0, text


def selftest():
    assert ver_tuple("v0.19.1") < ver_tuple("0.20.0") and ver_tuple("1.0.0") > ver_tuple("0.99.9")
    assert digest_hex("sha256:ab12") == "ab12"
    try:
        digest_hex(None); raise SystemExit("digest_hex accepted None")
    except AssertionError:
        pass
    assert api_url('[api]\nhostname = "127.0.0.1"\nport = 46885\n') == "http://127.0.0.1:46885"
    assert api_url("") == "http://127.0.0.1:46885"
    assert api_url('[api]\nhostname = "::1"\n') == "http://[::1]:46885"
    assert cli_argv("shares", {"num": "5", "tx": True}) == ["shares", "--num", "5", "--share-block-transactions"]
    assert cli_argv("pplns", {"limit": "1", "since": "Last hour"}, now=7200) == \
        ["pplns-shares", "--limit", "1", "--start-time", "3600"]
    assert cli_argv("block", {"ip": "-h"}) == ["peers", "block", "--", "-h"]
    assert cli_argv("auth", {"user": "me"}) == ["gen-auth", "--", "me"]
    for key, vals in (("shares", {"num": "x"}), ("shares", {"num": "²"}), ("block", {}), ("share", {}),
                      ("share", {"hash": "ab", "height": "1"}), ("pplns", {"limit": "1"}),
                      ("auth", {"user": "me", "password": "-"})):
        try:
            cli_argv(key, vals); raise SystemExit(f"cli_argv accepted {key} {vals}")
        except ValueError:
            pass
    with tempfile.NamedTemporaryFile() as f:
        f.write(b"abc"); f.flush()
        assert sha256_file(f.name) == hashlib.sha256(b"abc").hexdigest()
    global CONFIGS
    real, d = CONFIGS, Path(tempfile.mkdtemp())
    try:
        CONFIGS = {"p2poolv2": d / "c.toml"}
        save_config("p2poolv2", "a = 1\n")
        save_config("p2poolv2", "a = 2\n")
        assert (d / "c.toml").read_text() == "a = 2\n" and (d / "c.toml.bak").read_text() == "a = 1\n"
        assert (d / "c.toml").stat().st_mode & 0o777 == 0o600, "new config must not be world-readable"
        os.chmod(d / "c.toml", 0o640); save_config("p2poolv2", "a = 2\n")
        assert (d / "c.toml").stat().st_mode & 0o777 == 0o640, "save must keep the file's mode"
        try:
            save_config("p2poolv2", "a = = broken"); raise SystemExit("bad toml was saved")
        except ValueError:
            pass
        assert (d / "c.toml").read_text() == "a = 2\n"
    finally:
        CONFIGS = real
        shutil.rmtree(d)
    _test_p2pool_rollback()
    _test_setup_pieces()
    print("selftest ok")


def _test_setup_pieces():
    global NODE_DIR, BTC_BIN, UNIT_DIR
    d = Path(tempfile.mkdtemp())
    try:
        # paths.toml: defaults, overrides with ~, unknown keys refused
        assert load_paths(d / "none.toml")["node_dir"] == DATA_DIR / "p2poolv2"
        (d / "p.toml").write_text('node_dir = "~/x y"\npeer_script = "/a/peer.py"\n')
        p = load_paths(d / "p.toml")
        assert p["node_dir"] == Path.home() / "x y" and p["peer_script"] == Path("/a/peer.py") and p["btc_src"] == DATA_DIR / "bitcoin-src"
        (d / "bad.toml").write_text('nodedir = "/x"\n')
        try:
            load_paths(d / "bad.toml"); raise AssertionError("unknown paths.toml key accepted")
        except SystemExit:
            pass
        # templates: both configs agree on credentials and ports, the address lands, odd characters stay escaped
        pw = 'p"w\\x'
        t = tomllib.loads(p2pool_toml_text("u", pw, "tb1qexample"))
        assert t["bitcoinrpc"] == {"url": f"http://127.0.0.1:{RPC_PORT}", "username": "u", "password": pw}
        assert t["stratum"]["solo_address"] == "tb1qexample" and t["stratum"]["network"] == "testnet5"
        assert t["stratum"]["zmqpubhashblock"].endswith(str(ZMQ_PORT)) and api_url(p2pool_toml_text("u", "p", "a")) == f"http://127.0.0.1:{API_PORT}"
        conf = bitcoin_conf_text("u", "secret")
        assert rpc_creds(conf) == ("u", "secret") and f"rpcport={RPC_PORT}" in conf and f":{ZMQ_PORT}" in conf
        assert rpc_creds("rpcuser=a\nrpcpassword=b\n[testnet5]\nrpcpassword=c # note\n[main]\nrpcuser=z\n") == ("a", "c")
        assert rpc_creds("server=1\n") == (None, None)
        # write_private: 0600 and never overwrites
        write_private(d / "c" / "s.conf", "x")
        assert (d / "c" / "s.conf").stat().st_mode & 0o777 == 0o600
        try:
            write_private(d / "c" / "s.conf", "y"); raise AssertionError("write_private overwrote a file")
        except FileExistsError:
            pass
        # units quote paths with spaces; setup_needed follows binaries + units
        real = NODE_DIR, BTC_BIN, UNIT_DIR
        NODE_DIR, BTC_BIN, UNIT_DIR = d / "node dir", d / "btc bin", d / "units"
        try:
            assert f'ExecStart="{d}/node dir/p2poolv2" --config' in p2poolv2_unit_text()
            assert f'Environment="P2POOL_STATIC_DIR={d}/node dir/static"' in p2poolv2_unit_text()
            assert f'ExecStart="{d}/btc bin/bitcoind" "-conf=' in bitcoind_unit_text()
            assert setup_needed()
            for f in (NODE_DIR / "p2poolv2", BTC_BIN / "bitcoind", UNIT_DIR / "bitcoind.service", UNIT_DIR / "p2poolv2.service"):
                f.parent.mkdir(parents=True, exist_ok=True); f.touch()
            assert not setup_needed()
        finally:
            NODE_DIR, BTC_BIN, UNIT_DIR = real
    finally:
        shutil.rmtree(d)


def _test_p2pool_rollback():
    """Health check fails, then the swap itself fails: both must leave the old files in place."""
    g = globals()
    real = {k: g[k] for k in ("NODE_DIR", "TOML", "systemctl", "wait_healthy")}
    d = Path(tempfile.mkdtemp())
    try:
        node, src = d / "node", d / "src"
        (node / "static").mkdir(parents=True)
        (src / "pkg").mkdir(parents=True)
        (src / "static").mkdir()
        for b in ("p2poolv2", "p2poolv2_cli"):
            (node / b).write_text("old")
            (src / "pkg" / b).write_text("new")
        (node / "static/dashboard.html").write_text("old")
        (src / "static/dashboard.html").write_text("new")
        (node / "p2poolv2.toml").write_text("")
        with tarfile.open(d / P2POOL_ASSET, "w:xz") as t:
            t.add(src / "pkg", "pkg")
        with tarfile.open(d / "dashboard.tar.gz", "w:gz") as t:
            t.add(src / "static", "static")
        rel = {"tag_name": "v9.9.9", "assets": [
            {"name": n, "browser_download_url": (d / n).as_uri(), "digest": "sha256:" + sha256_file(d / n)}
            for n in (P2POOL_ASSET, "dashboard.tar.gz")]}
        g.update(NODE_DIR=node, TOML=node / "p2poolv2.toml", systemctl=lambda *a, **k: None,
                 wait_healthy=lambda *a, **k: False)
        old = lambda: [(node / f).read_text() for f in ("p2poolv2", "p2poolv2_cli", "static/dashboard.html")]

        try:
            update_p2pool(rel, log=lambda *_: None); raise SystemExit("unhealthy update not rolled back")
        except RuntimeError:
            pass
        assert old() == ["old"] * 3, old()

        real_copytree = shutil.copytree
        shutil.copytree = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        try:
            update_p2pool(rel, log=lambda *_: None); raise SystemExit("failed swap not reported")
        except OSError:
            pass
        finally:
            shutil.copytree = real_copytree
        assert old() == ["old"] * 3, old()
    finally:
        g.update(real)
        shutil.rmtree(d)


def cli(argv):
    if argv[:1] == ["--selftest"]:
        return selftest()
    if argv[:1] == ["--version"]:
        return print(f"p2poolv2ctl {__version__}")
    if argv[:1] == ["setup"] and len(argv) == 2:
        return setup(argv[1])
    if argv[:1] == ["update"] and argv[1:2] == ["bitcoind"]:
        return update_bitcoind()
    if argv[:1] == ["update"] and argv[1:2] == ["p2pool"]:
        rel = p2pool_latest()
        cur = p2pool_installed()
        print(f"installed {cur}, latest {rel['tag_name']}\n\n{(rel.get('body') or '')[:3000]}\n")
        if "--yes" not in argv and input("Install? [y/N] ").lower() != "y":
            return
        return update_p2pool(rel)
    print(__doc__)


# ---------- window + tray: ui.py ----------

if __name__ == "__main__":
    if sys.argv[1:] in ([], ["--hidden"]):
        import ui
        ui.run(hidden=bool(sys.argv[1:]))
    else:
        cli(sys.argv[1:])
