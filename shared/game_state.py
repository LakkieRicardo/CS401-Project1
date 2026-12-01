import math
from io import BytesIO
from pathlib import Path
from server.server_ui import ServerStateUI
from client.client_ui import ClientStateUI
import pygame
from .networking import (
    CHAT_MESSAGE_TYPE,
    CHARACTER_HP_FIELD_INDEX,
    CHARACTER_SHEET_FIELDS,
    CHARACTER_SHEET_TYPE,
    HEALTH_UPDATE_TYPE,
    LEVEL_IMAGE_TYPE,
    MAX_LEVEL_IMAGE_SIZE,
    NetworkInterface,
    decode_chat_message,
    decode_character_sheet,
    decode_health_update,
    decode_level_image,
    encode_chat_message,
    encode_character_sheet_update_request,
    encode_skill_check_request,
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
        self._incoming_level_images: SimpleQueue[bytes] = SimpleQueue()
        self._incoming_character_sheets: SimpleQueue[
            tuple[int, int, int, int, int, int]
        ] = SimpleQueue()
        self._incoming_character_sheet_changes: SimpleQueue[
            tuple[str, str, str, int]
        ] = SimpleQueue()
        self._incoming_health_updates: SimpleQueue[tuple[int, int]] = SimpleQueue()
        self._incoming_disconnects: SimpleQueue[OSError | None] = SimpleQueue()
        self._incoming_connection_requests: SimpleQueue[tuple[UUID, str, str]] = SimpleQueue()
        self._incoming_connection_cancellations: SimpleQueue[tuple[UUID, str, str]] = SimpleQueue()
        self.current_health: int | None = None
        self.max_health: int | None = None
        self.character_sheet: tuple[int, int, int, int, int, int] | None = None
        self.level_image: pygame.Surface | None = None
        self._scaled_level_background: pygame.Surface | None = None
        self._scaled_background_size: tuple[int, int] | None = None
        self.network_interface = None
        if exec_mode == "server":
            self.ui_state = ServerStateUI(pygame_ui_manager, self)
        elif exec_mode == "connect":
            self.ui_state = ClientStateUI(pygame_ui_manager, self)
        if network_interface is not None:
            self.set_network_interface(network_interface)
            if exec_mode == "connect":
                Thread(
                    target=network_interface.listen_for_messages,
                    daemon=True,
                ).start()
                self.ui_state.show_join_options(
                    network_interface.available_saved_players
                )
        elif exec_mode == "connect":
            self._start_client_session()

    def _start_client_session(self) -> None:
        if self._client_connection_factory is None:
            self.ui_state.show_join_error("Client connection is not configured.")
            return
        try:
            network_interface = self._client_connection_factory("")
            self.set_network_interface(network_interface)
        except OSError as error:
            self.ui_state.show_join_error(f"Connection failed: {error}")
            return
        Thread(
            target=network_interface.listen_for_messages,
            daemon=True,
        ).start()
        self.ui_state.show_join_options(network_interface.available_saved_players)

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
        self.network_interface.set_character_sheet_change_callback(
            self.handle_character_sheet_change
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
        if message[0] == LEVEL_IMAGE_TYPE:
            if self.exec_mode == "connect":
                image_data = decode_level_image(message)
                if image_data is not None:
                    self._incoming_level_images.put(image_data)
            return
        if message[0] == CHARACTER_SHEET_TYPE:
            if self.exec_mode == "connect":
                character_sheet = decode_character_sheet(message)
                if character_sheet is not None:
                    self._incoming_character_sheets.put(character_sheet)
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

    def handle_character_sheet_change(
        self, actor_name: str, target_username: str, field_name: str, value: int
    ) -> None:
        self._incoming_character_sheet_changes.put(
            (actor_name, target_username, field_name, value)
        )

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
                actor_name, target_username, field_name, value = (
                    self._incoming_character_sheet_changes.get_nowait()
                )
            except Empty:
                break
            self.message_history.append(
                f"{actor_name} changed {target_username}'s {field_name} value to {value}."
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
                image_data = self._incoming_level_images.get_nowait()
            except Empty:
                break
            try:
                image = pygame.image.load(BytesIO(image_data)).convert_alpha()
            except (OSError, pygame.error):
                self.ui_state.show_user_message("Received an invalid level image.")
            else:
                self._set_level_image(image)
        while True:
            try:
                character_sheet = self._incoming_character_sheets.get_nowait()
            except Empty:
                break
            self.character_sheet = character_sheet
            self.ui_state.update_character_sheet(character_sheet)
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

    def request_character_value_change(
        self, field_index: int, value_text: str
    ) -> bool:
        if self.exec_mode != "connect" or self.network_interface is None:
            self.ui_state.show_user_message("Connect to the server before editing values.")
            return False
        try:
            request = encode_character_sheet_update_request(field_index, value_text)
            self.network_interface.send_message(request)
        except ValueError:
            self.ui_state.show_user_message("Character value input is too long.")
            if field_index == CHARACTER_HP_FIELD_INDEX:
                if self.current_health is not None and self.max_health is not None:
                    self.ui_state.update_own_health(
                        self.current_health, self.max_health
                    )
            elif self.character_sheet is not None:
                self.ui_state.update_character_sheet(self.character_sheet)
            return False
        except OSError as error:
            self.ui_state.show_user_message(f"Could not send character sheet change: {error}")
            return False
        if self.character_sheet is not None:
            self.ui_state.update_character_sheet(self.character_sheet)
        return True

    def request_skill_check(self, field_index: int) -> bool:
        if self.exec_mode != "connect" or self.network_interface is None:
            self.ui_state.show_join_error(
                "Connect to the server before making a skill check."
            )
            return False
        try:
            self.network_interface.send_message(
                encode_skill_check_request(field_index)
            )
        except (OSError, ValueError) as error:
            self.ui_state.show_user_message(f"Could not send skill check: {error}")
            return False
        return True

    def _set_level_image(self, image: pygame.Surface) -> None:
        self.level_image = image
        self._scaled_level_background = None
        self._scaled_background_size = None

    def draw_background(self, screen: pygame.Surface) -> None:
        screen.fill("black")
        if self.level_image is None:
            return
        screen_size = screen.get_size()
        if (
            self._scaled_level_background is None
            or self._scaled_background_size != screen_size
        ):
            screen_width, screen_height = screen_size
            image_width, image_height = self.level_image.get_size()
            scale = max(
                screen_width / image_width,
                screen_height / image_height,
            )
            scaled_size = (
                math.ceil(image_width * scale),
                math.ceil(image_height * scale),
            )
            scaled_image = pygame.transform.smoothscale(
                self.level_image, scaled_size
            )
            crop = pygame.Rect(
                (scaled_size[0] - screen_width) // 2,
                (scaled_size[1] - screen_height) // 2,
                screen_width,
                screen_height,
            )
            self._scaled_level_background = scaled_image.subsurface(crop).copy()
            self._scaled_background_size = screen_size
        screen.blit(self._scaled_level_background, (0, 0))

    def _select_level_image(self) -> None:
        try:
            import tkinter as tk
            from tkinter import filedialog
        except ImportError:
            self.ui_state.show_user_message("The image file picker is unavailable.")
            return

        root = None
        try:
            root = tk.Tk()
            root.withdraw()
            image_path = filedialog.askopenfilename(
                parent=root,
                title="Select level background",
                filetypes=(
                    ("Image files", "*.png *.jpg *.jpeg"),
                    ("PNG images", "*.png"),
                    ("JPEG images", "*.jpg *.jpeg"),
                ),
            )
        except tk.TclError:
            self.ui_state.show_user_message("Could not open the image file picker.")
            return
        finally:
            if root is not None:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

        if not image_path:
            return
        path = Path(image_path)
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            self.ui_state.show_user_message("Choose a PNG or JPG image.")
            return
        try:
            with path.open("rb") as image_file:
                image_data = image_file.read(MAX_LEVEL_IMAGE_SIZE + 1)
            if len(image_data) > MAX_LEVEL_IMAGE_SIZE:
                self.ui_state.show_user_message("Level images must be 16 MiB or smaller.")
                return
            image = pygame.image.load(BytesIO(image_data), path.name).convert_alpha()
        except (OSError, pygame.error):
            self.ui_state.show_user_message("Could not load the selected image.")
            return

        if not self.network_interface.set_level_image(image_data, path.name):
            self.ui_state.show_user_message("Could not send the selected level image.")
            return
        self._set_level_image(image)
        self.ui_state.show_user_message(f"Loaded level background: {path.name}")

    def _select_game_folder(self, title: str) -> str | None:
        try:
            import tkinter as tk
            from tkinter import filedialog
        except ImportError:
            self.ui_state.show_user_message("The folder picker is unavailable.")
            return None

        root = None
        try:
            root = tk.Tk()
            root.withdraw()
            return filedialog.askdirectory(
                parent=root,
                title=title,
                mustexist=True,
            ) or None
        except tk.TclError:
            self.ui_state.show_user_message("Could not open the folder picker.")
            return None
        finally:
            if root is not None:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

    def _save_game(self) -> None:
        if self.exec_mode != "server" or self.network_interface is None:
            self.ui_state.show_user_message("Only the server can use /save.")
            return
        folder = self._select_game_folder("Select folder for game save")
        if folder is None:
            return
        try:
            saved_at = self.network_interface.save_game(folder)
        except (OSError, ValueError) as error:
            self.ui_state.show_user_message(f"Could not save game: {error}")
            return
        if saved_at is not None:
            self.ui_state.show_user_message(
                f"Game saved to {folder} at {saved_at}."
            )

    def _confirm_game_load(self, saved_game: dict) -> bool:
        try:
            import tkinter as tk
            from tkinter import messagebox
        except ImportError:
            self.ui_state.show_user_message("The load confirmation dialog is unavailable.")
            return False

        players = saved_game["players"]
        player_names = "\n".join(f"- {player.username}" for player in players)
        if not player_names:
            player_names = "- No saved players"
        message = (
            f"Saved: {saved_game['saved_at']}\n"
            f"Players ({len(players)}):\n{player_names}\n\n"
            "Load this game?"
        )
        root = None
        try:
            root = tk.Tk()
            root.withdraw()
            return messagebox.askyesno(
                "Confirm game load", message, parent=root
            )
        except tk.TclError:
            self.ui_state.show_user_message("Could not open the load confirmation dialog.")
            return False
        finally:
            if root is not None:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

    def _load_game(self) -> None:
        if self.exec_mode != "server" or self.network_interface is None:
            self.ui_state.show_user_message("Only the server can use /load.")
            return
        if (
            self.network_interface.client_connections
            or self.network_interface.has_pending_join
        ):
            self.ui_state.show_user_message(
                "Disconnect all pending and accepted players before loading a game."
            )
            return
        folder = self._select_game_folder("Select folder containing game save")
        if folder is None:
            return
        try:
            saved_game = self.network_interface.read_saved_game(folder)
            if saved_game is None:
                self.ui_state.show_user_message("This server cannot load saved games.")
                return
        except (OSError, ValueError) as error:
            self.ui_state.show_user_message(f"Could not read game save: {error}")
            return
        if not self._confirm_game_load(saved_game):
            return

        image_data = saved_game["level_image_data"]
        image = None
        if image_data is not None:
            try:
                image = pygame.image.load(
                    BytesIO(image_data), saved_game["level_image_filename"]
                ).convert_alpha()
            except (OSError, pygame.error):
                self.ui_state.show_user_message(
                    "The saved level image is invalid; game was not loaded."
                )
                return
        try:
            self.network_interface.load_saved_game(saved_game)
        except (OSError, ValueError) as error:
            self.ui_state.show_user_message(f"Could not load game: {error}")
            return
        if image is None:
            self.level_image = None
            self._scaled_level_background = None
            self._scaled_background_size = None
        else:
            self._set_level_image(image)
        self.ui_state.show_user_message(
            f"Loaded game saved at {saved_game['saved_at']} with {len(saved_game['players'])} players."
        )

    def submit_join_choice(
        self, player_id: UUID | None, username: str | None = None
    ) -> bool:
        if self.network_interface is None:
            self.ui_state.show_join_error("The server connection is unavailable.")
            return False
        try:
            if not self.network_interface.send_join_choice(player_id, username):
                self.ui_state.show_join_error("Could not submit the join request.")
                return False
        except (OSError, ValueError) as error:
            self.ui_state.show_join_error(f"Could not submit the join request: {error}")
            return False
        self.ui_state.show_join_request_sent()
        return True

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

        if command_name == "/level":
            if self.exec_mode != "server" or self.network_interface is None:
                self.ui_state.show_user_message("Only the server can use /level.")
            elif argument:
                self.ui_state.show_user_message("Usage: /level")
            else:
                self._select_level_image()
            return

        if command_name == "/save":
            if argument:
                self.ui_state.show_user_message("Usage: /save")
            else:
                self._save_game()
            return

        if command_name == "/load":
            if argument:
                self.ui_state.show_user_message("Usage: /load")
            else:
                self._load_game()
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
            self._start_client_session()
            return
        self.network_interface.send_message(encode_chat_message(message))