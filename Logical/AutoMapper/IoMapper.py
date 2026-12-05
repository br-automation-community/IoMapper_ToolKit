#!/usr/bin/env python3
"""
(*********************************************************************************
* Copyright: B&R Industrial Automation
* Author : Reshmin
* Description : Python code for auto-generating global varable and mapping it to 
*               physical io
* 
 *********************************************************************************)
"""
import argparse, csv, fnmatch, hashlib, os, re, shutil, sys, time
from collections import OrderedDict, defaultdict

# backup folder is named after this script file: IoMapper.py -> _IoMapper_backup
BACKUP_DIR = "_%s_backup" % re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(os.path.basename(os.path.abspath(__file__)))[0]).strip("_")


# ======================================================================================
# Spec / catalog file parser  
# ======================================================================================
class Section:
    def __init__(self, name, arg):
        self.name, self.arg, self.kv = name, arg, OrderedDict()
    def get(self, key, default=None):
        v = self.kv.get(key)
        return v[-1] if v else default
    def all(self, key):
        return list(self.kv.get(key, []))
    def flag(self, key, default=False):
        v = self.get(key)
        return default if v is None else v.strip().lower() in ("1", "yes", "true", "on")

def parse_text_sections(text):
    secs, cur = [], None
    for n, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"\s+#.*$", "", raw.strip())
        if not line or line[0] in "#;":
            continue
        m = re.match(r"^\[([A-Za-z_]+)(?:\s+([^\]]+))?\]$", line)
        if m:
            cur = Section(m.group(1).lower(), (m.group(2) or "").strip()); secs.append(cur); continue
        if "=" in line:
            if cur is None:                     # settings above the first [heading] belong to [project]
                cur = Section("project", ""); secs.append(cur)
            k, v = line.split("=", 1)
            cur.kv.setdefault(k.strip().lower(), []).append(v.strip().strip('"'))
        else:
            raise SystemExit("spec line %d not understood: %r\n  (every line must be  key = value,  a [section] heading, or a # comment)"
                             % (n, raw.strip()))
    return secs

def read_text(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8")          # BOM char (if any) is kept in the string

def write_text(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))

# ======================================================================================
# Project discovery
# ======================================================================================
class Project:
    pass

def discover(root, config=None, cpu=None):
    phys = os.path.join(root, "Physical")
    if not os.path.isdir(phys):
        raise SystemExit("no Physical folder under %s - is this an Automation Studio project?" % root)
    cands = []
    for cfg in sorted(os.listdir(phys)):
        d = os.path.join(phys, cfg)
        if not os.path.isfile(os.path.join(d, "Hardware.hw")):
            continue
        for sub in sorted(os.listdir(d)):
            if os.path.isfile(os.path.join(d, sub, "Cpu.pkg")):
                cands.append((cfg, sub))
    if config: cands = [c for c in cands if c[0] == config]
    if cpu:    cands = [c for c in cands if c[1] == cpu]
    if len(cands) != 1:
        raise SystemExit("choose configuration/cpu in the spec ([project] config=, cpu=); found: %s" % cands)
    cfg, sub = cands[0]
    p = Project()
    p.root, p.config, p.cpu = root, cfg, sub
    p.hw = os.path.join(phys, cfg, "Hardware.hw")
    p.hwl = os.path.join(phys, cfg, "Hardware.hwl")
    p.iom = os.path.join(phys, cfg, sub, "IoMap.iom")
    p.chancfg = os.path.join(root, "Temp", "Objects", cfg, sub, "ChannelConfiguration.xml")
    p.logical = os.path.join(root, "Logical")
    return p

def rel(p, path):
    return os.path.relpath(path, p.root)

# ======================================================================================
# 3. Hardware.hw 
# ======================================================================================
ATTR = re.compile(r'(\w+)="([^"]*)"')

class HwFile:
    def __init__(self, text):
        self.eol = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(self.eol)
        self.head, chunks, self.foot = [], [], []
        cur, state = None, "head"
        for ln in lines:
            if ln.startswith("  <Module "):
                state = "mods"
                if ln.rstrip().endswith("/>"):
                    chunks.append([ln]); cur = None
                else:
                    cur = [ln]
                continue
            if cur is not None:
                cur.append(ln)
                if ln == "  </Module>":
                    chunks.append(cur); cur = None
                continue
            (self.head if state == "head" else self.foot).append(ln)
        self.chunks = [self.eol.join(c) for c in chunks]
        if self.join() != text:
            raise SystemExit("Hardware.hw layout not understood (split/join is not lossless); refusing to edit")

    def join(self):
        return self.eol.join(self.head + self.chunks + self.foot)

    @staticmethod
    def parse_chunk(c):
        first = c.split("\n", 1)[0]
        a = dict(ATTR.findall(first))
        conns = re.findall(r'<Connection Connector="([^"]+)" TargetModule="([^"]+)" TargetConnector="([^"]+)"', c)
        params = re.findall(r'^    <Parameter ID="([^"]+)" Value="([^"]*)" />', c, re.M)
        nodes = re.findall(r'NodeNumber="(\d+)"', c)
        return dict(name=a["Name"], type=a["Type"], ver=a.get("Version", ""), conns=conns, params=params, text=c,
                    node=int(nodes[0]) if nodes else None)

    def modules(self):
        return [self.parse_chunk(c) for c in self.chunks]

    def add_chunk(self, chunk):
        self.chunks.append(chunk)
        # AS keeps <Module> sorted by Name, ordinal comparison (checked on 157/157 modules)
        self.chunks.sort(key=lambda c: ATTR.findall(c.split("\n", 1)[0])[0][1])

    def edit_chunk(self, name, fn):
        for i, c in enumerate(self.chunks):
            if dict(ATTR.findall(c.split("\n", 1)[0]))["Name"] == name:
                self.chunks[i] = fn(c); return
        raise KeyError(name)

BM_RE = re.compile(r"^X20c?BM\d+")

def x2x_layout(mods):
    """-> (ordered bus-module names over all stations, bm->next bm, bm->io module name, io->bm)"""
    bms = [m for m in mods if BM_RE.match(m["type"])]
    names = {m["name"] for m in bms}
    nxt, roots = {}, []
    for m in bms:
        tgt = [t for c, t, tc in m["conns"] if c == "X2X1"]
        if tgt and tgt[0] in names: nxt[tgt[0]] = m["name"]
        else: roots.append(m["name"])
    by = {m["name"]: m for m in mods}
    def station_key(root):
        """(node number of the bus controller that owns this root's base module, name). No station -> first."""
        base = [t for c, t, tc in by[root]["conns"] if c == "X2X1"]
        owner = [m for m in mods if base and any(c == "SL" and t == base[0] for c, t, tc in m["conns"])
                 and m["name"] != root]
        node = next((m["node"] for m in owner if m.get("node") is not None), None)
        return (-1 if not owner else (node if node is not None else 10 ** 6), root)
    order = []
    for r in sorted(roots, key=station_key):
        n = r
        while n:
            order.append(n); n = nxt.get(n)
    on_bm, bm_of = {}, {}
    for m in mods:
        for c, t, tc in m["conns"]:
            if c == "SL" and t in names:
                on_bm[t] = m["name"]; bm_of[m["name"]] = t
    return order, nxt, on_bm, bm_of

def next_name(base, existing):
    """Rule observed in AS projects: base ending in a digit gets letters (a..z, aa..), else numbers."""
    if base not in existing: return base
    def letters(i):
        s = ""; i += 1
        while i:
            i, r = divmod(i - 1, 26); s = chr(97 + r) + s
        return s
    for i in range(1, 100000):
        n = base + (letters(i - 1) if base[-1].isdigit() else str(i))
        if n not in existing: return n
    raise RuntimeError("no free name")

# ======================================================================================
# Module catalogue
# ======================================================================================
class TypeInfo:
    def __init__(self, name):
        self.name, self.version = name, None
        self.bm = self.tb = None            # (type, version)
        self.params, self.channels = [], [] # [(id,val)], [(id,dir,iec)]

SKIP_EXT = ("/INFO", "/OK", "/HW")

def learn_from_project(hw, chancfg_text):
    cat = {}
    mods = hw.modules()
    by = {m["name"]: m for m in mods}
    order, nxt, on_bm, bm_of = x2x_layout(mods)
    for m in mods:
        if m["name"] not in bm_of: continue
        ti = cat.setdefault(m["type"], TypeInfo(m["type"]))
        if ti.version: continue
        ti.version = m["ver"]
        bm = by[bm_of[m["name"]]]; ti.bm = (bm["type"], bm["ver"])
        for c, t, tc in m["conns"]:
            if c == "SS1" and t in by: ti.tb = (by[t]["type"], by[t]["ver"])
        ti.params = list(m["params"])
    if chancfg_text:
        for head, body in re.findall(r'<Module\s([^>]*)>(.*?)</Module>', chancfg_text, re.S):
            ma = dict(ATTR.findall(head))
            if "Hardware" not in ma: continue
            chans = []
            for tag in re.findall(r"<Channel\s([^>]*?)/?>", body):
                a = dict(ATTR.findall(tag))
                if a.get("Ext") in SKIP_EXT or "Diagnose" in a or "Direction" not in a or "Type" not in a:
                    continue
                chans.append((a["ID"], a["Direction"], a["Type"]))
            # the build names the hardware variant (e.g. X67DI1371F) but Hardware.hw uses the module's own type
            # (X67DI1371): register the channels under both, found through the module's instance name
            keys = [ma["Hardware"]]
            inst = by.get(ma.get("HardwareModuleName", ""))
            if inst and inst["type"] not in keys: keys.append(inst["type"])
            for k in keys:
                ti = cat.setdefault(k, TypeInfo(k))
                if not ti.channels: ti.channels = list(chans)
    return cat

def expand_channels(expr):
    """'DigitalInput{01..16} IN BOOL' or 'Temperature01 IN INT'"""
    parts = expr.split()
    if len(parts) != 3: raise ValueError("channels line needs 'ID DIR TYPE': %r" % expr)
    pat, d, t = parts
    m = re.search(r"\{(\d+)\.\.(\d+)\}", pat)
    if not m: return [(pat, d.upper(), t.upper())]
    w = len(m.group(1))
    return [(pat[:m.start()] + str(i).zfill(w) + pat[m.end():], d.upper(), t.upper())
            for i in range(int(m.group(1)), int(m.group(2)) + 1)]

def load_catalog_file(path, cat):
    for s in parse_text_sections(read_text(path)):
        if s.name != "type": continue
        ti = cat.setdefault(s.arg, TypeInfo(s.arg))
        ti.version = s.get("version", ti.version)
        for key, attr in (("bus_module", "bm"), ("terminal_block", "tb")):
            v = s.get(key)
            if v: t, ver = v.split(); setattr(ti, attr, (t, ver))
        if s.all("param"): ti.params = [tuple(p.split("=", 1)) for p in s.all("param")]
        ch = []
        for e in s.all("channels"): ch += expand_channels(e)
        if ch: ti.channels = ch

def catalog_to_text(cat, only_with_channels=True):
    out = ["# module catalogue written by %s learn" % os.path.basename(__file__), ""]
    for name in sorted(cat):
        ti = cat[name]
        if only_with_channels and not ti.channels: continue
        out.append("[type %s]" % name)
        if ti.version: out.append("version = %s" % ti.version)
        if ti.bm: out.append("bus_module = %s %s" % ti.bm)
        if ti.tb: out.append("terminal_block = %s %s" % ti.tb)
        for k, v in ti.params: out.append("param = %s=%s" % (k, v))
        for cid, d, t in ti.channels: out.append("channels = %s %s %s" % (cid, d, t))
        out.append("")
    return "\n".join(out)

# ======================================================================================
# IoMap.iom
# ======================================================================================
IOM_LINE = re.compile(r'^\s*(?P<var>\S+) AT %(?P<dir>[IQ])(?P<sz>[XBWD])\.(?P<mod>"[^"]+"|[^.\s]+)\.(?P<ch>[^;\s]+);\s*$')

class Mapping:
    def __init__(self, var, dir, sz, module, channel, cls=None, idx=None):
        self.var, self.dir, self.sz, self.module, self.channel = var, dir, sz, module, channel
        self.cls, self.idx = cls, idx
    def line(self):
        return '\t%s AT %%%s%s."%s".%s;' % (self.var, self.dir, self.sz, self.module, self.channel)

def parse_iom(text):
    """-> (maps, other_lines). Non-matching lines are kept verbatim (never silently dropped)."""
    if not text.strip(): return [], []
    lines = text.replace("\r\n", "\n").split("\n")
    maps, other = [], []
    for ln in lines:
        if ln.strip() in ("VAR_CONFIG", "END_VAR", ""): continue
        m = IOM_LINE.match(ln)
        if m: maps.append(Mapping(m["var"], m["dir"], m["sz"], m["mod"].strip('"'), m["ch"]))
        else: other.append(ln)
    return maps, other

def write_iom(maps, other, eol="\r\n"):
    return eol.join(["VAR_CONFIG"] + [m.line() for m in maps] + other + ["END_VAR", ""])

def size_letter(iec):
    return {"BOOL": "X", "SINT": "B", "USINT": "B", "BYTE": "B", "INT": "W", "UINT": "W", "WORD": "W",
            "DINT": "D", "UDINT": "D", "DWORD": "D", "REAL": "D", "LREAL": "D"}[iec]

# ======================================================================================
# Spec model
# ======================================================================================
DEFAULT_CLASSES = [
    ("DI", r"^DigitalInput\d+$",  "gDi", "K_MAX_DIGITAL_INPUT"),
    ("DO", r"^DigitalOutput\d+$", "gDo", "K_MAX_DIGITAL_OUTPUT"),
    ("AI", r"^AnalogInput\d+$",   "gAi", "K_MAX_ANALOG_INPUT"),
    ("AO", r"^AnalogOutput\d+$",  "gAo", "K_MAX_ANALOG_OUTPUT"),
]

class IoClass:
    def __init__(self, name, match, variable, constant=None, type=None, template=None, start=0, direction=None):
        self.name, self.rx = name, re.compile(match)
        self.variable, self.constant, self.type = variable, constant, type
        self.template = template or "::{variable}[{n}]"
        self.start, self.direction = start, direction
        self.explicit_var = self.explicit_const = False
        self.bound = None          # literal array bound found in a declaration, if any

def build_classes(spec):
    classes = OrderedDict((n, IoClass(n, m, v, c)) for n, m, v, c in DEFAULT_CLASSES)
    for s in spec:
        if s.name != "class": continue
        c = classes.get(s.arg)
        if c is None:
            c = classes[s.arg] = IoClass(s.arg, s.get("match", r"^$"), s.get("variable", "g" + s.arg))
        if s.get("match"): c.rx = re.compile(s.get("match"))
        for k in ("variable", "constant", "type", "template", "direction"):
            if s.get(k): setattr(c, k, s.get(k))
        c.explicit_var = c.explicit_var or bool(s.get("variable"))
        c.explicit_const = c.explicit_const or bool(s.get("constant"))
        if s.get("start"): c.start = int(s.get("start"))
    for s in spec:                       # [arrays]  DI = MyDiArray   (shortcut for [class DI] variable=)
        if s.name != "arrays": continue
        for cname, vals in s.kv.items():
            c = classes.get(cname.upper())
            if c is None: raise SystemExit("[arrays] %s: unknown class (known: %s)" % (cname, ", ".join(classes)))
            c.variable, c.explicit_var = vals[-1], True
    return list(classes.values())

# ======================================================================================
# Adding modules to Hardware.hw
# ======================================================================================
def build_module_text(name, ti, bm_name, tb_name, version, params, eol):
    p = OrderedDict(ti.params)
    for k, v in params: p[k] = v
    L = ['  <Module Name="%s" Type="%s" Version="%s">' % (name, ti.name, version)]
    if tb_name: L.append('    <Connection Connector="SS1" TargetModule="%s" TargetConnector="SS" />' % tb_name)
    L.append('    <Connection Connector="SL" TargetModule="%s" TargetConnector="SL1" />' % bm_name)
    L += ['    <Parameter ID="%s" Value="%s" />' % (k, v) for k, v in p.items()]
    L.append("  </Module>")
    return eol.join(L)

def add_module(hw, ti, name=None, after=None, version=None, params=()):
    mods = hw.modules()
    names = {m["name"] for m in mods}
    order, nxt, on_bm, bm_of = x2x_layout(mods)
    if not order: raise SystemExit("no X2X bus modules found in Hardware.hw - cannot place new module")
    if not (ti.version or version) or not ti.bm:
        raise SystemExit("module type %s is not in the project or any catalog; run `learn` on a project that has it"
                         % ti.name)
    if after:
        if after not in bm_of: raise SystemExit("[add] after=%s: no such I/O module on the X2X backplane" % after)
        prev = bm_of[after]
    else:
        prev = order[-1]
    follower = nxt.get(prev)
    n_mod = name or next_name(ti.name, names); names.add(n_mod)
    n_bm = next_name(ti.bm[0], names); names.add(n_bm)
    n_tb = None
    if ti.tb:
        n_tb = next_name(ti.tb[0], names); names.add(n_tb)
    eol = hw.eol
    new = [("module", build_module_text(n_mod, ti, n_bm, n_tb, version or ti.version, params, eol), n_mod, ti.name),
           ("bm", eol.join(['  <Module Name="%s" Type="%s" Version="%s">' % (n_bm, ti.bm[0], ti.bm[1]),
                            '    <Connection Connector="X2X1" TargetModule="%s" TargetConnector="X2X2" />' % prev,
                            "  </Module>"]), n_bm, ti.bm[0])]
    if n_tb:
        new.append(("tb", '  <Module Name="%s" Type="%s" Version="%s" />' % (n_tb, ti.tb[0], ti.tb[1]), n_tb, ti.tb[0]))
    if follower:   # inserting mid-chain: the bus module that followed `prev` now follows the new one
        hw.edit_chunk(follower, lambda c: c.replace('TargetModule="%s" TargetConnector="X2X2"' % prev,
                                                    'TargetModule="%s" TargetConnector="X2X2"' % n_bm, 1))
    for _, text, _, _ in new: hw.add_chunk(text)
    return n_mod, [(n, t) for _, _, n, t in new]

def hwl_add(text, new):
    eol = "\r\n" if "\r\n" in text else "\n"
    xy = re.findall(r'<Module Name="[^"]+" Type="[^"]+" X="(\d+)" Y="(\d+)" />', text)
    xs = [int(x) for x, y in xy if y == "290"]
    x = (max(xs) + 13) if xs else 322
    add = []
    for name, typ in new:
        tb = typ.startswith("X20TB")
        add.append('    <Module Name="%s" Type="%s" X="%d" Y="%d" />' % (name, typ, x, 317 if tb else 290))
        if tb: x += 13
    return text.replace(eol + "  </Modules>", eol + eol.join(add) + eol + "  </Modules>", 1)

# ======================================================================================
# Planning the mapping
# ======================================================================================
def classify(classes, cid, direction):
    for c in classes:
        if c.rx.search(cid) and (not c.direction or c.direction.upper() == direction):
            return c
    return None

def next_index(maps, var):
    rx = re.compile(r"^::%s\[(\d+)\]$" % re.escape(var))
    ix = [int(m.group(1)) for mp in maps for m in [rx.match(mp.var)] if m]
    return max(ix) + 1 if ix else None

def io_order(mods, order_mode):
    order, nxt, on_bm, bm_of = x2x_layout(mods)
    if order_mode == "name":
        return sorted({m["name"] for m in mods})
    chain = [on_bm[b] for b in order if b in on_bm]
    rest = sorted({m["name"] for m in mods} - set(chain))
    return chain + rest

def plan(hw, cat, classes, maps, other, spec, tags, warnings):
    sec_project = next((s for s in spec if s.name == "project"), Section("project", ""))
    mode = sec_project.get("mode", "append").lower()        # append | fill | rebuild
    order_mode = sec_project.get("order", "chain").lower()  # chain | name
    mods = hw.modules(); by = {m["name"]: m for m in mods}
    skips = [(s.get("module", "*"), s.get("channel", "*")) for s in spec if s.name == "skip"]
    rules = [s for s in spec if s.name == "map"]

    def skipped(mname, cid):
        return any(fnmatch.fnmatchcase(mname, m) and fnmatch.fnmatchcase(cid, c) for m, c in skips)

    existing = list(maps)
    if mode == "rebuild":   # drop every mapping whose channel belongs to one of our classes
        keep = []
        for mp in maps:
            ti = cat.get(by[mp.module]["type"]) if mp.module in by else None
            ch = next(((i, d, t) for i, d, t in (ti.channels if ti else []) if i == mp.channel), None)
            if not (ch and classify(classes, ch[0], ch[1])): keep.append(mp)
        existing = keep
    have = defaultdict(set)
    for mp in existing: have[mp.module].add(mp.channel)

    counters = {}
    def counter(var, cls):
        if var not in counters:
            n = next_index(existing, var)
            counters[var] = cls.start if n is None else max(n, cls.start)
        return counters[var]

    new, used_tags = [], set()
    for mname in io_order(mods, order_mode):
        m = by[mname]; ti = cat.get(m["type"])
        if not ti or not ti.channels: continue
        if have[mname] and mode == "append": continue
        for cid, d, iec in ti.channels:
            if cid in have[mname]: continue
            cls = classify(classes, cid, d)
            tag = tags.get((mname, cid))
            if not cls and not tag: continue
            if skipped(mname, cid): continue
            rule = next((r for r in rules if any(fnmatch.fnmatchcase(x, r.get("modules", "*")) for x in (mname, m["type"]))
                         and (not r.get("class") or (cls and r.get("class") == cls.name))), None)
            variable = (rule.get("variable") if rule and rule.get("variable") else (cls.variable if cls else None))
            template = (rule.get("template") if rule and rule.get("template") else (cls.template if cls else None))
            idx = None
            if tag:
                used_tags.add((mname, cid))
                var = tag if ":" in tag else "::" + tag
            else:
                if "{n}" in template:
                    idx = counter(variable, cls); counters[variable] += 1
                var = template.format(variable=variable, n=idx, module=mname, channel=cid, cls=cls.name,
                                      type=m["type"])
                if cls.type and size_letter(cls.type) != size_letter(iec) and cls.type != iec:
                    warnings.append("class %s declares %s but %s.%s is %s" % (cls.name, cls.type, mname, cid, iec))
            new.append(Mapping(var, "I" if d == "IN" else "Q", size_letter(iec), mname, cid,
                               cls.name if cls else "TAG", idx))
            new[-1].iec, new[-1].tagged = iec, bool(tag)
    for k in set(tags) - used_tags:
        warnings.append("tag %s -> %s.%s not applied (module/channel missing, already mapped or skipped)" % ((tags[k],) + k))
    return mode, existing, new

def validate(final, hw, warnings):
    names = hw.names() if hasattr(hw, "names") else {m["name"] for m in hw.modules()}
    seen_v, seen_c = {}, {}
    for m in final:
        if m.module not in names: warnings.append("mapping to missing module %s: %s" % (m.module, m.line().strip()))
        if m.var in seen_v: warnings.append("variable mapped twice: %s (%s.%s and %s.%s)" % (
            m.var, seen_v[m.var][0], seen_v[m.var][1], m.module, m.channel))
        if (m.module, m.channel) in seen_c: warnings.append("channel mapped twice: %s.%s" % (m.module, m.channel))
        seen_v[m.var] = (m.module, m.channel); seen_c[(m.module, m.channel)] = 1

def infer_classes(p, classes, maps, cat, by, notes):
    """Fill in array names / size constants the spec did not give, from what the project already does."""
    tally = defaultdict(lambda: defaultdict(int))
    for mp in maps:
        m = by.get(mp.module); ti = cat.get(m["type"]) if m else None
        ch = next(((i, d, t) for i, d, t in (ti.channels if ti else []) if i == mp.channel), None)
        c = classify(classes, ch[0], ch[1]) if ch else None
        mm = re.match(r"^::([A-Za-z_][\w.]*)\[\d+\]$", mp.var)
        if c and mm: tally[c.name][mm.group(1)] += 1
    texts = [read_text(f) for f in var_files(p)]
    for c in classes:
        if not c.explicit_var and tally[c.name]:
            c.variable = max(tally[c.name].items(), key=lambda kv: kv[1])[0]
            notes.append("%s array '%s' inferred from %d existing mappings" % (c.name, c.variable, tally[c.name][c.variable]))
        if c.explicit_const: continue
        rx = re.compile(r"\b%s\s*:\s*ARRAY\s*\[\s*\d+\s*\.\.\s*(\w+)\s*\]" % re.escape(c.variable))
        hit = next((m for t in texts for m in [rx.search(t)] if m), None)
        if hit:
            b = hit.group(1)
            if b.isdigit(): c.constant, c.bound = None, int(b)
            else: c.constant = b
            if tally[c.name] or c.constant:
                notes.append("%s size: %s" % (c.name, ("constant " + c.constant) if c.constant else
                                              "literal bound %d (no constant to update)" % c.bound))
        elif not c.explicit_const:
            c.constant = None          # no declaration in the project -> no constant, use a numeric size

# ======================================================================================
# Declarations / constants
# ======================================================================================
RANGE = {"USINT": 255, "UINT": 65535, "UDINT": 4294967295, "SINT": 127, "INT": 32767, "DINT": 2147483647}

GEN_MARK = """(*********************************************************************************
* Copyright: B&R Industrial Automation
* Description : Physical IO Variable declaration
* 
 *********************************************************************************)"""

def var_files(p):
    """Project .var files, except ones brio generated itself (those get regenerated, never treated as user code)."""
    out = []
    for r, ds, fs in os.walk(p.logical):
        for f in fs:
            if f.endswith(".var") and not read_text(os.path.join(r, f)).lstrip("\ufeff").replace("\r\n", "\n").startswith(GEN_MARK):
                out.append(os.path.join(r, f))
    return sorted(out, key=lambda x: (os.sep + "Libraries" + os.sep in x, len(x)))

def find_constant(p, name):
    rx = re.compile(r"(\b%s\s*:\s*)(\w+)(\s*:=\s*)(\d+)(\s*;)" % re.escape(name))
    for f in var_files(p):
        t = read_text(f)
        m = rx.search(t)
        if m: return f, t, m, rx
    return None

def is_declared(p, name):
    rx = re.compile(r"^\s*%s\s*:" % re.escape(name), re.M)
    return any(rx.search(read_text(f)) for f in var_files(p))

def make_declarations(p, spec, classes, final, tagged, outputs, warnings, eol):
    ds = next((s for s in spec if s.name == "declarations"), Section("declarations", ""))
    update = ds.flag("update_constants", True)
    emit = [e.strip() for e in ds.get("emit", "constants,arrays").split(",") if e.strip()]
    size_mode = ds.get("size", "auto").lower()    # auto: constant only if the project/spec already has one
    literal = size_mode == "literal"              # always ARRAY[0..127]
    force_const = size_mode == "constant"         # always ARRAY[0..K_MAX_DI] (K_MAX_<class> if unnamed)
    consts, arrays = [], []
    for c in classes:
        n = next_index(final, c.variable)
        if n is None: continue
        maxi = n - 1
        if not c.constant and force_const:
            c.constant = "K_MAX_" + c.name
        typ = "USINT" if maxi <= 255 else "UINT"
        hit = find_constant(p, c.constant) if c.constant else None
        if literal or not c.constant:
            pass
        elif hit and update and "constants" in emit:
            f, t, m, rx = hit
            if int(m.group(4)) != maxi:
                if maxi > RANGE.get(m.group(2).upper(), 1 << 62):
                    warnings.append("%s = %d does not fit in %s - change the constant's type" % (c.constant, maxi, m.group(2)))
                outputs[rel(p, f)] = outputs.get(rel(p, f), t)
                outputs[rel(p, f)] = rx.sub(lambda mm: mm.group(1) + mm.group(2) + mm.group(3) + str(maxi) + mm.group(5),
                                            outputs[rel(p, f)], count=1)
        elif not hit and "constants" in emit:
            consts.append("\t%s : %s := %d;" % (c.constant, typ, maxi))
        if "arrays" in emit and not is_declared(p, c.variable):
            types = sorted({m.iec for m in final if m.cls == c.name and hasattr(m, "iec") and not getattr(m, "tagged", False)})
            if len(types) > 1 and not c.type:
                warnings.append("class %s mixes data types %s - one array cannot hold both. Put the odd modules in their own "
                                "array with a [map] section (modules=..., variable=...)" % (c.name, "/".join(types)))
            ityp = c.type or (types[0] if types else "INT")
            arrays.append("\t%s : ARRAY[0..%s] OF %s;" % (c.variable, maxi if (literal or not c.constant) else c.constant, ityp))
    # arrays used only through [map] rules (e.g. gDiSpare): declare them too, numeric size
    classvars = {c.variable for c in classes}
    extra = {}
    for m in final:
        mm = re.match(r"^::(\w+)\[\d+\]$", m.var)
        if mm and mm.group(1) not in classvars: extra.setdefault(mm.group(1), [])
        if mm and mm.group(1) in extra and getattr(m, "iec", None): extra[mm.group(1)].append(m.iec)
    if "arrays" in emit:
        for v in sorted(extra):
            if is_declared(p, v): continue
            types = sorted(set(extra[v]))
            if len(types) > 1:
                warnings.append("array %s (from [map]) mixes data types %s - use one [map] per class (class = DI/DO/AI/AO)" % (v, "/".join(types)))
            arrays.append("\t%s : ARRAY[0..%d] OF %s;" % (v, next_index(final, v) - 1, types[0] if types else "INT"))
    tagvars = []
    if "tags" in emit:
        for m in final:
            if getattr(m, "tagged", False):
                name = m.var.lstrip(":")
                if not is_declared(p, name): tagvars.append("\t%s : %s;" % (name, m.iec))
    body = []
    if consts: body += ["VAR CONSTANT"] + consts + ["END_VAR"]
    if arrays or tagvars: body += ["VAR"] + arrays + tagvars + ["END_VAR"]
    if body:
        fpath = ds.get("file", "Logical/IoVars.var")
        outputs[fpath] = eol.join(GEN_MARK.split("\n") + [""] + body + [""])
        if ds.flag("register_in_package", True):
            pk = os.path.join(os.path.dirname(os.path.join(p.root, fpath)), "Package.pkg")
            if os.path.isfile(pk):
                t = read_text(pk); base = os.path.basename(fpath)
                if ">%s<" % base not in t:
                    peol = "\r\n" if "\r\n" in t else "\n"
                    line = '    <Object Type="File" Description="Generated I/O declarations">%s</Object>' % base
                    outputs[rel(p, pk)] = t.replace(peol + "  </Objects>", peol + line + peol + "  </Objects>", 1)
            else:
                warnings.append("no Package.pkg next to %s - add the file to the project manually" % fpath)

# ======================================================================================
# run
# ======================================================================================
def load_tags(path):
    tags = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            if not row or row[0].strip().startswith("#") or row[0].strip().lower() == "module": continue
            tags[(row[0].strip(), row[1].strip())] = row[2].strip()
    return tags

def cmd_run(a):
    spec_path = os.path.abspath(a.spec or os.path.join(os.path.dirname(os.path.abspath(__file__)), "spec.txt"))
    run_spec(parse_text_sections(read_text(spec_path)), os.path.dirname(spec_path), a)

def cmd_auto(a):
    root = os.path.abspath(a.project)
    spec = parse_text_sections("[project]\npath = %s\noutput = %s\n" % (root, a.out or "inplace"))
    a.dry = not a.apply; a.out = None
    run_spec(spec, os.getcwd(), a)

def run_spec(spec, base, a):
    sp = next((s for s in spec if s.name == "project"), None) or Section("project", "")
    path = a.project or sp.get("path")
    if path:
        root = path if os.path.isabs(path) else os.path.normpath(os.path.join(base, path))
    else:                                   # no path given: use the project this file lives in
        root, d = None, os.path.abspath(base)
        while True:
            if any(f.endswith(".apj") for f in os.listdir(d)): root = d; break
            if os.path.dirname(d) == d: break
            d = os.path.dirname(d)
        if root is None:
            raise SystemExit("no path= in [project] and no .apj found above %s - set path=" % base)
    inside = os.path.commonpath([os.path.abspath(root), os.path.abspath(base)]) == os.path.abspath(root)
    default_out = "inplace" if inside else "brio_out"
    p = discover(root, sp.get("config"), sp.get("cpu"))
    hw = HwFile(read_text(p.hw))
    chan = read_text(p.chancfg) if os.path.isfile(p.chancfg) else ""
    cat = learn_from_project(hw, chan)
    for cf in sp.all("catalog"):
        load_catalog_file(cf if os.path.isabs(cf) else os.path.join(base, cf), cat)
    classes = build_classes(spec)
    notes = []
    iom_text = read_text(p.iom) if os.path.isfile(p.iom) else ""
    maps, other = parse_iom(iom_text)
    warnings, outputs = [], OrderedDict()
    infer_classes(p, classes, maps, cat, {m["name"]: m for m in hw.modules()}, notes)
    tags = {}
    for t in sp.all("tags"): tags.update(load_tags(t if os.path.isabs(t) else os.path.join(base, t)))
    if not chan: warnings.append("no ChannelConfiguration.xml (project never built) - only catalog-file types have channels")

    # --- add modules
    added, hwl_new = [], []
    for s in spec:
        if s.name != "add": continue
        tname = s.get("type"); n = int(s.get("count", "1"))
        ti = cat.get(tname)
        if ti is None: raise SystemExit("[add] type=%s unknown: not in project, not in any catalog" % tname)
        if s.get("total"):      # idempotent form: make sure the project has N modules of this type
            n = max(0, int(s.get("total")) - sum(1 for m in hw.modules() if m["type"] == tname))
        params = [tuple(x.split("=", 1)) for x in s.all("param")]
        if not ti.channels:
            warnings.append("type %s has no channel list (build the project once or use a catalog) - "
                            "modules are added but nothing can be mapped for them" % tname)
        after = s.get("after")
        for i in range(n):
            nm, trio = add_module(hw, ti, s.get("name") if n == 1 else None, after, s.get("version"), params)
            added.append(nm); hwl_new += trio; after = nm
    # --- plan
    mode, existing, new = plan(hw, cat, classes, maps, other, spec, tags, warnings)
    final = existing + new
    byname = {m["name"]: m for m in hw.modules()}
    for mp in existing:                      # label pre-existing mappings with their class
        ti = cat.get(byname[mp.module]["type"]) if mp.module in byname else None
        ch = next(((i, d, t) for i, d, t in (ti.channels if ti else []) if i == mp.channel), None)
        c = classify(classes, ch[0], ch[1]) if ch else None
        mp.cls = c.name if c else None
        if ch: mp.iec = ch[2]
    validate(final, hw, warnings)
    _mods = hw.modules(); _bm_of = x2x_layout(_mods)[3]
    _skip = re.compile(r"^X(20|67)c?(PS|BB|BC|BM|TB|IF|CP|CS|HB|AC)")
    nochan = sorted({m["type"] for m in _mods if (m["name"] in _bm_of or m["type"].startswith("X67")) and not _skip.match(m["type"])
                     and not (cat.get(m["type"]) and cat[m["type"]].channels)})
    if nochan:
        warnings.insert(0, "NO CHANNEL LIST for: %s\n    -> nothing can be mapped for these modules yet. Build the project once in "
                        "Automation Studio (that creates Temp\\Objects\\...\\ChannelConfiguration.xml), then run again.\n"
                        "    -> or give a catalogue that contains them: catalog = file.txt (made with `learn` on a built project)."
                        % ", ".join(nochan))
    # --- outputs
    eol = hw.eol
    if added:
        outputs[rel(p, p.hw)] = hw.join()
        if os.path.isfile(p.hwl): outputs[rel(p, p.hwl)] = hwl_add(read_text(p.hwl), hwl_new)
    if new or mode == "rebuild":
        outputs[rel(p, p.iom)] = write_iom(final, other, eol)
    make_declarations(p, spec, classes, final, tags, outputs, warnings, eol)
    report = sp.get("report")
    if report:
        order = {n: i for i, n in enumerate(io_order(hw.modules(), "chain"))}
        by = {m["name"]: m for m in hw.modules()}
        rows = ["variable,direction,module,module_type,channel,class,physical_order"]
        for m in sorted(final, key=lambda m: (order.get(m.module, 1 << 30), m.channel)):
            rows.append("%s,%s,%s,%s,%s,%s,%s" % (m.var, "IN" if m.dir == "I" else "OUT", m.module,
                                                   by.get(m.module, {}).get("type", "?"), m.channel, m.cls or "", order.get(m.module, "")))
        outputs[report] = "\n".join(rows) + "\n"          # relative to the output folder

    # --- summary
    print("project   : %s  (config=%s cpu=%s)" % (p.root, p.config, p.cpu))
    print("mode      : %s   added modules: %s" % (mode, added or "none"))
    print("existing mappings kept: %d   new: %d   total: %d" % (len(existing), len(new), len(final)))
    print("%-6s %-14s %9s %7s %6s" % ("class", "array", "available", "mapped", "max"))
    avail = defaultdict(int)
    for m in hw.modules():
        ti = cat.get(m["type"])
        if ti and m["name"] in x2x_layout(hw.modules())[3]:
            for cid, d, t in ti.channels:
                c = classify(classes, cid, d)
                if c: avail[c.name] += 1
    for c in classes:
        mapped = sum(1 for m in final if m.cls == c.name)
        if mapped or avail[c.name]:
            n = next_index(final, c.variable)
            print("%-6s %-14s %9d %7d %6s" % (c.name, c.variable, avail[c.name], mapped, "-" if n is None else n - 1))
    for n in notes: print("auto:", n)
    _iom = [n for n in io_order(hw.modules(), sp.get("order", "chain").lower())
            if cat.get(byname[n]["type"]) and any(classify(classes, i, d) for i, d, t in cat[byname[n]["type"]].channels)]
    print("module order used (%s): %s" % (sp.get("order", "chain"), " > ".join(_iom)))
    for c in classes:
        n = next_index(final, c.variable)
        if c.bound is not None and n is not None and n - 1 > c.bound:
            warnings.append("%s needs index %d but %s is declared 0..%d - enlarge the array" % (c.name, n - 1, c.variable, c.bound))
    for m in new[:5]: print("  new:", m.line().strip())
    if len(new) > 5: print("  ... %d more" % (len(new) - 5))
    for w in warnings: print("WARNING:", w)
    print("files to write:", ", ".join(outputs) or "none")
    if nochan and not new:
        print("RESULT: nothing was mapped - see the first WARNING above."); a.failed = True
    if a.dry:
        print("(dry run - nothing written)"); return
    if not outputs:
        return
    inplace = (a.out or sp.get("output", default_out)).lower() == "inplace"
    if inplace:
        bk = os.path.join(p.root, BACKUP_DIR, time.strftime("%Y%m%d_%H%M%S"))
        for r in outputs:
            src = os.path.join(p.root, r)
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(os.path.join(bk, r)), exist_ok=True); shutil.copy2(src, os.path.join(bk, r))
        dest = p.root; print("backup of overwritten files:", bk)
    else:
        o = a.out or sp.get("output", default_out)
        dest = o if os.path.isabs(o) else os.path.join(base, o)
    for r, t in outputs.items(): write_text(os.path.join(dest, r), t)
    print("written to", dest)

# ======================================================================================
# learn / compare / init
# ======================================================================================
def cmd_learn(a):
    p = discover(a.project, a.config, a.cpu)
    hw = HwFile(read_text(p.hw))
    chan = read_text(p.chancfg) if os.path.isfile(p.chancfg) else ""
    cat = learn_from_project(hw, chan)
    text = catalog_to_text(cat)
    write_text(a.out, text)
    n = sum(1 for t in cat.values() if t.channels)
    print("%d module types with channels written to %s" % (n, a.out))
    if not chan: print("note: project has no ChannelConfiguration.xml (build it once in Automation Studio)")

def cmd_compare(a):
    skip = ("Temp", "Binaries", "Diagnosis", BACKUP_DIR)
    def walk(root):
        d = {}
        for r, ds, fs in os.walk(root):
            ds[:] = [x for x in ds if x not in skip]
            for f in fs:
                fp = os.path.join(r, f)
                with open(fp, "rb") as fh: d[os.path.relpath(fp, root)] = hashlib.sha1(fh.read()).hexdigest()
        return d
    A, B = walk(a.a), walk(a.b)
    print("added  :", sorted(set(B) - set(A)))
    print("removed:", sorted(set(A) - set(B)))
    print("changed:", sorted(k for k in set(A) & set(B) if A[k] != B[k]))

SAMPLE = """\
# brio spec - everything the tool needs to know. Lines starting with # are comments.

[project]
# path  = C:\\Projects\\MyMachine  # project root (folder with the .apj). LEAVE OUT when brio.py and this
                                # file sit inside the project: it finds the project itself
# config = MyConfig             # only needed if Physical has several configurations
# cpu    = X20CP1584            # only needed if a configuration has several CPUs
mode    = append                # append: map modules that have no mappings yet (default)
                                # fill   : also map unmapped channels of partly mapped modules
                                # rebuild: discard class-matching mappings and renumber everything
order   = chain                 # chain: physical X2X order (default)   name: alphabetical
# output = brio_out             # default: inplace when this file is inside the project (old versions are
                                # saved in _<this file name>_backup), else brio_out. A folder name writes there instead.
report  = io_list.csv           # optional CSV of every mapping
# catalog = my_modules.txt      # optional module catalogues made with `learn` (repeatable)
# tags    = tags.csv            # optional CSV: module,channel,variableName  (named variables)

# --- THE NAMES YOU WANT: one array per class. Each channel becomes an element: Name[0], Name[1], ...
# The arrays are declared for you (Logical/IoVars.var, registered in Package.pkg) and every
# channel found in the hardware is mapped to them in IoMap.iom.
[arrays]
DI = gDi
DO = gDo
AI = gAi
AO = gAo

# --- optional extras: first index, size constant name, extra classes
[class DI]
start = 0
[class TEMP]                    # a new class: RTD / thermocouple channels
match    = ^Temperature\\d+$
variable = gTemp
constant = K_MAX_TEMP

# --- modules to add (placed at the end of the X2X chain, or after an existing I/O module)
# [add]
# type  = X20cDIF371
# count = 2                     # add 2 more (NOT idempotent)  -- or --
# total = 8                     # make sure there are 8 of this type (safe to re-run)
# after = X20cDIF371f
# param = Supervision=off

# --- channels never mapped
# [skip]
# module  = X20cDOF322
# channel = DigitalOutput16

# --- per-module overrides (first matching rule wins); module name or type, globs allowed
# [map]
# modules  = X20cDIF371g
# variable = gDiSpare

# --- declarations: update existing K_ constants in place, write the rest to a new .var file
[declarations]
emit                = constants,arrays # constants, arrays, tags (comma list)
size                = auto             # auto: numeric ARRAY[0..127] unless a size constant exists/is named
                                       # literal: always numeric   constant: always ARRAY[0..K_MAX_DI]
update_constants    = yes
# file              = Logical/IoVars.var   (default)
# register_in_package = yes
"""

def cmd_init(a):
    if os.path.exists(a.spec) and not a.force: raise SystemExit("%s exists (use --force)" % a.spec)
    write_text(a.spec, SAMPLE); print("sample spec written to", a.spec)

def main():
    no_pause = "--no-pause" in sys.argv                     # only for scripts/automation
    if no_pause: sys.argv.remove("--no-pause")
    double_click = len(sys.argv) == 1                       # no arguments: behave like `run`
    print("%s  python %s  %s" % (os.path.basename(__file__), sys.version.split()[0], sys.platform))
    print("args: %s   cwd: %s" % (sys.argv[1:] or "(none -> run)", os.getcwd()))
    code = 0
    try:
        if double_click: sys.argv.append("run")
        _main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (1 if e.code else 0)
        if e.code and not isinstance(e.code, int): print("ERROR:", e.code)
    except Exception:
        import traceback; traceback.print_exc(); code = 1
        print("\nSomething went wrong - see the error above.")
    if no_pause is False and sys.stdin and sys.stdin.isatty():       # always keep the window open
        try: input("\nPress Enter to close...")
        except EOFError: pass
    sys.exit(code)

def _main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("init"); s.add_argument("spec", nargs="?", default="spec.txt"); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_init)
    s = sp.add_parser("run"); s.add_argument("spec", nargs="?", default=None); s.add_argument("--dry", action="store_true")
    s.add_argument("--project"); s.add_argument("--out"); s.set_defaults(f=cmd_run)
    s = sp.add_parser("auto", help="zero-config: infer everything from the project; dry run unless --apply")
    s.add_argument("project"); s.add_argument("--apply", action="store_true")
    s.add_argument("--out", help="output folder (default: write into the project with backups)"); s.set_defaults(f=cmd_auto)
    s = sp.add_parser("learn"); s.add_argument("project"); s.add_argument("--out", required=True)
    s.add_argument("--config"); s.add_argument("--cpu"); s.set_defaults(f=cmd_learn)
    s = sp.add_parser("compare"); s.add_argument("a"); s.add_argument("b"); s.set_defaults(f=cmd_compare)
    a = ap.parse_args(); a.f(a)
    if getattr(a, "failed", False): sys.exit(1)

if __name__ == "__main__":
    main()