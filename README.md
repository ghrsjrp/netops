# NetOps — Network Operations Center

Sistema de gerenciamento, descoberta e visualização de topologia de rede.  
Suporta **Cisco IOS/NX-OS**, **Juniper JunOS**, **Huawei VRP** e **MikroTik RouterOS** via **SSH** e **Telnet**.

---

## Funcionalidades

| Módulo | Descrição |
|--------|-----------|
| **Inventário** | CRUD completo de roteadores e switches |
| **LLDP/CDP** | Descoberta de vizinhança Layer 2 |
| **OSPF** | Adjacências, LSDB, áreas |
| **MPLS/TE** | Túneis RSVP-TE, LDP, SR-TE, caminhos reais e explícitos |
| **Topologia L2** | Grafo interativo com layout force-directed |
| **Topologia L3** | Grafo OSPF por área |
| **Terminal** | CLI SSH/Telnet com histórico e comandos rápidos |
| **Jobs** | Execução assíncrona de descobertas |

---

## Instalação Rápida

```bash
# 1. Clone/copie os arquivos para o servidor
cd /opt/netops

# 2. Execute o script de setup (cria venv + instala deps)
chmod +x start.sh
./start.sh

# 3. Acesse o sistema
http://SEU-SERVIDOR:8080
```

### Instalação Manual

```bash
python3 -m venv venv
source venv/bin/activate
pip install flask flask-cors netmiko paramiko
python3 main.py --host 0.0.0.0 --port 8080
```

### Dependências Python

```
flask          >= 2.3    # Web framework + API REST
flask-cors     >= 4.0    # CORS para APIs
netmiko        >= 4.3    # SSH multi-vendor (recomendado)
paramiko       >= 3.4    # SSH puro (fallback)
```

> **Nota**: O sistema funciona sem `netmiko` usando `paramiko` puro para SSH ou `telnetlib` para Telnet. Para melhor suporte multi-vendor, instale `netmiko`.

---

## Deploy como Serviço (systemd)

```bash
# Copiar arquivos
cp -r . /opt/netops
useradd -r -s /bin/false netops
chown -R netops:netops /opt/netops

# Instalar serviço
cp netops.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now netops

# Verificar status
systemctl status netops
journalctl -u netops -f
```

---

## Variáveis de Ambiente

| Variável | Padrão | Descrição |
|----------|--------|-----------|
| `NETOPS_HOST` | `0.0.0.0` | IP de bind |
| `NETOPS_PORT` | `8080` | Porta |
| `NETOPS_DB` | `./data/netops.db` | Caminho do banco SQLite |
| `NETOPS_TIMEOUT` | `30` | Timeout SSH/Telnet em segundos |

---

## API REST

### Dispositivos
```
GET    /api/devices              # Listar todos
POST   /api/devices              # Criar dispositivo
GET    /api/devices/{id}         # Detalhes
PUT    /api/devices/{id}         # Atualizar
DELETE /api/devices/{id}         # Remover
GET    /api/devices/{id}/ping    # Teste de conectividade
```

### Descoberta
```
POST /api/devices/{id}/discover  # Iniciar job
  Body: {"type": "lldp|ospf|mpls|interfaces|full|reachability"}
```

### Dados Descobertos
```
GET /api/devices/{id}/lldp              # Vizinhos LLDP/CDP
GET /api/devices/{id}/ospf/neighbors    # Adjacências OSPF
GET /api/devices/{id}/mpls              # Túneis MPLS
GET /api/mpls/tunnels                   # Todos os túneis
```

### Terminal
```
POST /api/devices/{id}/command
  Body: {"command": "show version"}
  Response: {"output": "..."}
```

### Topologia
```
GET /api/topology?type=l2|ospf    # Grafo (nós + links)
POST /api/topology/links          # Adicionar link manual
```

### Jobs & Stats
```
GET /api/jobs          # Histórico de jobs
GET /api/jobs/{id}     # Status de job específico
GET /api/stats         # Contadores gerais
```

---

## Estrutura de Arquivos

```
netops/
├── main.py              # Entrypoint
├── requirements.txt     # Dependências
├── start.sh             # Script de inicialização
├── netops.service       # Systemd unit
├── api/
│   └── server.py        # API REST (Flask)
├── core/
│   ├── connector.py     # SSH/Telnet (netmiko/paramiko/telnetlib)
│   ├── database.py      # SQLite (inventário + topologia)
│   ├── parsers.py       # Parsers multi-vendor
│   └── discovery.py     # Engine de descoberta assíncrona
├── static/
│   └── index.html       # Frontend (SPA)
└── data/
    └── netops.db        # Banco de dados (auto-criado)
```

---

## Vendors Suportados

### Cisco IOS / NX-OS
- LLDP: `show lldp neighbors detail`
- CDP: `show cdp neighbors detail` (fallback automático)
- OSPF: `show ip ospf neighbor` + `show ip ospf database`
- MPLS-TE: `show mpls traffic-eng tunnels`
- LDP: `show mpls ldp neighbor`

### Juniper JunOS
- LLDP: `show lldp neighbors`
- OSPF: `show ospf neighbor` + `show ospf database`
- MPLS: `show mpls lsp detail`

### Huawei VRP
- LLDP: `display lldp neighbor`
- OSPF: `display ospf peer` + `display ospf lsdb`
- MPLS-TE: `display mpls te tunnel verbose`

### MikroTik RouterOS
- LLDP: `/ip neighbor print detail`
- OSPF: `/routing ospf neighbor print`
- MPLS: `/mpls traffic-eng tunnel print`

---

## Segurança

- Senhas armazenadas em SQLite local (considere criptografar com `cryptography` ou `sqlcipher`)
- Execute atrás de proxy reverso (nginx) com HTTPS em produção
- Restrinja acesso via firewall à porta 8080
- Use usuário dedicado de baixo privilégio (read-only no dispositivo)
