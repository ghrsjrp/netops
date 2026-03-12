"""
collector.py — Coleta dados de um dispositivo em UMA sessão SSH

Cada função de coleta:
 1. Abre UMA sessão DeviceConnection
 2. Roda todos os comandos necessários
 3. Faz parse e salva no banco
 4. Retorna dict com resultados/erros

collect_all() é a função principal: coleta tudo em uma sessão.
"""
import logging
import traceback
from datetime import datetime

from core.connector import DeviceConnection, tcp_reachable
from core.parsers import (
    get_cmds, parse_version, parse_interfaces,
    parse_lldp, parse_cdp, parse_ospf_nbr, parse_ospf_lsdb, parse_ospf_lsdb_full,
)
from core.topology import build_ospf_graph
import core.db as db

log = logging.getLogger("netops.collector")


def collect_all(device: dict) -> dict:
    """
    Abre UMA sessão SSH e coleta: version, interfaces, LLDP, OSPF neighbors, OSPF LSDB.
    Cada etapa é independente — falha de uma não cancela as demais.
    """
    did    = device["id"]
    vendor = device.get("vendor", "cisco").lower()
    cmds   = get_cmds(vendor)
    result = {"device_id": did, "hostname": device.get("hostname","?"), "steps": {}}

    log.info("collect_all → %s (%s) vendor=%s", device.get("hostname","?"), device["mgmt_ip"], vendor)

    with DeviceConnection(device) as conn:
        log.info("sessão aberta via %s", getattr(conn, '_mode', '?'))

        result["steps"]["version"]    = _step("version",    lambda: _do_version(conn, did, vendor, cmds))
        result["steps"]["interfaces"] = _step("interfaces", lambda: _do_interfaces(conn, did, vendor, cmds))
        result["steps"]["lldp"]       = _step("lldp",       lambda: _do_lldp(conn, did, vendor, cmds))
        result["steps"]["ospf_nbr"]   = _step("ospf_nbr",   lambda: _do_ospf_nbr(conn, did, vendor, cmds))
        result["steps"]["ospf_lsdb"]  = _step("ospf_lsdb",  lambda: _do_ospf_lsdb(conn, did, vendor, cmds))

    db.device_update(did, {"status": "up", "last_seen": datetime.now().isoformat()})
    log.info("collect_all concluído → %s: %s", device.get("hostname","?"),
             {k: ("OK" if v.get("ok") else "ERR") for k, v in result["steps"].items()})
    return result


def collect_lldp(device: dict) -> dict:
    did, vendor = device["id"], device.get("vendor","cisco").lower()
    cmds = get_cmds(vendor)
    with DeviceConnection(device) as conn:
        return _do_lldp(conn, did, vendor, cmds)


def collect_ospf(device: dict) -> dict:
    did, vendor = device["id"], device.get("vendor","cisco").lower()
    cmds = get_cmds(vendor)
    with DeviceConnection(device) as conn:
        nbr  = _do_ospf_nbr(conn, did, vendor, cmds)
        lsdb = _do_ospf_lsdb(conn, did, vendor, cmds)
    return {"nbr": nbr, "lsdb": lsdb}


def collect_interfaces(device: dict) -> dict:
    did, vendor = device["id"], device.get("vendor","cisco").lower()
    cmds = get_cmds(vendor)
    with DeviceConnection(device) as conn:
        return _do_interfaces(conn, did, vendor, cmds)


def run_command(device: dict, command: str) -> str:
    with DeviceConnection(device) as conn:
        out = conn.cmd(command)
    db.log_cmd(device["id"], command, out)
    return out


# ── Steps internos ─────────────────────────────────────────────────────────────
def _step(name: str, fn) -> dict:
    try:
        r = fn()
        return {"ok": True, **(r or {})}
    except Exception as e:
        log.warning("step [%s] erro: %s", name, e)
        return {"ok": False, "error": str(e), "traceback": traceback.format_exc()}


def _do_version(conn, did, vendor, cmds):
    out = conn.cmd(cmds["version"])
    db.log_cmd(did, cmds["version"], out)
    info = parse_version(vendor, out)
    if info:
        db.device_update(did, info)
    return {"info": info}


def _do_interfaces(conn, did, vendor, cmds):
    out = conn.cmd(cmds["ip_brief"])
    db.log_cmd(did, cmds["ip_brief"], out)
    ifaces = parse_interfaces(vendor, out)
    db.save_interfaces(did, ifaces)
    return {"count": len(ifaces)}


def _do_lldp(conn, did, vendor, cmds):
    out = conn.cmd(cmds["lldp"])
    db.log_cmd(did, cmds["lldp"], out)
    nbrs = parse_lldp(vendor, out)

    # CDP fallback para Cisco
    if vendor == "cisco" and not nbrs:
        out2 = conn.cmd(cmds.get("cdp", "show cdp neighbors detail"))
        db.log_cmd(did, "cdp", out2)
        nbrs = parse_cdp(out2)

    db.save_lldp(did, nbrs)
    _build_l2_topo(did, nbrs)
    return {"count": len(nbrs), "neighbors": [
        {"local_port": n["local_port"], "system_name": n["system_name"],
         "port_id": n["port_id"], "mgmt_ip": n.get("mgmt_ip","")} for n in nbrs
    ]}


def _do_ospf_nbr(conn, did, vendor, cmds):
    out = conn.cmd(cmds["ospf_nbr"])
    db.log_cmd(did, cmds["ospf_nbr"], out)
    nbrs = parse_ospf_nbr(vendor, out)
    db.save_ospf_nbr(did, nbrs)
    return {"count": len(nbrs)}


def _do_ospf_lsdb(conn, did, vendor, cmds):
    out = conn.cmd(cmds["ospf_lsdb"])
    db.log_cmd(did, cmds["ospf_lsdb"], out)

    # Diagnóstico: salva raw output em arquivo para inspeção manual
    try:
        import pathlib
        raw_path = pathlib.Path(f"/tmp/lsdb_raw_{did}.txt")
        raw_path.write_text(out, encoding="utf-8", errors="replace")
        log.warning("LSDB raw (%d chars) → %s", len(out), raw_path)
    except Exception:
        pass
    log.warning("LSDB raw primeiras 2000 chars:\n%s", out[:2000])

    # Parser completo (NetVis-based): retorna {nodes, edges, lsas, stats}
    graph = parse_ospf_lsdb_full(vendor, out)
    lsas  = graph.get("lsas", [])
    stats = graph.get("stats", {})
    log.info("LSDB: %d LSAs, %d nós, %d arestas — dispositivo %s",
             stats.get("lsa_count",0), stats.get("node_count",0),
             stats.get("edge_count",0), did)

    if lsas:
        db.save_ospf_lsdb(did, lsas)

    if graph.get("edges"):
        db.save_ospf_topo(did, graph["edges"])
        # Salva grafo completo para API /topology/ospf
        db.save_ospf_graph(did, graph)
        _build_l3_topo_from_lsdb(graph)

    return {"lsa_count": len(lsas), "node_count": stats.get("node_count",0),
            "edge_count": stats.get("edge_count",0)}


def _build_l2_topo(did: int, nbrs: list):
    """
    Cria links L2 na tabela topology_links.
    Estratégia de match:
      1. Por mgmt_ip (se disponível)
      2. Por hostname exato
      3. Por hostname parcial (o nome pode estar truncado com "...")
    """
    device = db.device_get(did)
    if not device:
        return

    all_devs = db.device_list()

    for nbr in nbrs:
        nbr_dev = None
        name    = nbr.get("system_name", "")

        # 1. Por IP
        if nbr.get("mgmt_ip"):
            nbr_dev = db.device_by_ip(nbr["mgmt_ip"])

        # 2. Por hostname exato
        if not nbr_dev and name:
            nbr_dev = db.device_by_hostname(name)

        # 3. Por prefixo (nome truncado: "MIKROTIK CCR1009 BORD" casa com "MIKROTIK CCR1009 BORDER-01")
        if not nbr_dev and name and len(name) >= 8:
            # Remove "..." e espaços finais, busca por prefixo
            prefix = name.rstrip(". ").strip()
            for d in all_devs:
                h = d.get("hostname", "")
                if h.upper().startswith(prefix.upper()) or prefix.upper().startswith(h.upper()[:len(prefix)]):
                    nbr_dev = d
                    break

        if nbr_dev and nbr_dev["id"] != did:
            db.topo_upsert(
                did, nbr_dev["id"],
                nbr.get("local_port", ""),
                nbr.get("port_id", ""),
                "l2",
                metric=1,
                discovered_via="lldp",
                neighbor_name=name,
            )
            log.debug("L2 link: %s[%s] ↔ %s[%s]",
                      device["hostname"], nbr.get("local_port",""),
                      nbr_dev["hostname"], nbr.get("port_id",""))
        else:
            # Salva como "unresolved" para aparecer na topologia como nó externo
            db.topo_upsert_external(did, name,
                                    nbr.get("local_port",""), nbr.get("port_id",""),
                                    "l2", discovered_via="lldp")


def _build_l3_topo_from_lsdb(graph: dict):
    """Cruza router-IDs do grafo OSPF com IPs de gerência cadastrados."""
    all_devs = db.device_list()
    # Mapa IP → device_id (verifica mgmt_ip e interfaces conhecidas)
    ip_to_id = {d["mgmt_ip"]: d["id"] for d in all_devs}

    # Também tenta cruzar interfaces
    for dev in all_devs:
        ifaces = db.get_interfaces(dev["id"])
        for iface in ifaces:
            if iface.get("ip"):
                ip_to_id[iface["ip"]] = dev["id"]

    linked = 0
    for edge in graph["edges"]:
        src_id = ip_to_id.get(edge["src"])
        dst_id = ip_to_id.get(edge["dst"])
        if src_id and dst_id and src_id != dst_id:
            db.topo_upsert(src_id, dst_id,
                           edge.get("src_ip",""), edge.get("dst_ip",""),
                           "ospf", metric=edge.get("metric",1),
                           discovered_via="lsdb")
            linked += 1
    log.info("L3 topo: %d links criados de %d arestas OSPF", linked, len(graph["edges"]))
