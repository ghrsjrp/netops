"""
jobs.py — Execução assíncrona de coletas (threads daemon)
"""
import logging, threading, traceback
from datetime import datetime
import core.db as db
from core.collector import collect_all, collect_lldp, collect_ospf, collect_interfaces
from core.connector import tcp_reachable

log = logging.getLogger("netops.jobs")

JOB_FNS = {
    "full":         lambda d: collect_all(d),
    "lldp":         lambda d: collect_lldp(d),
    "ospf":         lambda d: collect_ospf(d),
    "interfaces":   lambda d: collect_interfaces(d),
    "reachability": lambda d: {"reachable": tcp_reachable(d["mgmt_ip"], int(d.get("port",22)))},
}


def launch(device_id: int, job_type: str) -> int:
    """Cria job e lança thread. Retorna job_id imediatamente."""
    if job_type not in JOB_FNS:
        raise ValueError(f"job_type inválido: {job_type!r}. Válidos: {list(JOB_FNS)}")
    jid = db.job_create(device_id, job_type)
    t = threading.Thread(target=_run, args=(jid, device_id, job_type), daemon=True)
    t.start()
    return jid


def _run(jid: int, did: int, jtype: str):
    db.job_update(jid, "running")
    device = db.device_get(did)
    if not device:
        db.job_update(jid, "error", error="Dispositivo não encontrado")
        return
    try:
        log.info("Job #%s [%s] → %s (%s)", jid, jtype, device.get("hostname","?"), device["mgmt_ip"])
        result = JOB_FNS[jtype](device)
        db.job_update(jid, "done", result=result)
        db.device_update(did, {"status":"up","last_seen":datetime.now().isoformat()})
        log.info("Job #%s concluído", jid)
    except Exception as e:
        tb = traceback.format_exc()
        log.error("Job #%s ERRO: %s\n%s", jid, e, tb)
        db.job_update(jid, "error", error=f"{e}\n\n{tb}")
        db.device_update(did, {"status":"down"})
