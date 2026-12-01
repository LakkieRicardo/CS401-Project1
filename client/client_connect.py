import socket
from collections import deque
import time
from shared.networking import (
    JOIN_OPTIONS_TYPE,
    MAX_JOIN_OPTIONS_SIZE,
    NetworkInterface,
    decode_join_options,
    encode_chat_message,
    encode_join_choice,
)

message_q = deque()


class ClientConnect(NetworkInterface):
    def __init__(self, host: str, port: int, username: str):
        super().__init__()
        self._host = host
        self._port = port
        self.username = username
        self._connection = socket.create_connection((host, port))
        try:
            self._connection.sendall(f"{username}\n".encode("utf-8"))
            header = self._receive_exact(5)
            if header[0] != JOIN_OPTIONS_TYPE:
                raise ConnectionError("Server returned invalid saved-player options.")
            options_size = int.from_bytes(header[1:5], "big")
            if options_size > MAX_JOIN_OPTIONS_SIZE:
                raise ConnectionError("Server returned too many saved-player options.")
            options = decode_join_options(header + self._receive_exact(options_size))
            if options is None:
                raise ConnectionError("Server returned invalid saved-player options.")
            self._available_saved_players = options
        except OSError:
            self.close()
            raise

    @property
    def available_saved_players(self):
        return self._available_saved_players

    def _receive_exact(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            chunk = self._connection.recv(size - len(data))
            if not chunk:
                raise ConnectionError("Server disconnected during join selection.")
            data.extend(chunk)
        return bytes(data)

    def send_join_choice(self, player_id, username: str | None = None) -> bool:
        try:
            self._connection.sendall(encode_join_choice(player_id, username))
        except OSError:
            return False
        if player_id is None and username is not None:
            self.username = username.strip()
        elif player_id is not None:
            self.username = next(
                (
                    saved_username
                    for saved_player_id, saved_username in self.available_saved_players
                    if saved_player_id == player_id
                ),
                self.username,
            )
        return True

    def send_message(self, message: bytes) -> None:
        self._connection.sendall(message)

    def receive_message(self, buffer_size: int = 1024) -> bytes:
        return self._connection.recv(buffer_size)

    def close(self) -> None:
        try:
            self._connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._connection.close()

    def get_connection_addr(self) -> str:
        return f"{self._host}:{self._port}"


def queue_message(msg: str):
    message_q.append(msg)

def connect_to_server(host, port, username):
    client = ClientConnect(host, port, username)
    try:
        if not client.send_join_choice(None, username):
            raise ConnectionError("Could not submit the new-character join choice.")
        while True:
            if len(message_q) > 0:
                msg_to_send = message_q.popleft()
                client.send_message(encode_chat_message(msg_to_send))
            else:
                time.sleep(0.1)
    finally:
        client.close()

