"""MF0: fabricator capability profiles for the manufacturing review (`openpcbsi dfm`).

A profile is a TOML file (openpcbsi/fabs/jlcpcb.toml is the exemplar) with:

  [published]  the fabricator's own limits, from its capability pages. Each value carries the page,
               the page's own words, what it measures, and how certain that reading is:
                 stated       the page says what it measures (a rule may fail a board with it)
                 interpreted  the profile had to choose a reading; a rule may warn, never fail
                 chosen       the board owner chose the reading (named in the note); a rule may fail
                 confirmed    the fabricator answered the question (note says who and when)
               and how it is used: limit (judged), order (the order checklist), input, record.
  [standard]   figures of a published industry standard (IPC), not of this fabricator;
  [guidance]   the fabricator's design articles (not capability pages): predictions, never limits;
  [assumed]    typical figures that neither states. Only the ranking models use these.

`resolve()` picks the limits that apply to one board (layer count, copper weight per layer, mask
colour, service, IPC class) and keeps where each came from, so every finding names its limit's origin.

Selectors. An entry that differs by service, mask colour or IPC class is a table of branches instead
of one value: `[published.drill.via_hole_min_mm.web]` and `[published.drill.via_hole_min_mm.custom]`,
each a full entry with its own page and quote. A branch may branch again (service, then colour). The
branch taken is the first that names the board's service (`[dfm] service`, else the profile's
`[fab] default_service`), its mask colour (`[dfm] mask_color`) or its class (`class2`, `class3` from
`[dfm] ipc_class`); else `default`, `other` or `others`; else the profile publishes no figure for this
board. Table rows (track, annular ring) filter instead: `services = [...]`, `side = "outer"|"inner"`,
`ipc_class = [...]`, and `copper = "start"` for rows by start copper (the outer layers' plating,
`[published.copper] outer_plating_oz`, is taken off the finished copper to find the row).

Sources. A `page` is a key of `[fab.pages]` (a web page) or of `[fab.documents]` (a document: title,
date, file, sha256), in which case `doc_page` gives the page number. `fab-check` reads a document from
a local copy (`OPENPCBSI_FAB_DOCS`, a list of folders) and checks its hash; a document that is not here
leaves its quotes unverified, not missing.
"""
import hashlib
import os
import tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
OZ_MM = 0.035          # finished copper thickness of 1 oz/ft2
META = ("page", "quote", "measurand", "certainty", "use", "note", "conflict", "doc_page", "recommended")
TABLES = ("part_spacing", "chip_spacing", "land_pattern", "courtyard_gap", "part_to_edge", "connector_spacing")   # one page and quote per table
SELECT_DEFAULT = ("default", "other", "others")


def is_entry(x):
    """A leaf entry: an inline table with a value, or a bare value."""
    return not isinstance(x, dict) or "value" in x


def pick(x, sel):
    """Follow the selector branches of an entry: (leaf, [branch keys]); (None, path) when no branch fits."""
    path = []
    while isinstance(x, dict) and "value" not in x:
        keys = {str(k).lower(): k for k in x}
        k = next((keys[s] for s in sel if s in keys), None) or next((keys[d] for d in SELECT_DEFAULT if d in keys), None)
        if k is None:
            return None, path
        path.append(str(k))
        x = x[k]
    return x, path


def leaves(x, path=()):
    """Every leaf of an entry with its branch path."""
    if is_entry(x):
        yield path, x
        return
    for k, v in x.items():
        yield from leaves(v, path + (str(k),))


def load(name_or_path):
    """A profile by file path, or by name from openpcbsi/fabs/<name>.toml."""
    path = name_or_path if os.path.exists(name_or_path) else os.path.join(HERE, "fabs", name_or_path + ".toml")
    if not os.path.exists(path):
        have = sorted(f[:-5] for f in os.listdir(os.path.join(HERE, "fabs")) if f.endswith(".toml"))
        raise FileNotFoundError(f"no fabricator profile '{name_or_path}' (a file path, or one of: {', '.join(have)})")
    raw = open(path, "rb").read()
    prof = tomllib.loads(raw.decode())
    prof["_path"], prof["_hash"] = path, hashlib.sha256(raw).hexdigest()[:12]
    return prof


def split(x):
    """(value, meta) of a profile entry: an inline table {value, page, quote, ...} or a bare value."""
    if isinstance(x, dict) and "value" in x:
        return x["value"], {k: x[k] for k in META if k in x}
    return x, {}


def sources(prof):
    """Every source key a quote may name: web pages and documents."""
    f = prof.get("fab", {})
    return set(f.get("pages", {})) | set(f.get("documents", {}))


def lint(prof):
    """Problems of a profile: every published value needs a page, the page's words and a measurand; a
    document quote needs its page number; branch keys must be services, colours, classes or a default."""
    out = []
    srcs = sources(prof)
    docs = prof.get("fab", {}).get("documents", {})
    services = [s.lower() for s in prof.get("fab", {}).get("services", [])]

    def src_ok(where, it):
        if it.get("page") and it["page"] not in srcs:
            out.append(f"{where}: page '{it['page']}' is not in [fab.pages] or [fab.documents]")
        if it.get("page") in docs and not it.get("doc_page"):
            out.append(f"{where}: a quote from document '{it['page']}' without its doc_page")
    for key, d in docs.items():
        for k in ("title", "date", "sha256", "file"):
            if not d.get(k):
                out.append(f"fab.documents.{key}: no {k}")
    for sec, body in prof.get("published", {}).items():
        items = body if isinstance(body, list) else [body]
        for i, it in enumerate(items):
            if isinstance(body, list) or sec in TABLES:          # tables: one page and quote per row
                for k in ("page", "quote"):
                    if not it.get(k):
                        out.append(f"published.{sec}[{i}]: no {k}")
                src_ok(f"published.{sec}[{i}]", it)
                for s in it.get("services", []) or []:
                    if services and s.lower() not in services:
                        out.append(f"published.{sec}[{i}]: service '{s}' is not in [fab] services")
                continue
            for key, v in it.items():
                for path, leaf in leaves(v):
                    where = f"published.{sec}.{key}" + "".join(f".{p}" for p in path)
                    for p in path:
                        if not (p.lower() in services or p.lower() in SELECT_DEFAULT or p.lower() in ("class1", "class2", "class3")
                                or p.lower() in COLOURS):
                            out.append(f"{where}: branch '{p}' is not a service, mask colour, IPC class or default")
                    val, meta = split(leaf)
                    if not meta:
                        out.append(f"{where}: a bare value (no page, quote, measurand)")
                        continue
                    for k in ("page", "quote", "measurand"):
                        if not meta.get(k):
                            out.append(f"{where}: no {k}")
                    src_ok(where, meta)
                    if meta.get("certainty", "stated") not in ("stated", "interpreted", "chosen", "confirmed"):
                        out.append(f"{where}: certainty '{meta['certainty']}'")
                    if meta.get("certainty") in ("interpreted", "chosen", "confirmed") and not meta.get("note"):
                        out.append(f"{where}: {meta['certainty']} without a note saying how")
    return out


COLOURS = ("green", "red", "blue", "black", "white", "yellow", "purple", "matte green", "matte black")


class Fab:
    """Limits for one board: `fab["mask_web_mm"]` is the value, `fab.src("mask_web_mm")` its origin."""

    def __init__(self, prof):
        self.name = prof.get("fab", {}).get("name", "?")
        self.retrieved = prof.get("fab", {}).get("retrieved")
        self.verified = prof.get("fab", {}).get("verified")
        self.pages = prof.get("fab", {}).get("pages", {})
        self.documents = prof.get("fab", {}).get("documents", {})
        self.sources = (sorted(set(self.pages.values())) + [f"{d['title']} ({d['date']})" for d in self.documents.values()]
                        or prof.get("fab", {}).get("sources", []))
        self.service = self.ipc_class = None
        self.services = prof.get("fab", {}).get("services", [])
        self.path, self.hash = prof.get("_path"), prof.get("_hash")
        self.limits = {}       # key -> {"value", "source": published | standard | guidance | assumed | config, meta...}
        self.notes = []
        self.read = set()      # keys a check has looked up
        self.judged_by = {}    # key -> checks that compared geometry with it

    def set(self, key, value, source, note="", meta=None):
        if value is not None:
            e = {"value": value, "source": source, "note": note}
            m = dict(meta or {})
            if m.get("note"):
                e["note"] = (note + "; " if note else "") + m.pop("note")
            if m.get("page") in self.pages:
                m["url"] = self.pages[m["page"]]
            elif m.get("page") in self.documents:
                d = self.documents[m["page"]]
                m["url"] = f"{d['title']} ({d['date']})" + (f", p. {m['doc_page']}" if m.get("doc_page") else "")
                m["document"] = d["date"]
            e.update(m)
            e.setdefault("certainty", "stated" if source in ("published", "standard", "config") else None)
            e.setdefault("use", "limit")
            self.limits[key] = e

    def __getitem__(self, key):
        self.read.add(key)
        return self.limits[key]["value"]

    def get(self, key, default=None):
        if key in self.limits:
            self.read.add(key)
            return self.limits[key]["value"]
        return default

    def judge(self, key, check):
        """The value of a limit a rule compares geometry with (None if the profile has none); records
        that `check` judged it."""
        if key not in self.limits or not self.judged(key):
            return None
        self.read.add(key)
        self.judged_by.setdefault(key, set()).add(check)
        return self.limits[key]["value"]

    def layer_key(self, key, layer):
        """`key@layer` where that layer's copper weight gives it its own limit, else `key`."""
        k = f"{key}@{layer}"
        return k if k in self.limits else key

    def judged(self, key):
        """A limit a rule check may judge with: published, standard or set in the board config."""
        return key in self.limits and self.limits[key]["source"] in ("published", "standard", "config")

    def certainty(self, key):
        return self.limits.get(key, {}).get("certainty") or "stated"

    def severity(self, key, sev):
        """A fail on a limit whose reading the profile had to interpret is a warning: the fabricator
        has not said what the figure measures."""
        if sev == "error" and self.certainty(key) == "interpreted":
            return "warning"
        return sev

    def src(self, key):
        """How a finding names its limit: its origin, and how its reading was settled when the page
        does not say."""
        e = self.limits.get(key, {})
        s = e.get("source")
        base = {"published": f"{self.name} published", "standard": "industry standard", "guidance": f"{self.name} guidance",
                "assumed": f"assumed, not published by {self.name}", "config": "board config"}.get(s, "default")
        if s in ("published", "guidance") and e.get("document"):
            base += f" ({self.documents.get(e.get('page'), {}).get('short') or e.get('page')}, {e['document']})"
        if e.get("recommended"):
            base += ", recommended"
        c = e.get("certainty")
        if s == "published" and c == "interpreted":
            base += f" (reading interpreted, not stated: {e.get('note', '')})"
        elif s == "published" and c == "chosen":
            base += f" (reading chosen by the board owner: {e.get('measurand', '').replace('_', ' ')})"
        return base

    def describe(self):
        out = []
        for k, v in self.limits.items():
            d = dict(key=k, used=k in self.read, judged_by=sorted(self.judged_by.get(k, ())), **v)
            out.append(d)
        return {"name": self.name, "retrieved": self.retrieved, "sources": self.sources, "pages": self.pages,
                "documents": self.documents, "service": self.service, "ipc_class": self.ipc_class,
                "profile": self.path, "profile_hash": self.hash, "notes": self.notes, "limits": out}

    def not_judged(self):
        """Published and standard limits (use = limit) that no check compared geometry with."""
        return sorted(k for k, v in self.limits.items() if v["source"] in ("published", "standard")
                      and v.get("use", "limit") == "limit" and k not in self.judged_by)


def _row(rows, n, oz, side=None, service=None, cls=None, plating=0.0):
    """The row of a by-layer-count, by-copper-weight table that applies; (row, note). Rows may be limited to
    services, to outer or inner layers and to IPC classes; rows by start copper (`copper = "start"`) are
    found from the finished copper less the outer layers' plating."""
    rows = [r for r in rows if r["layers"][0] <= n <= r["layers"][1]
            and (not r.get("services") or (service or "").lower() in [s.lower() for s in r["services"]])
            and (not r.get("side") or side is None or r["side"] == side)
            and (not r.get("ipc_class") or cls in r["ipc_class"])]
    if not rows:
        return None, None
    start = rows[0].get("copper") == "start"
    oz_f = oz
    if start and side == "outer" and plating:
        oz = max(oz - plating, 0.0)
    basis = (f"{oz_f:.2f} oz finished, {oz:.2f} oz start copper ({plating:g} oz plated on the outer layers)" if start and side == "outer" and plating
             else f"{oz:.2f} oz {'start ' if start else ''}copper")
    # a row without `oz` holds for any copper weight
    fit = sorted((r for r in rows if r.get("oz", 1e9) >= oz - 0.15), key=lambda r: r.get("oz", 1e9))
    if fit:
        note = basis if start else None
        if "oz" in fit[0] and fit[0]["oz"] > oz + 0.15:
            note = (f"{basis} has no row for {n} layers; the {fit[0]['oz']:g} oz row is used (heavier copper needs "
                    f"the wider figure, so this is the strict side)")
        return fit[0], note
    row = max(rows, key=lambda r: r.get("oz", 1e9))
    return row, f"{basis} is heavier than any row for {n} layers; the {row['oz']:g} oz row is used"


def _rowmeta(row, measurand):
    m = {"page": row.get("page"), "quote": row.get("quote"), "measurand": measurand} if row.get("quote") else {}
    for k in ("doc_page", "certainty", "note", "conflict"):
        if row.get(k) is not None and m:
            m[k] = row[k]
    return m


def _plating(prof):
    v = prof.get("published", {}).get("copper", {}).get("outer_plating_oz")
    return float(split(v)[0]) if v is not None else 0.0


def layer_rows(prof, board, service=None, cls=None):
    """Per copper layer: its copper weight (oz) and the track and annular-ring rows that apply to it."""
    pub = prof.get("published", {})
    n = len(board.layers)
    out = {}
    plating = _plating(prof)
    last = len(board.stack.copper) - 1
    for k, c in enumerate(board.stack.copper):
        oz = c["t"] / OZ_MM if c.get("t") else 1.0
        side = "outer" if k in (0, last) else "inner"
        tr, tnote = _row(pub.get("track", []), n, oz, side, service, cls, plating)
        ring, rnote = _row(pub.get("pth_ring", []), n, oz, side, service, cls, plating)
        out[c["name"]] = {"oz": round(oz, 2), "t_um": round(c["t"] * 1000, 1), "track": tr, "track_note": tnote,
                          "ring": ring, "ring_note": rnote, "side": side}
    return out


def selection(prof, cfg):
    """(service, IPC class, selector values) for a board config: the branch keys `pick` looks for."""
    d = cfg["dfm"]
    f = prof.get("fab", {})
    services = [s.lower() for s in f.get("services", [])]
    svc = str(d.get("service") or "").lower()
    if svc and services and svc not in services:
        raise ValueError(f"[dfm] service = {svc!r}: {f.get('name', 'the profile')} has the services {', '.join(services)}")
    if not svc:
        asm = str(d.get("assembly_service") or "").lower()
        svc = asm if asm in services else str(f.get("default_service") or (services[0] if services else "")).lower()
    try:
        cls = int(d.get("ipc_class") or 2)
    except (TypeError, ValueError):
        raise ValueError(f"[dfm] ipc_class = {d.get('ipc_class')!r}: give 1, 2 or 3")
    if cls not in (1, 2, 3):
        raise ValueError(f"[dfm] ipc_class = {cls}: give 1, 2 or 3")
    colour = str(d.get("mask_color", "green")).lower()
    return svc, cls, [x for x in (svc, colour, f"class{cls}") if x]


def resolve(prof, board, cfg):
    """The limits that apply to this board. `[dfm.fab_limits]` in the board config overrides any key.
    Copper-weight limits are kept per layer (`fab.per_layer`); the board-wide key holds the outer
    layer's value. Entries that branch by service, mask colour or IPC class take the board's branch."""
    fab = Fab(prof)
    pub, std, asm = prof.get("published", {}), prof.get("standard", {}), prof.get("assumed", {})
    d = cfg["dfm"]
    n = len(board.layers)
    svc, cls, sel = selection(prof, cfg)
    fab.service, fab.ipc_class = svc or None, cls
    svc_note = f"{svc} service" if svc else ""
    for k, v in (prof.get("fab", {}).get("service_names") or {}).items():
        if k.lower() == svc:
            svc_note = v
    fab.service_name = svc_note

    def put(sec, k, key=None, note="", source="published"):
        e = (pub if source == "published" else prof.get(source, {})).get(sec, {}).get(k)
        if e is None:
            return False
        leaf, path = pick(e, sel)
        if leaf is None:
            fab.notes.append(f"{sec}.{k}: {fab.name} publishes no figure for {' / '.join(sel)} (branches {', '.join(map(str, e))})")
            return False
        v, meta = split(leaf)
        how = "/".join(path)
        fab.set(key or k, v, source, "; ".join(x for x in (note, how) if x), meta)
        return True

    oz = board.stack.copper[0]["t"] / OZ_MM if board.stack.copper else 1.0
    what = f"{n} layers, {board.stack.copper[0]['t'] * 1000:.0f} um outer copper" if board.stack.copper else f"{n} layers"
    if svc_note:
        what += f", {svc_note}"
    plating = _plating(prof)
    put("copper", "outer_plating_oz", note="the outer layers' start copper is their finished copper less this")
    # per layer: the copper weight of each layer picks its own row (inner layers are often 0.5 oz)
    fab.per_layer = layer_rows(prof, board, svc, cls) if board.stack.copper else {}
    for ln, r in fab.per_layer.items():
        for k in ("track_note", "ring_note"):
            if r[k]:
                fab.notes.append(f"{ln} ({r['t_um']:g} um): {r[k]}")
    row, note = _row(pub.get("track", []), n, oz, "outer", svc, cls, plating)
    if row:
        fab.set("track_width_mm", row["width_mm"], "published", what + (f" ({note})" if note else ""), _rowmeta(row, "track_width"))
        fab.set("track_space_mm", row["space_mm"], "published", what + (f" ({note})" if note else ""), _rowmeta(row, "copper_gap"))
        fab.set("bga_track_mm", row.get("bga_mm"), "published", "width and spacing accepted locally in a BGA fan-out",
                _rowmeta(row, "track_width"))
        # a layer whose own copper weight (or side) picks another row gets its own keys (key@layer)
        for ln, r in fab.per_layer.items():
            tr = r["track"]
            if tr and tr is not row:
                lw = f"{ln}, {r['t_um']:g} um copper" + (f" ({r['track_note']})" if r["track_note"] else "")
                fab.set(f"track_width_mm@{ln}", tr["width_mm"], "published", lw, _rowmeta(tr, "track_width"))
                fab.set(f"track_space_mm@{ln}", tr["space_mm"], "published", lw, _rowmeta(tr, "copper_gap"))
    else:
        fab.notes.append(f"the profile has no track row for {n} layers{', ' + svc_note if svc_note else ''}: track width and spacing are not judged")
    put("etch", "same_net_spacing_mm", note="between tracks of one net")
    put("etch", "track_tolerance_pct", note="finished width; recorded, not judged")
    for k in ("via_hole_min_mm", "via_diameter_min_mm", "npth_min_mm", "drill_max_mm", "via_hole_spacing_mm", "pad_hole_spacing_mm",
              "castellated_hole_min_mm", "castellated_spacing_mm", "aspect_ratio_max", "microvia_aspect_ratio_max", "hole_to_edge_mm",
              "hole_density_per_in2", "backdrill_to_copper_mm", "backdrill_oversize_mm", "drill_tolerance_mm", "hole_position_tolerance_mm",
              "plated_slot_min_mm"):
        put("drill", k, note=what if k in ("aspect_ratio_max", "hole_density_per_in2") else "")
    if not put("drill", "via_ring_min_mm") and "via_diameter_over_hole_mm" in pub.get("drill", {}):
        leaf, _ = pick(pub["drill"]["via_diameter_over_hole_mm"], sel)
        if leaf is not None:
            v, meta = split(leaf)
            fab.set("via_ring_min_mm", v / 2, "published", f"via diameter at least {v:g} mm larger than its hole", dict(meta, measurand="via_ring"))
    if "plated_slot_min_mm" not in fab.limits:
        put("drill", "plated_slot_min_2l_mm" if n <= 2 else "plated_slot_min_ml_mm", "plated_slot_min_mm", what)
    ring, rnote = _row(pub.get("pth_ring", []), n, oz, "outer", svc, cls, plating)
    if ring:
        fab.set("pth_ring_min_mm", ring["min_mm"], "published", what + ", absolute minimum", _rowmeta(ring, "annular_ring"))
        fab.set("pth_ring_rec_mm", ring.get("recommended_mm"), "published", what + ", recommended", _rowmeta(ring, "annular_ring"))
    for k in ("via_hole_to_copper_mm", "pth_hole_to_copper_mm", "npth_hole_to_copper_mm", "inner_via_hole_to_copper_mm",
              "inner_pth_hole_to_copper_mm", "inner_npth_hole_to_copper_mm", "pad_to_track_mm", "copper_to_edge_mm", "copper_to_vcut_mm"):
        put("clearance", k)
    if n >= 3:
        put("clearance", "bga_pad_to_track_mm")
    for k in ("thickness_min_mm", "thickness_max_mm", "thickness_options_mm", "max_layers", "layer_counts", "max_area_mm2", "min_size_mm",
              "blind_buried", "ipc_classes", "max_plated_slots", "max_cutouts", "tenting", "impedance_tolerance_pct"):
        put("board", k, note=svc_note)
    rows = [r for r in pub.get("board_size", []) if r["layers"][0] <= n <= r["layers"][1]
            and (not r.get("services") or svc in [s.lower() for s in r["services"]])]
    if rows:
        r = rows[0]
        fab.set("max_size_mm", r["max_mm"], "published", f"{n} layers" + (f", {svc_note}" if svc_note else ""), _rowmeta(r, "board_size"))
    vc = pub.get("via_cover", {})
    if "filled_default_from_layers" in vc:
        v, meta = split(pick(vc["filled_default_from_layers"], sel)[0])
        fab.set("via_cover", "filled" if n >= v else "tented", "published",
                f"epoxy filled and capped is the default from {v} layers; this board has {n}", dict(meta, use="order"))
    elif "default" in vc:
        put("via_cover", "default", "via_cover")
    for k in ("filled_order_note", "filled_via_min_mm", "filled_via_max_mm", "plugged_via_max_mm", "plugged_to_opening_mm"):
        put("via_cover", k)
    m = pub.get("mask", {})
    colour = str(d.get("mask_color", "green")).lower()
    dark_v = split(m.get("dark_colors", []))[0] or []
    dark = colour in [x.lower() for x in dark_v]
    put("mask", "web_mm", "mask_web_mm", f"{colour} mask")
    if oz >= 1.5 and "pad_spacing_2oz_mm" in m:
        put("mask", "pad_spacing_2oz_mm", "mask_pad_spacing_mm", "2 oz copper, any colour")
    elif "pad_spacing_1oz_mm" in m:
        put("mask", "pad_spacing_1oz_dark_mm" if dark else "pad_spacing_1oz_mm", "mask_pad_spacing_mm", f"1 oz copper, {colour} mask")
    put("mask", "expansion_mm", "mask_expansion_mm", "the expansion the fabricator says it plots")
    put("mask", "opening_to_track_mm", "mask_to_track_mm")
    put("mask", "registration_mm", "mask_registration_mm", "recorded")
    for k in ("smd_pad_to_pad_mm", "smd_pad_min_mm"):
        put("pads", k)
    for k in ("line_min_mm", "text_height_min_mm", "to_pad_mm", "over_holes"):
        put("silk", k, f"silk_{k}")
    a = pub.get("assembly", {})
    service = svc or str(d.get("assembly_service", "standard")).lower()
    sv = svc_note or f"{service} assembly service"
    fab.service_name = sv
    for new, legacy in (("reflow_peak_c", f"reflow_peak_{service}_c"), ("min_package", f"min_package_{service}"),
                        ("pin_pitch_mm", f"pin_pitch_{service}_mm"), ("bga_pitch_mm", f"bga_pitch_{service}_mm"),
                        ("double_sided", f"double_sided_{service}"), ("fiducials_required", f"fiducials_{service}"),
                        ("rails_required", f"rails_{service}")):
        if not put("assembly", new, note=sv):
            put("assembly", legacy, new, sv)
    put("assembly", "reflow_peak_tol_c", note="recorded only")
    for k in ("max_tht_parts", "min_pad_mm", "part_to_edge_mm", "bga_one_pitch", "fiducial_diameter_mm", "fiducial_to_edge_mm",
              "fiducial_mask_ratio", "fiducial_count_min", "local_fiducials_pitch_mm", "dnp_no_paste", "part_to_hole_wall_mm",
              "part_to_ring_mm", "one_side_leadless"):
        put("assembly", k, note=sv)
    put("stencil", "thickness_mm", "stencil_thickness_mm", "standard thicknesses; the fabricator chooses")
    put("stencil", "engineer_chooses", "stencil_engineer_chooses")
    put("stencil", "aperture_min_mm", "stencil_aperture_min_mm")
    for tab in TABLES:
        ps = pub.get(tab, {})
        if not ps or (ps.get("services") and svc not in [s.lower() for s in ps["services"]]):
            continue
        body = {k: ps[k] for k in ("classes", "matrix", "rows", "default", "note_rows", "unit") if k in ps}
        fab.set(tab, body, "published", "recommended minimum" if ps.get("recommended", True) else "",
                {"page": ps.get("page"), "quote": ps.get("quote"), "measurand": ps.get("measurand", tab), "doc_page": ps.get("doc_page"),
                 "recommended": ps.get("recommended", True)})
    for k, e in pub.get("order", {}).items():
        leaf, path = pick(e, sel)
        if leaf is not None:
            v, meta = split(leaf)
            fab.set(f"order:{k}", v, "published", "/".join(path), dict(meta, use="order"))
    fab.set("stencil_area_ratio_min", std.get("stencil", {}).get("area_ratio_min"), "standard", "IPC-7525")
    fab.set("stencil_aspect_ratio_min", std.get("stencil", {}).get("aspect_ratio_min"), "standard", "IPC-7525")
    g = prof.get("guidance", {}).get("stencil")
    if g:
        fab.set("stencil_guide", g, "guidance", "thickness the fabricator's article gives per package and pitch",
                {"page": g.get("page"), "quote": g.get("quote"), "measurand": "stencil_thickness", "use": "input",
                 "conflict": g.get("conflict")})
    for k, e in prof.get("guidance", {}).items():          # other guidance figures: shown with the rankings, never judged
        if k == "stencil":
            continue
        leaf, path = pick(e, sel)
        if leaf is not None:
            v, meta = split(leaf)
            fab.set(f"guide:{k}", v, "guidance", "/".join(path), meta)
    fab.set("etch_factor", asm.get("etch", {}).get("etch_factor"), "assumed", "recorded only")
    fab.set("etchant", asm.get("etch", {}).get("etchant"), "assumed", "recorded only")
    fab.set("oven", asm.get("assembly", {}).get("oven"), "assumed", "recorded only")
    fab.set("h_w_m2k", asm.get("assembly", {}).get("h_w_m2k"), "assumed", "ranking models only")
    for k, v in prof.get("notes", {}).items():
        fab.notes.append(f"{k}: {v}")
    for k, e in fab.limits.items():
        if e.get("conflict"):
            fab.notes.append(f"{k}: {fab.name}'s sources disagree: {e['conflict']}")
    for k, v in (d.get("fab_limits") or {}).items():
        fab.set(k, v, "config", "set in [dfm.fab_limits] of the board config")
    for e in fab.limits.values():                  # assumed and guidance figures are never judged limits
        if e["source"] in ("assumed", "guidance") and e.get("use", "limit") == "limit":
            e["use"] = "input"
    return fab


# ------------------------------------------------------------------------------------------------
# freshness: are the quoted figures still on the fabricator's pages?

STALE_DAYS = 180       # a profile read longer ago than this is reported as a warning by the review


def _quotes(prof):
    """Every (where, page key, quote, document page) of a profile: published values, guidance and notes that cite a page."""
    out = []

    def walk(x, where):
        if isinstance(x, dict):
            if isinstance(x.get("quote"), str) and x.get("page"):
                out.append((where, x["page"], x["quote"], x.get("doc_page")))
            for qk in [k for k in x if k.endswith("_quote") and isinstance(x[k], str)]:
                pk = qk[:-len("_quote")] + "_page"
                out.append((f"{where}.{qk}", x.get(pk) or x.get("page"), x[qk], x.get(qk[:-len("_quote")] + "_doc_page") or x.get("doc_page")))
            for k, v in x.items():
                walk(v, f"{where}.{k}" if where else k)
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{where}[{i}]")
    walk(prof, "")
    return [q for q in out if q[1]]


def _norm(x):
    import html
    import re
    x = html.unescape(re.sub(r"<[^>]+>", " ", x))
    for a, b in (("\u2013", "-"), ("\u2014", "-"), ("\u00a0", " "), ("\u00b1", "+/-"), ("\u2009", " "), ("\u2019", "'"),
                 ("\uff08", "("), ("\uff09", ")"), ("\u2265", ">="), ("\u2267", ">="), ("\u200b", ""), ("\u00ad", ""),
                 ("\u201c", '"'), ("\u201d", '"'), ("\u2018", "'"), ("\u2033", '"')):
        x = x.replace(a, b)
    return re.sub(r"\s+", " ", x).lower()


def find_quote(page_text, quote):
    """How a quote appears in a page's text: "exact", "spacing" (only white space differs), "label+value"
    (a "label: value" quote whose value follows its label within a table row), "parts" (a quote the
    profile joined from several places with "; " or "...", each part found), or None. A trailing
    column label in parentheses that is not on the page ("(Standard PCBA)") is the profile's note of
    the table column and is not looked for."""
    import re
    how = _find_one(page_text, quote)
    if how:
        return how
    parts = [p.strip() for p in re.split(r";\s+|\s+\.\.\.\s+", quote) if p.strip()]
    if len(parts) > 1 and all(_find_one(page_text, p) for p in parts):
        return "parts"
    return None


def _find_one(page_text, quote):
    import re
    x = _norm(page_text)
    for q in (_norm(quote), _norm(re.sub(r"\s*\([^()]*\)\s*$", "", quote))):
        how = _match(x, q)
        if how:
            return how
    return None


def _match(x, q):
    import re
    if not q.strip():
        return None
    if q in x:
        return "exact"
    squash = lambda s: re.sub(r"\s+", "", s)
    if squash(q) in squash(x):
        return "spacing"
    if ":" in q:
        lab, val = q.split(":", 1)
        lab, val = lab.strip(), squash(val)
        for m in re.finditer(re.escape(lab), x):
            if val and val in squash(x[m.end():m.end() + 400]):
                return "label+value"
    return None


def check_pages(name_or_path, fetch=None, timeout=60):
    """Fetch every page a profile cites and look for each quote on it. Returns {name, retrieved, pages:
    {key: {url, error}}, quotes: [{where, page, quote, found}], missing}. `fetch(url) -> text` may be
    given (tests); by default the page is read over HTTPS with a generic client name."""
    import urllib.request
    prof = load(name_or_path)
    pages = prof.get("fab", {}).get("pages", {})

    class _HttpsOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not str(newurl).lower().startswith("https://"):
                raise ValueError(f"redirected to {newurl}: only https:// pages are read")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    # a profile is a file from someone else: only https:// is fetched (never file://, ftp:// or plain
    # http://), redirects included, and no other URL handler is installed
    opener = urllib.request.OpenerDirector()
    for h in (urllib.request.HTTPSHandler(), _HttpsOnly(), urllib.request.HTTPErrorProcessor(), urllib.request.HTTPDefaultErrorHandler()):
        opener.add_handler(h)

    def get(url):
        if not str(url).lower().startswith("https://"):
            raise ValueError(f"{url}: only https:// pages are read")
        req = urllib.request.Request(url, headers={"User-Agent": "openpcbsi-fab-check"})
        with opener.open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    fetch = fetch or get
    texts, status = {}, {}
    for key, url in pages.items():
        try:
            texts[key] = fetch(url)
            status[key] = {"url": url, "error": None}
        except Exception as e:
            status[key] = {"url": url, "error": str(e)[:200]}
    docs = prof.get("fab", {}).get("documents", {})
    doc_text = {}
    for key, dd in docs.items():
        path = find_document(dd)
        if path is None:
            status[key] = {"url": f"document: {dd.get('title')} ({dd.get('date')})", "error": None,
                           "unavailable": f"no local copy of {dd.get('file')} (set OPENPCBSI_FAB_DOCS to the folder that holds it)"}
            continue
        got = hashlib.sha256(open(path, "rb").read()).hexdigest()
        if got != dd.get("sha256"):
            status[key] = {"url": path, "error": f"SHA-256 {got[:16]}... is not the profile's {str(dd.get('sha256'))[:16]}...: another edition"}
            continue
        status[key] = {"url": path, "error": None}
        doc_text[key] = path
    res = []
    for where, page, quote, dp in _quotes(prof):
        if page in docs:
            if page not in doc_text:
                res.append({"where": where, "page": page, "quote": quote, "found": None, "unverified": True,
                            "note": status.get(page, {}).get("unavailable") or status.get(page, {}).get("error") or "document not read"})
                continue
            key = (page, dp)
            if key not in texts:
                texts[key] = pdf_text(doc_text[page], dp)
            res.append({"where": where, "page": page, "doc_page": dp, "quote": quote, "found": find_quote(texts[key], quote)})
            continue
        if page not in texts:
            res.append({"where": where, "page": page, "quote": quote, "found": None,
                        "note": "page not read" if page in pages else f"page key '{page}' is not in [fab.pages]"})
            continue
        res.append({"where": where, "page": page, "quote": quote, "found": find_quote(texts[page], quote)})
    unverified = [r for r in res if r.get("unverified") and not status.get(r["page"], {}).get("error")]
    return {"name": prof.get("fab", {}).get("name"), "retrieved": prof.get("fab", {}).get("retrieved"), "pages": status,
            "quotes": res, "unverified": unverified, "missing": [r for r in res if not r["found"] and r not in unverified]}


def find_document(d):
    """The local copy of a profile's document: in a folder of OPENPCBSI_FAB_DOCS (os.pathsep-separated)."""
    env = os.environ.get("OPENPCBSI_FAB_DOCS", "")
    # a value that is a folder is one folder (a path may hold the separator, as gvfs mounts do)
    for folder in ([env] if os.path.isdir(env) else [x for x in env.split(os.pathsep) if x]):
        p = os.path.join(folder, d.get("file") or "")
        if d.get("file") and os.path.isfile(p):
            return p
    return None


def pdf_text(path, page=None):
    """The text of a PDF (one page, or all), by pdftotext; empty when it cannot be read."""
    import subprocess
    cmd = ["pdftotext", "-layout"] + (["-f", str(page), "-l", str(page)] if page else []) + [path, "-"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def age_days(retrieved, today=None):
    import datetime
    try:
        d = datetime.date.fromisoformat(str(retrieved))
    except ValueError:
        return None
    return ((today or datetime.date.today()) - d).days
