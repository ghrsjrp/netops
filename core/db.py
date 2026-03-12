"""
db.py — SQLite persistence layer (thread-safe, auto-migrate)
"""
import sqlite3, json, os
from datetime import datetime

DB_PATH = os.environ.get(
    "NETOPS_DB",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "netops.db")
)

def _conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init():
    c = _conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS devices (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        hostname       TEXT NOT NULL,
        mgmt_ip        TEXT NOT NULL UNIQUE,
        vendor         TEXT NOT NULL DEFAULT 'cisco',
        device_type    TEXT DEFAULT 'switch',
        proto          TEXT DEFAULT 'ssh',
        port           INTEGER DEFAULT 22,
        username       TEXT NOT NULL,
        password       TEXT NOT NULL,
        enable_pass    TEXT DEFAULT '',
        site           TEXT DEFAULT 'default',
        description    TEXT DEFAULT '',
        os_version     TEXT DEFAULT '',
        model          TEXT DEFAULT '',
        serial         TEXT DEFAULT '',
        status         TEXT DEFAULT 'unknown',
        last_seen      TEXT DEFAULT '',
        created_at     TEXT DEFAULT (datetime('now')),
        updated_at     TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS interfaces (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id   INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        ip          TEXT DEFAULT '',
        admin       TEXT DEFAULT '',
        oper        TEXT DEFAULT '',
        updated_at  TEXT DEFAULT (datetime('now')),
        UNIQUE(device_id, name)
    );
    CREATE TABLE IF NOT EXISTS lldp_neighbors (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id        INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        local_port       TEXT DEFAULT '',
        neighbor_chassis TEXT DEFAULT '',
        neighbor_ip      TEXT DEFAULT '',
        neighbor_port    TEXT DEFAULT '',
        neighbor_name    TEXT DEFAULT '',
        neighbor_desc    TEXT DEFAULT '',
        updated_at       TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS ospf_adjacencies (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id   INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        router_id   TEXT DEFAULT '',
        nbr_ip      TEXT DEFAULT '',
        area        TEXT DEFAULT '0',
        state       TEXT DEFAULT '',
        iface       TEXT DEFAULT '',
        updated_at  TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS ospf_lsdb (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id   INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        adv_router  TEXT DEFAULT '',
        area        TEXT DEFAULT '0',
        links_json  TEXT DEFAULT '[]',
        age         INTEGER DEFAULT 0,
        updated_at  TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS topology_links (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        src_device     INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        dst_device     INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        src_port       TEXT DEFAULT '',
        dst_port       TEXT DEFAULT '',
        link_type      TEXT DEFAULT 'l2',
        metric         REAL DEFAULT 1.0,
        discovered_via TEXT DEFAULT 'auto',
        updated_at     TEXT DEFAULT (datetime('now')),
        UNIQUE(src_device, dst_device, src_port, dst_port, link_type)
    );
    CREATE TABLE IF NOT EXISTS ospf_topo (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id   INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        src_rid     TEXT NOT NULL,
        dst_rid     TEXT NOT NULL,
        src_ip      TEXT DEFAULT '',
        dst_ip      TEXT DEFAULT '',
        metric      REAL DEFAULT 1.0,
        area        TEXT DEFAULT '0',
        updated_at  TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS jobs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id   INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        job_type    TEXT DEFAULT '',
        status      TEXT DEFAULT 'pending',
        result_json TEXT DEFAULT '',
        error       TEXT DEFAULT '',
        started_at  TEXT DEFAULT '',
        finished_at TEXT DEFAULT '',
        created_at  TEXT DEFAULT (datetime('now'))
    );
    CREATE TABLE IF NOT EXISTS cmd_history (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id   INTEGER REFERENCES devices(id) ON DELETE CASCADE,
        command     TEXT NOT NULL,
        output      TEXT DEFAULT '',
        executed_at TEXT DEFAULT (datetime('now'))
    );
    """)
    c.commit(); c.close()
    print(f"[DB] {DB_PATH}")


# ── Devices ────────────────────────────────────────────────────────────────────
def device_list(site=None):
    c = _conn()
    if site:
        rows = c.execute("SELECT * FROM devices WHERE site=? ORDER BY hostname",(site,)).fetchall()
    else:
        rows = c.execute("SELECT * FROM devices ORDER BY hostname").fetchall()
    c.close(); return [dict(r) for r in rows]

def device_get(did):
    c = _conn()
    r = c.execute("SELECT * FROM devices WHERE id=?",(did,)).fetchone()
    c.close(); return dict(r) if r else None

def device_by_ip(ip):
    c = _conn()
    r = c.execute("SELECT * FROM devices WHERE mgmt_ip=?",(ip,)).fetchone()
    c.close(); return dict(r) if r else None

def device_by_hostname(h):
    c = _conn()
    r = c.execute("SELECT * FROM devices WHERE LOWER(hostname)=LOWER(?)",(h,)).fetchone()
    c.close(); return dict(r) if r else None

def device_create(data):
    c = _conn(); cur = c.cursor()
    cur.execute("""
        INSERT INTO devices (hostname,mgmt_ip,vendor,device_type,proto,port,
                             username,password,enable_pass,site,description)
        VALUES (:hostname,:mgmt_ip,:vendor,:device_type,:proto,:port,
                :username,:password,:enable_pass,:site,:description)
    """, {
        "hostname":    data["hostname"],   "mgmt_ip":  data["mgmt_ip"],
        "vendor":      data.get("vendor","cisco"),
        "device_type": data.get("device_type","switch"),
        "proto":       data.get("proto","ssh"),
        "port":        data.get("port",22),
        "username":    data["username"],   "password": data["password"],
        "enable_pass": data.get("enable_pass",""),
        "site":        data.get("site","default"),
        "description": data.get("description",""),
    })
    c.commit(); new_id = cur.lastrowid; c.close(); return new_id

def device_update(did, data):
    allowed = ["hostname","mgmt_ip","vendor","device_type","proto","port",
               "username","password","enable_pass","site","description",
               "os_version","model","serial","status","last_seen"]
    upd = {k:v for k,v in data.items() if k in allowed}
    if not upd: return
    upd["updated_at"] = datetime.now().isoformat(); upd["id"] = did
    sets = ",".join(f"{k}=:{k}" for k in upd if k!="id")
    c = _conn()
    c.execute(f"UPDATE devices SET {sets} WHERE id=:id", upd)
    c.commit(); c.close()

def device_delete(did):
    c = _conn()
    c.execute("DELETE FROM devices WHERE id=?",(did,))
    c.commit(); c.close()


# ── Interfaces ────────────────────────────────────────────────────────────────
def save_interfaces(did, ifaces):
    c = _conn()
    c.execute("DELETE FROM interfaces WHERE device_id=?",(did,))
    for i in ifaces:
        c.execute("INSERT OR REPLACE INTO interfaces (device_id,name,ip,admin,oper) VALUES (?,?,?,?,?)",
                  (did, i.get("name",""), i.get("ip",""), i.get("admin",""), i.get("oper","")))
    c.commit(); c.close()

def get_interfaces(did):
    c = _conn()
    rows = c.execute("SELECT * FROM interfaces WHERE device_id=?",(did,)).fetchall()
    c.close(); return [dict(r) for r in rows]


# ── LLDP ──────────────────────────────────────────────────────────────────────
def save_lldp(did, nbrs):
    c = _conn()
    c.execute("DELETE FROM lldp_neighbors WHERE device_id=?",(did,))
    for n in nbrs:
        c.execute("""INSERT INTO lldp_neighbors
            (device_id,local_port,neighbor_chassis,neighbor_ip,neighbor_port,neighbor_name,neighbor_desc)
            VALUES (?,?,?,?,?,?,?)""",
            (did, n.get("local_port",""), n.get("chassis_id",""),
             n.get("mgmt_ip",""), n.get("port_id",""),
             n.get("system_name",""), n.get("system_desc","")))
    c.commit(); c.close()

def get_lldp(did):
    c = _conn()
    rows = c.execute("SELECT * FROM lldp_neighbors WHERE device_id=?",(did,)).fetchall()
    c.close(); return [dict(r) for r in rows]


# ── OSPF ──────────────────────────────────────────────────────────────────────
def save_ospf_nbr(did, nbrs):
    c = _conn()
    c.execute("DELETE FROM ospf_adjacencies WHERE device_id=?",(did,))
    for n in nbrs:
        c.execute("""INSERT INTO ospf_adjacencies (device_id,router_id,nbr_ip,area,state,iface)
            VALUES (?,?,?,?,?,?)""",
            (did, n.get("router_id",""), n.get("ip",""), n.get("area","0"),
             n.get("state",""), n.get("iface","")))
    c.commit(); c.close()

def get_ospf_nbr(did):
    c = _conn()
    rows = c.execute("SELECT * FROM ospf_adjacencies WHERE device_id=?",(did,)).fetchall()
    c.close(); return [dict(r) for r in rows]

def save_ospf_lsdb(did, lsas):
    c = _conn()
    c.execute("DELETE FROM ospf_lsdb WHERE device_id=?",(did,))
    for lsa in lsas:
        c.execute("""INSERT INTO ospf_lsdb (device_id,adv_router,area,links_json,age)
            VALUES (?,?,?,?,?)""",
            (did, lsa.get("adv_router",""), lsa.get("area","0"),
             json.dumps(lsa.get("links",[])), lsa.get("age",0)))
    c.commit(); c.close()

def get_ospf_lsdb(did=None):
    c = _conn()
    if did:
        rows = c.execute("SELECT * FROM ospf_lsdb WHERE device_id=?",(did,)).fetchall()
    else:
        rows = c.execute("SELECT * FROM ospf_lsdb").fetchall()
    c.close()
    result = []
    for r in rows:
        d = dict(r)
        try: d["links"] = json.loads(d.get("links_json","[]"))
        except: d["links"] = []
        result.append(d)
    return result

def save_ospf_topo(did, edges):
    c = _conn()
    c.execute("DELETE FROM ospf_topo WHERE device_id=?",(did,))
    for e in edges:
        c.execute("""INSERT INTO ospf_topo (device_id,src_rid,dst_rid,src_ip,dst_ip,metric,area)
            VALUES (?,?,?,?,?,?,?)""",
            (did, e.get("src",""), e.get("dst",""), e.get("src_ip",""),
             e.get("dst_ip",""), e.get("metric",1), e.get("area","0")))
    c.commit(); c.close()

def get_ospf_topo():
    c = _conn()
    rows = c.execute("SELECT * FROM ospf_topo").fetchall()
    c.close(); return [dict(r) for r in rows]


# ── Topology links ────────────────────────────────────────────────────────────
def topo_upsert(src, dst, sp, dp, lt, **kw):
    c = _conn(); now = datetime.now().isoformat()
    ex = c.execute("""SELECT id FROM topology_links
        WHERE src_device=? AND dst_device=? AND src_port=? AND dst_port=? AND link_type=?""",
        (src,dst,sp,dp,lt)).fetchone()
    if ex:
        c.execute("""UPDATE topology_links SET metric=?,discovered_via=?,updated_at=? WHERE id=?""",
            (kw.get("metric",1), kw.get("discovered_via","auto"), now, ex[0]))
    else:
        c.execute("""INSERT INTO topology_links (src_device,dst_device,src_port,dst_port,link_type,metric,discovered_via,updated_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (src,dst,sp,dp,lt, kw.get("metric",1), kw.get("discovered_via","auto"), now))
    c.commit(); c.close()

def topo_get(link_type=None):
    c = _conn()
    if link_type:
        links = c.execute("SELECT * FROM topology_links WHERE link_type=?",(link_type,)).fetchall()
    else:
        links = c.execute("SELECT * FROM topology_links").fetchall()
    devs = c.execute("SELECT id,hostname,mgmt_ip,vendor,device_type,site,status FROM devices").fetchall()
    c.close()
    return {"devices":[dict(d) for d in devs], "links":[dict(l) for l in links]}


# ── Jobs ──────────────────────────────────────────────────────────────────────
def job_create(did, jtype):
    c = _conn(); cur = c.cursor()
    cur.execute("INSERT INTO jobs (device_id,job_type,status) VALUES (?,?,'pending')",(did,jtype))
    c.commit(); jid = cur.lastrowid; c.close(); return jid

def job_update(jid, status, result=None, error=None):
    c = _conn(); now = datetime.now().isoformat()
    if status == "running":
        c.execute("UPDATE jobs SET status=?,started_at=? WHERE id=?",(status,now,jid))
    else:
        c.execute("UPDATE jobs SET status=?,result_json=?,error=?,finished_at=? WHERE id=?",
            (status, json.dumps(result) if result else "", error or "", now, jid))
    c.commit(); c.close()

def job_get(jid):
    c = _conn()
    r = c.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    c.close(); return dict(r) if r else None

def job_list(did=None, limit=100):
    c = _conn()
    if did:
        rows = c.execute("SELECT * FROM jobs WHERE device_id=? ORDER BY id DESC LIMIT ?",(did,limit)).fetchall()
    else:
        rows = c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?",(limit,)).fetchall()
    c.close(); return [dict(r) for r in rows]


# ── Command history ───────────────────────────────────────────────────────────
def log_cmd(did, cmd, out):
    c = _conn()
    c.execute("INSERT INTO cmd_history (device_id,command,output) VALUES (?,?,?)",(did,cmd,out[:50000]))
    c.commit(); c.close()

def cmd_history(did, limit=50):
    c = _conn()
    rows = c.execute("SELECT * FROM cmd_history WHERE device_id=? ORDER BY id DESC LIMIT ?",(did,limit)).fetchall()
    c.close(); return [dict(r) for r in rows]


# ── Stats ─────────────────────────────────────────────────────────────────────
def stats():
    c = _conn()
    r = lambda q: c.execute(q).fetchone()[0]
    s = {
        "devices": {"total":r("SELECT COUNT(*) FROM devices"),
                    "up":   r("SELECT COUNT(*) FROM devices WHERE status='up'"),
                    "down": r("SELECT COUNT(*) FROM devices WHERE status='down'"),
                    "unknown": r("SELECT COUNT(*) FROM devices WHERE status='unknown'")},
        "topology": {"l2_links":  r("SELECT COUNT(*) FROM topology_links WHERE link_type='l2'"),
                     "l3_links":  r("SELECT COUNT(*) FROM topology_links WHERE link_type='ospf'"),
                     "lsdb_lsas": r("SELECT COUNT(*) FROM ospf_lsdb"),
                     "ospf_nbrs": r("SELECT COUNT(*) FROM ospf_adjacencies"),
                     "lldp_nbrs": r("SELECT COUNT(*) FROM lldp_neighbors")},
        "jobs_running": r("SELECT COUNT(*) FROM jobs WHERE status='running'"),
    }
    c.close(); return s


# ── Topology com nós externos (dispositivos não cadastrados) ──────────────────
def topo_upsert_external(src_id, neighbor_name, src_port, dst_port, lt, **kw):
    """
    Cria/atualiza link para vizinho LLDP que não está no banco como device.
    Usa tabela external_neighbors para guardar nós externos.
    """
    c = _conn()
    # Garante tabela
    c.execute("""CREATE TABLE IF NOT EXISTS external_neighbors (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        name           TEXT NOT NULL UNIQUE,
        chassis_id     TEXT DEFAULT '',
        mgmt_ip        TEXT DEFAULT '',
        vendor_guess   TEXT DEFAULT ''
    )""")
    # Upsert neighbor
    c.execute("INSERT OR IGNORE INTO external_neighbors (name) VALUES (?)", (neighbor_name,))
    row = c.execute("SELECT id FROM external_neighbors WHERE name=?",(neighbor_name,)).fetchone()
    ext_id = row[0]
    c.commit(); c.close()

    # Agora cria link na topology_links usando ext_id negativo para distinguir
    # Usa tabela separada: external_topology_links
    c = _conn()
    c.execute("""CREATE TABLE IF NOT EXISTS external_topology_links (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        src_device     INTEGER NOT NULL,
        dst_external   INTEGER NOT NULL,
        src_port       TEXT DEFAULT '',
        dst_port       TEXT DEFAULT '',
        link_type      TEXT DEFAULT 'l2',
        discovered_via TEXT DEFAULT 'lldp',
        updated_at     TEXT DEFAULT (datetime('now')),
        UNIQUE(src_device, dst_external, src_port, link_type)
    )""")
    now = datetime.now().isoformat()
    c.execute("""INSERT OR REPLACE INTO external_topology_links
        (src_device,dst_external,src_port,dst_port,link_type,discovered_via,updated_at)
        VALUES (?,?,?,?,?,?,?)""",
        (src_id, ext_id, src_port, dst_port, lt, kw.get("discovered_via","lldp"), now))
    c.commit(); c.close()


def topo_get_full(link_type=None):
    """
    Retorna topologia completa incluindo:
    - Devices cadastrados + links entre eles
    - Nós externos (vizinhos LLDP não cadastrados)
    """
    c = _conn()
    devs  = c.execute("SELECT id,hostname,mgmt_ip,vendor,device_type,site,status FROM devices").fetchall()
    links = []
    if link_type:
        rows = c.execute("SELECT * FROM topology_links WHERE link_type=?",(link_type,)).fetchall()
    else:
        rows = c.execute("SELECT * FROM topology_links").fetchall()
    for r in rows:
        links.append(dict(r))

    # External nodes (from LLDP discovery)
    try:
        c.execute("SELECT * FROM external_neighbors")
        ext_nbrs = c.execute("SELECT * FROM external_neighbors").fetchall()
        ext_links = c.execute("SELECT * FROM external_topology_links").fetchall()
        if link_type and link_type != "l2":
            ext_links = []
    except Exception:
        ext_nbrs = []; ext_links = []

    c.close()
    return {
        "devices":   [dict(d) for d in devs],
        "links":     links,
        "external_nodes": [dict(e) for e in ext_nbrs],
        "external_links": [dict(e) for e in ext_links],
    }

def save_ospf_graph(device_id: int, graph: dict):
    """Salva grafo OSPF completo (nodes+edges+stats) para a API de topologia."""
    c = _conn()
    c.execute("""CREATE TABLE IF NOT EXISTS ospf_graphs (
        device_id  INTEGER PRIMARY KEY,
        graph_json TEXT    NOT NULL,
        updated_at TEXT    DEFAULT (datetime('now'))
    )""")
    import json
    c.execute("INSERT OR REPLACE INTO ospf_graphs (device_id, graph_json, updated_at) VALUES (?,?,datetime('now'))",
              (device_id, json.dumps(graph)))
    c.commit(); c.close()


def get_ospf_graph(device_id: int = None) -> dict:
    """
    Retorna grafo OSPF completo.
    Se device_id=None, mescla grafos de todos os dispositivos.
    """
    import json
    c = _conn()
    try:
        c.execute("SELECT 1 FROM ospf_graphs LIMIT 1")
    except Exception:
        c.close()
        return {"nodes":[],"edges":[],"stats":{"node_count":0,"edge_count":0}}

    if device_id:
        row = c.execute("SELECT graph_json FROM ospf_graphs WHERE device_id=?", (device_id,)).fetchone()
        c.close()
        return json.loads(row[0]) if row else {"nodes":[],"edges":[]}

    # Mescla todos os grafos (NetworkX deduplica)
    rows = c.execute("SELECT graph_json FROM ospf_graphs").fetchall()
    c.close()
    all_nodes, all_edges = {}, {}
    for row in rows:
        g = json.loads(row[0])
        for n in g.get("nodes",[]): all_nodes[n["id"]] = n
        for e in g.get("edges",[]):
            key = tuple(sorted([e.get("src",e.get("from","")), e.get("dst",e.get("to",""))]))
            if key not in all_edges or e.get("cost",1) < all_edges[key].get("cost",9999):
                all_edges[key] = e
    nodes = list(all_nodes.values())
    edges = list(all_edges.values())
    return {"nodes": nodes, "edges": edges,
            "stats": {"node_count":len(nodes),"edge_count":len(edges)}}
