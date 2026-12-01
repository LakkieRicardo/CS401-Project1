from server.server_ui import ServerStateUI
from client.client_ui import ClientStateUI
from .networking import (
    CHAT_MESSAGE_TYPE,
    HEALTH_UPDATE_TYPE,
    NetworkInterface,
    decode_chat_message,
    decode_health_update,
    encode_chat_message,
)
from queue import Empty, SimpleQueue
from collections.abc import Callable
from threading import Thread
from uuid import UUID

class GameState():

    def __init__(
        self,
        exec_mode,
        pygame_ui_manager,
        network_interface: NetworkInterface | None = None,
        client_connection_factory: Callable[[str], NetworkInterface] | None = None,
    ):
        self.exec_mode = exec_mode
        self.pygame_ui_manager = pygame_ui_manager
        self._client_connection_factory = client_connection_factory
        self.message_history: list[str] = []
        self._incoming_network_messages: SimpleQueue[bytes] = SimpleQueue()
        self._incoming_health_updates: SimpleQueue[tuple[int, int]] = SimpleQueue()
        self._incoming_disconnects: SimpleQueue[OSError | None] = SimpleQueue()
        self._incoming_connection_requests: SimpleQueue[tuple[UUID, str, str]] = SimpleQueue()
        self._incoming_connection_cancellations: SimpleQueue[tuple[UUID, str, str]] = SimpleQueue()
        self.current_health: int | None = None
        self.max_health: int | None = None
        self.network_interface = None
        if exec_mode == "server":
            self.ui_state = ServerStateUI(pygame_ui_manager, self)
        elif exec_mode == "connect":
            self.ui_state = ClientStateUI(pygame_ui_manager, self)
            self.ui_state.show_user_message("Enter your username in chat to connect.")
        if network_interface is not None:
            self.set_network_interface(network_interface)

    def set_network_interface(self, network_interface: NetworkInterface) -> None:
        self.network_interface = network_interface
        self.network_interface.set_message_callback(self.handle_network_message)
        self.network_interface.set_connection_request_callback(
            self.handle_connection_request
        )
        self.network_interface.set_connection_cancelled_callback(
            self.handle_connection_cancelled
        )
        self.network_interface.set_disconnect_callback(
            self.handle_network_disconnected
        )

    def handle_connection_request(
        self, client_id: UUID, client_ip: str, username: str
    ) -> None:
        self._incoming_connection_requests.put((client_id, client_ip, username))

    def handle_connection_cancelled(
        self, client_id: UUID, client_ip: str, username: str
    ) -> None:
        self._incoming_connection_cancellations.put((client_id, client_ip, username))

    def handle_network_message(self, message: bytes) -> None:
        if not message:
            return
        if message[0] == HEALTH_UPDATE_TYPE:
            if self.exec_mode == "connect":
                health_update = decode_health_update(message)
                if health_update is not None:
                    self._incoming_health_updates.put(health_update)
            return
        if message[0] != CHAT_MESSAGE_TYPE:
            return
        if self.exec_mode == "server" and self.network_interface is not None:
            self.network_interface.send_message(message)
        self._incoming_network_messages.put(message)

    def handle_network_disconnected(self, error: OSError | None) -> None:
        if self.exec_mode == "connect":
            self._incoming_disconnects.put(error)

    def process_network_messages(self) -> None:
        history_changed = False
        while True:
            try:
                _, client_ip, username = self._incoming_connection_requests.get_nowait()
            except Empty:
                break
            self.message_history.append(
                f"User {username} from {client_ip} is requesting to join. Use /accept or /reject to decide."
            )
            history_changed = True
        while True:
            try:
                _, client_ip, username = self._incoming_connection_cancellations.get_nowait()
            except Empty:
                break
            self.message_history.append(
                f"User {username} from {client_ip} canceled their request to join."
            )
            history_changed = True
        while True:
            try:
                message = self._incoming_network_messages.get_nowait()
            except Empty:
                break
            chat_message = decode_chat_message(message)
            if chat_message is not None:
                self.message_history.append(chat_message)
                history_changed = True
        while True:
            try:
                current_health, max_health = self._incoming_health_updates.get_nowait()
            except Empty:
                break
            self.current_health = current_health
            self.max_health = max_health
            self.ui_state.update_own_health(current_health, max_health)
        while True:
            try:
                self._incoming_disconnects.get_nowait()
            except Empty:
                break
            self.message_history.append(
                "You are no longer connected to the server. Please close the app."
            )
            history_changed = True
        if history_changed:
            self.ui_state.show_message_history(self.message_history)
        if self.exec_mode == "server":
            self.ui_state.refresh_player_list()

    def process_command(self, command: str) -> None:
        command_parts = command.split(maxsplit=1)
        command_name = command_parts[0]
        argument = command_parts[1].strip() if len(command_parts) > 1 else ""

        if command_name in ("/roll", "/r"):
            if self.exec_mode == "connect":
                if self.network_interface is None:
                    self.ui_state.show_user_message("Connect to the server before rolling.")
                else:
                    self.client_send_message(command)
            elif self.network_interface is not None:
                self.network_interface.roll_dice("Server", argument)
            return

        if command_name == "/status":
            if self.exec_mode != "server" or self.network_interface is None:
                self.ui_state.show_user_message(
                    "Only the server can use /status."
                )
            elif argument:
                self.ui_state.show_user_message("Usage: /status")
            else:
                address = getattr(self.network_interface, "address", None)
                if address is None:
                    self.ui_state.show_user_message(
                        "The server port is unavailable."
                    )
                else:
                    self.ui_state.show_user_message(
                        f"Server is running on port {address[1]}."
                    )
            return

        if self.exec_mode != "server" or self.network_interface is None:
            self.ui_state.show_user_message(
                "Only the server can manage client connections."
            )
            return

        if command_name == "/accept" and not argument:
            result = self.network_interface.accept_pending_connection()
            response = (
                f"Accepted {result[1]} from {result[2]}"
                if result is not None
                else "There are no pending connections to accept."
            )
        elif command_name == "/reject" and not argument:
            result = self.network_interface.reject_pending_connection()
            response = (
                f"Rejected {result[1]} from {result[2]}"
                if result is not None
                else "There are no pending connections to reject."
            )
        elif command_name == "/kick":
            if not argument:
                self.ui_state.show_user_message("Usage: /kick <username>")
                return
            result = self.network_interface.kick_client(argument)
            response = (
                f"User {result[0]} ({result[1]}) has been kicked from the server."
                if result is not None
                else f"No unique accepted client named {argument}."
            )
        elif command_name == "/ban":
            if not argument:
                self.ui_state.show_user_message("Usage: /ban <ip address>")
                return
            try:
                kicked_clients = self.network_interface.ban_ip(argument)
            except ValueError:
                self.ui_state.show_user_message("Enter a valid IP address to ban.")
                return
            if kicked_clients is None:
                response = "IP bans are not supported by this server."
            else:
                for username, client_ip in kicked_clients:
                    self.ui_state.show_user_message(
                        f"User {username} ({client_ip}) has been kicked from the server."
                    )
                response = f"Banned IP address {argument}. Future requests will be rejected."
        elif command_name == "/unban":
            if not argument:
                self.ui_state.show_user_message("Usage: /unban <ip address>")
                return
            try:
                was_banned = self.network_interface.unban_ip(argument)
            except ValueError:
                self.ui_state.show_user_message("Enter a valid IP address to unban.")
                return
            if was_banned is None:
                response = "IP unbans are not supported by this server."
            elif was_banned:
                response = (
                    f"Unbanned IP address {argument}. Future requests will no longer be automatically rejected."
                )
            else:
                response = f"IP address {argument} was not banned."
        else:
            return
        self.ui_state.show_user_message(response)

    def process_events(self, event) -> bool:
        return self.ui_state.process_events(event)

    def client_send_message(self, message: str):
        if self.network_interface is None:
            if self._client_connection_factory is None:
                self.ui_state.show_user_message("Client connection is not configured.")
                return
            username = message.strip()
            if not username:
                self.ui_state.show_user_message("Username cannot be empty.")
                return
            try:
                network_interface = self._client_connection_factory(username)
                self.set_network_interface(network_interface)
            except OSError as error:
                self.ui_state.show_user_message(f"Connection failed: {error}")
                return
            Thread(
                target=network_interface.listen_for_messages,
                daemon=True,
            ).start()
            self.ui_state.show_user_message(f"Connecting to {self.network_interface.get_connection_addr()} as {username}...")
            return
        self.network_interface.send_message(encode_chat_message(message))