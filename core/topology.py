"""
topology.py — Constrói e analisa grafos de topologia de rede

L2: baseado em LLDP/CDP
L3 OSPF: baseado em LSAs Router (tipo 1) — equivalente ao Topolograph

Funcionalidades:
- build_ospf_graph(lsas) → grafo completo
- dijkstra(graph, source) → SPF / menor caminho
- simulate_failure(graph, edge) → recalcula sem aquele link
- simulate_cost_change(graph, src, dst, new_cost) → recalcula com novo custo
"""
import heapq
from collections import defaultdict


# ── Graph Builder ──────────────────────────────────────────────────────────────
def build_ospf_graph(lsas: list) -> dict:
    """
    Recebe LSAs do tipo:
      {"adv_router":"x","area":"0","links":[{"link_id","link_data","link_type","metric"}]}

    Retorna:
      {
        "nodes": [{"id":"x","area":"0","label":"x","hostname":""},...],
        "edges": [{"id":"e1","src":"x","dst":"y","metric":10,"area":"0","src_ip":"","dst_ip":""},...],
        "areas": ["0",...],
      }
    """
    router_lsas = {}
    for lsa in lsas:
        rid = lsa.get("adv_router","")
        if rid:
            router_lsas[rid] = lsa

    nodes   = {}
    edges   = []
    seen    = set()
    edge_id = [0]

    def add_node(rid, area):
        if rid not in nodes:
            nodes[rid] = {"id": rid, "area": area, "label": rid, "hostname": ""}

    for rid, lsa in router_lsas.items():
        area = lsa.get("area","0")
        add_node(rid, area)

        for lnk in lsa.get("links", []):
            lt     = str(lnk.get("link_type","")).lower()
            lid    = lnk.get("link_id","")
            ldata  = lnk.get("link_data","")
            metric = int(lnk.get("metric", 1))

            # Point-to-point ou transit: lid é o router-id do vizinho
            if any(k in lt for k in ("point","p-2-p","p2p","transit","pointtopoint")):
                nbr = lid
                if not nbr or nbr == rid:
                    continue
                add_node(nbr, area)
                key = tuple(sorted([rid, nbr]))
                if key not in seen:
                    seen.add(key)
                    edge_id[0] += 1
                    edges.append({
                        "id":     f"e{edge_id[0]}",
                        "src":    rid,
                        "dst":    nbr,
                        "metric": metric,
                        "area":   area,
                        "src_ip": ldata,
                        "dst_ip": "",
                    })
            # Stub/loopback → não gera aresta

    # Enriquece dst_ip com o link_data reverso
    rid_to_lsa = router_lsas
    for edge in edges:
        dst_lsa = rid_to_lsa.get(edge["dst"])
        if dst_lsa:
            for lnk in dst_lsa.get("links",[]):
                if lnk.get("link_id") == edge["src"]:
                    edge["dst_ip"] = lnk.get("link_data","")
                    break

    areas = sorted(set(n["area"] for n in nodes.values()))
    return {
        "nodes": list(nodes.values()),
        "edges": edges,
        "areas": areas,
    }


# ── Dijkstra / SPF ─────────────────────────────────────────────────────────────
def dijkstra(graph: dict, source: str, excluded_edges: set = None) -> dict:
    """
    SPF de source para todos os nós.
    excluded_edges: set de frozenset({src,dst}) a ignorar (simulação de falha).
    Retorna: {dest: {"cost": N, "path": [src,...,dest]}}
    """
    excluded = excluded_edges or set()

    adj = defaultdict(list)
    for e in graph["edges"]:
        key = frozenset([e["src"], e["dst"]])
        if key in excluded:
            continue
        adj[e["src"]].append((e["dst"], e["metric"]))
        adj[e["dst"]].append((e["src"], e["metric"]))  # undirected

    all_nodes = {n["id"] for n in graph["nodes"]}
    dist = {n: float("inf") for n in all_nodes}
    prev = {}
    dist[source] = 0
    pq = [(0, source)]

    while pq:
        cost, u = heapq.heappop(pq)
        if cost > dist[u]:
            continue
        for v, w in adj[u]:
            alt = dist[u] + w
            if alt < dist[v]:
                dist[v] = alt
                prev[v] = u
                heapq.heappush(pq, (alt, v))

    result = {}
    for dest, cost in dist.items():
        if dest == source or cost == float("inf"):
            continue
        path, cur = [], dest
        while cur in prev:
            path.insert(0, cur); cur = prev[cur]
        path.insert(0, source)
        result[dest] = {"cost": cost, "path": path}
    return result


# ── Simulações ─────────────────────────────────────────────────────────────────
def simulate_link_failure(graph: dict, src: str, dst: str) -> dict:
    """Remove o link src↔dst e recalcula SPF de cada nó afetado."""
    excluded = {frozenset([src, dst])}
    affected = {}
    all_nodes = [n["id"] for n in graph["nodes"]]
    for rid in all_nodes:
        spf = dijkstra(graph, rid, excluded_edges=excluded)
        if spf:
            affected[rid] = spf
    return {
        "failed_link": {"src": src, "dst": dst},
        "spf_results":  affected,
        "graph_without_link": _graph_without_edge(graph, src, dst),
    }


def simulate_cost_change(graph: dict, src: str, dst: str, new_cost: int) -> dict:
    """Altera o custo de um link e retorna grafo + SPF recalculados."""
    new_edges = []
    for e in graph["edges"]:
        if (e["src"] == src and e["dst"] == dst) or (e["src"] == dst and e["dst"] == src):
            e = dict(e); e["metric"] = new_cost
        new_edges.append(e)
    new_graph = dict(graph, edges=new_edges)
    # SPF de todos os nós
    results = {}
    for n in graph["nodes"]:
        results[n["id"]] = dijkstra(new_graph, n["id"])
    return {"modified_graph": new_graph, "spf_results": results}


def _graph_without_edge(graph, src, dst):
    edges = [e for e in graph["edges"]
             if not ((e["src"]==src and e["dst"]==dst) or
                     (e["src"]==dst and e["dst"]==src))]
    return dict(graph, edges=edges)
