import json
import socket
from abc import ABC, abstractmethod
from collections.abc import Callable
from uuid import UUID


MessageCallback = Callable[[bytes], None]
ConnectionRequestCallback = Callable[[UUID, str, str], None]
ConnectionCancelledCallback = Callable[[UUID, str, str], None]
DisconnectCallback = Callable[[OSError | None], None]
CharacterSheetChangeCallback = Callable[[str, str, str, int], None]
CHAT_MESSAGE_TYPE = 0
HEALTH_UPDATE_TYPE = 1
LEVEL_IMAGE_TYPE = 2
CHARACTER_SHEET_TYPE = 3
CHARACTER_SHEET_UPDATE_REQUEST_TYPE = 4
JOIN_OPTIONS_TYPE = 5
JOIN_CHOICE_TYPE = 6
SKILL_CHECK_REQUEST_TYPE = 7
MAX_LEVEL_IMAGE_SIZE = 16 * 1024 * 1024
MAX_JOIN_OPTIONS_SIZE = 1024 * 1024
CHARACTER_SHEET_FIELDS = (
    "constitution",
    "strength",
    "dexterity",
    "intelligence",
    "wisdom",
    "charisma",
)
CHARACTER_HP_FIELD_INDEX = len(CHARACTER_SHEET_FIELDS)
SERVER_MAX_HP_FIELD_INDEX = CHARACTER_HP_FIELD_INDEX + 1
CHARACTER_VALUE_MIN = 1
CHARACTER_VALUE_MAX = 20
MAX_CHARACTER_VALUE_TEXT_LENGTH = 64


def encode_chat_message(message: str) -> bytes:
    return bytes((CHAT_MESSAGE_TYPE,)) + message.encode("utf-8") + b"\n"


def decode_chat_message(message: bytes) -> str | None:
    if not message or message[0] != CHAT_MESSAGE_TYPE:
        return None
    return message[1:].rstrip(b"\r\n").decode("utf-8", errors="replace")


def encode_health_update(current_health: int, max_health: int) -> bytes:
    if (
        type(current_health) is not int
        or type(max_health) is not int
        or max_health <= 0
        or not 0 <= current_health <= max_health
        or max_health > 0xFFFFFFFF
    ):
        raise ValueError("Health values must fit in unsigned 32-bit fields.")
    return bytes((HEALTH_UPDATE_TYPE,)) + max_health.to_bytes(
        4, "big"
    ) + current_health.to_bytes(4, "big")


def decode_health_update(message: bytes) -> tuple[int, int] | None:
    if (
        len(message) != 9
        or message[0] != HEALTH_UPDATE_TYPE
    ):
        return None
    max_health = int.from_bytes(message[1:5], "big")
    current_health = int.from_bytes(message[5:9], "big")
    if max_health <= 0 or current_health < 0 or current_health > max_health:
        return None
    return current_health, max_health


def encode_character_sheet(values: tuple[int, int, int, int, int, int]) -> bytes:
    if (
        not isinstance(values, tuple)
        or len(values) != len(CHARACTER_SHEET_FIELDS)
        or any(
            type(value) is not int
            or not CHARACTER_VALUE_MIN <= value <= CHARACTER_VALUE_MAX
            for value in values
        )
    ):
        raise ValueError("Character sheet values must be six integers from 1 to 20.")
    return bytes((CHARACTER_SHEET_TYPE,)) + b"".join(
        value.to_bytes(1, "big") for value in values
    )


def decode_character_sheet(
    message: bytes,
) -> tuple[int, int, int, int, int, int] | None:
    expected_length = 1 + len(CHARACTER_SHEET_FIELDS)
    if len(message) != expected_length or message[0] != CHARACTER_SHEET_TYPE:
        return None
    values = tuple(message[1:])
    if any(not CHARACTER_VALUE_MIN <= value <= CHARACTER_VALUE_MAX for value in values):
        return None
    return values


def encode_character_sheet_update_request(field_index: int, value_text: str) -> bytes:
    if (
        type(field_index) is not int
        or not 0 <= field_index <= CHARACTER_HP_FIELD_INDEX
        or not isinstance(value_text, str)
    ):
        raise ValueError("Character sheet update request is invalid.")
    value_bytes = value_text.encode("utf-8")
    if len(value_bytes) > MAX_CHARACTER_VALUE_TEXT_LENGTH:
        raise ValueError("Character sheet value text is too long.")
    return (
        bytes((CHARACTER_SHEET_UPDATE_REQUEST_TYPE, field_index, len(value_bytes)))
        + value_bytes
    )


def decode_character_sheet_update_request(
    message: bytes,
) -> tuple[int, str] | None:
    if (
        len(message) < 3
        or message[0] != CHARACTER_SHEET_UPDATE_REQUEST_TYPE
        or message[1] > CHARACTER_HP_FIELD_INDEX
        or message[2] > MAX_CHARACTER_VALUE_TEXT_LENGTH
        or len(message) != 3 + message[2]
    ):
        return None
    return message[1], message[3:].decode("utf-8", errors="replace")


def encode_skill_check_request(field_index: int) -> bytes:
    if type(field_index) is not int or not 0 <= field_index < len(CHARACTER_SHEET_FIELDS):
        raise ValueError("Skill check field index is invalid.")
    return bytes((SKILL_CHECK_REQUEST_TYPE, field_index))


def decode_skill_check_request(message: bytes) -> int | None:
    if (
        len(message) != 2
        or message[0] != SKILL_CHECK_REQUEST_TYPE
        or message[1] >= len(CHARACTER_SHEET_FIELDS)
    ):
        return None
    return message[1]


def encode_join_options(players: tuple[tuple[UUID, str], ...]) -> bytes:
    payload = json.dumps(
        [
            {"uuid": str(player_id), "username": username}
            for player_id, username in players
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(payload) > MAX_JOIN_OPTIONS_SIZE:
        raise ValueError("Too many saved players to offer during join.")
    return bytes((JOIN_OPTIONS_TYPE,)) + len(payload).to_bytes(4, "big") + payload


def decode_join_options(message: bytes) -> tuple[tuple[UUID, str], ...] | None:
    if (
        len(message) < 5
        or message[0] != JOIN_OPTIONS_TYPE
        or int.from_bytes(message[1:5], "big") > MAX_JOIN_OPTIONS_SIZE
        or len(message) != 5 + int.from_bytes(message[1:5], "big")
    ):
        return None
    try:
        raw_players = json.loads(message[5:].decode("utf-8"))
        if not isinstance(raw_players, list):
            return None
        players = []
        for player in raw_players:
            if not isinstance(player, dict) or not isinstance(player.get("username"), str):
                return None
            players.append((UUID(player["uuid"]), player["username"]))
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, ValueError, TypeError):
        return None
    return tuple(players)


def encode_join_choice(
    player_id: UUID | None, username: str | None = None
) -> bytes:
    if player_id is None:
        if not isinstance(username, str) or not username.strip():
            raise ValueError("A username is required for a new character.")
        username_bytes = username.strip().encode("utf-8")
        if len(username_bytes) > 64:
            raise ValueError("Username must be 64 bytes or fewer.")
        return (
            bytes((JOIN_CHOICE_TYPE, 0, len(username_bytes)))
            + username_bytes
        )
    if not isinstance(player_id, UUID):
        raise ValueError("Saved player choice must be a UUID or None.")
    return bytes((JOIN_CHOICE_TYPE, 1)) + player_id.bytes


def decode_join_choice(message: bytes) -> tuple[UUID | None, str | None] | None:
    if not message or message[0] != JOIN_CHOICE_TYPE or len(message) < 2:
        return None
    if message[1] == 1 and len(message) == 18:
        return UUID(bytes=message[2:]), None
    if message[1] == 0 and len(message) >= 3:
        username_size = message[2]
        if 1 <= username_size <= 64 and len(message) == 3 + username_size:
            username = message[3:].decode("utf-8", errors="replace").strip()
            if username and len(username.encode("utf-8")) <= 64:
                return None, username
    return None


def encode_level_image(image_data: bytes) -> bytes:
    if (
        not isinstance(image_data, bytes)
        or not image_data
        or len(image_data) > MAX_LEVEL_IMAGE_SIZE
    ):
        raise ValueError("Level images must be between 1 byte and 16 MiB.")
    return bytes((LEVEL_IMAGE_TYPE,)) + len(image_data).to_bytes(4, "big") + image_data


def decode_level_image(message: bytes) -> bytes | None:
    if len(message) < 5 or message[0] != LEVEL_IMAGE_TYPE:
        return None
    image_size = int.from_bytes(message[1:5], "big")
    if (
        image_size == 0
        or image_size > MAX_LEVEL_IMAGE_SIZE
        or len(message) != 5 + image_size
    ):
        return None
    return message[5:]


def extract_complete_messages(pending: bytearray) -> tuple[bytes, ...]:
    messages = []
    while pending:
        if pending[0] == CHAT_MESSAGE_TYPE:
            line_end = pending.find(b"\n", 1)
            if line_end < 0:
                break
            messages.append(bytes(pending[: line_end + 1]))
            del pending[: line_end + 1]
        elif pending[0] == HEALTH_UPDATE_TYPE:
            if len(pending) < 9:
                break
            messages.append(bytes(pending[:9]))
            del pending[:9]
        elif pending[0] == LEVEL_IMAGE_TYPE:
            if len(pending) < 5:
                break
            image_size = int.from_bytes(pending[1:5], "big")
            if image_size == 0 or image_size > MAX_LEVEL_IMAGE_SIZE:
                del pending[0]
                continue
            frame_size = 5 + image_size
            if len(pending) < frame_size:
                break
            messages.append(bytes(pending[:frame_size]))
            del pending[:frame_size]
        elif pending[0] == CHARACTER_SHEET_TYPE:
            frame_size = 1 + len(CHARACTER_SHEET_FIELDS)
            if len(pending) < frame_size:
                break
            messages.append(bytes(pending[:frame_size]))
            del pending[:frame_size]
        elif pending[0] == CHARACTER_SHEET_UPDATE_REQUEST_TYPE:
            if len(pending) < 3:
                break
            frame_size = 3 + pending[2]
            if pending[2] > MAX_CHARACTER_VALUE_TEXT_LENGTH:
                del pending[0]
                continue
            if len(pending) < frame_size:
                break
            messages.append(bytes(pending[:frame_size]))
            del pending[:frame_size]
        elif pending[0] == JOIN_OPTIONS_TYPE:
            if len(pending) < 5:
                break
            payload_size = int.from_bytes(pending[1:5], "big")
            if payload_size > MAX_JOIN_OPTIONS_SIZE:
                del pending[0]
                continue
            frame_size = 5 + payload_size
            if len(pending) < frame_size:
                break
            messages.append(bytes(pending[:frame_size]))
            del pending[:frame_size]
        elif pending[0] == JOIN_CHOICE_TYPE:
            if len(pending) < 2:
                break
            if pending[1] == 0:
                if len(pending) < 3:
                    break
                username_size = pending[2]
                if not 1 <= username_size <= 64:
                    del pending[0]
                    continue
                frame_size = 3 + username_size
            elif pending[1] == 1:
                frame_size = 18
            else:
                del pending[0]
                continue
            if len(pending) < frame_size:
                break
            messages.append(bytes(pending[:frame_size]))
            del pending[:frame_size]
        elif pending[0] == SKILL_CHECK_REQUEST_TYPE:
            if len(pending) < 2:
                break
            messages.append(bytes(pending[:2]))
            del pending[:2]
        else:
            del pending[0]
    return tuple(messages)


class NetworkInterface(ABC):
    def __init__(self) -> None:
        self._message_callback: MessageCallback | None = None
        self._connection_request_callback: ConnectionRequestCallback | None = None
        self._connection_cancelled_callback: ConnectionCancelledCallback | None = None
        self._disconnect_callback: DisconnectCallback | None = None
        self._character_sheet_change_callback: CharacterSheetChangeCallback | None = None

    def set_message_callback(self, callback: MessageCallback) -> None:
        self._message_callback = callback

    def _dispatch_message(self, message: bytes) -> None:
        if self._message_callback is not None:
            self._message_callback(message)

    def set_connection_request_callback(
        self, callback: ConnectionRequestCallback
    ) -> None:
        self._connection_request_callback = callback

    def _dispatch_connection_request(
        self, client_id: UUID, client_ip: str, username: str
    ) -> None:
        if self._connection_request_callback is not None:
            self._connection_request_callback(client_id, client_ip, username)

    def set_connection_cancelled_callback(
        self, callback: ConnectionCancelledCallback
    ) -> None:
        self._connection_cancelled_callback = callback

    def _dispatch_connection_cancelled(
        self, client_id: UUID, client_ip: str, username: str
    ) -> None:
        if self._connection_cancelled_callback is not None:
            self._connection_cancelled_callback(client_id, client_ip, username)

    def set_disconnect_callback(self, callback: DisconnectCallback) -> None:
        self._disconnect_callback = callback

    def _dispatch_disconnect(self, error: OSError | None) -> None:
        if self._disconnect_callback is not None:
            self._disconnect_callback(error)

    def set_character_sheet_change_callback(
        self, callback: CharacterSheetChangeCallback
    ) -> None:
        self._character_sheet_change_callback = callback

    def _dispatch_character_sheet_change(
        self, actor_name: str, target_username: str, field_name: str, value: int
    ) -> None:
        if self._character_sheet_change_callback is not None:
            self._character_sheet_change_callback(
                actor_name, target_username, field_name, value
            )

    def accept_pending_connection(self) -> tuple[UUID, str, str] | None:
        return None

    @property
    def client_connections(self) -> dict[UUID, object]:
        return {}

    @property
    def has_pending_join(self) -> bool:
        return False

    @property
    def available_saved_players(self) -> tuple[tuple[UUID, str], ...]:
        return ()

    def send_join_choice(
        self, player_id: UUID | None, username: str | None = None
    ) -> bool:
        return False

    def reject_pending_connection(self) -> tuple[UUID, str, str] | None:
        return None

    def kick_client(self, username: str) -> tuple[str, str] | None:
        return None

    def roll_dice(self, username: str, notation: str) -> bool:
        return False

    def execute_skill_check(self, client_id: UUID, field_index: int) -> bool:
        return False

    def set_level_image(
        self, image_data: bytes, filename: str | None = None
    ) -> bool:
        return False

    def save_game(self, folder: str) -> str | None:
        return None

    def read_saved_game(self, folder: str) -> dict | None:
        return None

    def load_saved_game(self, data: dict) -> bytes | None:
        return None

    def ban_ip(self, ip_address: str) -> tuple[tuple[str, str], ...] | None:
        return None

    def unban_ip(self, ip_address: str) -> bool | None:
        return None

    @property
    def accepted_players(self) -> tuple[tuple[UUID, str, int, int], ...]:
        return ()

    def set_player_health(
        self, client_id: UUID, current_health: int, max_health: int | None = None
    ) -> tuple[int, int] | None:
        return None

    def listen_for_messages(self) -> None:
        pending = bytearray()
        while True:
            try:
                chunk = self.receive_message()
            except OSError as error:
                if pending and pending[0] == CHAT_MESSAGE_TYPE:
                    self._dispatch_message(bytes(pending))
                self._dispatch_disconnect(error)
                return
            if not chunk:
                if pending and pending[0] == CHAT_MESSAGE_TYPE:
                    self._dispatch_message(bytes(pending))
                self._dispatch_disconnect(None)
                return
            pending.extend(chunk)
            for message in extract_complete_messages(pending):
                self._dispatch_message(message)

    @abstractmethod
    def send_message(self, message: bytes) -> None:
        raise NotImplementedError

    @abstractmethod
    def receive_message(self, buffer_size: int = 1024) -> bytes:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


class SocketNetworkInterface(NetworkInterface):
    def __init__(self, connection: socket.socket) -> None:
        super().__init__()
        self._connection = connection

    def send_message(self, message: bytes) -> None:
        self._connection.sendall(message)

    def receive_message(self, buffer_size: int = 1024) -> bytes:
        return self._connection.recv(buffer_size)

    def close(self) -> None:
        self._connection.close()