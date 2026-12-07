#!/usr/bin/env python3
"""Tray app + CLI to run and update a testnet5 bitcoind and p2poolv2 node.

  p2poolv2ctl.py [--hidden]          window + tray icon (--hidden: tray only, used at login)
  p2poolv2ctl.py update p2pool|bitcoind [--yes]
  p2poolv2ctl.py --selftest
"""
import hashlib, json, os, shutil, sqlite3, subprocess, sys, tarfile, tempfile, time, tomllib, urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
NODE_DIR = BASE / "p2poolv2_node-x86_64-unknown-linux-gnu"
TOML = NODE_DIR / "p2poolv2.toml"
BTC_SRC = BASE / "bitcoin-t5"
BTC_BIN = Path.home() / ".local/opt/bitcoin-t5/bin"
BTC_CONF = Path.home() / ".bitcoin/bitcoin.conf"
BTC_REPO, BTC_BRANCH = "https://github.com/fjahr/bitcoin.git", "2026-07-t5-draft"
GENESIS = "00000000000008c1637e7d3252dc1c333d4546fd6fff6a474b200d674a91d497"
GH_LATEST = "https://api.github.com/repos/p2poolv2/p2poolv2/releases/latest"
P2POOL_ASSET = "p2poolv2_node-x86_64-unknown-linux-gnu.tar.xz"
UNITS = ("bitcoind", "p2poolv2")
# opt-in data collection script (written by someone else; lives next to the repo, not in it)
PEER_SCRIPT = BASE / "peer_data.py"
PEER_DB = BASE / "peer_logs.db"
PEER_UNIT = "peer-data"
PEER_UNIT_FILE = Path.home() / ".config/systemd/user" / f"{PEER_UNIT}.service"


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


def update_p2pool(release, log=print):
    tag = release["tag_name"]
    assets = {a["name"]: a for a in release["assets"]}
    tmp = Path(tempfile.mkdtemp(prefix="p2pool-upd-"))
    try:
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
        static_new = next((tmp / "dash").rglob("dashboard.html")).parent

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
            changelog = next((tmp / "x").rglob("CHANGELOG.md"), None)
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


def update_bitcoind(log=print):
    if not (BTC_SRC / ".git").exists():
        raise RuntimeError(f"{BTC_SRC} is not a git clone")
    run(["git", "fetch", "--depth", "1", "origin", BTC_BRANCH], log, cwd=BTC_SRC)
    rev = out(["git", "-C", BTC_SRC, "rev-parse", "FETCH_HEAD"])
    if rev == btc_installed_rev():
        log(f"Bitcoin Core already at {rev[:12]}")
        return
    run(["git", "reset", "--hard", "FETCH_HEAD"], log, cwd=BTC_SRC)  # branch is force-pushed on rebase
    if GENESIS not in (BTC_SRC / "src/kernel/chainparams.cpp").read_text():
        raise RuntimeError("testnet5 genesis hash changed upstream; refusing to deploy (read the PR first)")
    # build before stopping anything: a failed build costs no downtime
    run(["cmake", "-B", "build", "-DWITH_ZMQ=ON", "-DENABLE_IPC=OFF", "-DBUILD_GUI=OFF",
         "-DBUILD_TESTS=OFF", "-DBUILD_BENCH=OFF", "-DCMAKE_BUILD_TYPE=Release"], log, cwd=BTC_SRC)
    run(["cmake", "--build", "build", "-j", str(os.cpu_count()), "--target", "bitcoind", "bitcoin-cli"],
        log, cwd=BTC_SRC)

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
        BTC_BIN.mkdir(parents=True)
        for b in ("bitcoind", "bitcoin-cli"):
            shutil.copy2(BTC_SRC / "build/bin" / b, BTC_BIN / b)
        (BTC_BIN / "REV").write_text(rev + "\n")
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
        if not PEER_SCRIPT.exists():
            raise RuntimeError(f"{PEER_SCRIPT.name} is not in {PEER_SCRIPT.parent}")
        PEER_UNIT_FILE.write_text(peer_unit_text())
        systemctl("daemon-reload", log=log)
        systemctl("enable", "--now", PEER_UNIT, log=log)
    else:
        systemctl("disable", "--now", PEER_UNIT, log=log)


def peer_status():
    s = {"peer_enabled": out(["systemctl", "--user", "is-enabled", PEER_UNIT]) == "enabled",
         PEER_UNIT: unit_state(PEER_UNIT)}
    if PEER_DB.exists():
        try:
            with sqlite3.connect(f"{PEER_DB.as_uri()}?mode=ro", uri=True, timeout=1) as db:
                s["peer_records"], s["peer_last"] = db.execute("SELECT COUNT(*), MAX(time) FROM peer_logs").fetchone()
        except sqlite3.Error:
            pass
    return s


def boot_enabled():
    return all(out(["systemctl", "--user", "is-enabled", u]) == "enabled" for u in UNITS)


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
    print("selftest ok")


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
