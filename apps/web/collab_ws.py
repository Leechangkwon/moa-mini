"""Pure-stdlib RFC 6455 WebSocket collaboration hub for real-time Drive workbook presence, cursors, and edits."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from apps.core.phi_gate import _redact_inline_phi

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def compute_ws_accept(sec_key: str) -> str:
    """Compute RFC 6455 Sec-WebSocket-Accept header value."""
    digest = hashlib.sha1((sec_key.strip() + _WS_GUID).encode("ascii"), usedforsecurity=False).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_ws_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """Encode an unmasked server-to-client WebSocket frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length <= 0xFFFF:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


def encode_ws_json(obj: dict[str, Any]) -> bytes:
    return encode_ws_frame(json.dumps(obj, ensure_ascii=False).encode("utf-8"), opcode=0x1)


def _recv_exact(sock: Any, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def read_ws_frame(sock: Any, max_bytes: int = 2 * 1024 * 1024) -> tuple[int, bytes] | None:
    """Read and unmask a single RFC 6455 client-to-server WebSocket frame."""
    hdr = _recv_exact(sock, 2)
    if hdr is None:
        return None
    b1, b2 = hdr[0], hdr[1]
    opcode = b1 & 0x0F
    masked = (b2 & 0x80) != 0
    length = b2 & 0x7F
    if length == 126:
        ext = _recv_exact(sock, 2)
        if ext is None:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = _recv_exact(sock, 8)
        if ext is None:
            return None
        length = struct.unpack("!Q", ext)[0]
    if length > max_bytes:
        return None
    mask_key = _recv_exact(sock, 4) if masked else b""
    if masked and mask_key is None:
        return None
    raw_payload = _recv_exact(sock, length) if length > 0 else b""
    if raw_payload is None:
        return None
    if masked and mask_key:
        unmasked = bytes(raw_payload[i] ^ mask_key[i % 4] for i in range(length))
        return opcode, unmasked
    return opcode, raw_payload


@dataclass
class CollabPeer:
    client_id: str
    node_id: str
    user_id: str
    display_name: str
    access_level: str
    color_idx: int
    send_bytes: Callable[[bytes], None]
    sheet_idx: int = 0
    sel_r: int = 0
    sel_c: int = 0
    end_r: int = 0
    end_c: int = 0

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "user_id": self.user_id,
            "display_name": self.display_name,
            "access_level": self.access_level,
            "color_idx": self.color_idx,
            "sheet_idx": self.sheet_idx,
            "sel_r": self.sel_r,
            "sel_c": self.sel_c,
            "end_r": self.end_r,
            "end_c": self.end_c,
        }


class DriveCollabHub:
    """Thread-safe room registry for real-time presence, cursor sync, and live workbook edits."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rooms: dict[str, dict[str, CollabPeer]] = {}

    def join(
        self,
        node_id: str,
        *,
        user_id: str,
        display_name: str,
        access_level: str,
        send_bytes: Callable[[bytes], None],
    ) -> CollabPeer:
        cid = f"ws_{uuid.uuid4().hex[:10]}"
        with self._lock:
            room = self._rooms.setdefault(node_id, {})
            color_idx = len(room) % 4
            peer = CollabPeer(
                client_id=cid,
                node_id=node_id,
                user_id=user_id,
                display_name=display_name,
                access_level=access_level,
                color_idx=color_idx,
                send_bytes=send_bytes,
            )
            room[cid] = peer
            peers_snap = [p.to_public_dict() for p in room.values()]
            targets = list(room.values())

        self._safe_send(
            peer,
            {
                "type": "welcome",
                "client_id": cid,
                "color_idx": color_idx,
                "access_level": access_level,
                "peers": peers_snap,
            },
        )
        self._broadcast_list(targets, {"type": "presence_sync", "peers": peers_snap}, exclude_cid=cid)
        return peer

    def leave(self, node_id: str, client_id: str) -> None:
        with self._lock:
            room = self._rooms.get(node_id)
            if not room or client_id not in room:
                return
            room.pop(client_id, None)
            if not room:
                self._rooms.pop(node_id, None)
                return
            peers_snap = [p.to_public_dict() for p in room.values()]
            targets = list(room.values())
        self._broadcast_list(targets, {"type": "presence_sync", "peers": peers_snap})

    def list_peers(self, node_id: str) -> list[dict[str, Any]]:
        with self._lock:
            room = self._rooms.get(node_id) or {}
            return [p.to_public_dict() for p in room.values()]

    def handle_message(self, node_id: str, client_id: str, msg: dict[str, Any]) -> None:
        mtype = str(msg.get("type") or "").strip()
        with self._lock:
            room = self._rooms.get(node_id) or {}
            peer = room.get(client_id)
            if peer is None:
                return
            others = [p for cid, p in room.items() if cid != client_id]

        if mtype == "ping":
            self._safe_send(peer, {"type": "pong"})
            return

        if mtype == "cursor_move":
            sh_idx = max(0, int(msg.get("sheet_idx") or 0))
            sr = max(0, int(msg.get("sel_r") or 0))
            sc = max(0, int(msg.get("sel_c") or 0))
            er = max(0, int(msg.get("end_r") if msg.get("end_r") is not None else sr))
            ec = max(0, int(msg.get("end_c") if msg.get("end_c") is not None else sc))
            with self._lock:
                peer.sheet_idx = sh_idx
                peer.sel_r = sr
                peer.sel_c = sc
                peer.end_r = er
                peer.end_c = ec
            self._broadcast_list(
                others,
                {
                    "type": "cursor_move",
                    "client_id": peer.client_id,
                    "user_id": peer.user_id,
                    "display_name": peer.display_name,
                    "color_idx": peer.color_idx,
                    "sheet_idx": sh_idx,
                    "sel_r": sr,
                    "sel_c": sc,
                    "end_r": er,
                    "end_c": ec,
                },
            )
            return

        if mtype == "cell_patch":
            if peer.access_level not in ("owner", "editor"):
                self._safe_send(peer, {"type": "error", "code": "deny:viewer_readonly"})
                return
            raw_val = str(msg.get("raw_input") or "")[:2000]
            clean_val, _ = _redact_inline_phi(raw_val)
            self._broadcast_list(
                others,
                {
                    "type": "cell_patch",
                    "client_id": peer.client_id,
                    "user_id": peer.user_id,
                    "display_name": peer.display_name,
                    "sheet_idx": max(0, int(msg.get("sheet_idx") or 0)),
                    "r": max(0, int(msg.get("r") or 0)),
                    "c": max(0, int(msg.get("c") or 0)),
                    "raw_input": clean_val,
                },
            )
            return

        if mtype == "sheet_patch":
            if peer.access_level not in ("owner", "editor"):
                self._safe_send(peer, {"type": "error", "code": "deny:viewer_readonly"})
                return
            self._broadcast_list(
                others,
                {
                    "type": "sheet_patch",
                    "client_id": peer.client_id,
                    "user_id": peer.user_id,
                    "display_name": peer.display_name,
                    "sheet_idx": max(0, int(msg.get("sheet_idx") or 0)),
                    "action": str(msg.get("action") or "")[:40],
                    "payload": msg.get("payload") if isinstance(msg.get("payload"), dict) else {},
                },
            )

    def notify_saved(self, node_id: str, version_no: int, saved_by: str) -> None:
        with self._lock:
            room = self._rooms.get(node_id) or {}
            targets = list(room.values())
        self._broadcast_list(
            targets,
            {"type": "version_saved", "version_no": int(version_no), "saved_by": saved_by},
        )

    @staticmethod
    def _safe_send(peer: CollabPeer, obj: dict[str, Any]) -> None:
        try:
            peer.send_bytes(encode_ws_json(obj))
        except Exception:
            pass

    def _broadcast_list(self, peers: list[CollabPeer], obj: dict[str, Any], *, exclude_cid: str = "") -> None:
        raw = encode_ws_json(obj)
        for p in peers:
            if exclude_cid and p.client_id == exclude_cid:
                continue
            try:
                p.send_bytes(raw)
            except Exception:
                pass


def serve_drive_websocket_connection(
    sock: Any,
    hub: DriveCollabHub,
    *,
    node_id: str,
    user_id: str,
    display_name: str,
    access_level: str,
) -> None:
    """Serve one authenticated RFC 6455 WebSocket connection until close or disconnect."""
    send_lock = threading.Lock()

    def _send(raw_frame: bytes) -> None:
        with send_lock:
            sock.sendall(raw_frame)

    peer = hub.join(
        node_id,
        user_id=user_id,
        display_name=display_name,
        access_level=access_level,
        send_bytes=_send,
    )
    try:
        while True:
            frame = read_ws_frame(sock)
            if frame is None:
                break
            opcode, payload = frame
            if opcode == 0x8:
                try:
                    _send(encode_ws_frame(b"", opcode=0x8))
                except Exception:
                    pass
                break
            if opcode == 0x9:
                _send(encode_ws_frame(payload, opcode=0xA))
                continue
            if opcode in (0x1, 0x2):
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except Exception:
                    continue
                if isinstance(msg, dict):
                    hub.handle_message(node_id, peer.client_id, msg)
    finally:
        hub.leave(node_id, peer.client_id)
