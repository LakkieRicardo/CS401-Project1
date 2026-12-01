import pygame, pygame_gui
from typing import TYPE_CHECKING
from shared.ui_state import StateUI, UIHealthBar
from shared.networking import CHARACTER_HP_FIELD_INDEX, CHARACTER_SHEET_FIELDS

if TYPE_CHECKING:
    from shared.game_state import GameState

class ClientStateUI(StateUI):

    def __init__(self, manager: pygame_gui.UIManager, game_state: "GameState"):
        super().__init__(manager, game_state)
        self.chat_panel.hide()
        self.join_panel = pygame_gui.elements.UIPanel(
            relative_rect=pygame.Rect(360, 150, 560, 420),
            manager=manager,
            object_id="#join_panel",
        )
        self.join_title = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(16, 12, 528, 30),
            text="CHOOSE A CHARACTER",
            manager=manager,
            container=self.join_panel,
        )
        self.join_status = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(16, 44, 528, 28),
            text="Continue a saved character or create a new one.",
            manager=manager,
            container=self.join_panel,
        )
        self.saved_player_options = pygame_gui.elements.UIScrollingContainer(
            relative_rect=pygame.Rect(12, 78, 536, 324),
            manager=manager,
            container=self.join_panel,
            starting_height=324,
            allow_scroll_x=False,
            allow_scroll_y=True,
        )
        self._saved_player_buttons = {}
        self.create_new_character_button = None
        self.new_character_field = pygame_gui.elements.UITextEntryLine(
            relative_rect=pygame.Rect(16, 100, 528, 44),
            manager=manager,
            container=self.join_panel,
            placeholder_text="Character name",
        )
        self.submit_new_character_button = pygame_gui.elements.UIButton(
            relative_rect=pygame.Rect(340, 348, 204, 40),
            text="Join with new character",
            manager=manager,
            container=self.join_panel,
        )
        self.back_to_characters_button = pygame_gui.elements.UIButton(
            relative_rect=pygame.Rect(16, 348, 120, 40),
            text="Back",
            manager=manager,
            container=self.join_panel,
        )
        self.new_character_field.hide()
        self.submit_new_character_button.hide()
        self.back_to_characters_button.hide()
        self.health_panel = pygame_gui.elements.UIPanel(
            relative_rect=pygame.Rect(0, 0, 320, 112),
            manager=manager,
            object_id="#health_panel",
        )
        self.health_title = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(12, 8, 296, 26),
            text="YOUR HEALTH",
            manager=manager,
            container=self.health_panel,
        )
        self.health_value = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(12, 36, 296, 22),
            text="",
            manager=manager,
            container=self.health_panel,
        )
        self.health_bar = UIHealthBar(
            relative_rect=pygame.Rect(12, 66, 296, 24),
            manager=manager,
            container=self.health_panel,
            object_id="#health_bar",
        )
        self.health_panel.hide()
        self.character_sheet_panel = pygame_gui.elements.UIPanel(
            relative_rect=pygame.Rect(0, 122, 320, 598),
            manager=manager,
            object_id="#character_sheet_panel",
            anchors={"left": "left", "top": "top", "bottom": "bottom"},
        )
        self.character_sheet_title = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(12, 8, 296, 26),
            text="CHARACTER SHEET",
            manager=manager,
            container=self.character_sheet_panel,
        )
        self.character_sheet_container = pygame_gui.elements.UIScrollingContainer(
            relative_rect=pygame.Rect(0, 38, 320, 560),
            manager=manager,
            container=self.character_sheet_panel,
            starting_height=80 + len(CHARACTER_SHEET_FIELDS) * 44,
            allow_scroll_x=False,
            allow_scroll_y=True,
            anchors={"left": "left", "right": "right", "top": "top", "bottom": "bottom"},
        )
        self.sheet_hp_label = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(12, 8, 108, 30),
            text="HP:",
            manager=manager,
            container=self.character_sheet_container,
        )
        self.sheet_hp_label.text_horiz_alignment = "left"
        self.sheet_hp_label.rebuild()
        self.sheet_hp_value_field = pygame_gui.elements.UITextEntryLine(
            relative_rect=pygame.Rect(124, 8, 56, 30),
            initial_text="20",
            manager=manager,
            container=self.character_sheet_container,
        )
        self.sheet_hp_max_value = pygame_gui.elements.UILabel(
            relative_rect=pygame.Rect(184, 8, 108, 30),
            text="/ 20",
            manager=manager,
            container=self.character_sheet_container,
        )
        self.sheet_hp_max_value.text_horiz_alignment = "left"
        self.sheet_hp_max_value.rebuild()
        self.sheet_hp_bar = UIHealthBar(
            relative_rect=pygame.Rect(124, 42, 168, 18),
            manager=manager,
            container=self.character_sheet_container,
            object_id="#health_bar",
        )
        self.character_value_fields = {}
        self.skill_check_buttons = {}
        for index, field_name in enumerate(CHARACTER_SHEET_FIELDS):
            row_y = 72 + index * 44
            field_label = pygame_gui.elements.UILabel(
                relative_rect=pygame.Rect(12, row_y, 92, 36),
                text=f"{field_name}:",
                manager=manager,
                container=self.character_sheet_container,
            )
            field_label.text_horiz_alignment = "left"
            field_label.rebuild()
            button = pygame_gui.elements.UIButton(
                relative_rect=pygame.Rect(106, row_y + 3, 28, 30),
                text="X",
                manager=manager,
                container=self.character_sheet_container,
                object_id="#skill_check_button",
            )
            button.tool_tip_text = f"{field_name.title()} skill check"
            self.skill_check_buttons[field_name] = button
            self.character_value_fields[field_name] = pygame_gui.elements.UITextEntryLine(
                relative_rect=pygame.Rect(140, row_y, 152, 36),
                initial_text="--",
                manager=manager,
                container=self.character_sheet_container,
            )
        self.character_sheet_panel.hide()

    def update_own_health(self, current_health: int, max_health: int) -> None:
        self.health_value.set_text(f"{current_health} / {max_health} HP")
        self.health_bar.set_current_progress(current_health / max_health * 100)
        self.sheet_hp_value_field.set_text(str(current_health))
        self.sheet_hp_max_value.set_text(f"/ {max_health}")
        self.sheet_hp_bar.set_current_progress(current_health / max_health * 100)
        self.health_panel.show()

    def update_character_sheet(
        self, values: tuple[int, int, int, int, int, int]
    ) -> None:
        for field_name, value in zip(CHARACTER_SHEET_FIELDS, values):
            self.character_value_fields[field_name].set_text(str(value))
        self.character_sheet_panel.show()

    def _submit_character_value(self, field_name: str, field) -> None:
        value_text = field.text
        field.unfocus()
        field_index = (
            CHARACTER_HP_FIELD_INDEX
            if field_name == "HP"
            else CHARACTER_SHEET_FIELDS.index(field_name)
        )
        self.game_state.request_character_value_change(field_index, value_text)

    def show_join_options(self, players: tuple[tuple[object, str], ...]) -> None:
        self._saved_player_buttons = {}
        self.saved_player_options.kill()
        starting_height = max(324, 12 + (len(players) + 1) * 48)
        self.saved_player_options = pygame_gui.elements.UIScrollingContainer(
            relative_rect=pygame.Rect(12, 78, 536, 324),
            manager=self.manager,
            container=self.join_panel,
            starting_height=starting_height,
            allow_scroll_x=False,
            allow_scroll_y=True,
        )
        for index, (player_id, username) in enumerate(players):
            button = pygame_gui.elements.UIButton(
                relative_rect=pygame.Rect(8, 8 + index * 48, 500, 40),
                text=f"Continue as {username} [{str(player_id)[:8]}]",
                manager=self.manager,
                container=self.saved_player_options,
            )
            self._saved_player_buttons[button] = player_id
        self.create_new_character_button = pygame_gui.elements.UIButton(
            relative_rect=pygame.Rect(8, 8 + len(players) * 48, 500, 40),
            text="Create a new character",
            manager=self.manager,
            container=self.saved_player_options,
        )
        self.saved_player_options.show()
        self.new_character_field.hide()
        self.submit_new_character_button.hide()
        self.back_to_characters_button.hide()
        self.join_panel.show()

    def show_join_error(self, message: str) -> None:
        self.join_status.set_text(message)
        self.join_panel.show()

    def show_join_request_sent(self) -> None:
        self.join_panel.hide()
        self.chat_panel.show()
        self.show_user_message("Join request sent. Waiting for server approval.")

    def _show_new_character_form(self) -> None:
        self.saved_player_options.hide()
        self.new_character_field.set_text("")
        self.new_character_field.show()
        self.submit_new_character_button.show()
        self.back_to_characters_button.show()
        self.join_status.set_text("Enter a username for your new character.")
        self.new_character_field.focus()

    def _submit_new_character(self) -> bool:
        username = self.new_character_field.get_text().strip()
        if not username:
            self.join_status.set_text("Enter a character name to continue.")
            return True
        return self.game_state.submit_join_choice(None, username)

    def process_events(self, event) -> bool:
        if event.type == pygame_gui.UI_BUTTON_PRESSED:
            for field_index, button in enumerate(self.skill_check_buttons.values()):
                if event.ui_element == button:
                    self.game_state.request_skill_check(field_index)
                    return True
        if event.type == pygame_gui.UI_BUTTON_PRESSED:
            if event.ui_element == self.create_new_character_button:
                self._show_new_character_form()
                return True
            if event.ui_element == self.submit_new_character_button:
                return self._submit_new_character()
            if event.ui_element == self.back_to_characters_button:
                self.show_join_options(
                    self.game_state.network_interface.available_saved_players
                )
                return True
            player_id = self._saved_player_buttons.get(event.ui_element)
            if player_id is not None:
                return self.game_state.submit_join_choice(player_id)
        if (
            self.new_character_field.is_focused
            and event.type == pygame.KEYDOWN
            and event.key in (pygame.K_RETURN, pygame.K_KP_ENTER)
        ):
            return self._submit_new_character()
        if event.type == pygame.KEYDOWN and event.key in (
            pygame.K_RETURN,
            pygame.K_KP_ENTER,
        ):
            if self.sheet_hp_value_field.is_focused:
                self._submit_character_value("HP", self.sheet_hp_value_field)
                return True
            for field_index, (field_name, field) in enumerate(
                self.character_value_fields.items()
            ):
                if not field.is_focused:
                    continue
                self._submit_character_value(field_name, field)
                return True
        if event.type == pygame.MOUSEBUTTONDOWN:
            focused_fields = (
                ("HP", self.sheet_hp_value_field),
                *self.character_value_fields.items(),
            )
            for field_name, field in focused_fields:
                if field.is_focused and not field.rect.collidepoint(event.pos):
                    self._submit_character_value(field_name, field)
                    break
        event_handled = super().process_events(event)
        return event_handled

    def handle_message_sent(self, message: str) -> None:
        self.game_state.client_send_message(message)