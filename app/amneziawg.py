"""Official AWG Windows service + sing-box process/domain/IP classifier.

The native AWG adapter has no automatic routes or DNS. A high-metric route
allows explicitly interface-bound router sockets; ordinary traffic is pinned
to the original uplink. Only this application's named service is managed.
"""
from __future__ import annotations

from copy import deepcopy
import ctypes
import json
import ipaddress
import logging
import os
import socket
import ssl
from pathlib import Path
import subprocess
import threading
import time

from app.awg_profile import parse_awg_profile
from app.config_builder import build_singbox_config
from app.connection_check import check_https_proxy
from app.paths import BIN_DIR, CONFIG_DIR
from app.log_utils import redact
from app.singbox import SingBoxManager, is_admin, _create_no_window

log = logging.getLogger(__name__)
TUNNEL = "VEIL-AWG"
SERVICE = "AmneziaWGTunnel$" + TUNNEL
PROFILE_PATH = CONFIG_DIR / (TUNNEL + ".conf.dpapi")


def command(args, timeout=20):
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout, creationflags=_create_no_window())
    if result.returncode:
        # Do not echo configs, keys, or process arguments into the log.
        raise RuntimeError(f"Ошибка {Path(args[0]).name}, код {result.returncode}: "
                           + redact(result.stderr or result.stdout)[-1500:])
    return result.stdout.strip()


def powershell(script, timeout=20):
    return command(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; "
                    "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
                    "$OutputEncoding = [Console]::OutputEncoding; " + script], timeout)


DIRECT_HOSTS = ("www.microsoft.com", "www.mozilla.org")
TUNNEL_HOSTS = ("one.one.one.one", "www.wikipedia.org")


def probe_path(port, hosts, timeout=4, *, raise_failure=False):
    failure = None
    for host in hosts:
        started = time.monotonic()
        try:
            check_https_proxy(port, host, timeout=timeout)
            return round((time.monotonic() - started) * 1000)
        except (OSError, ValueError) as exc:
            if not isinstance(failure, ssl.SSLCertVerificationError):
                failure = exc
            log.warning("HTTPS probe failed for %s", host)
    if raise_failure and failure:
        raise failure
    return None


def configure_uplink(config, uplink, profile):
    # Windows may block public UDP DNS or require the LAN resolver.
    for value in uplink.get("DnsServers") or []:
        address = ipaddress.ip_address(value)
        if address.version == 4 and not (address.is_loopback or address.is_unspecified):
            for server in config["dns"]["servers"]:
                if server["tag"] in ("dns-direct", "dns-bootstrap"):
                    server["address"] = f"udp://{address}"
            break
    occupied = [ipaddress.ip_network(v.strip(), strict=False) for v in
                [*uplink.get("Networks", []), *profile.interface["address"].split(",")]
                if ":" not in v]
    for prefix in ("172.19.0.1/30", "172.30.255.1/30", "10.253.255.1/30", "192.168.253.1/30", "198.18.0.1/30"):
        if not any(ipaddress.ip_interface(prefix).network.overlaps(net) for net in occupied):
            config["inbounds"][0]["address"] = [prefix]
            break
    else:
        raise RuntimeError("Не удалось подобрать свободную подсеть для VEIL")


def get_uplink(tun_interface):
    # Ignore other VPN default routes when a real gateway is available. Never
    # route AWG's outer packets through our own classifier or another tunnel.
    excluded = [TUNNEL, tun_interface]
    escaped = ",".join("'" + value.replace("'", "''") + "'" for value in excluded)
    result = json.loads(powershell(
        "$adapters=@{}; Get-NetAdapter | ForEach-Object { $adapters[[int]$_.ifIndex]=$_ }; "
        f"$excluded=@({escaped}); "
        "$routes=@(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' | "
        "Where-Object { $_.InterfaceAlias -notin $excluded -and $_.NextHop -ne '0.0.0.0' "
        "-and $adapters[[int]$_.InterfaceIndex].Status -eq 'Up' }); "
        "$route=$routes | Sort-Object @{Expression={if($adapters[[int]$_.InterfaceIndex].HardwareInterface){0}else{1}}}, "
        "@{Expression={$_.RouteMetric + $_.InterfaceMetric}} | Select-Object -First 1; "
        "if($null -eq $route){throw 'No active uplink with a gateway'}; "
        "$dns=@((Get-DnsClientServerAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 "
        "-ErrorAction SilentlyContinue).ServerAddresses | Where-Object { $_ }); "
        "$nets=@(Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { \"$($_.IPAddress)/$($_.PrefixLength)\" }); "
        "[pscustomobject]@{InterfaceAlias=[string]$route.InterfaceAlias; InterfaceIndex=[int]$route.InterfaceIndex; "
        "NextHop=[string]$route.NextHop; DnsServers=[string[]]$dns; Networks=[string[]]$nets} "
        "| ConvertTo-Json -Compress"))
    if not result or "\ufffd" in result["InterfaceAlias"]:
        raise RuntimeError("Не удалось прочитать имя исходного сетевого интерфейса")
    return result


def resolve_endpoint(host):
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        addresses = {entry[4][0] for entry in socket.getaddrinfo(host, None, type=socket.SOCK_DGRAM)}
        if not addresses:
            raise RuntimeError("Не удалось разрешить адрес AWG-сервера")
        return sorted(addresses)


def wait_for_tunnel_addresses(addresses):
    """Wait for Windows to finish assigning usable addresses to the AWG adapter."""
    expected = [str(ipaddress.ip_address(address)) for address in addresses]
    literals = ",".join("'" + address + "'" for address in expected)
    powershell(
        f"$expected=@({literals}); $deadline=(Get-Date).AddSeconds(25); "
        "do { $a=Get-NetAdapter -Name 'VEIL-AWG' -ErrorAction SilentlyContinue; "
        "$ready=@(); if($a -and $a.Status -eq 'Up'){ "
        "$ready=@(Get-NetIPAddress -InterfaceIndex $a.ifIndex -ErrorAction SilentlyContinue | "
        "Where-Object { $_.AddressState -eq 'Preferred' } | ForEach-Object { ([System.Net.IPAddress]::Parse($_.IPAddress)).ToString() }) }; "
        "$missing=@($expected | Where-Object { $_ -notin $ready }); "
        "if($missing.Count -eq 0){return}; Start-Sleep -Milliseconds 200 "
        "} while((Get-Date) -lt $deadline); "
        "throw 'AWG adapter address readiness timeout'", timeout=35)


def protect_bytes(data: bytes) -> bytes:
    """DPAPI machine scope: the tunnel service runs as LocalSystem."""
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(source), TUNNEL, None,
                                                None, None, 4, ctypes.byref(output)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        ctypes.windll.kernel32.LocalFree(output.data)


def find_binary() -> Path:
    candidates = [BIN_DIR / "amneziawg" / "amneziawg.exe",
                  Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "AmneziaWG" / "amneziawg.exe"]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError("Не найден AmneziaWG 3.1. Запустите tools\\prepare-runtime.ps1 или установите официальный AmneziaWG 3.1.")


def service_state() -> int:
    """Query only our service using SCM; 0 means absent."""
    from ctypes import wintypes
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.OpenSCManagerW.restype = wintypes.HANDLE
    api.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    api.OpenServiceW.restype = wintypes.HANDLE
    api.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    api.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    manager = api.OpenSCManagerW(None, None, 1)
    if not manager:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        handle = api.OpenServiceW(manager, SERVICE, 4)
        if not handle:
            code = ctypes.get_last_error()
            if code == 1060:
                return 0
            raise ctypes.WinError(code)
        try:
            status = (wintypes.DWORD * 9)()
            needed = wintypes.DWORD()
            api.QueryServiceStatusEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                 wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
            if not api.QueryServiceStatusEx(handle, 0, status, ctypes.sizeof(status), ctypes.byref(needed)):
                raise ctypes.WinError(ctypes.get_last_error())
            return int(status[1])
        finally:
            api.CloseServiceHandle(handle)
    finally:
        api.CloseServiceHandle(manager)


class AmneziaWGManager:
    def __init__(self):
        self.router = SingBoxManager()
        self.active_settings = None
        self._owned = False
        self._lock = threading.RLock()
        self._endpoint_routes = []
        self.cancel_event = threading.Event()
        self._transport_started_at = None
        self.health_warning = None

    def has_fresh_handshake(self, stats):
        timestamp = stats.get("handshake") or 0
        return bool(stats.get("alive") and (stats.get("rx") or 0) > 0
                    and self._transport_started_at is not None
                    and timestamp >= self._transport_started_at - 2
                    and 0 <= time.time() - timestamp <= 180)

    def check_health(self, port, *, timeout=6, stats=None):
        try:
            latency = probe_path(port, TUNNEL_HOSTS, timeout, raise_failure=True)
        except ssl.SSLCertVerificationError as exc:
            # TLS remains rejected. A separate authenticated AWG handshake can
            # establish VPN readiness; it does not validate the HTTPS endpoint.
            if not self.has_fresh_handshake(stats if stats is not None else self.telemetry()):
                raise RuntimeError(
                    "HTTPS-проверка: не удалось проверить сертификат. "
                    "Свежий handshake AWG также не подтверждён. "
                    "Проверьте дату Windows и журнал событий."
                ) from exc
            warning = ("Туннель AWG подтверждён, но сертификат HTTPS-проверки не прошёл проверку. "
                       "Отклик HTTPS недоступен. Проверьте дату Windows, обновления сертификатов "
                       "и HTTPS-фильтрацию антивируса.")
            if not self.health_warning:
                log.warning("HTTPS certificate rejected (code=%s, reason=%s); fresh AWG handshake and RX verified; tunnel retained",
                            getattr(exc, "verify_code", None), getattr(exc, "verify_message", str(exc)))
            self.health_warning = warning
            return None
        if self.health_warning:
            log.info("HTTPS certificate verification recovered")
        self.health_warning = None
        return latency

    def _check_cancelled(self):
        if self.cancel_event.is_set():
            raise RuntimeError("Подключение отменено")

    @property
    def running(self):
        return self._owned and self.router.running

    def _remove_service(self):
        if service_state():
            command([str(find_binary()), "/uninstalltunnelservice", TUNNEL])
            deadline = time.monotonic() + 10
            while service_state() and time.monotonic() < deadline:
                time.sleep(.15)
            if service_state():
                raise RuntimeError("Служба VEIL-AWG ещё останавливается. Повторите отключение.")
        PROFILE_PATH.unlink(missing_ok=True)
        self._owned = False

    def cleanup_stale(self):
        with self._lock:
            if not self._owned and service_state():
                log.warning("Removing stale VEIL-AWG service from previous session")
                self._remove_service()

    def start(self, settings):
        with self._lock:
            self._check_cancelled()
            if self.running:
                return
            if not is_admin():
                raise PermissionError("Для сетевого адаптера нужны права администратора. Запустите VEIL от имени администратора.")
            profile = parse_awg_profile(settings.awg_config)
            executable = find_binary()
            # Never guess capabilities from a file name or accept an older AWG release.
            version = powershell(f"(Get-Item -LiteralPath '{str(executable).replace(chr(39), chr(39)*2)}').VersionInfo.ProductVersion")
            if not version.startswith("3.1."):
                raise RuntimeError("Нужен официальный AmneziaWG версии 3.1.x. Обновите сетевой runtime.")
            self.router.ensure_binary()
            self._check_cancelled()
            if self.needs_cleanup:
                self.stop()
            self.cleanup_stale()
            with socket.socket() as test:
                try:
                    test.bind(("127.0.0.1", settings.socks_port))
                except OSError:
                    # Only the session snapshot changes. Never probe another client's SOCKS.
                    test.bind(("127.0.0.1", 0))
                    settings = deepcopy(settings)
                    settings.socks_port = test.getsockname()[1]
                    log.warning("Configured SOCKS port busy, using %s", settings.socks_port)
            uplink = get_uplink(settings.tun_interface)
            if not uplink:
                raise RuntimeError("Не найдено прямое подключение к интернету")
            config = build_singbox_config(settings, proxy_outbound={
                "type": "direct", "tag": "proxy", "bind_interface": TUNNEL,
                "inet4_bind_address": profile.ipv4, "connect_timeout": "8s",
            }, server_host=profile.host)
            config["outbounds"][1]["bind_interface"] = uplink["InterfaceAlias"]
            configure_uplink(config, uplink, profile)
            log.info("Direct uplink selected: %s (index %s)", uplink["InterfaceAlias"], uplink["InterfaceIndex"])
            endpoints = resolve_endpoint(profile.host)
            endpoint_routes = [address + ("/32" if ipaddress.ip_address(address).version == 4 else "/128")
                               for address in endpoints]
            config["inbounds"][0]["route_exclude_address"] = endpoint_routes
            config["route"]["rules"].insert(0, {"ip_cidr": endpoint_routes, "outbound": "direct"})
            config["route"]["rules"].insert(0, {"process_name": ["amneziawg.exe"], "outbound": "direct"})
            # Keep diagnostics independent from selected presets and exercise both DNS paths.
            config["dns"]["rules"][:0] = [
                {"inbound": ["mixed-in"], "domain": list(DIRECT_HOSTS), "server": "dns-direct"},
                {"inbound": ["mixed-in"], "domain": list(TUNNEL_HOSTS), "server": "dns-remote"},
            ]
            config["route"]["rules"].insert(0, {"inbound": ["mixed-in"], "outbound": "proxy"})
            config["route"]["rules"].insert(0, {
                "inbound": ["mixed-in"], "domain": list(DIRECT_HOSTS), "outbound": "direct"})
            config["inbounds"][0]["mtu"] = max(1280, min(1400, int(profile.interface["mtu"])))
            # Capture IPv6 as well, so a selected process cannot bypass AWG via
            # an IPv6 literal or a previously cached AAAA record.
            config["inbounds"][0]["address"].append("fdfe:dcba:9876::1/126")
            v6 = [ipaddress.ip_interface(value.strip()) for value in profile.interface["address"].split(",")
                  if ipaddress.ip_interface(value.strip()).version == 6]
            if v6 and any(ipaddress.ip_network(value.strip(), strict=False) == ipaddress.ip_network("::/0")
                          for value in profile.peer["allowedips"].split(",")):
                config["outbounds"][0]["inet6_bind_address"] = str(v6[0].ip)
            else:
                # The TUN still captures IPv6; explicitly refuse selected IPv6
                # instead of letting a socket fall back to the physical uplink.
                rules = []
                for rule in config["route"]["rules"]:
                    if rule.get("outbound") == "proxy":
                        reject = {key: value for key, value in rule.items() if key != "outbound"}
                        reject.update({"ip_version": 6, "action": "reject"})
                        rules.append(reject)
                    rules.append(rule)
                config["route"]["rules"] = rules
            # Resolve once so the service cannot pick an address outside the exclusions.
            address = next((a for a in endpoints if ":" not in a), endpoints[0])
            port = profile.endpoint.rsplit(":", 1)[1]
            profile.peer["endpoint"] = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            # A broad on-link prefix on AWG could eclipse a LAN or DNS gateway.
            # Only interface-bound sockets use this adapter, via its explicit routes.
            profile.interface["address"] = ", ".join(
                f"{ip.ip}/{ip.max_prefixlen}" for ip in
                (ipaddress.ip_interface(v.strip()) for v in profile.interface["address"].split(","))
            )
            try:
                PROFILE_PATH.write_bytes(protect_bytes(profile.service_config().encode("utf-8")))
                command(["icacls.exe", str(PROFILE_PATH), "/inheritance:r", "/grant:r",
                         "*S-1-5-18:F", "*S-1-5-32-544:F"])
                log.info("Starting official AmneziaWG 3.1 transport")
                self._owned = True  # Roll back even if installation partially succeeds.
                self._transport_started_at = time.time()
                command([str(executable), "/installtunnelservice", str(PROFILE_PATH)])
                self._check_cancelled()
                powershell(
                    "$deadline=(Get-Date).AddSeconds(15); do { "
                    "$a=Get-NetAdapter -Name 'VEIL-AWG' -ErrorAction SilentlyContinue; "
                    "if($a.Status -eq 'Up'){break}; Start-Sleep -Milliseconds 150 "
                    "} while((Get-Date) -lt $deadline); "
                    "if($a.Status -ne 'Up'){throw 'AWG adapter readiness timeout'}; "
                    "Set-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -AutomaticMetric Disabled -InterfaceMetric 6000; "
                    "New-NetRoute -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' "
                    "-NextHop '0.0.0.0' -RouteMetric 6000 -PolicyStore ActiveStore | Out-Null")
                if config["outbounds"][0].get("inet6_bind_address"):
                    powershell(
                        "Set-NetIPInterface -InterfaceAlias 'VEIL-AWG' -AddressFamily IPv6 -AutomaticMetric Disabled -InterfaceMetric 6000; "
                        "New-NetRoute -InterfaceAlias 'VEIL-AWG' -AddressFamily IPv6 -DestinationPrefix '::/0' "
                        "-NextHop '::' -RouteMetric 6000 -PolicyStore ActiveStore | Out-Null")
                addresses = [profile.ipv4]
                if config["outbounds"][0].get("inet6_bind_address"):
                    addresses.append(config["outbounds"][0]["inet6_bind_address"])
                wait_for_tunnel_addresses(addresses)
                log.info("AWG adapter addresses ready")
                self._check_cancelled()
                # Preserve an explicit physical route while TUN is active. The
                # native service's own bind cannot override a more specific TUN route.
                if ipaddress.ip_address(address).version == 4:
                    route_script = (
                        f"$prefix='{address}/32'; $index={int(uplink['InterfaceIndex'])}; "
                        f"$gateway='{ipaddress.ip_address(uplink['NextHop'])}'; "
                        "$existing=Get-NetRoute -InterfaceIndex $index -DestinationPrefix $prefix -ErrorAction SilentlyContinue; "
                        "if(-not $existing){ New-NetRoute -InterfaceIndex $index -DestinationPrefix $prefix "
                        "-NextHop $gateway -RouteMetric 1 -PolicyStore ActiveStore | Out-Null; 'created' }")
                    if powershell(route_script) == "created":
                        self._endpoint_routes.append((address + "/32", int(uplink["InterfaceIndex"]), str(ipaddress.ip_address(uplink["NextHop"]))))
                self._check_cancelled()
                # Prove both paths without capturing any Windows traffic. The same
                # outbound binds and DNS rules are then checked with TUN enabled.
                local = dict(config, inbounds=[config["inbounds"][1]])
                self.router.start(settings, kill_external=False, config=local)
                self._verify_paths(settings.socks_port)
                self.router.stop()
                self._check_cancelled()
                self.router.start(settings, kill_external=False, config=config)
                latency = self._verify_paths(settings.socks_port)
                self.active_settings = deepcopy(settings)
                log.info("AmneziaWG tunnel verified; split routing active")
                return latency
            except Exception:
                self.stop()
                PROFILE_PATH.unlink(missing_ok=True)
                raise

    def _verify_paths(self, port):
        self._check_cancelled()
        if probe_path(port, DIRECT_HOSTS) is None:
            raise RuntimeError("Не удалось проверить прямой доступ. Маршрутизация отменена.")
        self._check_cancelled()
        latency = self.check_health(port, timeout=6)
        self._check_cancelled()
        return latency

    def stop(self):
        with self._lock:
            errors = []
            try:
                self.router.stop()
            except Exception as exc:
                errors.append(exc)
            if self._owned:
                try:
                    self._remove_service()
                except Exception as exc:
                    errors.append(exc)
            for route in list(self._endpoint_routes):
                prefix, index, gateway = route
                try:
                    powershell(f"Get-NetRoute -DestinationPrefix '{prefix}' -InterfaceIndex {index} "
                               f"-NextHop '{gateway}' -PolicyStore ActiveStore -ErrorAction SilentlyContinue | "
                               "Where-Object { $_.RouteMetric -eq 1 } | Remove-NetRoute -Confirm:$false")
                    self._endpoint_routes.remove(route)
                except Exception as exc:
                    errors.append(exc)
            self.active_settings = None
            self._transport_started_at = None
            self.health_warning = None
            if errors:
                raise RuntimeError("Не удалось завершить очистку VEIL: " + " / ".join(map(str, errors)))
            log.info("VEIL tunnel disconnected")

    @property
    def needs_cleanup(self):
        return bool(self._owned or self.router.running or self._endpoint_routes)

    def check_paths(self, port):
        if service_state() != 4:
            return False, None, None
        direct = probe_path(port, DIRECT_HOSTS)
        if direct is None:
            return True, None, None
        try:
            latency = self.check_health(port, timeout=4)
        except (OSError, ValueError, RuntimeError):
            return True, direct, None
        return True, direct, latency, self.health_warning

    def telemetry(self):
        """No private keys: query only transfer and handshake via official awg CLI."""
        executable = find_binary().with_name("awg.exe")
        if not executable.exists():
            return {"rx": None, "tx": None, "handshake": None, "alive": service_state() == 4}
        output = command([str(executable), "show", TUNNEL, "transfer"], timeout=3)
        rx = tx = 0
        for line in output.splitlines():
            fields = line.split()
            if len(fields) == 3:
                rx += int(fields[1]); tx += int(fields[2])
        handshakes = command([str(executable), "show", TUNNEL, "latest-handshakes"], timeout=3)
        latest = max((int(line.split()[-1]) for line in handshakes.splitlines() if line.split()), default=0)
        return {"rx": rx, "tx": tx, "handshake": latest, "alive": service_state() == 4}
