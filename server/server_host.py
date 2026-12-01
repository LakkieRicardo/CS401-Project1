import socketserver
import socket
import select
import threading
import ipaddress
import json
import random
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from queue import Queue
from threading import Thread
from typing import Literal
from uuid import UUID, uuid4

from shared.networking import (
    CHAT_MESSAGE_TYPE,
    CHARACTER_SHEET_FIELDS,
    CHARACTER_HP_FIELD_INDEX,
    CHARACTER_SHEET_UPDATE_REQUEST_TYPE,
    SERVER_MAX_HP_FIELD_INDEX,
    CHARACTER_VALUE_MAX,
    CHARACTER_VALUE_MIN,
    JOIN_CHOICE_TYPE,
    JOIN_OPTIONS_TYPE,
    MAX_LEVEL_IMAGE_SIZE,
    SKILL_CHECK_REQUEST_TYPE,
    NetworkInterface,
    decode_chat_message,
    decode_character_sheet_update_request,
    decode_join_choice,
    decode_level_image,
    decode_skill_check_request,
    encode_chat_message,
    encode_character_sheet,
    encode_health_update,
    encode_join_options,
    encode_level_image,
    extract_complete_messages,
)


@dataclass
class ClientConnection:
    client_id: UUID
    connection: socket.socket
    address: tuple[str, int]
    username: str
    max_health: int = 20
    current_health: int = 20
    character_sheet: tuple[int, int, int, int, int, int] | None = None
    decision: threading.Event = field(default_factory=threading.Event)
    connection_state: Literal["pending", "accepted"] = "pending"
    send_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


@dataclass(frozen=True)
class SavedPlayer:
    client_id: UUID
    username: str
    character_sheet: tuple[int, int, int, int, int, int]
    current_health: int
    max_health: int


class _MessageHandler(socketserver.BaseRequestHandler):
    def handle(self):
        host = self.server.network_interface
        client = None
        join_handshake_pending = False
        try:
            username = host._receive_username(self.request)
            host._begin_join_handshake()
            join_handshake_pending = True
            self.request.sendall(encode_join_options(host.available_saved_players))
            resume_player_id, new_username = host._receive_join_choice(self.request)
            client = host._queue_connection(
                self.request,
                self.client_address,
                new_username or username,
                resume_player_id,
            )
            host._end_join_handshake()
            join_handshake_pending = False
            if client is None:
                self.request.sendall(
                    encode_chat_message(
                        "Server rejected your join: this IP is banned or the saved character is unavailable."
                    )
                )
                return
            if not host._wait_for_connection_decision(client):
                return
            pending = bytearray()

            def enqueue_chat_message(frame: bytes) -> None:
                if not frame:
                    return
                if frame[0] == SKILL_CHECK_REQUEST_TYPE:
                    field_index = decode_skill_check_request(frame)
                    if field_index is not None:
                        host.execute_skill_check(client.client_id, field_index)
                    return
                if frame[0] == CHARACTER_SHEET_UPDATE_REQUEST_TYPE:
                    update = decode_character_sheet_update_request(frame)
                    if update is not None:
                        host.update_character_sheet_value(client, *update)
                    return
                if frame[0] != CHAT_MESSAGE_TYPE:
                    return
                chat_message = decode_chat_message(frame)
                if chat_message is not None:
                    try:
                        command_parts = chat_message.split(maxsplit=1)
                        if command_parts[0] in ("/roll", "/r"):
                            notation = command_parts[1] if len(command_parts) > 1 else ""
                            host.roll_dice(client.username, notation)
                        else:
                            host._incoming_messages.put(
                                encode_chat_message(f"{client.username}: {chat_message}")
                            )
                    except Exception:
                        host._incoming_messages.put(
                            encode_chat_message(
                                f"{client.username}: Unable to process that command."
                            )
                        )

            while data := self.request.recv(1024):
                pending.extend(data)
                for message in extract_complete_messages(pending):
                    enqueue_chat_message(message)
            if pending and pending[0] == CHAT_MESSAGE_TYPE:
                enqueue_chat_message(bytes(pending))
        except (OSError, ValueError):
            pass
        finally:
            if join_handshake_pending:
                host._end_join_handshake()
            if client is not None:
                host._remove_connection(client.client_id)


class _ThreadedTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, network_interface):
        self.network_interface = network_interface
        super().__init__(server_address, _MessageHandler)


class ServerHost(NetworkInterface):
    def __init__(self, port: int, host: str = "0.0.0.0"):
        super().__init__()
        self._incoming_messages: Queue[bytes] = Queue()
        self._client_conns: dict[UUID, ClientConnection] = {}
        self._pending_conn_order: deque[UUID] = deque()
        self._banned_ips: set[str] = set()
        self._player_records: dict[UUID, SavedPlayer] = {}
        self._level_image_message: bytes | None = None
        self._level_image_filename: str | None = None
        self._active_join_handshakes = 0
        self._connections_lock = threading.Lock()
        self._serving = threading.Event()
        self._server = _ThreadedTCPServer((host, port), self)

    @property
    def address(self) -> tuple[str, int]:
        return self._server.server_address

    @property
    def client_connections(self) -> dict[UUID, ClientConnection]:
        with self._connections_lock:
            return dict(self._client_conns)

    @property
    def accepted_players(self) -> tuple[tuple[UUID, str, int, int], ...]:
        with self._connections_lock:
            return tuple(
                (
                    client.client_id,
                    client.username,
                    client.current_health,
                    client.max_health,
                )
                for client in self._client_conns.values()
                if client.connection_state == "accepted"
            )

    @property
    def pending_connections(self) -> dict[UUID, ClientConnection]:
        with self._connections_lock:
            return {
                client_id: client
                for client_id, client in self._client_conns.items()
                if client.connection_state == "pending"
            }

    @property
    def available_saved_players(self) -> tuple[tuple[UUID, str], ...]:
        with self._connections_lock:
            connected_ids = set(self._client_conns)
            return tuple(
                (player_id, player.username)
                for player_id, player in self._player_records.items()
                if player_id not in connected_ids
            )

    @property
    def has_pending_join(self) -> bool:
        with self._connections_lock:
            return self._active_join_handshakes > 0 or any(
                client.connection_state == "pending"
                for client in self._client_conns.values()
            )

    def _begin_join_handshake(self) -> None:
        with self._connections_lock:
            self._active_join_handshakes += 1

    def _end_join_handshake(self) -> None:
        with self._connections_lock:
            self._active_join_handshakes = max(
                0, self._active_join_handshakes - 1
            )

    @staticmethod
    def _receive_username(connection: socket.socket) -> str:
        username = bytearray()
        while len(username) < 64:
            byte = connection.recv(1)
            if not byte:
                raise ConnectionError("Client disconnected before sending username")
            if byte == b"\n":
                return username.decode("utf-8").strip()
            username.extend(byte)
        raise ValueError("Username must be 64 bytes or fewer")

    @staticmethod
    def _receive_exact(connection: socket.socket, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            chunk = connection.recv(size - len(data))
            if not chunk:
                raise ConnectionError("Client disconnected during join selection")
            data.extend(chunk)
        return bytes(data)

    @classmethod
    def _receive_join_choice(
        cls, connection: socket.socket
    ) -> tuple[UUID | None, str | None]:
        header = cls._receive_exact(connection, 2)
        if header[0] != JOIN_CHOICE_TYPE or header[1] not in (0, 1):
            raise ValueError("Invalid saved-player selection.")
        frame = header
        if header[1] == 1:
            frame += cls._receive_exact(connection, 16)
        else:
            username_size = cls._receive_exact(connection, 1)
            frame += username_size + cls._receive_exact(
                connection, username_size[0]
            )
        choice = decode_join_choice(frame)
        if choice is None:
            raise ValueError("Invalid saved-player selection.")
        return choice

    def _queue_connection(
        self,
        connection: socket.socket,
        address: tuple[str, int],
        username: str,
        resume_player_id: UUID | None = None,
    ) -> ClientConnection | None:
        with self._connections_lock:
            if self._normalize_ip_address(address[0]) in self._banned_ips:
                return None
            if resume_player_id is not None:
                saved_player = self._player_records.get(resume_player_id)
                if saved_player is None or resume_player_id in self._client_conns:
                    return None
                client = ClientConnection(
                    resume_player_id,
                    connection,
                    address,
                    saved_player.username,
                    current_health=saved_player.current_health,
                    max_health=saved_player.max_health,
                    character_sheet=saved_player.character_sheet,
                )
                request_name = f"{saved_player.username} (continuing saved character)"
            else:
                if not username.strip() or len(username.encode("utf-8")) > 64:
                    return None
                client_id = uuid4()
                client = ClientConnection(client_id, connection, address, username)
                request_name = f"{username} (new character)"
            self._client_conns[client.client_id] = client
            self._pending_conn_order.append(client.client_id)
            self._dispatch_connection_request(
                client.client_id, address[0], request_name
            )
        return client

    @staticmethod
    def _normalize_ip_address(ip_address: str) -> str:
        return ipaddress.ip_address(ip_address).compressed

    def _wait_for_connection_decision(self, client: ClientConnection) -> bool:
        while not client.decision.wait(0.1):
            if not self._has_client_disconnected(client.connection):
                continue

            with self._connections_lock:
                still_pending = (
                    self._client_conns.get(client.client_id) is client
                    and client.connection_state == "pending"
                )
            if still_pending:
                self._remove_connection(client.client_id)
                self._dispatch_connection_cancelled(
                    client.client_id, client.address[0], client.username
                )
            return False
        return client.connection_state == "accepted"

    @staticmethod
    def _has_client_disconnected(connection: socket.socket) -> bool:
        try:
            readable, _, _ = select.select([connection], [], [], 0)
            return bool(readable) and connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def accept_pending_connection(self) -> tuple[UUID, str, str] | None:
        accepted_client = None
        with self._connections_lock:
            while self._pending_conn_order:
                client_id = self._pending_conn_order.popleft()
                client = self._client_conns.get(client_id)
                if client is None or client.connection_state != "pending":
                    continue
                client.connection_state = "accepted"
                if client.character_sheet is None:
                    client.character_sheet = tuple(
                        min(
                            CHARACTER_VALUE_MAX,
                            max(
                                CHARACTER_VALUE_MIN,
                                round(random.gauss(10, 4)),
                            ),
                        )
                        for _ in CHARACTER_SHEET_FIELDS
                    )
                self._store_player_record(client)
                client.decision.set()
                accepted_client = client
                break
        if accepted_client is None:
            return None
        try:
            with accepted_client.send_lock:
                accepted_client.connection.sendall(
                    encode_health_update(
                        accepted_client.current_health,
                        accepted_client.max_health,
                    )
                )
                accepted_client.connection.sendall(
                    encode_character_sheet(accepted_client.character_sheet)
                )
                if self._level_image_message is not None:
                    accepted_client.connection.sendall(self._level_image_message)
        except OSError:
            self._remove_connection(accepted_client.client_id)
            accepted_client.connection.close()
            return None
        return (
            accepted_client.client_id,
            accepted_client.username,
            accepted_client.address[0],
        )

    def reject_pending_connection(self) -> tuple[UUID, str, str] | None:
        with self._connections_lock:
            while self._pending_conn_order:
                client_id = self._pending_conn_order.popleft()
                client = self._client_conns.get(client_id)
                if client is None or client.connection_state != "pending":
                    continue
                connection = client.connection
                username = client.username
                client_ip = client.address[0]
                break
            else:
                return None
        try:
            connection.sendall(encode_chat_message("Server rejected your connection."))
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self._remove_connection(client_id)
        connection.close()
        return client_id, username, client_ip

    def _remove_connection(self, client_id: UUID) -> None:
        with self._connections_lock:
            client = self._client_conns.pop(client_id, None)
            if client is not None and client.connection_state == "pending":
                client.decision.set()

    def _store_player_record(self, client: ClientConnection) -> None:
        if client.character_sheet is None:
            return
        self._player_records[client.client_id] = SavedPlayer(
            client.client_id,
            client.username,
            client.character_sheet,
            client.current_health,
            client.max_health,
        )

    def _disconnect_client(self, client: ClientConnection) -> tuple[str, str]:
        username = client.username
        client_ip = client.address[0]
        if client.connection_state == "accepted":
            message = (
                f"User {username} ({client_ip}) has been kicked from the server."
            )
            self.send_message(encode_chat_message(message))
        self._remove_connection(client.client_id)
        try:
            client.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        client.connection.close()
        return username, client_ip

    def kick_client(self, username: str) -> tuple[str, str] | None:
        with self._connections_lock:
            matches = tuple(
                client
                for client in self._client_conns.values()
                if client.username == username
                and client.connection_state == "accepted"
            )
        if len(matches) != 1:
            return None
        return self._disconnect_client(matches[0])

    def roll_dice(self, username: str, notation: str) -> bool:
        invalid_result = (
            f"{username}: Invalid roll. Use /roll 2d20+1d6+12 "
            "(max 20 total dice, 20 sides per die, and 1000000 total modifier)."
        )
        expression = re.sub(r"\s+", "", notation)
        terms = re.findall(r"([+-]?)([^+-]+)", expression)
        parsed_terms: list[tuple[int, tuple[int, int] | int]] = []
        total_dice = 0
        total_modifier = 0
        valid = (
            len(notation) <= 128
            and bool(terms)
            and "".join(sign + term for sign, term in terms) == expression
        )

        if valid:
            for index, (operator, term) in enumerate(terms):
                sign = -1 if operator == "-" else 1
                match = re.fullmatch(r"([1-9]\d*)[dD]([1-9]\d*)", term)
                if match is not None:
                    dice_count, sides = (int(value) for value in match.groups())
                    total_dice += dice_count
                    if total_dice > 20 or sides > 20:
                        valid = False
                        break
                    parsed_terms.append((sign, (dice_count, sides)))
                elif re.fullmatch(r"\d+", term):
                    modifier = int(term)
                    total_modifier += modifier
                    if total_modifier > 1_000_000:
                        valid = False
                        break
                    parsed_terms.append((sign, modifier))
                else:
                    valid = False
                    break

        if not valid or total_dice == 0:
            result = invalid_result
        else:
            result_terms = []
            total = 0
            for index, (sign, term) in enumerate(parsed_terms):
                if isinstance(term, tuple):
                    dice_count, sides = term
                    rolls = [random.randint(1, sides) for _ in range(dice_count)]
                    total += sign * sum(rolls)
                    rendered_term = f"[{', '.join(map(str, rolls))}]"
                else:
                    total += sign * term
                    rendered_term = str(term)
                if index == 0:
                    result_terms.append(
                        f"{'-' if sign < 0 else ''}{rendered_term}"
                    )
                else:
                    result_terms.append(
                        f"{' - ' if sign < 0 else ' + '}{rendered_term}"
                    )
            result = (
                f"{username} rolled {notation}: "
                f"{''.join(result_terms)} = {total}"
            )
        self._incoming_messages.put(encode_chat_message(result))
        return True

    def execute_skill_check(self, client_id: UUID, field_index: int) -> bool:
        if (
            type(field_index) is not int
            or not 0 <= field_index < len(CHARACTER_SHEET_FIELDS)
        ):
            return False
        with self._connections_lock:
            client = self._client_conns.get(client_id)
            if (
                client is None
                or client.connection_state != "accepted"
                or client.character_sheet is None
            ):
                return False
            username = client.username
            field_name = CHARACTER_SHEET_FIELDS[field_index]
            skill_value = client.character_sheet[field_index]

        modifier = (skill_value - 10) // 2
        notation = f"1d20{modifier:+d}"
        self._incoming_messages.put(
            encode_chat_message(
                f"{username} did a {field_name.title()} skill check."
            )
        )
        self.roll_dice(username, notation)
        return True

    def ban_ip(self, ip_address: str) -> tuple[tuple[str, str], ...]:
        normalized_ip = self._normalize_ip_address(ip_address)
        with self._connections_lock:
            self._banned_ips.add(normalized_ip)
            clients = tuple(
                client
                for client in self._client_conns.values()
                if self._normalize_ip_address(client.address[0]) == normalized_ip
            )
        return tuple(self._disconnect_client(client) for client in clients)

    def unban_ip(self, ip_address: str) -> bool:
        normalized_ip = self._normalize_ip_address(ip_address)
        with self._connections_lock:
            was_banned = normalized_ip in self._banned_ips
            self._banned_ips.discard(normalized_ip)
        return was_banned

    def set_player_health(
        self, client_id: UUID, current_health: int, max_health: int | None = None
    ) -> tuple[int, int] | None:
        with self._connections_lock:
            client = self._client_conns.get(client_id)
            if client is None or client.connection_state != "accepted":
                return None
            resolved_max_health = (
                client.max_health if max_health is None else max_health
            )
            if (
                type(current_health) is not int
                or type(resolved_max_health) is not int
                or resolved_max_health <= 0
                or resolved_max_health > 0xFFFFFFFF
                or not 0 <= current_health <= resolved_max_health
            ):
                raise ValueError("Player health must be between zero and max health.")
            client.current_health = current_health
            client.max_health = resolved_max_health
            self._store_player_record(client)
            update = encode_health_update(current_health, resolved_max_health)
        try:
            with client.send_lock:
                client.connection.sendall(update)
        except OSError:
            self._remove_connection(client_id)
            return None
        return current_health, resolved_max_health

    def update_character_sheet_value(
        self,
        client: ClientConnection,
        field_index: int,
        value_text: str,
        actor_name: str | None = None,
    ) -> None:
        if field_index == CHARACTER_HP_FIELD_INDEX:
            self._update_client_health_value(client, value_text, actor_name)
            return
        if field_index == SERVER_MAX_HP_FIELD_INDEX:
            if actor_name is not None:
                self._update_client_max_health(client, value_text, actor_name)
            return
        field_names = CHARACTER_SHEET_FIELDS
        if not 0 <= field_index < len(field_names):
            return
        with self._connections_lock:
            if (
                self._client_conns.get(client.client_id) is not client
                or client.connection_state != "accepted"
                or client.character_sheet is None
            ):
                return
            try:
                if not value_text.isascii() or not value_text.isdecimal():
                    raise ValueError
                value = int(value_text)
            except ValueError:
                value = None
            if value is None or not CHARACTER_VALUE_MIN <= value <= CHARACTER_VALUE_MAX:
                updated_sheet = client.character_sheet
                rejection = (
                    f"Values must be whole numbers from {CHARACTER_VALUE_MIN} to {CHARACTER_VALUE_MAX}; "
                    f"{field_names[field_index]} was restored to {client.character_sheet[field_index]}."
                )
            else:
                values = list(client.character_sheet)
                values[field_index] = value
                client.character_sheet = tuple(values)
                self._store_player_record(client)
                updated_sheet = client.character_sheet
                rejection = None

        try:
            with client.send_lock:
                client.connection.sendall(encode_character_sheet(updated_sheet))
                if rejection is not None:
                    client.connection.sendall(encode_chat_message(rejection))
        except OSError:
            self._remove_connection(client.client_id)
            return
        if rejection is not None:
            return
        self._dispatch_character_sheet_change(
            actor_name or client.username,
            client.username,
            field_names[field_index],
            value,
        )

    def _update_client_health_value(
        self,
        client: ClientConnection,
        value_text: str,
        actor_name: str | None = None,
    ) -> None:
        with self._connections_lock:
            if (
                self._client_conns.get(client.client_id) is not client
                or client.connection_state != "accepted"
            ):
                return
            current_health = client.current_health
            max_health = client.max_health
            try:
                if not value_text.isascii() or not value_text.isdecimal():
                    raise ValueError
                requested_health = int(value_text)
            except ValueError:
                requested_health = None
            valid = (
                requested_health is not None
                and 0 <= requested_health <= max_health
            )

        if not valid:
            try:
                with client.send_lock:
                    client.connection.sendall(
                        encode_health_update(current_health, max_health)
                    )
                    client.connection.sendall(
                        encode_chat_message(
                            f"HP must be a whole number from 0 to {max_health}; restored to {current_health}."
                        )
                    )
            except OSError:
                self._remove_connection(client.client_id)
            return

        result = self.set_player_health(client.client_id, requested_health, max_health)
        if result is not None:
            self._dispatch_character_sheet_change(
                actor_name or client.username,
                client.username,
                "HP",
                requested_health,
            )

    def _update_client_max_health(
        self, client: ClientConnection, value_text: str, actor_name: str
    ) -> None:
        with self._connections_lock:
            if (
                self._client_conns.get(client.client_id) is not client
                or client.connection_state != "accepted"
            ):
                return
            current_health = client.current_health
            max_health = client.max_health
            try:
                if not value_text.isascii() or not value_text.isdecimal():
                    raise ValueError
                requested_max_health = int(value_text)
            except ValueError:
                requested_max_health = None
            valid = (
                requested_max_health is not None
                and 0 < requested_max_health <= 0xFFFFFFFF
                and current_health <= requested_max_health
            )

        if not valid:
            try:
                with client.send_lock:
                    client.connection.sendall(
                        encode_health_update(current_health, max_health)
                    )
                    client.connection.sendall(
                        encode_chat_message(
                            f"Max HP must be a whole number at least {current_health}; restored to {max_health}."
                        )
                    )
            except OSError:
                self._remove_connection(client.client_id)
            return

        result = self.set_player_health(
            client.client_id, current_health, requested_max_health
        )
        if result is not None:
            self._dispatch_character_sheet_change(
                actor_name,
                client.username,
                "Max HP",
                requested_max_health,
            )

    def _send_client_message(self, client: ClientConnection, message: str) -> None:
        try:
            with client.send_lock:
                client.connection.sendall(encode_chat_message(message))
        except OSError:
            self._remove_connection(client.client_id)

    def send_message(self, message: bytes) -> None:
        with self._connections_lock:
            clients = tuple(
                client
                for client in self._client_conns.values()
                if client.connection_state == "accepted"
            )
        for client in clients:
            connection = client.connection
            try:
                with client.send_lock:
                    connection.sendall(message)
            except OSError:
                with self._connections_lock:
                    stale_ids = [
                        client_id
                        for client_id, connected_client in self._client_conns.items()
                        if connected_client.connection is connection
                    ]
                for client_id in stale_ids:
                    self._remove_connection(client_id)

    def set_level_image(
        self, image_data: bytes, filename: str | None = None
    ) -> bool:
        try:
            message = encode_level_image(image_data)
        except ValueError:
            return False
        self._level_image_message = message
        self._level_image_filename = Path(filename).name if filename else None
        self.send_message(message)
        return True

    @staticmethod
    def read_saved_game(folder: str | Path) -> dict:
        folder_path = Path(folder)
        save_path = folder_path / "game_state.json"
        try:
            raw_data = save_path.read_bytes()
            if len(raw_data) > 16 * 1024 * 1024:
                raise ValueError("Save file is too large.")
            data = json.loads(raw_data.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(f"Could not read game save: {error}") from error
        if not isinstance(data, dict) or data.get("format_version") != 1:
            raise ValueError("Unsupported or invalid game save format.")
        saved_at = data.get("saved_at")
        try:
            if not isinstance(saved_at, str):
                raise ValueError
            datetime.fromisoformat(saved_at)
        except ValueError as error:
            raise ValueError("Save timestamp is missing or invalid.") from error

        raw_players = data.get("players")
        if not isinstance(raw_players, list):
            raise ValueError("Save file has no valid player list.")
        players = []
        seen_ids = set()
        for raw_player in raw_players:
            if not isinstance(raw_player, dict):
                raise ValueError("Save file contains an invalid player record.")
            try:
                player_id = UUID(raw_player["uuid"])
                username = raw_player["username"]
                character_sheet = tuple(raw_player["character_sheet"])
                current_health = raw_player["current_health"]
                max_health = raw_player["max_health"]
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError("Save file contains an incomplete player record.") from error
            if player_id in seen_ids:
                raise ValueError("Save file contains duplicate player UUIDs.")
            if (
                not isinstance(username, str)
                or not username.strip()
                or len(username.encode("utf-8")) > 64
                or len(character_sheet) != len(CHARACTER_SHEET_FIELDS)
                or any(
                    type(value) is not int
                    or not CHARACTER_VALUE_MIN <= value <= CHARACTER_VALUE_MAX
                    for value in character_sheet
                )
                or type(max_health) is not int
                or not 1 <= max_health <= 0xFFFFFFFF
                or type(current_health) is not int
                or not 0 <= current_health <= max_health
            ):
                raise ValueError(f"Save file contains invalid data for {username!r}.")
            seen_ids.add(player_id)
            players.append(
                SavedPlayer(
                    player_id,
                    username.strip(),
                    character_sheet,
                    current_health,
                    max_health,
                )
            )

        raw_banned_players = data.get("banned_players", [])
        if not isinstance(raw_banned_players, list):
            raise ValueError("Save file contains an invalid banned-player list.")
        try:
            banned_ips = {
                ipaddress.ip_address(value).compressed
                for value in raw_banned_players
                if isinstance(value, str)
            }
            if len(banned_ips) != len(raw_banned_players):
                raise ValueError
        except ValueError as error:
            raise ValueError("Save file contains an invalid banned IP address.") from error

        image_filename = data.get("level_image")
        image_data = None
        if image_filename is not None:
            if (
                not isinstance(image_filename, str)
                or Path(image_filename).name != image_filename
                or Path(image_filename).suffix.lower() not in (".png", ".jpg", ".jpeg")
            ):
                raise ValueError("Save file contains an invalid level-image filename.")
            try:
                image_data = (folder_path / image_filename).read_bytes()
                if not image_data or len(image_data) > MAX_LEVEL_IMAGE_SIZE:
                    raise ValueError
                encode_level_image(image_data)
            except (OSError, ValueError) as error:
                raise ValueError("Could not read the saved level image.") from error

        return {
            "saved_at": saved_at,
            "players": tuple(players),
            "banned_ips": banned_ips,
            "level_image_filename": image_filename,
            "level_image_data": image_data,
        }

    def save_game(self, folder: str | Path) -> str:
        folder_path = Path(folder)
        folder_path.mkdir(parents=True, exist_ok=True)
        with self._connections_lock:
            players = tuple(self._player_records.values())
            banned_players = sorted(self._banned_ips)
            level_image_message = self._level_image_message
            original_filename = self._level_image_filename

        level_image_filename = None
        if level_image_message is not None:
            image_data = decode_level_image(level_image_message)
            if image_data is None:
                raise ValueError("Current level image cannot be decoded for saving.")
            suffix = Path(original_filename or "").suffix.lower()
            if suffix not in (".png", ".jpg", ".jpeg"):
                suffix = ".png" if image_data.startswith(b"\x89PNG\r\n\x1a\n") else ".jpg"
            level_image_filename = f"level{suffix}"
            (folder_path / level_image_filename).write_bytes(image_data)

        saved_at = datetime.now().astimezone().isoformat(timespec="seconds")
        save_data = {
            "format_version": 1,
            "saved_at": saved_at,
            "players": [
                {
                    "uuid": str(player.client_id),
                    "username": player.username,
                    "character_sheet": list(player.character_sheet),
                    "current_health": player.current_health,
                    "max_health": player.max_health,
                }
                for player in players
            ],
            "banned_players": banned_players,
            "level_image": level_image_filename,
        }
        save_path = folder_path / "game_state.json"
        temporary_path = folder_path / "game_state.json.tmp"
        temporary_path.write_text(
            json.dumps(save_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(save_path)
        return saved_at

    def load_saved_game(self, data: dict) -> bytes | None:
        with self._connections_lock:
            if self._client_conns or self._active_join_handshakes:
                raise ValueError("Disconnect all players before loading a game.")
            players = {player.client_id: player for player in data["players"]}
            if len(players) != len(data["players"]):
                raise ValueError("Save file contains duplicate player UUIDs.")
            image_data = data["level_image_data"]
            image_message = encode_level_image(image_data) if image_data is not None else None
            self._player_records = players
            self._banned_ips = set(data["banned_ips"])
            self._level_image_message = image_message
            self._level_image_filename = data["level_image_filename"]
        return image_data

    def receive_message(self, buffer_size: int = 1024) -> bytes:
        return self._incoming_messages.get()

    def serve_forever(self) -> None:
        self._serving.set()
        try:
            self._server.serve_forever()
        finally:
            self._serving.clear()

    def close(self) -> None:
        if self._serving.is_set():
            self._server.shutdown()
        self._server.server_close()
        with self._connections_lock:
            clients = tuple(self._client_conns.values())
            self._client_conns.clear()
            self._pending_conn_order.clear()
            for client in clients:
                if client.connection_state == "pending":
                    client.decision.set()
        for client in clients:
            client.connection.close()
        self._incoming_messages.put(b"")

def host_server(port):
    server = ServerHost(port)
    server.set_message_callback(
        lambda message: print(decode_chat_message(message))
    )
    message_listener = Thread(target=server.listen_for_messages, daemon=True)
    message_listener.start()
    print(f"Listening on 127.0.0.1:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    finally:
        server.close()