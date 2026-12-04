"""Send a draft through an explicitly configured AnyDesk TCP tunnel."""
from __future__ import annotations

import hmac
import secrets
import socket
import struct
import threading
import time
from collections.abc import Callable

PORT = 47762
HOST = "127.0.0.1"
MAX_DRAFT_BYTES = 256 * 1024
MAX_REPLY_BYTES = 1024
NONCE_BYTES = 16
MAC_BYTES = 32
TIMEOUT = 4
ARM_SECONDS = 600


def _mac(key: bytes, purpose: bytes, nonce: bytes, body: bytes = b"") -> bytes:
    return hmac.digest(key, purpose + nonce + body, "sha256")


def _read(stream, size: int) -> bytes:
    result = stream.read(size)
    if len(result) != size:
        raise ValueError("The connection ended before the message arrived.")
    return result


def _receive(stream, limit: int) -> bytes:
    size, = struct.unpack("!I", _read(stream, 4))
    if not 0 < size <= limit:
        raise ValueError("Invalid message size.")
    return _read(stream, size)


def _send(connection: socket.socket, body: bytes, mac: bytes) -> None:
    connection.sendall(struct.pack("!I", len(body)) + body + mac)


class DraftReceiver:
    def __init__(self, accept_draft: Callable[[str], str], *, port: int = PORT):
        self._accept_draft = accept_draft
        self._key = secrets.token_bytes(16)
        self._stop = threading.Event()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self._socket.bind((HOST, port))
            self.port = self._socket.getsockname()[1]
            self._socket.listen(2)
            self._socket.settimeout(.25)
        except OSError:
            self._socket.close()
            raise
        self._expires = time.monotonic() + ARM_SECONDS
        self._thread = threading.Thread(target=self._listen, name="remote-draft", daemon=True)
        self._thread.start()

    @property
    def code(self) -> str:
        return self._key.hex()

    @property
    def active(self) -> bool:
        return not self._stop.is_set() and time.monotonic() < self._expires

    def close(self) -> None:
        self._stop.set()
        self._socket.close()

    def _listen(self) -> None:
        try:
            while self.active:
                try:
                    connection, _ = self._socket.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with connection:
                    connection.settimeout(TIMEOUT)
                    try:
                        self._handle(connection)
                    except (OSError, ValueError):
                        continue
        finally:
            self.close()

    def _handle(self, connection: socket.socket) -> None:
        nonce = secrets.token_bytes(NONCE_BYTES)
        connection.sendall(nonce + _mac(self._key, b"receiver", nonce))
        with connection.makefile("rb") as stream:
            body = _receive(stream, MAX_DRAFT_BYTES)
            proof = _read(stream, MAC_BYTES)
        if not hmac.compare_digest(proof, _mac(self._key, b"draft", nonce, body)):
            return
        text = body.decode("utf-8")
        result = self._accept_draft(text) if self.active else "Receiving has ended on the remote PC."
        reply = ("error:" + result if result else "started").encode("utf-8")
        _send(connection, reply, _mac(self._key, b"reply", nonce, reply))


def send_draft(code: str, text: str, *, port: int = PORT) -> None:
    try:
        key = bytes.fromhex(code.strip())
    except ValueError:
        key = b""
    if len(key) != 16:
        raise ValueError("Enter the receiving code shown on the remote PC.")
    if not text.strip():
        raise ValueError("Add text to the draft first.")
    body = text.encode("utf-8")
    if len(body) > MAX_DRAFT_BYTES:
        raise ValueError("This draft is too large. Send a smaller section.")
    sent = False
    try:
        with socket.create_connection((HOST, port), timeout=TIMEOUT) as connection:
            with connection.makefile("rb") as stream:
                nonce = _read(stream, NONCE_BYTES)
                proof = _read(stream, MAC_BYTES)
                if not hmac.compare_digest(proof, _mac(key, b"receiver", nonce)):
                    raise ValueError("The receiving code doesn't match. Check the code and the AnyDesk tunnel.")
                sent = True
                _send(connection, body, _mac(key, b"draft", nonce, body))
                reply = _receive(stream, MAX_REPLY_BYTES)
                if not hmac.compare_digest(_read(stream, MAC_BYTES), _mac(key, b"reply", nonce, reply)):
                    raise OSError("Invalid response")
    except (OSError, ValueError) as exc:
        if sent:
            raise OSError("Could not confirm whether typing started. Check the remote PC before retrying.") from exc
        if isinstance(exc, OSError):
            raise OSError("Can't reach Human Typer. Check the AnyDesk tunnel and start receiving on the remote PC.") from exc
        raise
    if reply.startswith(b"error:"):
        raise ValueError(reply[6:].decode("utf-8"))
    if reply != b"started":
        raise OSError("Could not confirm whether typing started. Check the remote PC before retrying.")
