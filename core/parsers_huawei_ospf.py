"""
parsers_huawei_ospf.py — Parser OSPF LSDB Huawei VRP
Baseado na lógica do NetVis (ospf.py), adaptado para o NetOps.

Formato Huawei VRP real (validado com outputs reais):

  Type      : Router
  Ls id     : 10.254.255.18        ← âncora do bloco
  Adv rtr   : 10.254.255.18
  Ls age    : 1761
  Link count: 7
  * Link ID : 10.254.255.20        ← router-id vizinho (P-2-P) ou rede (StubNet)
    Data    : 10.254.20.6          ← IP local do link
    Link Type: P-2-P
    Metric  : 1                    ← finaliza o link

Diferenças entre formatos observados:
  - "* Link ID :" vs "Link ID :"   (asterisco opcional)
  - "Link Type:" vs "Link Type :"  (espaço opcional)
  - "Adv rtr" vs "Adv Router"      (abreviações)
"""
import re
import networkx as nx


def _is_valid_ip(s: str) -> bool:
    return bool(re.match(r"^\d{1,3}(\.\d{1,3}){3}$", s.strip()))


def parse_huawei_lsdb(text: str) -> dict:
    """
    Parseia 'display ospf lsdb router' do Huawei VRP.
    Retorna dict compatível com o resto do NetOps:
      {
        nodes: [{id, label, area}],
        edges: [{id, src, dst, from, to, cost, metric, src_ip, dst_ip, area}],
        lsas:  [...],   # raw LSAs para salvar no banco
        stats: {...}
      }
    """
    G = nx.Graph()
    lsas = []

    current_lsid    = None   # Ls id  (âncora do bloco)
    current_adv     = None   # Adv rtr
    current_area    = "0.0.0.0"
    current_age     = 0
    current_seq     = ""
    current_links   = []

    # Campos do link em construção
    _lid  = None
    _ldat = None
    _ltyp = None

    def _commit_lsa():
        """Salva LSA acumulado se válido."""
        if current_adv and _is_valid_ip(current_adv):
            lsas.append({
                "adv_router": current_adv,
                "ls_id":      current_lsid or current_adv,
                "area":       current_area,
                "age":        current_age,
                "seq":        current_seq,
                "links":      list(current_links),
            })

    def _commit_link():
        """Finaliza link em construção e adiciona ao current_links + grafo."""
        nonlocal _lid, _ldat, _ltyp
        if not _lid or not _is_valid_ip(_lid):
            _lid = _ldat = _ltyp = None
            return
        lt = (_ltyp or "").lower()
        is_p2p = "p" in lt and ("2" in lt or lt.count("p") > 1)
        if is_p2p:
            current_links.append({
                "link_id":   _lid,
                "link_data": _ldat or "",
                "link_type": _ltyp or "P-2-P",
                "metric":    _current_metric,
            })
            if current_adv and _is_valid_ip(current_adv) and _is_valid_ip(_lid):
                src, dst = current_adv, _lid
                if G.has_edge(src, dst):
                    if _current_metric < G[src][dst].get("cost", 9999):
                        G[src][dst]["cost"]   = _current_metric
                        G[src][dst]["src_ip"] = _ldat or ""
                else:
                    G.add_node(src)
                    G.add_node(dst)
                    G.add_edge(src, dst, cost=_current_metric,
                               src_ip=_ldat or "", area=current_area)
        else:
            current_links.append({
                "link_id":   _lid,
                "link_data": _ldat or "",
                "link_type": _ltyp or "StubNet",
                "metric":    _current_metric,
            })
        _lid = _ldat = _ltyp = None

    _current_metric = 1

    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            continue

        # ── Área ──────────────────────────────────────────────────────────────
        m = re.search(r"Area\s*:\s*(\d+\.\d+\.\d+\.\d+|\d+)", s, re.I)
        if m and not re.match(r"\*", s):
            current_area = m.group(1)
            continue

        # ── Type: Router ──────────────────────────────────────────────────────
        # Apenas reseta _link em construção; o LSA só fecha no próximo "Ls id"
        if re.match(r"Type\s*:\s*Router", s, re.I):
            continue

        # ── Ls id ─────────────────────────────────────────────────────────────
        m = re.match(r"Ls\s+id\s*:\s*(\S+)", s, re.I)
        if m:
            # Fecha LSA anterior
            _commit_lsa()
            current_lsid  = m.group(1).rstrip(".")
            current_adv   = None
            current_age   = 0
            current_seq   = ""
            current_links = []
            _lid = _ldat = _ltyp = None
            continue

        if current_lsid is None:
            continue

        # ── Adv rtr ───────────────────────────────────────────────────────────
        m = re.match(r"(?:Adv\s+rtr|Adv\s+Router|Advertising\s+Router)\s*:\s*(\S+)", s, re.I)
        if m:
            current_adv = m.group(1).rstrip(".")
            if _is_valid_ip(current_adv):
                G.add_node(current_adv)
            continue

        # ── Ls age ────────────────────────────────────────────────────────────
        m = re.match(r"Ls\s+age\s*:\s*(\d+)", s, re.I)
        if m:
            current_age = int(m.group(1))
            continue

        # ── seq# ──────────────────────────────────────────────────────────────
        m = re.match(r"seq#\s*:\s*(\S+)", s, re.I)
        if m:
            current_seq = m.group(1)
            continue

        # ── * Link ID ─────────────────────────────────────────────────────────
        m = re.match(r"\*?\s*Link\s+ID\s*:\s*(\S+)", s, re.I)
        if m:
            # Se havia link anterior sem Metric, descarta (incompleto)
            _lid  = m.group(1).rstrip(".")
            _ldat = None
            _ltyp = None
            _current_metric = 1
            continue

        # ── Data ──────────────────────────────────────────────────────────────
        m = re.match(r"Data\s*:\s*(\S+)", s, re.I)
        if m:
            _ldat = m.group(1).rstrip(".")
            continue

        # ── Link Type ─────────────────────────────────────────────────────────
        m = re.match(r"Link\s+Type\s*:\s*(\S+)", s, re.I)
        if m:
            _ltyp = m.group(1)
            continue

        # ── Metric ────────────────────────────────────────────────────────────
        # Metric fecha o link atual
        m = re.match(r"Metric\s*:\s*(\d+)", s, re.I)
        if m:
            _current_metric = int(m.group(1))
            if _lid:
                _commit_link()
            continue

    # Fecha último LSA
    _commit_lsa()

    # ── Layout com NetworkX ───────────────────────────────────────────────────
    if G.number_of_nodes() > 0:
        try:
            # spring_layout não precisa de numpy
            pos = nx.spring_layout(G, seed=42, k=2.0)
        except Exception:
            try:
                pos = nx.circular_layout(G)
            except Exception:
                pos = {n: (i % 10 * 0.2, i // 10 * 0.2)
                       for i, n in enumerate(G.nodes())}
    else:
        pos = {}

    # ── Serializa nós ─────────────────────────────────────────────────────────
    nodes = []
    for node_id in G.nodes():
        x, y = pos.get(node_id, (0.0, 0.0))
        nodes.append({
            "id":        node_id,
            "label":     node_id,
            "router_id": node_id,
            "area":      current_area,
            "x":         round(float(x) * 600, 2),
            "y":         round(float(y) * 400, 2),
        })

    # ── Serializa arestas ─────────────────────────────────────────────────────
    edges = []
    seen  = set()
    for i, (src, dst, data) in enumerate(G.edges(data=True)):
        key = tuple(sorted([src, dst]))
        if key in seen:
            continue
        seen.add(key)
        edges.append({
            "id":     f"e{i}",
            "src":    src,
            "dst":    dst,
            "from":   src,   # compat NetVis
            "to":     dst,
            "cost":   data.get("cost", 1),
            "metric": data.get("cost", 1),
            "label":  str(data.get("cost", 1)),
            "src_ip": data.get("src_ip", ""),
            "dst_ip": data.get("dst_ip", ""),
            "area":   data.get("area", current_area),
        })

    return {
        "nodes": nodes,
        "edges": edges,
        "lsas":  lsas,
        "stats": {
            "node_count":  len(nodes),
            "edge_count":  len(edges),
            "lsa_count":   len(lsas),
            "vendor":      "huawei_vrp",
        },
    }
