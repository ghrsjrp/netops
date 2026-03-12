"""
parsers.py — Extrai dados de outputs CLI de equipamentos de rede
Vendors: Cisco, Juniper, Huawei VRP, MikroTik
"""
import re
from collections import defaultdict
from core.parsers_huawei_ospf import parse_huawei_lsdb as _parse_huawei_lsdb_full

# ── Comandos por vendor ───────────────────────────────────────────────────────
CMDS = {
    "cisco": {
        "version":    "show version",
        "ip_brief":   "show ip interface brief",
        "lldp":       "show lldp neighbors detail",
        "cdp":        "show cdp neighbors detail",
        "ospf_nbr":   "show ip ospf neighbor",
        "ospf_lsdb":  "show ip ospf database router",
        "bgp":        "show bgp summary",
    },
    "juniper": {
        "version":    "show version",
        "ip_brief":   "show interfaces terse",
        "lldp":       "show lldp neighbors",
        "ospf_nbr":   "show ospf neighbor",
        "ospf_lsdb":  "show ospf database detail",
        "bgp":        "show bgp summary",
    },
    "huawei": {
        "version":    "display version",
        "ip_brief":   "display ip interface brief",
        "lldp":       "display lldp neighbor brief",
        "ospf_nbr":   "display ospf peer",
        "ospf_lsdb":  "display ospf lsdb router",
        "bgp":        "display bgp summary",
    },
    "mikrotik": {
        "version":    "/system resource print",
        "ip_brief":   "/ip address print",
        "lldp":       "/ip neighbor print detail",
        "ospf_nbr":   "/routing ospf neighbor print",
        "ospf_lsdb":  "/routing ospf lsa print detail",
        "bgp":        "/routing bgp peer print",
    },
}

def get_cmds(vendor: str) -> dict:
    return CMDS.get(vendor.lower(), CMDS["cisco"])


# ── Version ───────────────────────────────────────────────────────────────────
def parse_version(vendor: str, out: str) -> dict:
    v = vendor.lower()
    info = {}
    if v == "cisco":
        m = re.search(r"Version\s+([\d\w\.():]+)", out)
        if m: info["os_version"] = m.group(1).rstrip(",")
        m = re.search(r"^(\S+)\s+uptime", out, re.M)
        if m: info["hostname"] = m.group(1)
        m = re.search(r"cisco\s+(\S+).*?processor", out, re.I)
        if m: info["model"] = m.group(1)
    elif v == "juniper":
        m = re.search(r"Junos:\s+(\S+)", out)
        if m: info["os_version"] = m.group(1)
        m = re.search(r"Hostname:\s+(\S+)", out)
        if m: info["hostname"] = m.group(1)
        m = re.search(r"Model:\s+(\S+)", out)
        if m: info["model"] = m.group(1)
    elif v == "huawei":
        m = re.search(r"VRP.{0,40}V([\d\.R]+)", out)
        if m: info["os_version"] = "VRP V" + m.group(1)
        m = re.search(r"HUAWEI\s+(\S+)", out)
        if m: info["model"] = m.group(1)
        # hostname from prompt: <HOSTNAME>
        m = re.search(r"<([^>]+)>", out)
        if m: info["hostname"] = m.group(1)
    elif v == "mikrotik":
        m = re.search(r"version:\s+(\S+)", out)
        if m: info["os_version"] = m.group(1)
        m = re.search(r"board-name:\s+(.+)", out)
        if m: info["model"] = m.group(1).strip()
    return info


# ── Interfaces ────────────────────────────────────────────────────────────────
def parse_interfaces(vendor: str, out: str) -> list:
    v = vendor.lower()
    ifaces = []
    if v == "cisco":
        for ln in out.splitlines():
            m = re.match(r"(\S+)\s+([\d.]+|unassigned)\s+\S+\s+\S+\s+(\S+)\s+(\S+)", ln.strip())
            if m and not ln.strip().startswith("Interface"):
                ifaces.append({"name":m.group(1),"ip":m.group(2) if m.group(2)!="unassigned" else "",
                                "admin":m.group(3),"oper":m.group(4)})
    elif v == "juniper":
        for ln in out.splitlines():
            m = re.match(r"(\S+)\s+(\S+)\s+(\S+)(?:\s+([\d.]+/\d+))?", ln.strip())
            if m and not ln.strip().startswith("Interface"):
                ifaces.append({"name":m.group(1),"admin":m.group(2),"oper":m.group(3),
                                "ip":m.group(4).split("/")[0] if m.group(4) else ""})
    elif v == "huawei":
        for ln in out.splitlines():
            ln = ln.strip()
            if not ln or ln.startswith(("Interface","*","-","IP","Phy","Vlan")): continue
            p = ln.split()
            if len(p) < 2: continue
            name = p[0]
            if not re.match(r"[A-Za-z]", name): continue
            ip = ""
            for tok in p[1:]:
                if re.match(r"\d+\.\d+\.\d+\.\d+", tok):
                    ip = tok.split("/")[0]; break
            ifaces.append({"name":name,"ip":ip,
                           "admin":p[2] if len(p)>2 else "",
                           "oper": p[3] if len(p)>3 else ""})
    elif v == "mikrotik":
        cur = {}
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.startswith("address="):
                if cur: ifaces.append(cur)
                cur = {"name":"","ip":ln.split("=",1)[1].split("/")[0],"admin":"up","oper":"up"}
            elif ln.startswith("interface=") and cur:
                cur["name"] = ln.split("=",1)[1].strip()
        if cur: ifaces.append(cur)
    return ifaces


# ═════════════════════════════════════════════════════════════════════════════
# LLDP — PARSER PRINCIPAL
#
# Formato Huawei brief (REAL, colunas de largura fixa):
#   Local Intf       Neighbor Dev             Neighbor Intf     Exptime(s)
#   XGE0/0/2         MIKROTIK CCR1009 BORD... sfp-sfpplus1      109
#
# Peculiaridades:
#   - Nomes truncados com "..."  (col 17-42, 25 chars)
#   - Múltiplas linhas por porta física (VLANs/bridges do mesmo vizinho)
#   - "-" como device name (MAC desconhecido)
#   - Precisamos DEDUPLICA por (local_port, neighbor_canonical_name)
# ═════════════════════════════════════════════════════════════════════════════

def parse_lldp(vendor: str, out: str) -> list:
    v = vendor.lower()
    if v == "huawei":
        return _lldp_huawei(out)
    elif v == "cisco":
        return _lldp_cisco(out)
    elif v == "juniper":
        return _lldp_juniper(out)
    elif v == "mikrotik":
        return _lldp_mikrotik(out)
    return []


def _lldp_huawei(out: str) -> list:
    """
    Parseia 'display lldp neighbor brief' do Huawei VRP.

    Saída real:
      Local Intf       Neighbor Dev             Neighbor Intf     Exptime(s)
      XGE0/0/2         MIKROTIK CCR1009 BORD... sfp-sfpplus1      109

    Colunas (largura fixa baseada na header):
      col 0-16 : Local Intf     (17 chars)
      col 17-41: Neighbor Dev   (25 chars)
      col 42-67: Neighbor Intf  (26 chars)
      col 68+  : Exptime

    Deduplicação:
      Vários entries com mesma porta + mesmo vizinho (nomes de VLANs/bridges)
      → agrupamos por (local_port, neighbor_dev) e guardamos só o 1º port_id
        que parece ser interface física (não VLAN/BRIDGE/etc).
    """
    # Remove prompt e linhas de cabeçalho
    lines = []
    for ln in out.splitlines():
        s = ln.strip()
        if not s: continue
        # Pula header, prompt e separadores
        if re.match(r"^[<\[]", s): continue          # prompt
        if re.match(r"^Local\s+Intf", s): continue   # header
        if re.match(r"^-+$", s): continue            # separador
        lines.append(ln)

    # Detecta posições das colunas a partir da header (se disponível)
    # Se não encontrar, usa posições padrão
    col_dev  = 17
    col_intf = 42
    col_exp  = 68

    # Tenta achar header para calcular posições reais
    for ln in out.splitlines():
        if re.search(r"Local\s+Intf\s+Neighbor Dev", ln):
            # encontra posição de "Neighbor Dev" e "Neighbor Intf"
            m = re.search(r"(Neighbor Dev\s+)(Neighbor Intf)", ln)
            if m:
                col_dev  = ln.index("Neighbor Dev")
                col_intf = ln.index("Neighbor Intf")
                # Exptime pode não ter posição fixa, pega resto
            break

    raw = []   # lista de (local_port, dev_name, port_id, exptime)
    for ln in lines:
        if len(ln) < col_dev + 3:
            continue
        local_port = ln[:col_dev].strip()
        dev_name   = ln[col_dev:col_intf].strip()
        rest       = ln[col_intf:].strip()

        # Separa port_id de exptime (número no final)
        exp_m = re.search(r"\s+(\d+)\s*$", rest)
        exptime  = exp_m.group(1) if exp_m else ""
        port_id  = rest[:exp_m.start()].strip() if exp_m else rest

        if not local_port:
            continue

        # Normaliza: remove "..." no final do nome
        dev_clean = dev_name.rstrip(".").strip()
        raw.append((local_port, dev_name, dev_clean, port_id, exptime))

    # Agrupa por (local_port, dev_clean) — deduplicação de VLANs/bridges
    # Mesma porta física ↔ mesmo vizinho aparecem N vezes com ports diferentes
    groups = defaultdict(list)
    for local_port, dev_name, dev_clean, port_id, exptime in raw:
        groups[(local_port, dev_clean)].append((dev_name, port_id, exptime))

    # Para cada grupo, escolhe o "melhor" port_id:
    # Preferência: porta física (sfp, eth, GE, XGE) sobre VLAN/BRIDGE/VLAN-PON
    def score_port(pid):
        p = pid.lower()
        if re.match(r"(eth|sfp|ge|xge|ether|100ge|bundle|lo)", p): return 0
        if "bridge" in p or "vlan" in p or "transporte" in p: return 2
        return 1

    result = []
    for (local_port, dev_clean), entries in groups.items():
        # Escolhe melhor port_id
        best = sorted(entries, key=lambda x: score_port(x[1]))[0]
        dev_name, port_id, exptime = best
        # Ignora entries com device "-" (apenas MAC)
        if dev_clean in ("-", ""):
            continue
        result.append({
            "local_port":   local_port,
            "system_name":  dev_clean,
            "port_id":      port_id,
            "chassis_id":   "",
            "mgmt_ip":      "",
            "exptime":      exptime,
            # Guarda todos os port_ids observados (bridges/VLANs) para contexto
            "all_ports":    [e[1] for e in entries],
        })

    return result


def _lldp_cisco(out: str) -> list:
    """Cisco 'show lldp neighbors detail'"""
    nbrs, cur = [], {}
    for ln in out.splitlines():
        s = ln.strip()
        if re.match(r"^-+$", s):
            if cur.get("local_port"): nbrs.append(cur)
            cur = {}
        elif s.startswith("Local Intf"):
            cur["local_port"] = re.sub(r"Local Intf\s*[:\-]\s*","",s).strip()
        elif s.startswith("Chassis id"):
            cur["chassis_id"] = re.sub(r"Chassis id\s*[:\-]\s*","",s).strip()
        elif s.startswith("Port id"):
            cur["port_id"] = re.sub(r"Port id\s*[:\-]\s*","",s).strip()
        elif s.startswith("System Name"):
            cur["system_name"] = re.sub(r"System Name\s*[:\-]\s*","",s).strip()
        elif "IP address:" in s or "Management Addresses" in s:
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", s)
            if m and "mgmt_ip" not in cur: cur["mgmt_ip"] = m.group(1)
    if cur.get("local_port"): nbrs.append(cur)
    return nbrs


def _lldp_juniper(out: str) -> list:
    nbrs, cur = [], {}
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("Local Interface"):
            if cur: nbrs.append(cur)
            cur = {"local_port": s.split()[-1].rstrip(",")}
        elif "Chassis ID" in s:   cur["chassis_id"] = s.split(":",1)[-1].strip()
        elif "Port ID" in s:       cur["port_id"] = s.split(":",1)[-1].strip()
        elif "System Name" in s:   cur["system_name"] = s.split(":",1)[-1].strip()
        elif "Management Address" in s:
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", s)
            if m: cur["mgmt_ip"] = m.group(1)
    if cur: nbrs.append(cur)
    return nbrs


def _lldp_mikrotik(out: str) -> list:
    nbrs, cur = [], {}
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("interface="):
            if cur: nbrs.append(cur)
            cur = {"local_port": s.split("=",1)[1]}
        elif s.startswith("identity="):    cur["system_name"] = s.split("=",1)[1]
        elif s.startswith("mac-address="): cur["chassis_id"]  = s.split("=",1)[1]
        elif s.startswith("interface-name="): cur["port_id"]  = s.split("=",1)[1]
        elif s.startswith("address="):     cur["mgmt_ip"]     = s.split("=",1)[1]
    if cur: nbrs.append(cur)
    return nbrs


def parse_cdp(out: str) -> list:
    nbrs, cur = [], {}
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("Device ID:"):
            if cur: nbrs.append(cur)
            cur = {"system_name": s.split(":",1)[1].strip()}
        elif s.startswith(("IP address:", "IPv4 Address:")):
            cur["mgmt_ip"] = s.split(":",1)[1].strip()
        elif s.startswith("Interface:"):
            pts = s.split(",")
            cur["local_port"] = pts[0].split(":",1)[1].strip() if pts else ""
            if len(pts) > 1:
                cur["port_id"] = pts[1].replace("Port ID (outgoing port):","").strip()
        elif s.startswith("Platform:"):
            cur["system_desc"] = s.split(":",1)[1].strip()
    if cur: nbrs.append(cur)
    return nbrs


# ── OSPF Neighbors ────────────────────────────────────────────────────────────
def parse_ospf_nbr(vendor: str, out: str) -> list:
    v = vendor.lower()
    nbrs = []
    if v == "cisco":
        for ln in out.splitlines():
            m = re.match(
                r"\s*(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s+(\S+)\s+\S+\s+(\d+\.\d+\.\d+\.\d+)\s+(\S+)", ln)
            if m:
                nbrs.append({"router_id":m.group(1),"priority":m.group(2),
                             "state":m.group(3),"ip":m.group(4),"iface":m.group(5),"area":"0"})
    elif v == "huawei":
        area = "0"
        for ln in out.splitlines():
            am = re.search(r"[Aa]rea\s*[:\s]+(\d+\.\d+\.\d+\.\d+|\d+)", ln)
            if am: area = am.group(1); continue
            m = re.match(
                r"\s*(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+\S+\s+(\S+)\s+\S+\s+(\d+)\s+(\S+)\s+(\S+)",
                ln)
            if m:
                nbrs.append({"router_id":m.group(1),"ip":m.group(2),"state":m.group(3),
                             "priority":m.group(4),"dead_time":m.group(5),
                             "iface":m.group(6),"area":area})
    elif v == "juniper":
        for ln in out.splitlines():
            m = re.match(
                r"\s*(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s+(\S+)\s+\S+\s+(\S+)\s+(\d+\.\d+\.\d+\.\d+)", ln)
            if m:
                nbrs.append({"router_id":m.group(1),"priority":m.group(2),
                             "state":m.group(3),"iface":m.group(4),"ip":m.group(5),"area":"0"})
    elif v == "mikrotik":
        cur = {}
        for ln in out.splitlines():
            s = ln.strip()
            if s.startswith("router-id="): cur = {"router_id":s.split("=",1)[1]}
            elif s.startswith("address=") and cur:  cur["ip"] = s.split("=",1)[1]
            elif s.startswith("state=") and cur:
                cur["state"] = s.split("=",1)[1]; nbrs.append(cur); cur={}
    return nbrs


# ── OSPF LSDB (LSA tipo Router) ───────────────────────────────────────────────
def parse_ospf_lsdb(vendor: str, out: str) -> list:
    """
    Retorna lista de LSAs raw para compatibilidade com o banco.
    Para Huawei, usa o parser completo (NetVis-based) e extrai as LSAs.
    """
    v = vendor.lower()
    if v == "cisco":    return _lsdb_cisco(out)
    elif v == "huawei":
        result = _parse_huawei_lsdb_full(out)
        return result.get("lsas", [])
    elif v == "juniper":return _lsdb_juniper(out)
    return []

def parse_ospf_lsdb_full(vendor: str, out: str) -> dict:
    """
    Retorna grafo completo {nodes, edges, lsas, stats}.
    Usado pela topologia OSPF e análise de rede.
    """
    v = vendor.lower()
    if v == "huawei":
        return _parse_huawei_lsdb_full(out)
    # Para outros vendors, converte LSAs em grafo via topology.py
    from core.topology import build_ospf_graph
    lsas = parse_ospf_lsdb(vendor, out)
    graph = build_ospf_graph(lsas)
    # Adiciona formato compatível
    nodes = [{"id":n["id"],"label":n.get("label",n["id"]),"router_id":n["id"],"x":0,"y":0} for n in graph["nodes"]]
    edges = [{"id":f"e{i}","src":e["src"],"dst":e["dst"],"from":e["src"],"to":e["dst"],
              "cost":e.get("metric",1),"metric":e.get("metric",1),"label":str(e.get("metric",1)),
              "src_ip":e.get("src_ip",""),"dst_ip":e.get("dst_ip",""),"area":e.get("area","0")}
             for i,e in enumerate(graph["edges"])]
    return {"nodes":nodes,"edges":edges,"lsas":lsas,"stats":{"node_count":len(nodes),"edge_count":len(edges),"lsa_count":len(lsas),"vendor":vendor}}


def _lsdb_cisco(out: str) -> list:
    lsas, cur, area, in_links = [], None, "0", False
    for ln in out.splitlines():
        am = re.search(r"Area\s+(\S+)\s+Link|OSPF Router with ID.*Area\s+([\d.]+)", ln)
        if am: area = (am.group(1) or am.group(2) or "0").rstrip(")")
        adv = re.search(r"Advertising Router:\s+(\S+)", ln)
        if adv:
            if cur: lsas.append(cur)
            cur = {"adv_router": adv.group(1), "area": area, "links": []}
            in_links = False
        if not cur: continue
        if re.search(r"LS age:", ln):
            m = re.search(r"(\d+)", ln.split("age:")[-1])
            if m: cur["age"] = int(m.group(1))
        if re.search(r"Number of Links|Link connected to:", ln): in_links = True
        if not in_links: continue
        m = re.search(r"Link connected to:\s+(.+)", ln)
        if m: cur["_lt"] = m.group(1).strip(); cur["_lid"] = ""; cur["_ld"] = ""
        m = re.search(r"\(Link ID\).*?:\s+(\S+)", ln)
        if m: cur["_lid"] = m.group(1)
        m = re.search(r"\(Link Data\).*?:\s+(\S+)", ln)
        if m: cur["_ld"] = m.group(1)
        m = re.search(r"TOS\s+0\s+Metrics?:\s+(\d+)|Metric:\s+(\d+)", ln)
        if m and "_lt" in cur:
            cur["links"].append({
                "link_id":   cur.pop("_lid",""), "link_data": cur.pop("_ld",""),
                "link_type": cur.pop("_lt",""),
                "metric":    int(m.group(1) or m.group(2))})
    if cur: lsas.append(cur)
    return lsas


def _lsdb_huawei(out: str) -> list:
    """
    'display ospf lsdb router' — Huawei VRP (formato real validado)

    Estrutura de cada LSA:
      Type      : Router
      Ls id     : 200.201.34.1
      Adv rtr   : 200.201.34.1      ← identificador do roteador anunciante
      Ls age    : 1195
      Link count: 10
      * Link ID : 200.201.34.2      ← router-id do vizinho (P-2-P) ou rede (StubNet)
        Data    : 10.255.10.1       ← IP local do link (P-2-P) ou máscara (StubNet)
        Link Type: P-2-P | StubNet | TransNet
        Metric  : 1                 ← finaliza o link
    """
    lsas, cur = [], None
    area = "0.0.0.0"

    for ln in out.splitlines():
        s = ln.strip()
        if not s:
            continue

        # Área: "Area: 0.0.0.0"
        m = re.search(r"Area\s*:\s*(\d+\.\d+\.\d+\.\d+|\d+)", s)
        if m:
            area = m.group(1)
            continue

        # "Type      : Router" — início de novo bloco LSA
        if re.match(r"Type\s*:\s*Router", s):
            if cur and cur.get("adv_router"):
                lsas.append(cur)
            cur = {"adv_router": "", "area": area, "links": [], "age": 0, "seq": ""}
            continue

        if cur is None:
            continue

        # "Adv rtr   : 200.201.34.1"
        m = re.match(r"Adv\s+rtr\s*:\s*(\S+)", s)
        if m:
            cur["adv_router"] = m.group(1)
            continue

        # "Ls age    : 1195"
        m = re.match(r"Ls\s+age\s*:\s*(\d+)", s)
        if m:
            cur["age"] = int(m.group(1))
            continue

        # "seq#      : 80006756"
        m = re.match(r"seq#\s*:\s*(\S+)", s)
        if m:
            cur["seq"] = m.group(1)
            continue

        # "* Link ID : 200.201.34.2"  (asterisco indica link)
        m = re.match(r"\*?\s*Link\s+ID\s*:\s*(\S+)", s)
        if m:
            cur["_lid"] = m.group(1)
            continue

        # "Data    : 10.255.10.1"
        m = re.match(r"Data\s*:\s*(\S+)", s)
        if m:
            cur["_ldat"] = m.group(1)
            continue

        # "Link Type: P-2-P"
        m = re.match(r"Link\s+Type\s*:\s*(\S+)", s)
        if m:
            cur["_ltyp"] = m.group(1)
            continue

        # "Metric  : 1"  ← finaliza o link atual
        m = re.match(r"Metric\s*:\s*(\d+)", s)
        if m and "_lid" in cur:
            cur["links"].append({
                "link_id":   cur.pop("_lid",   ""),
                "link_data": cur.pop("_ldat",  ""),
                "link_type": cur.pop("_ltyp",  ""),
                "metric":    int(m.group(1)),
            })

    if cur and cur.get("adv_router"):
        lsas.append(cur)

    # Limpa campos temporários que possam ter ficado sem Metric
    for lsa in lsas:
        for k in ("_lid", "_ldat", "_ltyp"):
            lsa.pop(k, None)

    return lsas


def _lsdb_juniper(out: str) -> list:
    lsas, cur = [], None
    for ln in out.splitlines():
        m = re.search(r"OSPF Router LSA.*Adv rtr\s+(\S+)", ln)
        if m:
            if cur: lsas.append(cur)
            cur = {"adv_router": m.group(1), "area": "0", "links": []}
        if not cur: continue
        m = re.search(r"area\s+(\S+)", ln, re.I)
        if m: cur["area"] = m.group(1)
        m = re.search(r"id\s+(\S+),\s+data\s+(\S+),\s+Type\s+(\S+).*metric\s+(\d+)", ln)
        if m:
            cur["links"].append({"link_id":m.group(1),"link_data":m.group(2),
                                  "link_type":m.group(3),"metric":int(m.group(4))})
    if cur: lsas.append(cur)
    return lsas
