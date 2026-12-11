"""Folder updates for VEIL. Legacy single-EXE manifests are never applied."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

from app import __version__

MANIFEST = "https://raw.githubusercontent.com/KashAlOt4SV/VlessBoost/main/update/version.json"
RELEASES = "https://github.com/KashAlOt4SV/VlessBoost/releases/download"
ROOTS = {"VEIL.exe", "_internal", "bin", "licenses", "THIRD-PARTY-NOTICES.txt", "INSTALL-RU.txt"}
REQUIRED = {"VEIL.exe", "_internal/PySide6/Qt6Core.dll", "bin/sing-box.exe",
            "bin/amneziawg/amneziawg.exe", "bin/amneziawg/awg.exe", "bin/amneziawg/wintun.dll"}
MAX_ZIP = 300 * 1024**2


@dataclass(frozen=True)
class Release:
    version: str
    sha256: str

    @property
    def url(self):
        return f"{RELEASES}/v{self.version}/VEIL-{self.version}-windows-x64.zip"


def parse_release(data):
    item = data.get("veil_windows") or {}
    version = item.get("version", "")
    if not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", version):
        raise ValueError("Нет версии VEIL для Windows")
    if tuple(map(int, version.split("."))) <= tuple(map(int, __version__.split("."))):
        return None
    release = Release(version, item.get("sha256", ""))
    if (item.get("manual_install") is not False or item.get("url") != release.url
            or not re.fullmatch("[0-9a-f]{64}", release.sha256)):
        raise ValueError("Для этой версии доступна только ручная установка")
    return release


def check_release():
    with urllib.request.urlopen(MANIFEST, timeout=10) as response:
        if not response.url.startswith("https://raw.githubusercontent.com/"):
            raise ValueError("Неизвестный источник обновления")
        return parse_release(json.loads(response.read(65536)))


def extract_verified(archive, target, digest):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("Контрольная сумма обновления не совпадает")
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if len(entries) > 12000 or sum(i.file_size for i in entries) > 1024**3:
            raise ValueError("Слишком большой архив VEIL")
        members = {}
        seen = set()
        for item in entries:
            parts = item.filename.split("/")
            if (len(parts) < 2 or parts[0] != "VEIL" or parts[1] not in ROOTS
                    or any(not p or p.endswith((" ", ".")) or ":" in p or "\\" in p
                           or PureWindowsPath(p).is_reserved() for p in parts)
                    or stat.S_ISLNK(item.external_attr >> 16) or item.filename.casefold() in seen):
                raise ValueError("Недопустимый путь в архиве VEIL")
            seen.add(item.filename.casefold())
            members["/".join(parts[1:])] = item
        if not REQUIRED.issubset(members):
            raise ValueError("Неполная сборка VEIL")
        for name, item in members.items():
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(item) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1024**2)


def stage_release(release, cancelled):
    if not getattr(sys, "frozen", False) or Path(sys.executable).name.lower() != "veil.exe":
        raise RuntimeError("Установка доступна в собранном VEIL.exe")
    root = Path(sys.executable).resolve().parent
    work = Path(tempfile.mkdtemp(prefix=".veil-update-", dir=root))
    try:
        archive = work / "download.zip"
        deadline = time.monotonic() + 300
        with urllib.request.urlopen(release.url, timeout=20) as response, archive.open("xb") as output:
            if not response.url.startswith("https://"):
                raise ValueError("Для обновления требуется HTTPS")
            while chunk := response.read(512 * 1024):
                if cancelled.is_set() or time.monotonic() > deadline:
                    raise TimeoutError("Загрузка отменена или истекло время ожидания")
                if output.tell() + len(chunk) > MAX_ZIP:
                    raise ValueError("Превышен размер обновления")
                output.write(chunk)
        extract_verified(archive, work / "new", release.sha256)
        archive.unlink()
        (work / "previous" / "bin").mkdir(parents=True)
        return work
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


# Paths travel only as environment values. The previous version stays available
# inside the staging directory. Never replace the parent (it may be the Desktop).
APPLY = r"""
$ErrorActionPreference = 'Stop'
$root = $env:VEIL_INSTALL
$work = $env:VEIL_STAGE
$next = Join-Path $work 'new'
$backup = Join-Path $work 'previous'
$process = Get-Process -Id ([int]$env:VEIL_WAIT) -ErrorAction SilentlyContinue
if ($process -and !$process.WaitForExit(60000)) { throw 'VEIL still running' }
$old = @()
$installed = @()
try {
    foreach ($name in @('VEIL.exe','_internal','bin/sing-box.exe','bin/amneziawg','licenses','THIRD-PARTY-NOTICES.txt','INSTALL-RU.txt')) {
        $dst = Join-Path $root $name
        $src = Join-Path $next $name
        if (!(Test-Path -LiteralPath $src)) { continue }
        if (Test-Path -LiteralPath $dst) {
            Move-Item -LiteralPath $dst -Destination (Join-Path $backup $name)
            $old += $name
        }
        Move-Item -LiteralPath $src -Destination $dst
        $installed += $name
    }
    $env:QT_QPA_PLATFORM = 'offscreen'
    $check = Start-Process -FilePath (Join-Path $root 'VEIL.exe') -WorkingDirectory $work -PassThru -ArgumentList '--self-check verification.json'
    if (!$check.WaitForExit(45000)) {
        $check.Kill()
        $check.WaitForExit()
        throw 'Verification timeout'
    }
    if ($check.ExitCode -ne 0 -or !(Test-Path -LiteralPath (Join-Path $work 'verification.json'))) {
        throw 'Verification failed'
    }
    $env:QT_QPA_PLATFORM = $null
    Start-Process -FilePath (Join-Path $root 'VEIL.exe') -WorkingDirectory $root
} catch {
    $env:QT_QPA_PLATFORM = $null
    $_ | Out-File -LiteralPath (Join-Path $work 'error.txt')
    foreach ($name in $installed) { Move-Item -LiteralPath (Join-Path $root $name) -Destination (Join-Path $next $name) }
    foreach ($name in $old) { Move-Item -LiteralPath (Join-Path $backup $name) -Destination (Join-Path $root $name) }
    Start-Process -FilePath (Join-Path $root 'VEIL.exe') -WorkingDirectory $root
}
"""


def launch_install(work):
    root = Path(sys.executable).resolve().parent
    if work.parent != root or not work.name.startswith(".veil-update-"):
        raise ValueError("Неверная папка обновления")
    env = dict(os.environ, VEIL_INSTALL=str(root), VEIL_STAGE=str(work), VEIL_WAIT=str(os.getpid()),
               PYINSTALLER_RESET_ENVIRONMENT="1")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.Popen([str(shell), "-NoProfile", "-NonInteractive", "-Command", APPLY],
                     cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
