#!/usr/bin/env python3
"""NetOps / OpenX — Network Topology & Operations System"""
import sys, os, logging
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def setup_logging(debug=False):
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s [%(levelname).1s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    for lib in ("paramiko","netmiko","urllib3","werkzeug"):
        logging.getLogger(lib).setLevel(logging.WARNING)

if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--host",  default="0.0.0.0")
    p.add_argument("--port",  type=int, default=8080)
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()
    setup_logging(args.debug)

    from core.connector import available_methods
    m = available_methods()
    from api.server import create_app
    app = create_app()

    print(f"""
╔══════════════════════════════════════════════╗
║      NetOps / OpenX — Network Operations     ║
╠══════════════════════════════════════════════╣
║  URL  : http://localhost:{args.port}
║  SSH  : {m.get('ssh_bin') or '✗ openssh não encontrado'}
║  pexpect : {'✓' if m['pexpect'] else '✗ pip install pexpect'}
║  netmiko : {'✓' if m['netmiko'] else '✗ pip install netmiko'}
╚══════════════════════════════════════════════╝""")
    if not m["pexpect"]:
        print("  ⚠  pexpect necessário para Huawei VRP: pip install pexpect\n")
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
