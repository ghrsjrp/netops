import re
"""
connector.py — SSH/Telnet para equipamentos de rede
Prioridade: pexpect+openssh (resolve Huawei VRP publickey bug)
"""
import os, re, shutil, socket, threading, time, logging

log = logging.getLogger("netops.ssh")

TIMEOUT = int(os.environ.get("NETOPS_TIMEOUT", "30"))
CMD_TO  = int(os.environ.get("NETOPS_CMD_TIMEOUT", "90"))
SSH_BIN = shutil.which("ssh") or "/usr/bin/ssh"

# ── Imports opcionais ──────────────────────────────────────────────────────────
try:
    import pexpect
    HAS_PEXPECT = True
except ImportError:
    HAS_PEXPECT = False

try:
    import paramiko
    _orig = list(getattr(paramiko.Transport, "_preferred_auth", []))
    paramiko.Transport._preferred_auth = tuple(m for m in _orig if m != "publickey")
    HAS_PARAMIKO = True
except ImportError:
    HAS_PARAMIKO = False

try:
    from netmiko import ConnectHandler
    HAS_NETMIKO = True
except ImportError:
    HAS_NETMIKO = False

try:
    import telnetlib
    HAS_TELNET = True
except ImportError:
    HAS_TELNET = False

# ── SSH flags que eliminam publickey ──────────────────────────────────────────
SSH_OPTS = [
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "PubkeyAuthentication=no",
    "-o", "PreferredAuthentications=keyboard-interactive,password",
    "-o", "PasswordAuthentication=yes",
    "-o", "NumberOfPasswordPrompts=3",
    "-o", f"ConnectTimeout={TIMEOUT}",
    "-o", "ServerAliveInterval=30",
    "-o", "LogLevel=ERROR",
]

# ── Prompts por vendor (string mode) ─────────────────────────────────────────
PROMPTS = {
    "huawei":   [r"<[^>\r\n]+>\s*$", r"\[[^\]\r\n]+\]\s*$"],
    "cisco":    [r"[A-Za-z0-9][A-Za-z0-9_\-\.]*[#>]\s*$"],
    "juniper":  [r"[A-Za-z0-9@_\-\.]+[#\$>]\s*$"],
    "mikrotik": [r"\[.+\]\s*>?\s*$"],
    "_default": [r"[>\]#\$]\s*$"],
}

NETMIKO_TYPES = {
    ("cisco",    "ssh"):    "cisco_ios",
    ("cisco",    "telnet"): "cisco_ios_telnet",
    ("juniper",  "ssh"):    "juniper_junos",
    ("huawei",   "ssh"):    "huawei",
    ("huawei",   "telnet"): "huawei_telnet",
    ("mikrotik", "ssh"):    "mikrotik_routeros",
}

# ── Comandos de paginação por vendor ─────────────────────────────────────────
# CRÍTICO: screen-length 0 temporary evita quebra de linha e paginação
# screen-width 512 temporary evita truncamento de linhas longas (colunas LLDP)
PAGINATION_CMDS = {
    "huawei":   [
        "screen-length 0 temporary",   # desativa paginação (--More--)
        "screen-width 512 temporary",   # evita quebra de linha em colunas largas
    ],
    "cisco":    [
        "terminal length 0",
        "terminal width 512",
    ],
    "juniper":  [
        "set cli screen-length 0",
        "set cli screen-width 512",
    ],
    "mikrotik": [],  # não precisa
}


# ═══════════════════════════════════════════════════════════════════════════════
class _Pexpect:
    """Canal SSH via pexpect, modo string (encoding=utf-8)."""

    def __init__(self, child, vendor: str):
        self._child   = child
        self._vendor  = vendor.lower()
        self._prompts = PROMPTS.get(self._vendor, PROMPTS["_default"])
        self._lock    = threading.Lock()

    def _wait(self, timeout=CMD_TO) -> str:
        """
        Aguarda prompt, tratando --More-- inline caso screen-length falhe.
        Acumula buffer completo mesmo em outputs longos.
        """
        buf = ""
        deadline = timeout
        more_pat  = re.compile(r"---- More ----|\s*--More--", re.I)
        pats = self._prompts + [
            r"---- More ----|--More--",  # paginação residual
            pexpect.EOF,
            pexpect.TIMEOUT,
        ]
        prompt_count = len(self._prompts)

        while True:
            idx = self._child.expect(pats, timeout=deadline)
            buf += self._child.before or ""

            if idx < prompt_count:
                # Chegou ao prompt — output completo
                return buf

            if idx == prompt_count:
                # --More-- detectado: envia espaço para continuar
                log.debug("--More-- detectado, enviando espaço")
                buf += self._child.before or ""
                self._child.send(" ")
                continue

            # EOF ou TIMEOUT
            raise TimeoutError(
                f"Sem prompt em {timeout}s — "
                f"last 300: {buf[-300:]!r}"
            )

    def send(self, cmd: str, timeout=CMD_TO) -> str:
        with self._lock:
            self._child.sendline(cmd)
            raw = self._wait(timeout)

            # Log raw completo para diagnóstico (WARNING visível nos logs)
            log.warning("CMD %r → raw=%d chars, first200: %r",
                        cmd, len(raw), raw[:200])

            # Remove eco do comando: procura a linha que contém o cmd enviado
            # e descarta tudo até ela (inclusive)
            lines = raw.splitlines()
            cmd_stripped = cmd.strip()
            start = 0
            if cmd_stripped:
                for i, ln in enumerate(lines):
                    if cmd_stripped in ln:
                        start = i + 1
                        break

            # Remove linhas de sistema
            out = []
            for ln in lines[start:]:
                s = ln.strip()
                if s.startswith(("Info:", "Warning:", "Note:",
                                  "Error:", "^")):
                    continue
                out.append(ln)

            return "\n".join(out).strip()

    def close(self):
        try:
            self._child.sendline("quit" if self._vendor == "huawei" else "exit")
            time.sleep(0.4)
        except Exception:
            pass
        try:
            self._child.close(force=True)
        except Exception:
            pass


def _pexpect_connect(d: dict) -> _Pexpect:
    host, port = d["mgmt_ip"], int(d.get("port", 22))
    user, pwd  = d["username"], d["password"]
    vendor     = d.get("vendor", "").lower()

    args = SSH_OPTS + ["-p", str(port), "-l", user, host]
    log.info("pexpect ssh → %s@%s:%s", user, host, port)

    child = pexpect.spawn(SSH_BIN, args, timeout=TIMEOUT,
                          encoding="utf-8", codec_errors="replace")

    idx = child.expect([
        r"[Pp]assword[: ]+",
        r"yes/no",
        r"[Cc]onnection refused",
        r"[Nn]o route",
        r"timed out",
        r"[Pp]ermission denied",
        pexpect.EOF,
        pexpect.TIMEOUT,
    ], timeout=TIMEOUT)

    if idx == 1:
        child.sendline("yes")
        child.expect([r"[Pp]assword[: ]+", pexpect.EOF, pexpect.TIMEOUT], timeout=15)
    elif idx >= 2:
        child.close(force=True)
        msgs = {2:"porta recusada", 3:"sem rota", 4:"timeout TCP",
                5:"perm denied", 6:"EOF", 7:"timeout"}
        raise ConnectionError(f"{host}:{port}: {msgs.get(idx,'falha')}")

    child.sendline(pwd)

    ch   = _Pexpect(child, vendor)
    pats = ch._prompts + [
        r"[Pp]assword[: ]+", r"[Aa]uth.*failed", r"[Ll]ogin failed",
        r"[Pp]ermission denied", r"[Aa]ccess denied",
        pexpect.EOF, pexpect.TIMEOUT,
    ]
    idx2 = child.expect(pats, timeout=TIMEOUT)
    if idx2 >= len(ch._prompts):
        child.close(force=True)
        raise ConnectionError(f"Autenticação falhou: {user}@{host}:{port}")

    log.info("pexpect conectado → %s", d.get("hostname", host))
    _disable_pagination(ch, vendor)
    return ch


def _disable_pagination(ch, vendor: str):
    """
    Envia comandos de paginação ANTES de qualquer coleta.
    CRÍTICO para Huawei: screen-length 0 + screen-width 512
    Sem isso, comandos longos como 'display ospf lsdb' quebram linhas
    e os parsers falham.
    """
    cmds = PAGINATION_CMDS.get(vendor, [])
    for cmd in cmds:
        try:
            ch.send(cmd, timeout=10)
            log.debug("pagination: %s → OK", cmd)
        except Exception as e:
            log.warning("pagination cmd '%s' falhou: %s", cmd, e)


# ═══════════════════════════════════════════════════════════════════════════════
class DeviceConnection:
    """
    Context manager SSH/Telnet. UMA sessão para todos os comandos.
    Uso:
        with DeviceConnection(device_dict) as c:
            out = c.cmd("display ospf lsdb router")
    """

    def __init__(self, device: dict):
        self._d    = device
        self._conn = None
        self._mode = None

    def __enter__(self):
        self._connect()
        return self

    def __exit__(self, *_):
        self._close()

    # ── connect ───────────────────────────────────────────────────────────────
    def _connect(self):
        if self._d.get("proto", "ssh").lower() == "telnet":
            self._telnet()
            return

        errors = []

        if HAS_PEXPECT and SSH_BIN and os.path.isfile(SSH_BIN):
            try:
                self._conn = _pexpect_connect(self._d)
                self._mode = "pexpect"
                return
            except Exception as e:
                errors.append(f"pexpect: {e}")
                log.warning("pexpect falhou → %s", e)

        if HAS_NETMIKO:
            try:
                self._conn = self._netmiko_connect()
                self._mode = "netmiko"
                return
            except Exception as e:
                errors.append(f"netmiko: {e}")
                log.warning("netmiko falhou → %s", e)

        if HAS_PARAMIKO:
            try:
                self._conn = self._paramiko_connect()
                self._mode = "paramiko"
                return
            except Exception as e:
                errors.append(f"paramiko: {e}")

        hint = "" if HAS_PEXPECT else "\n  → pip install pexpect  (necessário para Huawei)"
        raise ConnectionError(
            f"Falha em {self._d.get('hostname','?')} ({self._d['mgmt_ip']})\n"
            f"Erros: {' | '.join(errors)}{hint}"
        )

    def _netmiko_connect(self):
        d = self._d
        vendor = d.get("vendor","cisco").lower()
        dtype  = NETMIKO_TYPES.get(
            (vendor, d.get("proto","ssh").lower()), "cisco_ios"
        )
        conn = ConnectHandler(
            device_type=dtype, host=d["mgmt_ip"],
            username=d["username"], password=d["password"],
            port=int(d.get("port",22)), timeout=TIMEOUT,
            session_timeout=TIMEOUT, fast_cli=False,
            use_keys=False, allow_agent=False,
        )
        if d.get("enable_pass"):
            try: conn.enable()
            except Exception: pass
        # Paginação via netmiko
        for cmd in PAGINATION_CMDS.get(vendor, []):
            try: conn.send_command(cmd, read_timeout=10)
            except Exception: pass
        return conn

    def _paramiko_connect(self):
        d = self._d
        vendor = d.get("vendor","cisco").lower()
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        c.connect(d["mgmt_ip"], port=int(d.get("port",22)),
                  username=d["username"], password=d["password"],
                  timeout=TIMEOUT, allow_agent=False, look_for_keys=False)
        # Paginação via canal interativo (invoke_shell)
        # paramiko exec_command não suporta estado de sessão, então guardamos
        # os cmds de paginação para injetar antes de cada comando
        c._netops_vendor    = vendor
        c._netops_pag_cmds  = PAGINATION_CMDS.get(vendor, [])
        c._netops_pag_done  = False
        return c

    def _telnet(self):
        if not HAS_TELNET:
            raise RuntimeError("telnetlib não disponível")
        d = self._d
        tn = telnetlib.Telnet(d["mgmt_ip"], int(d.get("port",23)), timeout=TIMEOUT)
        tn.expect([b"Username:", b"login:"], timeout=10)
        tn.write(d["username"].encode() + b"\n")
        tn.expect([b"Password:"], timeout=10)
        tn.write(d["password"].encode() + b"\n")
        time.sleep(1.5)
        self._conn = tn
        self._mode = "telnet"

    # ── cmd ───────────────────────────────────────────────────────────────────
    def cmd(self, command: str, timeout=CMD_TO) -> str:
        if self._conn is None:
            raise RuntimeError("Não conectado")

        if self._mode == "pexpect":
            return self._conn.send(command, timeout)

        if self._mode == "netmiko":
            return self._conn.send_command(command, read_timeout=timeout)

        if self._mode == "paramiko":
            # Para paramiko, usa invoke_shell para manter estado de sessão
            # e poder enviar cmds de paginação
            if not getattr(self._conn, '_netops_shell', None):
                sh = self._conn.invoke_shell(width=512, height=10000)
                time.sleep(1.5)
                sh.recv(65535)  # flush banner
                # Envia paginação
                for pc in getattr(self._conn, '_netops_pag_cmds', []):
                    sh.send(pc + "\n")
                    time.sleep(0.5)
                    sh.recv(65535)
                self._conn._netops_shell = sh
            sh = self._conn._netops_shell
            sh.send(command + "\n")
            time.sleep(min(timeout * 0.1, 3))
            buf = b""
            deadline = time.time() + timeout
            while time.time() < deadline:
                if sh.recv_ready():
                    buf += sh.recv(65535)
                    time.sleep(0.3)
                else:
                    time.sleep(0.2)
                    # Verifica se prompt está no final
                    try:
                        tail = buf[-200:].decode("utf-8","replace")
                        vendor = getattr(self._conn, '_netops_vendor','')
                        prompts = PROMPTS.get(vendor, PROMPTS["_default"])
                        if any(re.search(p, tail, re.M) for p in prompts):
                            break
                    except Exception:
                        pass
            return buf.decode("utf-8", errors="replace")

        if self._mode == "telnet":
            self._conn.write(command.encode() + b"\n")
            time.sleep(3)
            return self._conn.read_very_eager().decode("utf-8", errors="replace")
        return ""

    # ── close ─────────────────────────────────────────────────────────────────
    def _close(self):
        if self._conn is None:
            return
        try:
            if self._mode == "pexpect":
                self._conn.close()
            elif self._mode == "netmiko":
                self._conn.disconnect()
            elif self._mode == "paramiko":
                if getattr(self._conn, '_netops_shell', None):
                    self._conn._netops_shell.close()
                self._conn.close()
            elif self._mode == "telnet":
                self._conn.close()
        except Exception:
            pass
        finally:
            self._conn = None
            self._mode = None


# ── Utilitários ────────────────────────────────────────────────────────────────
def tcp_reachable(ip: str, port=22, timeout=5) -> bool:
    try:
        s = socket.create_connection((ip, port), timeout=timeout)
        s.close(); return True
    except Exception:
        return False

def available_methods():
    return {
        "pexpect":  HAS_PEXPECT,
        "netmiko":  HAS_NETMIKO,
        "paramiko": HAS_PARAMIKO,
        "telnet":   HAS_TELNET,
        "ssh_bin":  SSH_BIN or None,
    }
