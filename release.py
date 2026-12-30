#!/usr/bin/env python3
"""Upload a new build of LimanSoft Support to limansoft.com.

Usage:
    python release.py status                 # What the server has and which version is next
    python release.py bump [X.Y.Z]           # Write the next version (or the given one) to VERSION
    python release.py upload macos linux --description "What is new"
    python release.py upload win10 --dry-run # Check the files, send nothing

Files go to a draft. Clients get it only after a person activates it in the admin.
The upload key is read from ~/.limansoft/builds-header.txt and is never printed.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
VERSION_FILE = ROOT / "VERSION"
KEY_FILE = Path.home() / ".limansoft" / "builds-header.txt"
SERVER = "https://limansoft.com"
PROGRAM = "limansoft-support"
MAX_CHANGELOG = 5000
MAX_DESCRIPTION = 1000

# target: (platforms, installer names, binary names); the first existing name is taken
TARGETS = {
    "macos": (["macos"], ["SoftSupport.dmg"], ["SoftSupport.app/Contents/MacOS/SoftSupport"]),
    "linux": (["linux"], ["limansoft-support_{version}_amd64.deb"], ["SoftSupport-linux", "SoftSupport"]),
    "win10": (["windows_10", "windows_11"], ["SoftSupport_Setup.exe"], ["SoftSupport.exe"]),
    "win7": (["windows_7"], ["SoftSupport_Setup.exe"], ["SoftSupport.exe"]),
}


class ReleaseError(Exception):
    """A reason to stop that is shown to the person as is."""


def read_version():
    return VERSION_FILE.read_text(encoding="utf-8").strip()


def read_changelog(version):
    """Return the section of this version from CHANGELOG.md."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(rf"^## v{re.escape(version)}[ \t]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    section = match.group(1).strip() if match else ""
    if not section:
        raise ReleaseError(f"В CHANGELOG.md нет раздела «## v{version}» с описанием изменений.")
    if len(section) > MAX_CHANGELOG:
        raise ReleaseError(f"Раздел v{version} в CHANGELOG.md длиннее {MAX_CHANGELOG} знаков.")
    return section


def find_file(names, version):
    for name in names:
        path = DIST / name.format(version=version)
        if path.is_file():
            return path
    raise ReleaseError(f"Нет файла dist/{names[0].format(version=version)}. Сначала соберите программу.")


def collect(targets, version):
    """Find the files of all targets and refuse stale or mixed up builds before anything is sent."""
    files = []
    for target in targets:
        platforms, installers, binaries = TARGETS[target]
        installer, binary = find_file(installers, version), find_file(binaries, version)

        if binary.stat().st_mtime < VERSION_FILE.stat().st_mtime:
            raise ReleaseError(f"{binary.name} собран раньше, чем изменили VERSION. Соберите программу заново.")
        if installer.stat().st_mtime < binary.stat().st_mtime:
            raise ReleaseError(f"{installer.name} старше самой программы. Соберите установщик заново.")
        if target in ("win7", "win10"):
            # PyInstaller keeps the name of the Python library as plain text; Windows 7 needs Python 3.8.
            is_win7 = b"python38.dll" in binary.read_bytes()
            if is_win7 != (target == "win7"):
                raise ReleaseError(f"{binary.name} собран не для {target}: Windows 7 собирают на Python 3.8, остальные на новом.")

        files.append((target, "installer", platforms, installer))
        files.append((target, "binary", platforms, binary))
    return files


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def request(server, path, fields=()):
    """Call the API with curl: it always checks the certificate, unlike the fallback in ssl_ctx."""
    if not KEY_FILE.is_file():
        raise ReleaseError(f"Нет ключа {KEY_FILE}. Создайте его: {SERVER}/admin/updates?tab=keys")

    cmd = ["curl", "-sS", "--connect-timeout", "20", "--max-time", "1200", "-w", "\n%{http_code}",
           "-H", f"@{KEY_FILE.as_posix()}", "-H", "Accept: application/json"]
    for flag, value in fields:
        cmd += [flag, value]

    try:
        result = subprocess.run(cmd + [f"{server}/api/v1/builds{path}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise ReleaseError("Не найден curl.") from None
    if result.returncode != 0:
        raise ReleaseError(f"Нет связи с сервером: {result.stderr.decode('utf-8', 'replace').strip()}")

    body, _, status = result.stdout.decode("utf-8", "replace").rpartition("\n")
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    if status not in ("200", "201"):
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        text = f"Сервер отказал ({status} {error.get('code', '')}): {error.get('message', 'без объяснения')}"
        if error.get("suggested_version"):
            text += f" Следующая версия: {error['suggested_version']}."
        raise ReleaseError(text)
    return data, status


def describe(groups):
    return "; ".join(f"{g['type']}: {', '.join(g['platforms'])}" for g in groups) or "ничего"


def status(args):
    data, _ = request(args.server, f"/{PROGRAM}")
    print(f"У клиентов сейчас: {data['active_version'] or 'нет'}")
    print(f"Последняя на сервере: {data['latest_version'] or 'нет'}")
    print(f"Следующая: {data['suggested_version']}")
    print(f"В файле VERSION: {read_version()}")
    for draft in data["drafts"]:
        print(f"Черновик {draft['version']}: есть {describe(draft['uploaded'])}. Не хватает: {describe(draft['missing'])}")
        print(f"  {draft['admin_url']}")


def bump(args):
    version = args.version or request(args.server, f"/{PROGRAM}")[0]["suggested_version"]
    if not re.fullmatch(r"\d+(\.\d+){0,3}", version):
        raise ReleaseError("Версия состоит из чисел через точку, например 1.0.9.")
    VERSION_FILE.write_text(version, encoding="utf-8")
    print(f"VERSION: {version}. Добавьте раздел «## v{version}» в CHANGELOG.md и соберите программу.")


def upload(args):
    version = read_version()
    changelog = read_changelog(version)
    description = (args.description or "").strip()
    if not description and not args.dry_run:
        raise ReleaseError("Нужно короткое описание: --description \"Что нового\".")
    if len(description) > MAX_DESCRIPTION:
        raise ReleaseError(f"Описание длиннее {MAX_DESCRIPTION} знаков.")

    files = collect(dict.fromkeys(args.targets), version)
    print(f"Версия {version}")
    for target, kind, _, path in files:
        print(f"  {target} {kind}: {path.name}, {path.stat().st_size / 1048576:.1f} МБ")
    if args.dry_run:
        print("Проверка пройдена, ничего не отправлено.")
        return

    data = {}
    with tempfile.TemporaryDirectory() as tmp:
        # Texts go through files: on Windows curl would damage Cyrillic in arguments.
        texts = {"description": description, "changelog": changelog}
        for name, text in texts.items():
            (Path(tmp) / name).write_bytes(text.encode("utf-8"))

        for target, kind, platforms, path in files:
            fields = [("--form-string", f"program={PROGRAM}"), ("--form-string", f"version={version}"),
                      ("--form-string", f"type={kind}"), ("--form-string", f"sha256={sha256(path)}")]
            fields += [("--form-string", f"platforms[]={platform}") for platform in platforms]
            fields += [("-F", f"{name}=<{(Path(tmp) / name).as_posix()}") for name in texts]
            fields.append(("-F", f"file=@{path.as_posix()}"))
            data, code = request(args.server, "", fields)
            print(f"  {target} {kind}: {'загружен' if code == '201' else 'уже был на сервере'}")

    print(f"Черновик {version} на сервере. Не хватает: {describe(data['missing'])}")
    print(f"Включить: {data['admin_url']}")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Upload LimanSoft Support builds")
    parser.add_argument("--server", default=SERVER, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status").set_defaults(run=status)
    bump_parser = commands.add_parser("bump")
    bump_parser.add_argument("version", nargs="?")
    bump_parser.set_defaults(run=bump)
    upload_parser = commands.add_parser("upload")
    upload_parser.add_argument("targets", nargs="+", choices=list(TARGETS))
    upload_parser.add_argument("--description")
    upload_parser.add_argument("--dry-run", action="store_true")
    upload_parser.set_defaults(run=upload)
    args = parser.parse_args()

    try:
        args.run(args)
    except ReleaseError as e:
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
