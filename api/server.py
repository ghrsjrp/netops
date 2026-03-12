"""
api/server.py — Flask REST API
"""
import json, os, logging
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
import core.db as db
from core.jobs import launch
from core.collector import run_command
from core.connector import tcp_reachable, available_methods
from core.analysis import (shortest_path as _spf_analysis, simulate_link_failure as _sim_link,
    simulate_node_failure as _sim_node, detect_asymmetric_paths as _asym,
    compute_heatmap as _heatmap, graph_stats as _gstats)
from core.autodiscovery import autodiscover as _autodiscover
from core.topology import build_ospf_graph, dijkstra, simulate_link_failure, simulate_cost_change

log = logging.getLogger("netops.api")
STATIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")


def create_app():
    app = Flask(__name__, static_folder=STATIC)
    CORS(app)
    db.init()

    # ── Static ────────────────────────────────────────────────────────────────
    @app.route("/")
    def index(): return send_from_directory(STATIC, "index.html")

    @app.route("/<path:p>")
    def static_f(p): return send_from_directory(STATIC, p)

    # ── Devices ───────────────────────────────────────────────────────────────
    @app.route("/api/devices", methods=["GET"])
    def list_devs():
        return jsonify(db.device_list(request.args.get("site")))

    @app.route("/api/devices", methods=["POST"])
    def create_dev():
        d = request.get_json() or {}
        for f in ["hostname","mgmt_ip","vendor","username","password"]:
            if not d.get(f):
                return jsonify({"error":f"Campo obrigatório: {f}"}), 400
        try:
            new_id = db.device_create(d)
            return jsonify({"id":new_id,"message":"Criado"}), 201
        except Exception as e:
            return jsonify({"error":str(e)}), 400

    @app.route("/api/devices/<int:did>", methods=["GET"])
    def get_dev(did):
        d = db.device_get(did)
        return jsonify(d) if d else (jsonify({"error":"Not found"}),404)

    @app.route("/api/devices/<int:did>", methods=["PUT"])
    def upd_dev(did):
        if not db.device_get(did): return jsonify({"error":"Not found"}),404
        db.device_update(did, request.get_json() or {})
        return jsonify({"message":"Atualizado"})

    @app.route("/api/devices/<int:did>", methods=["DELETE"])
    def del_dev(did):
        if not db.device_get(did): return jsonify({"error":"Not found"}),404
        db.device_delete(did)
        return jsonify({"message":"Removido"})

    # ── Ping ──────────────────────────────────────────────────────────────────
    @app.route("/api/devices/<int:did>/ping", methods=["GET"])
    def ping(did):
        d = db.device_get(did)
        if not d: return jsonify({"error":"Not found"}),404
        ok = tcp_reachable(d["mgmt_ip"], int(d.get("port",22)))
        db.device_update(did,{"status":"up" if ok else "down"})
        return jsonify({"reachable":ok})

    # ── Jobs / Discovery ──────────────────────────────────────────────────────
    @app.route("/api/devices/<int:did>/collect", methods=["POST"])
    def collect(did):
        if not db.device_get(did): return jsonify({"error":"Not found"}),404
        data = request.get_json() or {}
        jtype = data.get("type","full")
        try:
            jid = launch(did, jtype)
            return jsonify({"job_id":jid,"status":"pending"})
        except ValueError as e:
            return jsonify({"error":str(e)}),400

    @app.route("/api/jobs", methods=["GET"])
    def list_jobs():
        return jsonify(db.job_list(request.args.get("device_id",type=int)))

    @app.route("/api/jobs/<int:jid>", methods=["GET"])
    def get_job(jid):
        j = db.job_get(jid)
        return jsonify(j) if j else (jsonify({"error":"Not found"}),404)

    # ── Command ───────────────────────────────────────────────────────────────
    @app.route("/api/devices/<int:did>/command", methods=["POST"])
    def cmd(did):
        d = db.device_get(did)
        if not d: return jsonify({"error":"Not found"}),404
        c = (request.get_json() or {}).get("command","").strip()
        if not c: return jsonify({"error":"command obrigatório"}),400
        try:
            out = run_command(d, c)
            return jsonify({"command":c,"output":out})
        except Exception as e:
            return jsonify({"error":str(e)}),500

    # ── Device data ───────────────────────────────────────────────────────────
    @app.route("/api/devices/<int:did>/interfaces", methods=["GET"])
    def ifaces(did): return jsonify(db.get_interfaces(did))

    @app.route("/api/devices/<int:did>/lldp", methods=["GET"])
    def lldp(did): return jsonify(db.get_lldp(did))

    @app.route("/api/devices/<int:did>/ospf/neighbors", methods=["GET"])
    def ospf_nbr(did): return jsonify(db.get_ospf_nbr(did))

    @app.route("/api/devices/<int:did>/ospf/lsdb", methods=["GET"])
    def ospf_lsdb(did): return jsonify(db.get_ospf_lsdb(did))

    @app.route("/api/devices/<int:did>/history", methods=["GET"])
    def history(did):
        return jsonify(db.cmd_history(did, request.args.get("limit",50,type=int)))

    # ── Topology ──────────────────────────────────────────────────────────────
    @app.route("/api/topology", methods=["GET"])
    def topology():
        lt = request.args.get("type")  # l2 | ospf | None = all
        return jsonify(db.topo_get_full(lt))

    @app.route("/api/topology/ospf", methods=["GET"])
    def ospf_graph():
        """Retorna grafo OSPF completo (nodes com layout + edges com custo)."""
        did   = request.args.get("device_id", type=int)
        graph = db.get_ospf_graph(did)
        # Enriquece com hostname dos dispositivos cadastrados
        ip_map = {d["mgmt_ip"]: d["hostname"] for d in db.device_list()}
        for n in graph.get("nodes", []):
            n["hostname"] = ip_map.get(n["id"], "")
            n["label"]    = ip_map.get(n["id"], n["id"])
        return jsonify(graph)

    # ── OSPF SPF ──────────────────────────────────────────────────────────────
    @app.route("/api/ospf/spf", methods=["POST"])
    def spf():
        data   = request.get_json() or {}
        source = data.get("source","")
        if not source: return jsonify({"error":"source obrigatório"}),400
        rows = db.get_ospf_lsdb()
        lsas = [{"adv_router":r["adv_router"],"area":r["area"],"links":r["links"]} for r in rows]
        graph = build_ospf_graph(lsas)
        result = dijkstra(graph, source)
        return jsonify({"source":source,"paths":result})

    # ── OSPF Simulações (estilo Topolograph) ──────────────────────────────────
    @app.route("/api/ospf/simulate/failure", methods=["POST"])
    def sim_failure():
        """Simula rompimento de link — recalcula rotas sem aquele circuito."""
        data = request.get_json() or {}
        src, dst = data.get("src",""), data.get("dst","")
        if not src or not dst: return jsonify({"error":"src e dst obrigatórios"}),400
        rows = db.get_ospf_lsdb()
        lsas = [{"adv_router":r["adv_router"],"area":r["area"],"links":r["links"]} for r in rows]
        graph = build_ospf_graph(lsas)
        result = simulate_link_failure(graph, src, dst)
        return jsonify(result)

    @app.route("/api/ospf/simulate/cost", methods=["POST"])
    def sim_cost():
        """Simula alteração de custo OSPF — recalcula rotas com novo custo."""
        data = request.get_json() or {}
        src  = data.get("src",""); dst = data.get("dst","")
        cost = data.get("cost")
        if not src or not dst or cost is None:
            return jsonify({"error":"src, dst e cost obrigatórios"}),400
        rows = db.get_ospf_lsdb()
        lsas = [{"adv_router":r["adv_router"],"area":r["area"],"links":r["links"]} for r in rows]
        graph = build_ospf_graph(lsas)
        result = simulate_cost_change(graph, src, dst, int(cost))
        return jsonify(result)

    # ── Auto-Discovery ───────────────────────────────────────────────────────
    @app.route("/api/devices/<int:did>/autodiscover", methods=["POST"])
    def autodiscov(did):
        """
        BFS de descoberta automática: parte do dispositivo did,
        segue os vizinhos LLDP e cadastra novos dispositivos automaticamente.
        """
        if not db.device_get(did): return jsonify({"error":"Not found"}),404
        data  = request.get_json() or {}
        depth = data.get("max_depth", 4)
        creds = data.get("credentials")   # {"username","password"} opcionais
        import threading
        result_holder = {}
        def _run():
            try:
                result_holder["result"] = _autodiscover(did, max_depth=depth,
                                                         credential_overrides=creds)
            except Exception as e:
                result_holder["error"] = str(e)
        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(timeout=300)   # max 5 min
        if "error" in result_holder:
            return jsonify({"error": result_holder["error"]}), 500
        return jsonify(result_holder.get("result", {}))

    # ── OSPF Analysis (NetworkX) ─────────────────────────────────────────────
    @app.route("/api/ospf/analysis/shortest-path", methods=["POST"])
    def ospf_analysis_spf():
        data  = request.get_json() or {}
        graph = db.get_ospf_graph()
        if not graph.get("nodes"):
            return jsonify({"error":"Sem grafo OSPF. Execute a coleta primeiro."}), 404
        return jsonify(_spf_analysis(graph, data.get("source",""), data.get("target",""),
                                      data.get("excluded_nodes",[])))

    @app.route("/api/ospf/analysis/simulate-link", methods=["POST"])
    def ospf_analysis_sim_link():
        data  = request.get_json() or {}
        graph = db.get_ospf_graph()
        return jsonify(_sim_link(graph, data.get("edge_from",""), data.get("edge_to",""),
                                  data.get("source"), data.get("target")))

    @app.route("/api/ospf/analysis/simulate-node", methods=["POST"])
    def ospf_analysis_sim_node():
        data  = request.get_json() or {}
        graph = db.get_ospf_graph()
        return jsonify(_sim_node(graph, data.get("node_id","")))

    @app.route("/api/ospf/analysis/heatmap", methods=["GET"])
    def ospf_analysis_heatmap():
        return jsonify(_heatmap(db.get_ospf_graph()))

    @app.route("/api/ospf/analysis/asymmetric", methods=["GET"])
    def ospf_analysis_asymmetric():
        return jsonify(_asym(db.get_ospf_graph()))

    @app.route("/api/ospf/analysis/stats", methods=["GET"])
    def ospf_analysis_stats():
        return jsonify(_gstats(db.get_ospf_graph()))


    @app.route("/api/diag/ospf-parse", methods=["POST"])
    def diag_ospf_parse():
        """
        Diagnóstico: recebe texto LSDB via POST e retorna o resultado do parser.
        Uso: curl -X POST http://localhost:8080/api/diag/ospf-parse -d @/tmp/lsdb_raw_1.txt
        """
        from core.parsers_huawei_ospf import parse_huawei_lsdb
        text = request.get_data(as_text=True)
        result = parse_huawei_lsdb(text)
        return jsonify({
            "node_count": result["stats"]["node_count"],
            "edge_count":  result["stats"]["edge_count"],
            "lsa_count":   result["stats"]["lsa_count"],
            "nodes": [n["id"] for n in result["nodes"][:10]],
            "edges": [{"src":e["src"],"dst":e["dst"],"cost":e["cost"]}
                      for e in result["edges"][:10]],
        })

    @app.route("/api/diag/db-ospf", methods=["GET"])
    def diag_db_ospf():
        """Diagnóstico: mostra o que está no banco ospf_graphs."""
        import json
        try:
            graph = db.get_ospf_graph()
            return jsonify({
                "node_count": len(graph.get("nodes",[])),
                "edge_count":  len(graph.get("edges",[])),
                "nodes_sample": [n["id"] for n in graph.get("nodes",[])[:5]],
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # ── Stats / System ────────────────────────────────────────────────────────
    @app.route("/api/stats", methods=["GET"])
    def stats(): return jsonify(db.stats())

    @app.route("/api/system/methods", methods=["GET"])
    def methods(): return jsonify(available_methods())

    return app
