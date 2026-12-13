#!/usr/bin/env python3
"""Claude Session Mover: a full-screen Terminal app to see the Claude desktop
app's Code-tab sessions for every account on this Mac, name the accounts, and
copy or sync sessions between them.

Standard library only (works with macOS's /usr/bin/python3 3.9). Nothing
leaves the Mac. Only sidebar entries (local_*.json) are copied: the
conversations live in ~/.claude/projects and every account already shares
them. Nothing is ever deleted, and a session deleted in an account never
comes back.
"""

import glob
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid

HOME = os.path.expanduser("~")
APP_DIR = os.environ.get("CLAUDE_APP_DIR") or os.path.join(HOME, "Library", "Application Support", "Claude")
SESSIONS = os.path.join(APP_DIR, "claude-code-sessions")
SETTINGS_DIR = os.environ.get("SESSION_MOVER_DIR") or os.path.join(HOME, "Library", "Application Support", "Claude Session Mover")
SETTINGS = os.path.join(SETTINGS_DIR, "settings.json")
BACKUPS = os.environ.get("SESSION_MOVER_BACKUPS") or os.path.join(HOME, "claude-session-backups")
TEST_MODE = bool(os.environ.get("CLAUDE_APP_DIR"))  # never touch the real app in tests


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def load_settings():
    s = read_json(SETTINGS, {}) or {}
    s.setdefault("nicknames", {})
    s.setdefault("preferred", None)
    return s


def claude_running():
    if TEST_MODE:
        return os.path.exists(os.path.join(APP_DIR, ".running"))
    try:
        return subprocess.run(["pgrep", "-x", "Claude"], stdout=subprocess.DEVNULL).returncode == 0
    except Exception:
        return False


def signed_in_account():
    return (read_json(os.path.join(APP_DIR, "config.json"), {}) or {}).get("lastKnownAccountUuid") or ""


def stamp():
    return time.strftime("%Y%m%d-%H%M%S")


# --------------------------------------------------------------------------
# The app's Local Storage (LevelDB): sidebar sections live there
# --------------------------------------------------------------------------

def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]; i += 1; r |= (c & 0x7f) << s; s += 7
        if c < 0x80:
            return r, i


def _snappy(b):
    _, i = _varint(b, 0); o = bytearray()
    while i < len(b):
        t = b[i]; i += 1; k = t & 3
        if k == 0:
            n = t >> 2
            if n >= 60:
                nb = n - 59; n = int.from_bytes(b[i:i + nb], "little"); i += nb
            n += 1; o += b[i:i + n]; i += n; continue
        if k == 1:
            n = ((t >> 2) & 7) + 4; off = ((t >> 5) << 8) | b[i]; i += 1
        elif k == 2:
            n = (t >> 2) + 1; off = int.from_bytes(b[i:i + 2], "little"); i += 2
        else:
            n = (t >> 2) + 1; off = int.from_bytes(b[i:i + 4], "little"); i += 4
        for _ in range(n):
            o.append(o[-off])
    return bytes(o)


def _block(f, off, size):
    f.seek(off); d = f.read(size + 5)
    return _snappy(d[:size]) if d[size] == 1 else d[:size]


def _entries(d):
    n = struct.unpack("<I", d[-4:])[0]; end = len(d) - 4 - 4 * n; i = 0; key = b""
    while i < end:
        sh, i = _varint(d, i); ns, i = _varint(d, i); vl, i = _varint(d, i)
        key = key[:sh] + d[i:i + ns]; i += ns; v = d[i:i + vl]; i += vl
        yield key, v


LS_DIR = os.path.join(APP_DIR, "Local Storage", "leveldb")
SCOPES_KEY = b"LSS-persisted.dframe-group-scopes"     # sections, and which session is in which
LAYOUT_KEY = b"LSS-persisted.dframe-code-sections"    # each section's place and view settings


def _log_records(b):
    """Whole records from a LevelDB log file (also the MANIFEST format)."""
    i = 0; buf = b""
    while i + 7 <= len(b):
        left = 32768 - (i % 32768)
        if left < 7:
            i += left; continue
        ln = struct.unpack("<H", b[i + 4:i + 6])[0]; t = b[i + 6]
        data = b[i + 7:i + 7 + ln]; i += 7 + ln
        if t == 0:
            continue
        buf = data if t in (1, 2) else buf + data
        if t in (1, 4):
            yield buf


def _scan(db):
    """{key: (seq, value or None)} for the newest version of every key, and the
    highest sequence number seen."""
    latest = {}; top = [0]

    def put(k, seq, v):
        top[0] = max(top[0], seq)
        if k not in latest or latest[k][0] < seq:
            latest[k] = (seq, v)

    for p in glob.glob(db + "/*.ldb"):
        try:
            with open(p, "rb") as f:
                f.seek(-48, 2); ft = f.read(48)
                _, j = _varint(ft, 0); _, j = _varint(ft, j); io, j = _varint(ft, j); isz, j = _varint(ft, j)
                for _, h in _entries(_block(f, io, isz)):
                    bo, j = _varint(h, 0); bs, j = _varint(h, j)
                    for kk, v in _entries(_block(f, bo, bs)):
                        packed = struct.unpack("<Q", kk[-8:])[0]
                        put(kk[:-8], packed >> 8, v if (packed & 0xff) == 1 else None)
        except Exception:
            pass
    for p in glob.glob(db + "/*.log"):
        with open(p, "rb") as f:
            b = f.read()
        for buf in _log_records(b):
            if len(buf) < 12:
                continue
            try:
                seq = struct.unpack("<Q", buf[:8])[0]; cnt = struct.unpack("<I", buf[8:12])[0]; j = 12
                for n in range(cnt):
                    ty = buf[j]; j += 1; kl, j = _varint(buf, j); k = buf[j:j + kl]; j += kl
                    v = None
                    if ty == 1:
                        vl, j = _varint(buf, j); v = buf[j:j + vl]; j += vl
                    put(k, seq + n, v)
            except Exception:
                pass
    return latest, top[0]


def _ls_get(latest, suffix):
    """(full key, parsed JSON) of the Local Storage item whose name is suffix."""
    for k, (_, v) in latest.items():
        if k.endswith(b"\x00\x01" + suffix) and v:
            try:
                raw = v[1:].decode("utf-16-le") if v[0] == 0 else v[1:].decode("latin-1")
                return k, json.loads(raw)
            except Exception:
                return k, None
    return None, None


_SECTIONS_CACHE = {"sig": None, "data": {}, "raw": None}


def read_sidebar():
    """The raw sidebar data: {"scopes": {account: {...}}, "layout": {account: {...}}}."""
    if not os.path.isdir(LS_DIR):
        return {"scopes": {}, "layout": {}}
    try:
        sig = tuple(sorted((p, os.path.getmtime(p)) for p in glob.glob(LS_DIR + "/*")))
    except Exception:
        sig = None
    if sig and sig == _SECTIONS_CACHE["sig"] and _SECTIONS_CACHE["raw"] is not None:
        return _SECTIONS_CACHE["raw"]
    tmp = tempfile.mkdtemp(prefix="session-mover-")
    raw = {"scopes": {}, "layout": {}}
    try:
        db = os.path.join(tmp, "db")
        shutil.copytree(LS_DIR, db, ignore=shutil.ignore_patterns("LOCK"))
        latest, _ = _scan(db)
        _, sc = _ls_get(latest, SCOPES_KEY)
        _, ly = _ls_get(latest, LAYOUT_KEY)
        raw = {"scopes": (sc or {}).get("value") or {}, "layout": (ly or {}).get("value") or {}}
    except Exception:
        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _SECTIONS_CACHE["sig"] = sig
    _SECTIONS_CACHE["raw"] = raw
    return raw


def read_sections():
    """{ "account/org": {"names": {gid: name}, "order": {gid: n}, "assign": {sid: gid}} }"""
    raw = read_sidebar()
    out = {}
    for key, sc in raw["scopes"].items():
        names = {g["id"]: g.get("name", "") for g in sc.get("groups", []) if g.get("mode", "code") == "code"}
        order = {s.get("id"): s.get("order", 999) for s in (raw["layout"].get(key) or {}).get("sections", [])}
        assign = {}
        for k, gid in (sc.get("assignments") or {}).items():
            if k.startswith("code:") and gid in names:
                assign[k[5:]] = gid
        out[key] = {"names": names, "order": order, "assign": assign}
    return out


# ---- writing (only while the Claude app is closed) ------------------------

_CRC_TABLE = []


def _crc32c(data):
    if not _CRC_TABLE:
        for n in range(256):
            c = n
            for _ in range(8):
                c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
            _CRC_TABLE.append(c)
    c = 0xFFFFFFFF
    for x in data:
        c = _CRC_TABLE[(c ^ x) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


def _masked_crc(data):
    c = _crc32c(data)
    return ((((c >> 15) | (c << 17)) & 0xFFFFFFFF) + 0xA282EAD8) & 0xFFFFFFFF


def _put_varint(n):
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80); n >>= 7
    out.append(n)
    return bytes(out)


def _manifest(db):
    """(last sequence, current log number) from the MANIFEST."""
    with open(os.path.join(db, "CURRENT")) as f:
        name = f.read().strip()
    with open(os.path.join(db, name), "rb") as f:
        b = f.read()
    last = lognum = 0
    for rec in _log_records(b):
        i = 0
        while i < len(rec):
            tag, i = _varint(rec, i)
            if tag == 1:
                n, i = _varint(rec, i); i += n
            elif tag in (2, 3, 4, 9):
                v, i = _varint(rec, i)
                if tag == 4:
                    last = max(last, v)
                elif tag == 2:
                    lognum = v
            elif tag == 5:
                _, i = _varint(rec, i); n, i = _varint(rec, i); i += n
            elif tag == 6:
                _, i = _varint(rec, i); _, i = _varint(rec, i)
            elif tag == 7:
                for _ in range(3):
                    _, i = _varint(rec, i)
                for _ in range(2):
                    n, i = _varint(rec, i); i += n
            else:
                break
    return last, lognum


def _ldb_put(db, items, seq):
    """Append one write batch to the database's current log, the way LevelDB
    itself would. The app replays it the next time it opens."""
    _, lognum = _manifest(db)
    logs = sorted((int(os.path.basename(p).split(".")[0]), p) for p in glob.glob(db + "/*.log"))
    logs = [p for n, p in logs if n >= lognum]
    if not logs:
        raise RuntimeError("the app's storage has no open log")
    payload = struct.pack("<QI", seq, len(items)) + b"".join(
        b"\x01" + _put_varint(len(k)) + k + _put_varint(len(v)) + v for k, v in items)
    with open(logs[-1], "r+b") as f:
        f.seek(0, 2); off = f.tell(); out = bytearray(); first = True
        while True:
            left = 32768 - (off % 32768)
            if left < 7:
                out += b"\x00" * left; off += left; continue
            frag, payload = payload[:left - 7], payload[left - 7:]
            last = not payload
            t = (1 if last else 2) if first else (4 if last else 3)
            out += struct.pack("<IHB", _masked_crc(bytes([t]) + frag), len(frag), t) + frag
            off += 7 + len(frag); first = False
            if last:
                break
        f.write(out); f.flush(); os.fsync(f.fileno())


def _ls_value(obj):
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    try:
        return b"\x01" + text.encode("latin-1")
    except UnicodeEncodeError:
        return b"\x00" + text.encode("utf-16-le")


def merge_sidebar(scopes, layout, src_key, dst_key, present):
    """The target's sidebar with the source's sections added: same names, same
    sessions in them (those the target has), same order and view settings.
    Sections the target already has (by name) are reused, never duplicated.
    Returns (scope entry, layout entry, names created, sessions filed)."""
    s_sc = scopes.get(src_key) or {}
    d_sc = json.loads(json.dumps(scopes.get(dst_key) or {}))
    d_sc.setdefault("groups", []); d_sc.setdefault("assignments", {}); d_sc.setdefault("order", {})
    by_name = {g.get("name"): g["id"] for g in d_sc["groups"] if g.get("mode", "code") == "code"}
    remap = {}; created = []
    place = {x.get("id"): x.get("order", 999) for x in (layout.get(src_key) or {}).get("sections") or []}
    for g in sorted(s_sc.get("groups", []), key=lambda g: place.get(g.get("id"), 999)):
        if g.get("mode", "code") != "code":
            continue
        if g.get("name") in by_name:
            remap[g["id"]] = by_name[g["name"]]
        else:
            nid = "cg-%s" % uuid.uuid4()
            d_sc["groups"].append(dict(g, id=nid)); by_name[g.get("name")] = nid
            remap[g["id"]] = nid; created.append(g.get("name", ""))
    filed = 0
    for k, gid in (s_sc.get("assignments") or {}).items():
        if k.startswith("code:") and gid in remap and k[5:] in present and d_sc["assignments"].get(k) != remap[gid]:
            d_sc["assignments"][k] = remap[gid]; filed += 1
    for gid, members in (s_sc.get("order") or {}).items():
        if gid in remap:
            mine = [k for k in members if k[5:] in present]
            rest = [k for k in d_sc["order"].get(remap[gid], []) if k not in mine]
            d_sc["order"][remap[gid]] = mine + rest

    s_list = (layout.get(src_key) or {}).get("sections") or []
    d_entry = json.loads(json.dumps(layout.get(dst_key) or {}))
    d_list = d_entry.get("sections") or []
    if not any(x.get("kind") == "manual" for x in d_list):
        # A sidebar with no sections of its own takes the source's whole layout.
        d_list = [dict(x, id=remap[x["id"]]) if x.get("kind") == "manual" else dict(x)
                  for x in s_list if x.get("kind") != "manual" or x.get("id") in remap]
    else:
        have = {x.get("id") for x in d_list}
        add = [dict(x, id=remap[x["id"]]) for x in s_list
               if x.get("kind") == "manual" and x.get("id") in remap and remap[x["id"]] not in have]
        at = next((i for i, x in enumerate(d_list) if x.get("kind") == "sessions"), len(d_list))
        d_list = d_list[:at] + add + d_list[at:]
    for n, x in enumerate(d_list):
        x["order"] = n
    d_entry["sections"] = d_list
    return d_sc, d_entry, created, filed


def sync_sidebar(target_key, source_key=None):
    """Give the target account the sidebar sections of the account you were
    using. Only while Claude is closed. Backs up the app's storage first.
    Returns None when there is nothing to bring, else what was done."""
    if claude_running():
        raise RuntimeError("the Claude app is open")
    if not os.path.isdir(LS_DIR):
        return None
    latest, top = _scan(LS_DIR)
    sk, sc_obj = _ls_get(latest, SCOPES_KEY)
    lk, ly_obj = _ls_get(latest, LAYOUT_KEY)
    if not sk or not sc_obj:
        return None
    scopes = sc_obj.get("value") or {}
    layout = ((ly_obj or {}).get("value") or {})

    def ngroups(k):
        return len([g for g in (scopes.get(k) or {}).get("groups", []) if g.get("mode", "code") == "code"])

    if not source_key:
        live = [k for k in scopes if k != target_key and ngroups(k)
                and os.path.isdir(os.path.join(SESSIONS, *k.split("/")))]
        signed = [k for k in live if k.split("/")[0] == signed_in_account()]
        source_key = (signed or sorted(live, key=ngroups, reverse=True) or [None])[0]
    if not source_key or source_key == target_key or not ngroups(source_key):
        return None
    present = set(load_sessions(os.path.join(SESSIONS, *target_key.split("/"))).keys())
    d_sc, d_ly, created, filed = merge_sidebar(scopes, layout, source_key, target_key, present)
    if not created and not filed and d_ly == (layout.get(target_key) or {}):
        return {"from": source_key, "created": [], "filed": 0, "backup": None}

    os.makedirs(BACKUPS, exist_ok=True)
    bid = "%s-sidebar" % stamp(); n = 2
    while os.path.exists(os.path.join(BACKUPS, bid)):
        bid = "%s-sidebar-%d" % (stamp(), n); n += 1
    shutil.copytree(LS_DIR, os.path.join(BACKUPS, bid, "leveldb"), ignore=shutil.ignore_patterns("LOCK"))
    write_json_atomic(os.path.join(BACKUPS, bid, "backup.json"),
                      {"kind": "sidebar", "target": target_key, "createdAt": stamp()})

    now = int(time.time() * 1000)
    scopes[target_key] = d_sc
    items = [(sk, _ls_value(dict(sc_obj, value=scopes, timestamp=now)))]
    if lk:
        layout[target_key] = d_ly
        items.append((lk, _ls_value(dict(ly_obj, value=layout, timestamp=now))))
    _manifest_last, _ = _manifest(LS_DIR)
    _ldb_put(LS_DIR, items, max(top, _manifest_last) + 1)
    _SECTIONS_CACHE["sig"] = None
    return {"from": source_key, "created": created, "filed": filed, "backup": bid}


# --------------------------------------------------------------------------
# Accounts and sessions
# --------------------------------------------------------------------------

def account_dirs():
    if not os.path.isdir(SESSIONS):
        return []
    out = []
    for acct in sorted(os.listdir(SESSIONS)):
        ap = os.path.join(SESSIONS, acct)
        if not os.path.isdir(ap):
            continue
        for org in sorted(os.listdir(ap)):
            if os.path.isdir(os.path.join(ap, org)):
                out.append((acct, org))
    return out


def session_files(d):
    return glob.glob(os.path.join(d, "local_*.json"))


def tombstones(d):
    return {os.path.basename(p)[len("deleted_"):] for p in glob.glob(os.path.join(d, "deleted_*"))}


def sid_uuid(sid):
    return sid[len("local_"):] if sid.startswith("local_") else sid


def load_sessions(d):
    out = {}
    for p in session_files(d):
        sid = os.path.basename(p)[:-5]
        j = read_json(p, {}) or {}
        out[sid] = {
            "id": sid,
            "title": j.get("title") or "(untitled)",
            "cwd": j.get("cwd") or "",
            "archived": bool(j.get("isArchived")),
            "last": j.get("lastActivityAt") or j.get("createdAt") or int(os.path.getmtime(p) * 1000),
            "mtime": os.path.getmtime(p),
        }
    return out


def suggest_name(sessions, others, index):
    """A placeholder name until the user picks one. It describes what only this
    account has (folders of sessions no other account has), so two accounts
    that share most sessions still look different."""
    folders = {}
    for sid, s in sessions.items():
        if sid in others:
            continue
        base = os.path.basename(s["cwd"].rstrip("/")) if s["cwd"] else ""
        if base and not base.startswith("scratch-"):
            folders[base] = folders.get(base, 0) + 1
    top = [f for f, _ in sorted(folders.items(), key=lambda x: (-x[1], x[0]))[:2]]
    letter = chr(ord("A") + index) if index < 26 else str(index + 1)
    if top:
        return "Account %s · %s" % (letter, " & ".join(top))
    return "Account " + letter


def state():
    settings = load_settings()
    signed = signed_in_account()
    sections = read_sections()
    accounts = []
    auto_names = dict(settings.get("autoNames") or {})
    dirs = account_dirs()
    # Letters follow the order the accounts first appeared on this Mac, so
    # "Account A" stays "Account A".
    dirs.sort(key=lambda ao: os.stat(os.path.join(SESSIONS, ao[0], ao[1])).st_birthtime
              if hasattr(os.stat(SESSIONS), "st_birthtime") else 0)
    loaded = [(acct, org, load_sessions(os.path.join(SESSIONS, acct, org))) for acct, org in dirs]
    for i, (acct, org, ss) in enumerate(loaded):
        key = acct + "/" + org
        others = set()
        for a2, o2, s2 in loaded:
            if (a2, o2) != (acct, org):
                others.update(s2.keys())
        lasts = [s["last"] for s in ss.values()]
        sec = sections.get(key, {})
        accounts.append({
            "key": key,
            "account": acct,
            "org": org,
            "nickname": settings["nicknames"].get(key, ""),
            "suggested": auto_names.setdefault(key, suggest_name(ss, others, i)),
            "order": i,
            "preferred": settings.get("preferred") == key,
            "signedIn": acct == signed,
            "count": sum(1 for s in ss.values() if not s["archived"]),
            "archived": sum(1 for s in ss.values() if s["archived"]),
            "last": max(lasts) if lasts else None,
            "sections": [sec["names"][g] for g in sorted(sec.get("names", {}), key=lambda g: sec["order"].get(g, 999))],
        })
    if auto_names != (settings.get("autoNames") or {}):
        # Remember suggested names so they don't change once shown.
        try:
            s2 = load_settings(); s2["autoNames"] = auto_names; write_json_atomic(SETTINGS, s2)
        except Exception:
            pass
    accounts.sort(key=lambda a: (not a["preferred"], not a["signedIn"], -(a["last"] or 0)))
    return {
        "accounts": accounts,
        "claudeRunning": claude_running(),
        "signedIn": signed,
        "backups": list_backups(),
        "appDir": APP_DIR,
    }


def compare(src_key, dst_key):
    """Every session in src, with what copying it to dst would do."""
    src = os.path.join(SESSIONS, *src_key.split("/"))
    dst = os.path.join(SESSIONS, *dst_key.split("/")) if dst_key else None
    a = load_sessions(src)
    b = load_sessions(dst) if dst and os.path.isdir(dst) else {}
    dead = tombstones(dst) if dst and os.path.isdir(dst) else set()
    sec = read_sections().get(src_key, {})
    rows = []
    for sid, s in a.items():
        if sid_uuid(sid) in dead:
            status = "deleted"       # deleted in the target: never brought back
        elif sid not in b:
            status = "new"
        elif s["mtime"] > b[sid]["mtime"] + 1:
            status = "newer"         # changed in src after the target's copy
        elif b[sid]["mtime"] > s["mtime"] + 1:
            status = "older"         # the target's copy is newer
        else:
            status = "same"
        gid = sec.get("assign", {}).get(sid)
        row = dict(s)
        row["status"] = status
        row["section"] = sec.get("names", {}).get(gid, "") if gid else ""
        row["folder"] = os.path.basename(s["cwd"].rstrip("/")) if s["cwd"] else ""
        if sid in b and b[sid]["title"] != s["title"]:
            row["targetTitle"] = b[sid]["title"]
        rows.append(row)
    rows.sort(key=lambda r: -r["last"])
    return rows


def list_backups():
    out = []
    for p in sorted(glob.glob(os.path.join(BACKUPS, "*")), reverse=True):
        if os.path.isdir(p):
            meta = read_json(os.path.join(p, "backup.json"), {}) or {}
            out.append({"id": os.path.basename(p), "target": meta.get("target", ""),
                        "reason": meta.get("reason", ""), "count": meta.get("count")})
    return out[:30]


def backup_target(dst_key, reason):
    dst = os.path.join(SESSIONS, *dst_key.split("/"))
    bid = stamp()
    path = os.path.join(BACKUPS, bid)
    n = 2
    while os.path.exists(path):
        path = os.path.join(BACKUPS, "%s-%d" % (bid, n)); n += 1
    os.makedirs(path)
    shutil.copytree(dst, os.path.join(path, "sessions"))
    write_json_atomic(os.path.join(path, "backup.json"), {
        "target": dst_key, "reason": reason, "count": len(session_files(dst)), "at": time.time()})
    return os.path.basename(path)


def rebuild_archived_index(d):
    arch = sorted(os.path.basename(p)[:-5] for p in session_files(d) if (read_json(p, {}) or {}).get("isArchived"))
    tmp = os.path.join(d, ".archived-sessions.idx.tmp")
    with open(tmp, "w") as f:
        json.dump({"v": 1, "archived": arch}, f, separators=(",", ":"))
    os.replace(tmp, os.path.join(d, "archived-sessions.idx"))


def copy_sessions(src_key, dst_key, ids, sync, dry):
    if src_key == dst_key:
        raise ValueError("Pick two different accounts.")
    src = os.path.join(SESSIONS, *src_key.split("/"))
    dst = os.path.join(SESSIONS, *dst_key.split("/"))
    if not os.path.isdir(src) or not os.path.isdir(dst):
        raise ValueError("One of the accounts has no sessions folder.")
    if not dry and claude_running():
        raise ValueError("Quit the Claude app first. It could overwrite the files while it's open.")
    rows = {r["id"]: r for r in compare(src_key, dst_key)}
    plan = {"add": [], "update": [], "skipDeleted": [], "skipSame": [], "skipOlder": []}
    for sid in ids:
        r = rows.get(sid)
        if not r:
            continue
        st = r["status"]
        if st == "new":
            plan["add"].append(sid)
        elif st == "newer" and sync:
            plan["update"].append(sid)
        elif st == "deleted":
            plan["skipDeleted"].append(sid)
        elif st == "older":
            plan["skipOlder"].append(sid)
        else:
            plan["skipSame"].append(sid)
    result = {k: len(v) for k, v in plan.items()}
    result["titles"] = {k: [rows[s]["title"] for s in v[:50]] for k, v in plan.items() if k in ("add", "update")}
    if dry or not (plan["add"] or plan["update"]):
        result["dry"] = True
        return result
    result["backup"] = backup_target(dst_key, "before copying from " + src_key)
    for sid in plan["add"]:
        target = os.path.join(dst, sid + ".json")
        if not os.path.exists(target):
            shutil.copy2(os.path.join(src, sid + ".json"), target)
    for sid in plan["update"]:
        tmp = os.path.join(dst, "." + sid + ".tmp")
        shutil.copy2(os.path.join(src, sid + ".json"), tmp)
        os.replace(tmp, os.path.join(dst, sid + ".json"))
    rebuild_archived_index(dst)
    result["dry"] = False
    return result


def export_sections(src_key, dst_key):
    sec = read_sections().get(src_key)
    if not sec or not sec["names"]:
        return {"sections": [], "path": None, "prompt": None}
    dst = os.path.join(SESSIONS, *dst_key.split("/"))
    present = set(load_sessions(dst).keys())
    sections = []
    for gid in sorted(sec["names"], key=lambda g: sec["order"].get(g, 999)):
        members = [sid for sid, g in sec["assign"].items() if g == gid and sid in present]
        sections.append({"name": sec["names"][gid], "session_ids": members})
    os.makedirs(BACKUPS, exist_ok=True)
    path = os.path.join(BACKUPS, "sections-%s.json" % stamp())
    write_json_atomic(path, {"about": "Claude Code sidebar sections to recreate. Create each section in this "
                                      "order, then move the listed session ids into it.",
                             "sections": sections})
    prompt = ("Recreate my sidebar sections from %s: create each section in the order listed "
              "(reuse one that already exists with the same name), then move the listed session ids "
              "into it. Tell me which sessions you couldn't move." % path)
    return {"sections": [{"name": s["name"], "count": len(s["session_ids"])} for s in sections],
            "path": path, "prompt": prompt}


def restore_backup(bid):
    if claude_running():
        raise ValueError("Quit the Claude app first.")
    path = os.path.join(BACKUPS, os.path.basename(bid))
    meta = read_json(os.path.join(path, "backup.json"), {}) or {}
    if meta.get("kind") == "sidebar":
        src = os.path.join(path, "leveldb")
        if not os.path.isfile(os.path.join(src, "CURRENT")):
            raise ValueError("That sidebar backup is incomplete.")
        for f in os.listdir(LS_DIR):
            if f != "LOCK":
                os.remove(os.path.join(LS_DIR, f))
        for f in os.listdir(src):
            shutil.copy2(os.path.join(src, f), os.path.join(LS_DIR, f))
        _SECTIONS_CACHE["sig"] = None
        return {"restored": "sidebar"}
    key = meta.get("target", "")
    if not key or not os.path.isdir(os.path.join(path, "sessions")):
        raise ValueError("That backup can't be restored by this app.")
    dst = os.path.join(SESSIONS, *key.split("/"))
    safety = backup_target(key, "before restoring " + os.path.basename(path)) if os.path.isdir(dst) else None
    old = dst + ".replaced-" + stamp()
    if os.path.isdir(dst):
        os.rename(dst, old)
    shutil.copytree(os.path.join(path, "sessions"), dst)
    shutil.rmtree(old, ignore_errors=True)   # its contents are in the safety backup
    return {"restored": key, "safetyBackup": safety}




# --------------------------------------------------------------------------
# Terminal interface (curses)
# --------------------------------------------------------------------------

import curses
import locale
import unicodedata

def cw(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def fit(s, w):
    """Cut or pad s to exactly w terminal columns."""
    s = str(s or "").replace("\n", " ").replace("\t", " ")
    out, used = [], 0
    for ch in s:
        c = cw(ch)
        if used + c > w:
            if out and w > 0:
                while out and used + 1 > w:
                    used -= cw(out.pop())
                out.append("…"); used += 1
            break
        out.append(ch); used += c
    return "".join(out) + " " * max(0, w - used)


def ago(ms):
    if not ms:
        return "never"
    d = (time.time() * 1000 - ms) / 864e5
    if d < 1 / 24:
        return "just now"
    if d < 1:
        return "%d h ago" % round(d * 24)
    if d < 2:
        return "yesterday"
    if d < 45:
        return "%d days ago" % round(d)
    return time.strftime("%Y-%m-%d", time.localtime(ms / 1000))


def cursor(on):
    try:
        curses.curs_set(1 if on else 0)
    except curses.error:
        pass   # some terminals can't hide the cursor


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def account_name(a):
    return a["nickname"] or a["suggested"]


def overview():
    """Accounts, plus what each one is missing compared with the others."""
    st = state()
    accts = st["accounts"]
    accts.sort(key=lambda a: a["order"])   # fixed order: the list never jumps
    for a in accts:
        missing, behind = set(), set()
        for b in accts:
            if a is b:
                continue
            for r in compare(b["key"], a["key"]):
                if r["status"] == "new":
                    missing.add(r["id"])
                elif r["status"] == "newer":
                    behind.add(r["id"])
        a["missing"], a["behind"] = len(missing), len(behind - missing)
    return st


def switch_to(target_key):
    """Make every account hold every session, newest copy winning, so nothing
    is lost whichever account you sign into. Never deletes; a session deleted
    in an account stays deleted there. Returns what changed and the backups."""
    st = state()
    keys = [a["key"] for a in st["accounts"]]
    # Bring everything into the target first, then send the result back out.
    order = [(k, target_key) for k in keys if k != target_key] + [(target_key, k) for k in keys if k != target_key]
    added = updated = 0
    backups = []
    for src, dst in order:
        ids = [r["id"] for r in compare(src, dst) if r["status"] in ("new", "newer")]
        if not ids:
            continue
        r = copy_sessions(src, dst, ids, True, False)
        added += r["add"]; updated += r["update"]
        if r.get("backup"):
            backups.append(r["backup"])
    # Bring the sidebar sections along too (needs Claude closed).
    try:
        sidebar = sync_sidebar(target_key)
        if sidebar and sidebar.get("backup"):
            backups.append(sidebar["backup"])
    except Exception as e:
        sidebar = {"error": str(e)}
    s = load_settings()
    s["lastSwitch"] = {"backups": backups, "at": time.time(), "target": target_key}
    write_json_atomic(SETTINGS, s)
    return added, updated, backups, sidebar


def undo_last_switch():
    s = load_settings()
    last = s.get("lastSwitch") or {}
    bks = last.get("backups") or []
    for bid in reversed(bks):
        restore_backup(bid)
    s["lastSwitch"] = None
    write_json_atomic(SETTINGS, s)
    return len(bks)


def section_message(target_key):
    """If another account has sidebar sections the target lacks, save them and
    return the message to paste into Claude. Otherwise None."""
    secs = read_sections()
    have = set((secs.get(target_key) or {}).get("names", {}).values())
    for key, sec in secs.items():
        if key == target_key or not os.path.isdir(os.path.join(SESSIONS, *key.split("/"))):
            continue
        if set(sec["names"].values()) - have:
            r = export_sections(key, target_key)
            if r["prompt"]:
                return r
    return None


class UI:
    def __init__(self, scr):
        self.scr = scr
        self.i = 0
        self.msg = ""
        self.bad = False
        cursor(False)
        self.c = {}
        try:
            curses.use_default_colors()
            for n, fg in enumerate([curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_CYAN], 1):
                curses.init_pair(n, fg, -1)
            self.c = {"ok": curses.color_pair(1), "warn": curses.color_pair(2), "bad": curses.color_pair(3), "info": curses.color_pair(4)}
        except curses.error:
            pass
        self.load()
        keys = [a["key"] for a in self.S["accounts"]]
        # Start on the account you're NOT signed into: that's where you'd switch to.
        other = [n for n, a in enumerate(self.S["accounts"]) if not a["signedIn"]]
        self.i = other[0] if other else 0

    def col(self, k):
        return self.c.get(k, 0)

    def load(self):
        key = None
        if getattr(self, "S", None) and self.S["accounts"]:
            key = self.S["accounts"][min(self.i, len(self.S["accounts"]) - 1)]["key"]
        self.S = overview()
        keys = [a["key"] for a in self.S["accounts"]]
        self.i = keys.index(key) if key in keys else min(self.i, max(0, len(keys) - 1))

    def put(self, y, x, text, attr=0, w=None):
        H, W = self.scr.getmaxyx()
        if y < 0 or y >= H or x >= W:
            return
        w = min(w if w is not None else W - x, W - x - (1 if y == H - 1 else 0))
        if w <= 0:
            return
        try:
            self.scr.addstr(y, x, fit(text, w), attr)
        except curses.error:
            pass

    def draw(self, busy=None):
        self.scr.erase()
        H, W = self.scr.getmaxyx()
        accts = self.S["accounts"]
        self.put(1, 2, "Claude Session Mover", curses.A_BOLD)
        self.put(2, 2, "Pick the account you want to use and press Enter. All your sessions come with you.", curses.A_DIM)
        y = 4
        if not accts:
            self.put(y, 2, "No Claude Code sessions found on this Mac yet.")
        elif len(accts) == 1:
            self.put(y + 3, 2, "Only one account so far. Sign into your other account in the Claude app,", self.col("warn"))
            self.put(y + 4, 2, "start one session in its Code tab, then open Session Mover again.", self.col("warn"))
        for n, a in enumerate(accts):
            cur = n == self.i
            self.put(y, 2, "▸" if cur else " ", curses.A_BOLD)
            self.put(y, 4, account_name(a), (curses.A_REVERSE if cur else 0) | (curses.A_BOLD if a["nickname"] else 0), 28)
            self.put(y, 33, plural(a["count"] + a["archived"], "session"), 0, 14)
            if a["missing"] or a["behind"]:
                parts = []
                if a["missing"]:
                    parts.append("%d missing" % a["missing"])
                if a["behind"]:
                    parts.append("%d out of date" % a["behind"])
                self.put(y, 48, ", ".join(parts), self.col("warn"), 26)
            else:
                self.put(y, 48, "has everything", self.col("ok"), 26)
            if a["signedIn"]:
                self.put(y, 75, "← signed in now", self.col("info") | curses.A_BOLD)
            y += 1
        y += 1
        if busy:
            self.put(y, 2, busy, self.col("info") | curses.A_BOLD)
        elif self.msg:
            for line in self.msg.split("\n"):
                self.put(y, 2, line, self.col("bad") if self.bad else self.col("ok"))
                y += 1
        if self.S["claudeRunning"] and not busy:
            self.put(H - 4, 2, "Claude is open. It will be closed for you when you press Enter.", curses.A_DIM)
        keys = "Enter switch to this account    n rename    "
        if (load_settings().get("lastSwitch") or {}).get("backups"):
            keys += "u undo last switch    "
        keys += "q quit"
        self.put(H - 2, 2, keys, curses.A_BOLD)
        self.scr.refresh()

    def ask(self, line):
        H, _ = self.scr.getmaxyx()
        self.put(H - 4, 2, line + "  (y/n)", self.col("warn") | curses.A_BOLD)
        self.scr.refresh()
        ch = self.scr.get_wch()
        return ch in ("y", "Y")

    def edit(self, label, value=""):
        H, W = self.scr.getmaxyx()
        buf = list(value)
        cursor(True)
        try:
            while True:
                self.put(H - 4, 2, " " * (W - 4))
                text = label + "".join(buf)
                self.put(H - 4, 2, text, self.col("info"))
                try:
                    self.scr.move(H - 4, min(W - 2, 2 + sum(cw(c) for c in text)))
                except curses.error:
                    pass
                self.scr.refresh()
                ch = self.scr.get_wch()
                if ch in ("\n", "\r", curses.KEY_ENTER):
                    return "".join(buf)
                if ch == "\x1b":
                    return None
                if ch in (curses.KEY_BACKSPACE, "\x7f", "\b", 127):
                    if buf:
                        buf.pop()
                elif isinstance(ch, str) and ch.isprintable():
                    buf.append(ch)
        finally:
            cursor(False)

    def quit_claude(self):
        if not TEST_MODE:
            subprocess.run(["osascript", "-e", 'quit app "Claude"'])
        for _ in range(60):
            if not claude_running():
                return True
            time.sleep(0.25)
        return False

    def do_switch(self):
        accts = self.S["accounts"]
        if len(accts) < 2:
            return
        a = accts[self.i]
        name = account_name(a)
        if claude_running():
            if not self.ask("Close the Claude app to switch? Sessions that are working will stop."):
                self.msg, self.bad = "Nothing changed.", False
                return
            self.draw("Closing Claude…")
            if not self.quit_claude():
                self.msg, self.bad = "Claude didn't close. Quit it yourself (⌘Q), then press Enter again.", True
                return
        self.draw("Bringing your sessions into %s…" % name)
        try:
            added, updated, _, sidebar = switch_to(a["key"])
        except Exception as e:
            self.msg, self.bad = "Something went wrong: %s. Nothing was deleted." % e, True
            return
        self.load()
        lines = []
        lines.append("✓ Done. Every account now has all your sessions (%d added, %d updated)." % (added, updated)
                     if added or updated else "✓ Every account already had all your sessions.")
        if a["signedIn"]:
            lines.append("Open the Claude app: you're already signed into %s." % name)
        else:
            lines.append("Now open the Claude app, log out (your name, bottom left), and log in as %s." % name)
        sec = None
        if sidebar and sidebar.get("created"):
            names = sidebar["created"]
            lines.append("Your sidebar sections came along too: %s." % (
                ", ".join(names[:4]) + (" and %d more" % (len(names) - 4) if len(names) > 4 else "")))
        elif sidebar and sidebar.get("filed"):
            lines.append("Your sidebar sections are up to date too.")
        elif not sidebar or sidebar.get("error"):
            sec = section_message(a["key"])
        if sec:
            try:
                if TEST_MODE:
                    raise RuntimeError("no clipboard in tests")
                subprocess.run(["pbcopy"], input=sec["prompt"].encode("utf-8"), check=True)
                lines.append("Your sidebar sections: start a Code session there and paste (⌘V). The message is copied.")
            except Exception:
                lines.append("To get your sidebar sections, paste this into a Code session: " + sec["prompt"])
        self.msg, self.bad = "\n".join(lines), False

    def do_rename(self):
        accts = self.S["accounts"]
        if not accts:
            return
        a = accts[self.i]
        v = self.edit("Name (like Personal or Work): ", a["nickname"])
        if v is None:
            return
        s = load_settings()
        v = v.strip()[:40]
        if v:
            s["nicknames"][a["key"]] = v
        else:
            s["nicknames"].pop(a["key"], None)
        write_json_atomic(SETTINGS, s)
        key = a["key"]
        self.load()
        self.i = [x["key"] for x in self.S["accounts"]].index(key)
        self.msg, self.bad = "", False

    def do_undo(self):
        if not (load_settings().get("lastSwitch") or {}).get("backups"):
            return
        if claude_running():
            if not self.ask("Close the Claude app to undo? Sessions that are working will stop."):
                return
            if not self.quit_claude():
                self.msg, self.bad = "Claude didn't close. Quit it yourself (⌘Q), then press u again.", True
                return
        if not self.ask("Put every account's sessions and sidebar back the way they were before the last switch?"):
            return
        try:
            undo_last_switch()
            self.load()
            self.msg, self.bad = "✓ Undone. The session lists and sidebar are back as they were.", False
        except Exception as e:
            self.msg, self.bad = "Couldn't undo: %s" % e, True

    def run(self):
        self.scr.keypad(True)
        self.scr.timeout(3000)
        while True:
            self.draw()
            try:
                ch = self.scr.get_wch()
            except curses.error:
                # idle: keep "Claude is open" and "signed in" current
                running, signed = claude_running(), signed_in_account()
                if running != self.S["claudeRunning"] or signed != self.S["signedIn"]:
                    self.load()
                continue
            n = len(self.S["accounts"])
            if ch in ("q", "Q", "\x1b"):
                return
            if ch in (curses.KEY_UP, "k"):
                self.i = max(0, self.i - 1); self.msg = ""
            elif ch in (curses.KEY_DOWN, "j"):
                self.i = min(max(0, n - 1), self.i + 1); self.msg = ""
            elif ch in ("\n", "\r", curses.KEY_ENTER):
                self.do_switch()
            elif ch in ("n", "N"):
                self.do_rename()
            elif ch in ("u", "U"):
                self.do_undo()
            elif ch == "\x0c":
                self.scr.clear()


def main():
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    if not os.path.isdir(SESSIONS):
        print("No Claude Code sessions found on this Mac (%s)." % SESSIONS)
        return
    curses.wrapper(lambda scr: UI(scr).run())
    print("Session Mover closed.")


if __name__ == "__main__":
    main()
