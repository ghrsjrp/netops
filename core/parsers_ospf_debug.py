"""
Teste isolado do parser OSPF Huawei — rode diretamente no servidor:
  python3 core/parsers_ospf_debug.py

Cole o output do switch quando executar:
  display ospf lsdb router
"""
import re, sys

def parse_lsdb_huawei_v2(out: str) -> list:
    """
    Parser OSPF LSDB Huawei — múltiplos formatos suportados:

    Formato 1 (VRP V200R002+):
      AdvRouter: 10.255.1.1     Age: 300  Seq: 0x80000023 ...
        Link count: 2
        Link ID: 10.0.0.1   Data: 10.0.0.2   Type: P-2-P   Metric: 10

    Formato 2 (VRP mais antigo):
      Link State ID : 10.255.1.1
      Adv Router   : 10.255.1.1
      ...
        Link ID   : 10.0.0.1
        Data      : 10.0.0.2
        Link Type : P-2-P
        Metric    : 10

    Formato 3 (tabular/resumido — NÃO tem detalhes de link):
      RouterId        Area        Type      State    ...
    """
    lsas  = []
    cur   = None
    area  = "0.0.0.0"
    stats = {"lines": 0, "adv_found": 0, "links_found": 0, "format": "?"}

    lines = out.splitlines()
    stats["lines"] = len(lines)

    for ln in lines:
        # ── Área ──────────────────────────────────────────────────────────────
        am = re.search(
            r"(?:[Aa]rea|AREA)\s+[ID:\s]*(\d+\.\d+\.\d+\.\d+|\d+)", ln)
        if am:
            area = am.group(1)

        # ── Advertising Router (Formato 1) ────────────────────────────────────
        # "AdvRouter: 10.x.x.x" ou "Adv Router: 10.x.x.x" ou "AdvRtr: 10.x.x.x"
        adv1 = re.search(
            r"(?:AdvRouter|Adv\s*Router|AdvRtr)\s*[:\s]+(\d+\.\d+\.\d+\.\d+)", ln)
        if adv1:
            if cur:
                lsas.append(cur)
            age_m = re.search(r"Age\s*[:\s]+(\d+)", ln)
            seq_m = re.search(r"Seq\s*[:\s]+(\S+)", ln)
            cur = {
                "adv_router": adv1.group(1),
                "area":       area,
                "links":      [],
                "age":        int(age_m.group(1)) if age_m else 0,
                "seq":        seq_m.group(1) if seq_m else "",
            }
            stats["adv_found"] += 1
            stats["format"] = "fmt1"
            continue

        # ── Advertising Router (Formato 2) ────────────────────────────────────
        # "Adv Router   : 10.x.x.x" (linha separada)
        adv2 = re.search(r"^\s*Adv\s+Router\s*:\s*(\d+\.\d+\.\d+\.\d+)", ln)
        if adv2 and (cur is None or cur.get("adv_router") != adv2.group(1)):
            if cur and cur.get("adv_router"):
                lsas.append(cur)
            cur = {
                "adv_router": adv2.group(1),
                "area":       area,
                "links":      [],
                "age":        0,
                "seq":        "",
            }
            stats["adv_found"] += 1
            stats["format"] = "fmt2"
            continue

        if not cur:
            continue

        # Age em linha separada (Formato 2)
        age2 = re.search(r"^\s*(?:LS\s+)?Age\s*:\s*(\d+)", ln)
        if age2:
            cur["age"] = int(age2.group(1))

        # ── Links — Formato 1 (tudo na mesma linha) ───────────────────────────
        # "  Link ID: x   Data: y   Type: z   Metric: n"
        lm1 = re.search(
            r"Link\s+ID\s*[:\s]+(\S+)\s+"
            r"Data\s*[:\s]+(\S+)\s+"
            r"(?:Link\s+)?Type\s*[:\s]+(\S+)\s+"
            r"Metric\s*[:\s]+(\d+)", ln)
        if lm1:
            cur["links"].append({
                "link_id":   lm1.group(1),
                "link_data": lm1.group(2),
                "link_type": lm1.group(3),
                "metric":    int(lm1.group(4)),
            })
            stats["links_found"] += 1
            continue

        # ── Links — Formato 2 (multi-linha) ──────────────────────────────────
        # Coleta campos individualmente e monta quando tiver o Metric
        lid  = re.search(r"^\s*Link\s+ID\s*:\s*(\S+)", ln)
        if lid:
            cur["_lid"] = lid.group(1); continue

        ldat = re.search(r"^\s*Data\s*:\s*(\S+)", ln)
        if ldat:
            cur["_ldat"] = ldat.group(1); continue

        ltyp = re.search(r"^\s*Link\s+Type\s*:\s*(\S+)", ln)
        if ltyp:
            cur["_ltyp"] = ltyp.group(1); continue

        lmet = re.search(r"^\s*Metric\s*:\s*(\d+)", ln)
        if lmet and "_lid" in cur:
            cur["links"].append({
                "link_id":   cur.pop("_lid",""),
                "link_data": cur.pop("_ldat",""),
                "link_type": cur.pop("_ltyp","P-2-P"),
                "metric":    int(lmet.group(1)),
            })
            stats["links_found"] += 1
            continue

    if cur and cur.get("adv_router"):
        lsas.append(cur)

    # Limpa campos temporários
    for lsa in lsas:
        for k in ["_lid","_ldat","_ltyp"]:
            lsa.pop(k, None)

    return lsas, stats


if __name__ == "__main__":
    if len(sys.argv) > 1:
        with open(sys.argv[1]) as f:
            text = f.read()
    else:
        print("Cole o output do 'display ospf lsdb router' abaixo.")
        print("Pressione Ctrl+D (Linux/Mac) ou Ctrl+Z+Enter (Windows) quando terminar:")
        text = sys.stdin.read()

    lsas, stats = parse_lsdb_huawei_v2(text)
    print(f"\n=== RESULTADO ===")
    print(f"Linhas processadas : {stats['lines']}")
    print(f"AdvRouter encontrados: {stats['adv_found']}")
    print(f"Links encontrados    : {stats['links_found']}")
    print(f"Formato detectado    : {stats['format']}")
    print(f"LSAs parseadas       : {len(lsas)}")
    print()
    for lsa in lsas[:20]:
        print(f"  {lsa['adv_router']}  área={lsa['area']}  age={lsa['age']}  links={len(lsa['links'])}")
        for lk in lsa["links"]:
            print(f"    → {lk['link_id']:15s}  tipo={lk['link_type']:8s}  métrica={lk['metric']}")
    if len(lsas) > 20:
        print(f"  ... e mais {len(lsas)-20} LSAs")
