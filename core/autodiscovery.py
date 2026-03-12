"""
autodiscovery.py — Descoberta automática em cadeia via LLDP

Funcionamento:
  1. Parte de um "seed" (switch já cadastrado)
  2. Coleta LLDP desse switch
  3. Para cada vizinho com IP de gerência, tenta SSH com as mesmas credenciais
  4. Se conseguir conectar, cadastra o novo dispositivo
  5. Repete recursivamente (BFS) até profundidade máxima ou sem novos vizinhos

Isso resolve o problema de 60 switches:
  - Cadastra 1 switch manualmente
  - Clica "Auto-Descobrir" → o sistema descobre e cadastra todos os vizinhos
"""
import logging, threading, time
from collections import deque
from datetime import datetime

from core.connector import DeviceConnection, tcp_reachable
from core.parsers import get_cmds, parse_lldp, parse_version
import core.db as db

log = logging.getLogger("netops.autodiscovery")

# IPs que nunca devem ser cadastrados automaticamente
BLACKLIST_PREFIXES = ["127.", "0.0.0.", "255.255.255."]


def autodiscover(seed_device_id: int, max_depth: int = 5,
                 credential_overrides: dict = None) -> dict:
    """
    BFS a partir de seed_device_id.
    Para cada vizinho LLDP com IP, tenta conectar usando as credenciais do
    dispositivo pai (ou credential_overrides se fornecido).

    Retorna:
      {"discovered": [lista de hostnames novos], "failed": [...], "total": N}
    """
    seed = db.device_get(seed_device_id)
    if not seed:
        raise ValueError(f"Dispositivo {seed_device_id} não encontrado")

    discovered = []
    failed     = []
    visited_ips = {seed["mgmt_ip"]}

    # BFS queue: (device_dict, depth)
    queue = deque([(seed, 0)])

    while queue:
        device, depth = queue.popleft()
        if depth >= max_depth:
            continue

        log.info("autodiscover: processando %s (depth=%d)", device["hostname"], depth)

        # Coleta LLDP desse dispositivo
        try:
            nbrs = _get_lldp(device)
        except Exception as e:
            log.warning("LLDP falhou em %s: %s", device["hostname"], e)
            continue

        for nbr in nbrs:
            mgmt_ip = nbr.get("mgmt_ip", "").strip()
            name    = nbr.get("system_name", "").strip()

            # Sem IP → não conseguimos conectar automaticamente
            if not mgmt_ip:
                log.debug("vizinho sem IP: %s", name)
                continue

            # Já visitado
            if mgmt_ip in visited_ips:
                continue

            # Blacklist
            if any(mgmt_ip.startswith(p) for p in BLACKLIST_PREFIXES):
                continue

            visited_ips.add(mgmt_ip)

            # Já está no banco?
            existing = db.device_by_ip(mgmt_ip)
            if existing:
                log.debug("já cadastrado: %s (%s)", name, mgmt_ip)
                queue.append((existing, depth + 1))
                continue

            # Tenta conectar com credenciais herdadas
            creds = credential_overrides or {
                "username": device["username"],
                "password": device["password"],
                "enable_pass": device.get("enable_pass",""),
            }

            new_dev = _try_connect_and_register(
                mgmt_ip, name, device, creds, depth
            )

            if new_dev:
                discovered.append({"hostname": new_dev["hostname"], "ip": mgmt_ip, "depth": depth+1})
                queue.append((new_dev, depth + 1))
            else:
                failed.append({"name": name, "ip": mgmt_ip, "depth": depth+1})

    log.info("autodiscovery concluída: %d novos, %d falhas", len(discovered), len(failed))
    return {
        "seed":       seed["hostname"],
        "discovered": discovered,
        "failed":     failed,
        "total_new":  len(discovered),
    }


def _get_lldp(device: dict) -> list:
    """Abre sessão e coleta LLDP."""
    vendor = device.get("vendor","cisco").lower()
    cmds   = get_cmds(vendor)
    with DeviceConnection(device) as conn:
        out = conn.cmd(cmds["lldp"])
        nbrs = parse_lldp(vendor, out)
    return nbrs


def _try_connect_and_register(ip: str, name: str, parent: dict,
                               creds: dict, depth: int) -> dict | None:
    """
    Tenta conectar em ip com as credenciais fornecidas.
    Se conseguir, detecta vendor, pega hostname real e cadastra.
    Retorna o device_dict cadastrado ou None se falhou.
    """
    # TCP reachability rápida
    port = int(parent.get("port", 22))
    if not tcp_reachable(ip, port, timeout=5):
        log.debug("não alcançável: %s:%s", ip, port)
        return None

    # Tenta os vendors mais comuns
    for vendor in ["huawei", "cisco", "juniper", "mikrotik"]:
        probe = {
            "id":         -1,
            "hostname":   name or ip,
            "mgmt_ip":    ip,
            "vendor":     vendor,
            "proto":      parent.get("proto","ssh"),
            "port":       port,
            "username":   creds["username"],
            "password":   creds["password"],
            "enable_pass":creds.get("enable_pass",""),
        }
        try:
            cmds = get_cmds(vendor)
            with DeviceConnection(probe) as conn:
                out  = conn.cmd(cmds["version"])
                info = parse_version(vendor, out)
                if not info:
                    continue  # provavelmente vendor errado

                hostname = info.get("hostname") or name or ip
                model    = info.get("model","")
                os_ver   = info.get("os_version","")

                # Cadastra
                new_id = db.device_create({
                    "hostname":    hostname,
                    "mgmt_ip":     ip,
                    "vendor":      vendor,
                    "device_type": "switch",
                    "proto":       parent.get("proto","ssh"),
                    "port":        port,
                    "username":    creds["username"],
                    "password":    creds["password"],
                    "enable_pass": creds.get("enable_pass",""),
                    "site":        parent.get("site","default"),
                    "description": f"Descoberto via LLDP de {parent['hostname']} (depth {depth})",
                })
                db.device_update(new_id, {
                    "model": model, "os_version": os_ver,
                    "status":"up", "last_seen": datetime.now().isoformat()
                })
                log.info("NOVO dispositivo cadastrado: %s (%s) vendor=%s depth=%d",
                         hostname, ip, vendor, depth)
                return db.device_get(new_id)

        except Exception as e:
            log.debug("vendor=%s ip=%s falhou: %s", vendor, ip, e)
            continue

    log.warning("não conseguiu detectar vendor em %s (%s)", name, ip)
    return None
