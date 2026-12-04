"""The connector library (openpcbsi/connectors.toml): inductance of mated board-to-board connectors (SD10).

A rail's `package = { connector = "<name>" }` resolves here to the inductance beyond its load pins: the
entry's per-contact loop inductance divided by the number of the connector's pads on the rail's net.
"""
import fnmatch
import os
import tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "connectors.toml")
REQUIRED = ("title", "match", "l_contact_nh", "basis", "source", "source_short")
_LIB = None


def library():
    global _LIB
    if _LIB is None:
        with open(PATH, "rb") as f:
            _LIB = tomllib.load(f)
    return _LIB


def lint(lib=None):
    """Problems with the library's entries (empty when it is sound)."""
    out = []
    for name, e in (lib or library()).items():
        for k in REQUIRED:
            if not e.get(k):
                out.append(f"{name}: no {k}")
        if e.get("basis") not in ("published", "derived"):
            out.append(f"{name}: basis is {e.get('basis')!r}, not published or derived")
        if e.get("basis") == "derived" and not e.get("derivation"):
            out.append(f"{name}: a derived figure needs its derivation")
        lo_hi = e.get("l_contact_range_nh")
        if lo_hi and not (lo_hi[0] <= e.get("l_contact_nh", -1) <= lo_hi[1]):
            out.append(f"{name}: l_contact_nh outside its range {lo_hi}")
    return out


def match(fp, lib=None):
    """The library entry a footprint is (by its library id or its value), as (name, entry), or None."""
    keys = [str(fp.get("fpid") or ""), str(fp.get("value") or "")]
    for name, e in (lib or library()).items():
        if any(fnmatch.fnmatch(k.lower(), pat.lower()) for pat in e["match"] for k in keys if k):
            return name, e
    return None


def resolve(b, rail, pk, lib=None):
    """`package` with `connector` -> the same with l_nh and source filled from the library, or with a
    `problem` (an unknown name, no such connector among the loads, no pad on the rail's net)."""
    lib = lib or library()
    name = pk.get("connector")
    if name not in lib:
        return dict(pk, problem=f"connector {name!r} is not in openpcbsi/connectors.toml ({', '.join(sorted(lib))})")
    e = lib[name]
    refs = [pk["ref"]] if pk.get("ref") else list(rail.get("loads", []))
    hit = [r for r in refs if r in b.fps and match(b.fps[r], {name: e})]
    if not hit and pk.get("ref") and pk["ref"] in b.fps:
        hit = [pk["ref"]]                       # named by the config: the person says it is this connector
    if not hit:
        return dict(pk, problem=f"no load of the rail is {e['title']} (looked at {', '.join(refs) or 'no loads'})")
    ref = hit[0]
    n = pk.get("contacts") or sum(1 for p in b.pads_by_ref.get(ref, []) if p["net"] == rail["net"])
    if not n:
        return dict(pk, problem=f"{ref} has no pad on {rail['net']}")
    out = dict(pk)
    out.update(l_nh=round(e["l_contact_nh"] / n, 4), contacts=n, l_contact_nh=e["l_contact_nh"], ref=ref,
               source=f"{e['source_short']} ({e['basis']}): {e['l_contact_nh']:g} nH per contact, {n} contacts of {ref} "
                      f"on {rail['net']} in parallel, mutual inductance ignored; openpcbsi/connectors.toml [{name}]")
    return out
