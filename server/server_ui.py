import pygame, pygame_gui
from typing import TYPE_CHECKING
from shared.ui_state import StateUI, UIHealthBar
from shared.networking import (
    CHARACTER_HP_FIELD_INDEX,
    CHARACTER_SHEET_FIELDS,
    SERVER_MAX_HP_FIELD_INDEX,
    encode_chat_message,
)

if TYPE_CHECKING:
    from shared.game_state import GameState

class ServerStateUI(StateUI):

    def __init__(self, manager: pygame_gui.UIManager, game_state: "GameState"):
        super().__init__(manager, game_state)
        self.players_panel = pygame_gui.elements.UIPanel(
            relative_rect=pygame.Rect(0, 0, 320, 720),
            manager=manager,
            object_id="#players_panel",
        )
        self.players_title = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(108, 10, 200, 30),
            text="ACCEPTED PLAYERS",
            manager=manager,
            container=self.players_panel,
        )
        self.players_title.text_horiz_alignment = "left"
        self.players_title.rebuild()
        self.player_list = None
        self._player_rows = {}
        self._player_order = None
        self._sheet_buttons = []
        self.character_sheet_list = None
        self._character_sheet_signature = None
        self._sheet_view_visible = False
        self._selected_sheet_client_id = None
        self._sheet_value_fields = {}
        self._skill_check_buttons = {}
        self.sheet_back_button = pygame_gui.elements.UIButton(
            relative_rect=pygame.Rect(12, 10, 88, 34),
            text="Back",
            manager=manager,
            container=self.players_panel,
        )
        self.sheet_back_button.hide()
        self.refresh_player_list()

    def refresh_player_list(self) -> None:
        network_interface = self.game_state.network_interface
        players = (
            network_interface.accepted_players
            if network_interface is not None
            else ()
        )
        player_order = tuple((client_id, username) for client_id, username, _, _ in players)
        if player_order != self._player_order:
            for row in self._player_rows.values():
                for element in row:
                    element.kill()
            if self.player_list is not None:
                self.player_list.kill()
            self._player_rows = {}
            self.player_list = pygame_gui.elements.UIScrollingContainer(
                relative_rect=pygame.Rect(0, 46, 320, 620),
                manager=self.manager,
                container=self.players_panel,
                starting_height=max(620, len(players) * 128 + 16),
                allow_scroll_x=False,
                allow_scroll_y=True,
            )
            self._player_order = player_order
            self._player_rows = {}
            self._sheet_buttons = []
            if not players:
                pygame_gui.elements.UILabel(
                    relative_rect=pygame.Rect(12, 10, 280, 28),
                    text="No accepted players",
                    manager=self.manager,
                    container=self.player_list,
                )
            for index, (client_id, username, _, _) in enumerate(players):
                row_y = 8 + index * 128
                player_card = pygame_gui.elements.UIPanel(
                    relative_rect=pygame.Rect(4, row_y, 312, 112),
                    manager=self.manager,
                    container=self.player_list,
                    object_id="#player_card",
                )
                username_label = pygame_gui.elements.UILabel(
                    relative_rect=pygame.Rect(10, 6, 190, 24),
                    text=username,
                    manager=self.manager,
                    container=player_card,
                )
                health_label = pygame_gui.elements.UILabel(
                    relative_rect=pygame.Rect(10, 32, 190, 20),
                    text="",
                    manager=self.manager,
                    container=player_card,
                )
                health_bar = UIHealthBar(
                    relative_rect=pygame.Rect(10, 58, 190, 22),
                    manager=self.manager,
                    container=player_card,
                    object_id="#health_bar",
                )
                sheet_button = pygame_gui.elements.UIButton(
                    relative_rect=pygame.Rect(210, 62, 88, 34),
                    text="Sheet",
                    manager=self.manager,
                    container=player_card,
                )
                divider = pygame_gui.elements.UIPanel(
                    relative_rect=pygame.Rect(12, row_y + 118, 296, 2),
                    manager=self.manager,
                    container=self.player_list,
                    object_id="#player_divider",
                )
                self._player_rows[client_id] = (
                    player_card,
                    username_label,
                    health_label,
                    health_bar,
                    sheet_button,
                    divider,
                )
                self._sheet_buttons.append((sheet_button, client_id))
        for client_id, _, current_health, max_health in players:
            _, _, health_label, health_bar, _, _ = self._player_rows[client_id]
            health_label.set_text(f"{current_health} / {max_health} HP")
            health_bar.set_current_progress(current_health / max_health * 100)
        if self._sheet_view_visible:
            self.player_list.hide()
            self.refresh_character_sheet()
            self.character_sheet_list.show()
        else:
            self.player_list.show()
            if self.character_sheet_list is not None:
                self.character_sheet_list.hide()

    def refresh_character_sheet(self) -> None:
        network_interface = self.game_state.network_interface
        connections = (
            network_interface.client_connections
            if network_interface is not None
            else {}
        )
        client = connections.get(self._selected_sheet_client_id)
        player = (
            (
                client.client_id,
                client.username,
                client.character_sheet,
                client.current_health,
                client.max_health,
            )
            if client is not None and client.connection_state == "accepted"
            else None
        )
        signature = (self._selected_sheet_client_id, player)
        if (
            self.character_sheet_list is not None
            and signature == self._character_sheet_signature
        ):
            return
        if self.character_sheet_list is not None:
            self.character_sheet_list.kill()
        self._sheet_value_fields = {}
        self._skill_check_buttons = {}
        self.character_sheet_list = pygame_gui.elements.UIScrollingContainer(
            relative_rect=pygame.Rect(0, 46, 320, 620),
            manager=self.manager,
            container=self.players_panel,
            starting_height=620,
            allow_scroll_x=False,
            allow_scroll_y=True,
        )
        self._character_sheet_signature = signature
        if player is None:
            pygame_gui.elements.UILabel(
                relative_rect=pygame.Rect(12, 10, 280, 28),
                text="Player sheet is unavailable",
                manager=self.manager,
                container=self.character_sheet_list,
            )
            return
        _, username, values, current_health, max_health = player
        player_label = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(12, 10, 280, 24),
            text=username,
            manager=self.manager,
            container=self.character_sheet_list,
        )
        player_label.text_horiz_alignment = "left"
        player_label.rebuild()
        health_label = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(12, 42, 40, 30),
            text="HP:",
            manager=self.manager,
            container=self.character_sheet_list,
        )
        health_label.text_horiz_alignment = "left"
        health_label.rebuild()
        self._sheet_value_fields["HP"] = pygame_gui.elements.UITextEntryLine(
            relative_rect=pygame.Rect(54, 42, 56, 30),
            initial_text=str(current_health),
            manager=self.manager,
            container=self.character_sheet_list,
        )
        pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(114, 42, 12, 30),
            text="/",
            manager=self.manager,
            container=self.character_sheet_list,
        )
        self._sheet_value_fields["Max HP"] = pygame_gui.elements.UITextEntryLine(
            relative_rect=pygame.Rect(128, 42, 64, 30),
            initial_text=str(max_health),
            manager=self.manager,
            container=self.character_sheet_list,
        )
        health_bar = UIHealthBar(
            relative_rect=pygame.Rect(12, 68, 280, 20),
            manager=self.manager,
            container=self.character_sheet_list,
            object_id="#health_bar",
        )
        health_bar.set_current_progress(current_health / max_health * 100)
        for value_index, field_name in enumerate(CHARACTER_SHEET_FIELDS):
            value = values[value_index] if values is not None else "--"
            row_y = 96 + value_index * 34
            value_label = pygame_gui.elements.UILabel(
                relative_rect=pygame.Rect(12, row_y, 130, 30),
                text=f"{field_name}:",
                manager=self.manager,
                container=self.character_sheet_list,
            )
            value_label.text_horiz_alignment = "left"
            value_label.rebuild()
            skill_check_button = pygame_gui.elements.UIButton(
                relative_rect=pygame.Rect(146, row_y, 28, 30),
                text="X",
                manager=self.manager,
                container=self.character_sheet_list,
                object_id="#skill_check_button",
            )
            skill_check_button.tool_tip_text = f"{field_name.title()} skill check"
            self._skill_check_buttons[field_name] = skill_check_button
            self._sheet_value_fields[field_name] = pygame_gui.elements.UITextEntryLine(
                relative_rect=pygame.Rect(178, row_y, 114, 30),
                initial_text=str(value),
                manager=self.manager,
                container=self.character_sheet_list,
            )

    def show_character_sheet(self, client_id) -> None:
        self._selected_sheet_client_id = client_id
        self._sheet_view_visible = True
        self.player_list.hide()
        self.refresh_character_sheet()
        self.character_sheet_list.show()
        self.players_title.set_text("CHARACTER SHEET")
        self.sheet_back_button.show()

    def show_player_list(self) -> None:
        self._sheet_view_visible = False
        self._selected_sheet_client_id = None
        self.character_sheet_list.hide()
        self.player_list.show()
        self.players_title.set_text("ACCEPTED PLAYERS")
        self.sheet_back_button.hide()

    def _submit_sheet_value(self, field_name: str, field) -> None:
        value_text = field.text
        field.unfocus()
        network_interface = self.game_state.network_interface
        connections = (
            network_interface.client_connections
            if network_interface is not None
            else {}
        )
        client = connections.get(self._selected_sheet_client_id)
        if client is None or network_interface is None:
            return
        field_index = (
            CHARACTER_HP_FIELD_INDEX
            if field_name == "HP"
            else SERVER_MAX_HP_FIELD_INDEX
            if field_name == "Max HP"
            else CHARACTER_SHEET_FIELDS.index(field_name)
        )
        network_interface.update_character_sheet_value(
            client, field_index, value_text, actor_name="Server"
        )
        self._character_sheet_signature = None
        self.refresh_character_sheet()
        self.character_sheet_list.show()

    def handle_message_sent(self, message: str) -> None:
        formatted_message = f"Server: {message}"
        if self.game_state.network_interface is not None:
            self.game_state.network_interface.send_message(
                encode_chat_message(formatted_message)
            )
        self.add_chat_message(formatted_message)

    def process_events(self, event) -> bool:
        event_handled = super().process_events(event)
        if (
            self._sheet_view_visible
            and event.type == pygame_gui.UI_BUTTON_PRESSED
        ):
            network_interface = self.game_state.network_interface
            if network_interface is not None:
                for field_name, button in self._skill_check_buttons.items():
                    if event.ui_element == button:
                        field_index = CHARACTER_SHEET_FIELDS.index(field_name)
                        network_interface.execute_skill_check(
                            self._selected_sheet_client_id, field_index
                        )
                        return True
        if self._sheet_view_visible and event.type == pygame.MOUSEBUTTONDOWN:
            for field_name, field in self._sheet_value_fields.items():
                if field.is_focused and not field.rect.collidepoint(event.pos):
                    self._submit_sheet_value(field_name, field)
                    break
        if (
            self._sheet_view_visible
            and event.type == pygame.KEYDOWN
            and event.key in (pygame.K_RETURN, pygame.K_KP_ENTER)
        ):
            for field_name, field in self._sheet_value_fields.items():
                if not field.is_focused:
                    continue
                self._submit_sheet_value(field_name, field)
                return True
        if (
            event.type == pygame_gui.UI_BUTTON_PRESSED
        ):
            if event.ui_element == self.sheet_back_button:
                self.show_player_list()
                return True
            for sheet_button, client_id in self._sheet_buttons:
                if event.ui_element == sheet_button:
                    self.show_character_sheet(client_id)
                    return True
        return event_handled