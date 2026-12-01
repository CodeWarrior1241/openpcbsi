"""Reference corpus (plan phase 0): real boards recorded once from KiCad itself.

    python3 tests/harness/corpus.py build [NAME ...]     record the boards of tests/corpus.toml
    python3 tests/harness/corpus.py list                 what is recorded

A board is a file here (`source`), a file in a repository at a pinned commit (`repo`, `commit`, `file`:
fetched into cache/corpus_src/ over https), or a board saved by a newer KiCad (`downgrade`: the kicad-cli
that writes a 10.0 copy, which is recorded). `built = true` marks boards that were fabricated: the
manufacturing review runs on them as a test of its own false alarms (acceptance test 80).

The corpus lives in corpus/ at the repository root (OPENPCBSI_CORPUS overrides it). It is gitignored:
the boards belong to their authors. Recording needs KiCad's pcbnew (the golden snapshot) and
kicad-cli; it is done while both are installed, and later readers are compared with it.
"""
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CORPUS = os.environ.get("OPENPCBSI_CORPUS", os.path.join(ROOT, "corpus"))
MANIFEST = os.path.join(ROOT, "tests", "corpus.toml")


FETCHED = os.path.join(os.environ.get("OPENPCBSI_CACHE", os.path.join(ROOT, "cache")), "corpus_src")


def _expand(x, env):
    for k, v in env.items():
        x = x.replace("${" + k + "}", v)
    return x if "${" not in x else None


def manifest():
    """The boards of tests/corpus.toml with `path`: the board file to record (None when its source is not
    here). A board from a repository (`repo`, `commit`, `file`) is fetched into the cache first."""
    env = dict(os.environ, OPENPCBSI_ROOT=ROOT, KICAD_DEMOS=os.environ.get("KICAD_DEMOS", "/usr/share/kicad/demos"))
    out = []
    for e in tomllib.load(open(MANIFEST, "rb"))["board"]:
        if e.get("repo"):
            src = os.path.join(FETCHED, f"{e['name']}_{e['commit'][:10]}", os.path.basename(e["file"]))
        else:
            src = _expand(e["source"], env)
        out.append(dict(e, path=src, downgrade_cli=_expand(e["downgrade"], env) if e.get("downgrade") else None))
    return out


def fetch(e, log=print):
    """Fetch a board, its project and its rules from GitHub at the pinned commit (https only)."""
    import urllib.request
    d = os.path.dirname(e["path"])
    os.makedirs(d, exist_ok=True)
    stem = os.path.splitext(e["file"])[0]
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        dst = os.path.join(d, os.path.basename(stem) + ext)
        if os.path.exists(dst):
            continue
        url = f"https://raw.githubusercontent.com/{e['repo']}/{e['commit']}/{stem}{ext}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "openpcbsi-corpus"})
            with urllib.request.urlopen(req, timeout=600) as r, open(dst + ".part", "wb") as f:
                shutil.copyfileobj(r, f)
            os.replace(dst + ".part", dst)
        except Exception as ex:
            if ext == ".kicad_pcb":
                raise RuntimeError(f"{e['name']}: {url}: {ex}")
            log(f"    {e['name']}: no {ext} at the commit ({ex})")
    return e["path"]


def board_dir(name):
    return os.path.join(CORPUS, name)


def recorded(name):
    """Paths of a recorded board, or None."""
    d = board_dir(name)
    meta = os.path.join(d, "meta.json")
    if not os.path.exists(meta):
        return None
    m = json.load(open(meta))
    return dict(m, dir=d, board=os.path.join(d, m["board_file"]), snapshot=os.path.join(d, "snapshot_pcbnew.json.gz"),
                ipc2581=os.path.join(d, "ipc2581.xml"), drc=os.path.join(d, "drc.json"), gerbers=os.path.join(d, "gerbers"),
                pos=os.path.join(d, "pos.csv"))


def load_snapshot(name):
    r = recorded(name)
    with gzip.open(r["snapshot"], "rt") as f:
        return json.load(f)


def _cli(args, log):
    p = subprocess.run(["kicad-cli"] + args, capture_output=True, text=True)
    if p.returncode != 0:
        log(f"    kicad-cli {' '.join(args[:3])}: exit {p.returncode}: {(p.stderr or p.stdout).strip().splitlines()[-1:]}")
    return p.returncode


def build(names=None, log=print):
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    done = []
    for e in manifest():
        if names and e["name"] not in names:
            continue
        if e.get("repo") and not os.path.exists(e["path"] or ""):
            log(f"  {e['name']}: fetching {e['repo']} at {e['commit'][:10]}")
            fetch(e, log)
        if not e["path"] or not os.path.exists(e["path"]):
            log(f"  {e['name']}: source not found ({e['source']}), skipped")
            continue
        d = board_dir(e["name"])
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.makedirs(d)
        t = time.time()
        stem = os.path.splitext(os.path.basename(e["path"]))[0]
        for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
            s = os.path.splitext(e["path"])[0] + ext
            if os.path.exists(s) and not (ext == ".kicad_pcb" and e["downgrade_cli"]):
                shutil.copy(s, os.path.join(d, stem + ext))
        brd = os.path.join(d, stem + ".kicad_pcb")
        down = None
        if e.get("downgrade"):
            # a board saved by a newer KiCad (Backplane's 10.99): that KiCad writes a 10.0 copy, which is recorded
            cli = e["downgrade_cli"]
            if not cli or not os.path.exists(cli):
                log(f"  {e['name']}: the downgrading kicad-cli is not here ({e['downgrade']}), skipped")
                shutil.rmtree(d)
                continue
            p = subprocess.run([cli, "pcb", "downgrade", "--target", "10.0", "-o", brd, e["path"]], capture_output=True, text=True)
            if p.returncode != 0 or not os.path.exists(brd):
                log(f"  {e['name']}: downgrade failed: {(p.stderr or p.stdout).strip()[-300:]}")
                shutil.rmtree(d)
                continue
            v = subprocess.run([cli, "version"], capture_output=True, text=True).stdout.strip()
            import hashlib
            down = {"kicad_cli": cli, "version": v, "target": "10.0",
                    "source_sha256": hashlib.sha256(open(e["path"], "rb").read()).hexdigest()}
        # the zones are refilled by kicad-cli and the board saved (in the corpus copy), as openpcbsi's file
        # reader does, so that both readers see the same fills: a difference is then a reading difference,
        # not one of fill engines (pcbnew's in-memory filler does not regenerate teardrops, kicad-cli does)
        _cli(["pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "-o", os.path.join(d, "refill_drc.json"), brd], log)
        os.environ["OPENPCBSI_NO_REFILL"] = "1"
        try:
            snap = snapshot.extract(brd)
        finally:
            os.environ.pop("OPENPCBSI_NO_REFILL", None)
        with gzip.open(os.path.join(d, "snapshot_pcbnew.json.gz"), "wt") as f:
            json.dump(snap, f)
        if e.get("ipc2581", True):
            _cli(["pcb", "export", "ipc2581", "-o", os.path.join(d, "ipc2581.xml"), brd], log)
        _cli(["pcb", "drc", "--format", "json", "--all-track-errors", "--refill-zones", "-o", os.path.join(d, "drc.json"), brd], log)
        g = os.path.join(d, "gerbers")
        os.makedirs(g)
        _cli(["pcb", "export", "gerbers", "-o", g + os.sep, brd], log)
        _cli(["pcb", "export", "drill", "-o", g + os.sep, brd], log)
        _cli(["pcb", "export", "pos", "--format", "csv", "--units", "mm", "-o", os.path.join(d, "pos.csv"), brd], log)
        meta = {"name": e["name"], "source": e["path"], "board_file": stem + ".kicad_pcb", "sha256": snap["sha256"],
                "kicad": snap["kicad"], "snapshot_version": snap["version"], "recorded": time.strftime("%Y-%m-%d %H:%M"),
                "pads": len(snap["pads"]), "seconds": round(time.time() - t, 1), "built": bool(e.get("built")),
                "repo": e.get("repo"), "commit": e.get("commit"), "downgraded": down}
        json.dump(meta, open(os.path.join(d, "meta.json"), "w"), indent=1)
        log(f"  {e['name']}: {meta['pads']} pads, {len(snap['tracks'])} track segments, {meta['seconds']} s")
        done.append(e["name"])
    return done


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] == "list":
        for e in manifest():
            r = recorded(e["name"])
            print(f"{e['name']:14s} {'recorded ' + r['recorded'] if r else 'not recorded'}  {e['why']}")
    elif a[0] == "build":
        build(a[1:] or None)
