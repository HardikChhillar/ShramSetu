"""Runs on the computer beside a fingerprint machine and passes its punches on to ShramSetu.

    python3 gate_bridge.py https://YOUR-SHRAMSETU-ADDRESS --serial MACHINE-SERIAL

It asks for the device key once (page "Attendance at the gate") and keeps it in gate-bridge/key.
Then, in the machine's menu: Comm. > Cloud / ADMS server: this computer's address, port 8090.

Many machines sold in India (ZKTeco, eSSL and others) can push punches in this way, called "ADMS".
Written from how that protocol is commonly described; try it with your machine before relying on it.

Why a program in between: these machines often send without a password or encryption. So they talk
only to this computer inside the company, and it talks to ShramSetu with a key over https. It stores
every punch in a file first, so nothing is lost without a network. No fingerprint is ever sent or
stored: anything but a time record is thrown away. Needs only Python 3.10 or later.
"""

import argparse
import getpass
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

IST = timezone(timedelta(hours=5, minutes=30))
BATCH = 100
LARGEST = 2 * 1024 * 1024
KEEP_DAYS = 30


def read_line(line: str) -> "tuple[int, str] | None":
    """'123<TAB>2026-12-27 08:01:15<TAB>0<TAB>1' as the gate number and the moment."""
    parts = line.strip().split("\t")
    if len(parts) < 2 or not re.fullmatch(r"[0-9]{1,9}", parts[0].strip()) or int(parts[0]) < 1:
        return None
    try:
        moment = datetime.strptime(parts[1].strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    except ValueError:
        return None
    return int(parts[0]), moment.isoformat()


class Store:
    """Punches on this computer: result is empty until ShramSetu has answered."""

    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS punch"
            "(number INTEGER, at TEXT, result TEXT, PRIMARY KEY (number, at))"
        )
        self.db.commit()

    def add(self, items: "list[tuple[int, str]]") -> None:
        with self.lock, self.db:
            self.db.executemany("INSERT OR IGNORE INTO punch(number, at) VALUES (?, ?)", items)

    def waiting(self) -> "list[tuple[int, str]]":
        with self.lock:
            return self.db.execute(
                "SELECT number, at FROM punch WHERE result IS NULL ORDER BY at LIMIT ?", (BATCH,)
            ).fetchall()

    def done(self, items: "list[tuple[int, str]]", results: "list[str]") -> None:
        old = (datetime.now(IST) - timedelta(days=KEEP_DAYS)).isoformat()
        with self.lock, self.db:
            self.db.executemany(
                "UPDATE punch SET result = ? WHERE number = ? AND at = ?",
                [(r, *item) for r, item in zip(results, items, strict=True)],
            )
            self.db.execute("DELETE FROM punch WHERE result IS NOT NULL AND at < ?", (old,))


def send(server: str, key: str, items: "list[tuple[int, str]]") -> "list[str]":
    body = json.dumps({"punches": [{"number": n, "at": at} for n, at in items]}).encode()
    request = urllib.request.Request(  # noqa: S310
        server.rstrip("/") + "/api/v1/gate/punches",
        body,
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
        results = json.load(answer)["results"]
    if len(results) != len(items):
        raise ValueError("unexpected answer")
    return [str(result) for result in results]


def keep_sending(store: Store, server: str, key: str, stop: threading.Event) -> None:
    wait = 5
    while not stop.is_set():
        items = store.waiting()
        try:
            if items:
                results = send(server, key, items)
                store.done(items, results)
                for (number, at), result in zip(items, results, strict=True):
                    print(at[:19].replace("T", " "), "number", number, result, flush=True)
            wait = 1 if len(items) == BATCH else 5
        except urllib.error.HTTPError as problem:
            hint = " (is the key right, and the device not stopped?)" if problem.code == 401 else ""
            print(f"ShramSetu answered {problem.code}{hint}. Punches are kept.", flush=True)
            wait = 60
        except (OSError, ValueError, KeyError) as problem:
            print(f"No connection to ShramSetu ({type(problem).__name__}). Kept.", flush=True)
            wait = min(wait * 2, 60)
        stop.wait(wait)


def handler(store: Store, serial: str) -> "type[BaseHTTPRequestHandler]":
    class Machine(BaseHTTPRequestHandler):
        timeout = 30

        def reply(self, text: str, status: int = 200) -> None:
            body = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def asked(self) -> "tuple[str, dict[str, str]] | None":
            parts = urlsplit(self.path)
            given = {name: values[0] for name, values in parse_qs(parts.query).items()}
            if not parts.path.startswith("/iclock/") or given.get("SN") != serial:
                print(
                    "Refused a machine with serial number", repr(given.get("SN"))[:40], flush=True
                )
                self.reply("unknown device", 403)
                return None
            return parts.path, given

        def do_GET(self) -> None:
            if found := self.asked():
                path, given = found
                if path == "/iclock/cdata" and "options" in given:
                    # Ask for time records only, sent as they happen: no users and no fingerprints.
                    self.reply(
                        f"GET OPTION FROM: {serial}\nATTLOGStamp=None\nOPERLOGStamp=9999\n"
                        "ErrorDelay=30\nDelay=10\nTransTimes=00:00;12:00\nTransInterval=1\n"
                        "TransFlag=TransData AttLog\nTimeZone=5.5\nRealtime=1\nEncrypt=None\n"
                    )
                else:
                    self.reply("OK")

        def do_POST(self) -> None:
            length = self.headers.get("Content-Length", "0")
            if not length.isdecimal() or int(length) > LARGEST:
                self.close_connection = True
                return self.reply("too large", 413)
            body = self.rfile.read(int(length)).decode("utf-8", "replace")
            if found := self.asked():
                lines = [line for line in body.splitlines() if line.strip()]
                if found[1].get("table") == "ATTLOG":
                    read = [read_line(line) for line in lines]
                    store.add([item for item in read if item])  # on disk before we say OK
                    if None in read:
                        print(read.count(None), "lines could not be read", flush=True)
                self.reply(f"OK: {len(lines)}")
            return None

        def log_message(self, format: str, *args: object) -> None:
            """Quiet: the punches are printed when they have been sent."""

    return Machine


def main() -> None:
    parser = argparse.ArgumentParser(description="Passes fingerprint punches on to ShramSetu.")
    parser.add_argument("server", help="https address of ShramSetu")
    parser.add_argument("--serial", required=True, help="serial number of the machine")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--listen", default="0.0.0.0", help="address of this computer")  # noqa: S104
    parser.add_argument("--folder", default="gate-bridge")
    options = parser.parse_args()
    address = urlsplit(options.server)
    if address.scheme != "https" and address.hostname not in ("localhost", "127.0.0.1"):
        parser.error("the address must start with https://")
    folder = Path(options.folder)
    folder.mkdir(mode=0o700, exist_ok=True)
    kept = folder / "key"
    if not kept.exists():
        key = getpass.getpass("Device key (not shown while you type): ").strip()
        with os.fdopen(os.open(kept, os.O_WRONLY | os.O_CREAT, 0o600), "w") as file:
            file.write(key)
    store, stop = Store(folder / "punches.db"), threading.Event()
    key = kept.read_text().strip()
    threading.Thread(
        target=keep_sending, args=(store, options.server, key, stop), daemon=True
    ).start()
    server = ThreadingHTTPServer((options.listen, options.port), handler(store, options.serial))
    print(f"Waiting for machine {options.serial} on port {options.port}. Stop with Ctrl+C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop.set()
        time.sleep(0.1)


if __name__ == "__main__":
    main()
