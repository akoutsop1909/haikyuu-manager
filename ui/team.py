import asyncio
from datetime import datetime, timezone

from better_profanity import profanity
import discord

from database import get_user_cards, get_lineups, clear_lineup, update_lineup_name, add_to_lineup, remove_pinch
from engine.data_loader import TEAM_CONFIG, ALL_SLOTS
from ui.utils import lock_view_ui, format_lineup_court_display, create_card_embed, add_card_metadata_fields, \
    LineupSelectMenu, PositionFilterSelectMenu, CardSelectMenu, BaseCardRosterView

SINGLE_SLOT_BY_POSITION = {"L": "libero", "OP": "opposite", "S": "setter"}
POSITION_DISPLAY_NAMES = {"L": "Libero (L)", "OP": "Opposite Hitter (OP)", "S": "Setter (S)"}

DEFAULT_LINEUP_NAME = TEAM_CONFIG["default_lineup_name_format"]


class LineupRenameModal(discord.ui.Modal, title="Rename Lineup"):
    lineup_name = discord.ui.TextInput(
        label="New Lineup Name",
        placeholder="Enter lineup name...",
        max_length=16,
        required=True
    )

    def __init__(self, parent_view, lineup_index: int):
        super().__init__()
        self.parent_view = parent_view
        self.lineup_index = lineup_index

    async def on_submit(self, interaction: discord.Interaction):
        new_name = self.lineup_name.value.strip()

        if profanity.contains_profanity(new_name):
            await interaction.response.send_message(
                "❌ That lineup name isn't allowed. Try picking another one!",
                ephemeral=True
            )
            return

        # Refresh from DB so the renamed lineup appears in the UI
        await update_lineup_name(self.parent_view.user_id, self.lineup_index, new_name)
        await self.parent_view.update_screen(interaction, refresh_lineups=True)

class TeamScreenView(BaseCardRosterView):
    def __init__(self, user_id: int, user_cards: list[dict], selected_card_id: str | None = None,
                 lineups: dict[int, dict] = None):
        super().__init__(user_id, user_cards, selected_card_id)
        self.selected_lineup_index = 1
        self._last_lineup_index = self.selected_lineup_index  # Track lineup changes in update_screen
        self.lineups = lineups or {}
        self._card_availability = None
        self._target_card = None
        self.is_slot_selection_mode = False
        self.is_clearing_confirmation = False
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int, selected_card_id: str | None = None):
        user_cards, lineups = await asyncio.gather(
            get_user_cards(user_id),
            get_lineups(user_id)
        )

        view = cls(user_id, user_cards, selected_card_id, lineups)
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def build_content(self) -> str:
        team_data = self.lineups.get(self.selected_lineup_index, {})
        content = format_lineup_court_display(team_data, self.user_cards, self.selected_lineup_index)
        return content

    def build_embed(self) -> discord.Embed:
        target_card = self._target_card

        embed = create_card_embed(target_card, extra_stats=target_card["scaled_stats"], show_quote=False)

        is_on_trip, is_exhausted, exhausted_until = self._card_availability

        if is_on_trip or is_exhausted:
            status_lines = []
            if is_on_trip:
                status_lines.append("This player is away on a Tokyo Trip.")
            if is_exhausted:
                ts = int(exhausted_until.timestamp())
                status_lines.append(f"This player is exhausted until <t:{ts}:R> (<t:{ts}:f>).")

            embed.add_field(name="⚠️ Player Unavailable", value="\n".join(status_lines), inline=False)

        add_card_metadata_fields(embed, target_card)
        return embed

    def _setup_components(self):
        _, page_cards, max_pages, page_info = self._setup_pagination()
        self._target_card = self._get_target_card()
        self._card_availability = self._check_card_availability(self._target_card)
        lineup_names_map = {i: data.get("lineup_name", DEFAULT_LINEUP_NAME.format(i)) for i, data in self.lineups.items()}
        team_data = self.lineups.get(self.selected_lineup_index, {})

        # Row 0: Lineup Selector
        self.add_item(LineupSelectMenu(self.selected_lineup_index, lineup_names_map))

        # Row 1: Position Filter
        self.add_item(PositionFilterSelectMenu(self.user_cards, self.selected_position, row=1))

        # Row 2: Cards Dropdown
        self.add_item(CardSelectMenu(page_cards, self.selected_card_id, page_info, row=2))

        if not self.is_slot_selection_mode:
            if self.is_clearing_confirmation:
                # Row 3: Confirmation buttons for clearing the lineup
                btn_confirm_clear = discord.ui.Button(label="Yes, Clear Lineup", style=discord.ButtonStyle.danger, emoji="🗑️", row=3)
                btn_cancel_clear = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌", row=3)

                btn_confirm_clear.callback = self._confirm_clear_action
                btn_cancel_clear.callback = self._cancel_clear_action

                self.add_item(btn_confirm_clear)
                self.add_item(btn_cancel_clear)

            else:
                is_lineup_empty = all(not team_data.get(k) for k in ALL_SLOTS)

                # Row 3: Main Screen Buttons (Edit, Rename, Clear)
                btn_edit = discord.ui.Button(label="Edit", style=discord.ButtonStyle.primary, emoji="📋", row=3)
                btn_rename = discord.ui.Button(label="Rename", style=discord.ButtonStyle.secondary, emoji="✏️", row=3)
                btn_clear = discord.ui.Button(label="Clear", style=discord.ButtonStyle.danger, emoji="🗑️", row=3, disabled=is_lineup_empty)

                btn_edit.callback = self._handle_enter_slot_selection
                btn_rename.callback = self._handle_rename_lineup
                btn_clear.callback = self._handle_clear_lineup

                self.add_item(btn_edit)
                self.add_item(btn_rename)
                self.add_item(btn_clear)

                # Row 4: Navigation / Back Buttons
                btn_prev = discord.ui.Button(label="Prev", style=discord.ButtonStyle.secondary, emoji="◀️", row=4,
                                             disabled=(self.current_page == 0))
                btn_next = discord.ui.Button(label="Next", style=discord.ButtonStyle.secondary, emoji="▶️", row=4,
                                             disabled=(self.current_page >= max_pages - 1))
                btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=4)

                btn_prev.callback = self._handle_prev_page
                btn_next.callback = self._handle_next_page
                btn_back.callback = self._handle_back

                self.add_item(btn_prev)
                self.add_item(btn_next)
                self.add_item(btn_back)

        else:
            # Slot Selection Sub-Screen Buttons
            is_on_trip, is_exhausted, _ = self._card_availability
            is_unavailable = is_on_trip or is_exhausted
            pos = self._target_card["position"]
            has_pinch_server = bool(team_data.get("pinch_server"))

            # Row 3: Position specific slot buttons
            if pos in ("MB", "WS"):
                btn_slot1 = discord.ui.Button(label=f"Add to {pos}1", style=discord.ButtonStyle.primary, emoji="1️⃣",
                                              row=3, disabled=is_unavailable)
                btn_slot2 = discord.ui.Button(label=f"Add to {pos}2", style=discord.ButtonStyle.primary, emoji="2️⃣",
                                              row=3, disabled=is_unavailable)

                prefix = "middle_blocker" if pos == "MB" else "wing_spiker"
                btn_slot1.callback = lambda i, s=f"{prefix}_1": self._handle_select_slot(i, s)
                btn_slot2.callback = lambda i, s=f"{prefix}_2": self._handle_select_slot(i, s)

                self.add_item(btn_slot1)
                self.add_item(btn_slot2)

            elif pos in ("L", "OP", "S"):
                slot_name = SINGLE_SLOT_BY_POSITION.get(pos)
                pos_display = POSITION_DISPLAY_NAMES.get(pos, pos)

                btn_slot = discord.ui.Button(label=f"Add to {pos_display}", style=discord.ButtonStyle.primary,
                                             emoji="📌", row=3, disabled=is_unavailable)

                btn_slot.callback = lambda i, s=slot_name: self._handle_select_slot(i, s)
                self.add_item(btn_slot)

            # Row 4: Pinch Server management and Cancel
            btn_add_pinch = discord.ui.Button(label="Add Pinch", style=discord.ButtonStyle.secondary, row=4,
                                              disabled=(pos == "L" or is_unavailable))  # Liberos cannot serve as pinch servers
            btn_remove_pinch = discord.ui.Button(label="Remove Pinch", style=discord.ButtonStyle.danger, row=4,
                                                 disabled=not has_pinch_server)
            btn_cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌", row=4)

            btn_add_pinch.callback = lambda i, s="pinch_server": self._handle_select_slot(i, s)
            btn_remove_pinch.callback = self._handle_remove_pinch
            btn_cancel.callback = self._handle_cancel_slot_selection

            self.add_item(btn_add_pinch)
            self.add_item(btn_remove_pinch)
            self.add_item(btn_cancel)

    async def update_screen(self, interaction: discord.Interaction, refresh_lineups: bool = False):
        if refresh_lineups:
            self.lineups = await get_lineups(self.user_id)

        if self.selected_lineup_index != self._last_lineup_index:
            self.is_slot_selection_mode = False
            self.is_clearing_confirmation = False
            self._last_lineup_index = self.selected_lineup_index

        self._setup_components()
        content, embed, attachments = self._get_screen_payload()

        if not interaction.response.is_done():
            await interaction.response.edit_message(content=content, embed=embed, view=self, attachments=attachments)
        else:
            await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_enter_slot_selection(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_slot_selection_mode = True
        await self.update_screen(interaction)

    async def _handle_select_slot(self, interaction: discord.Interaction, slot_name: str):
        await lock_view_ui(self, interaction)
        await add_to_lineup(self.user_id, self.selected_lineup_index, slot_name, self.selected_card_id)
        await self.update_screen(interaction, refresh_lineups=True)

    async def _handle_cancel_slot_selection(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_slot_selection_mode = False
        await self.update_screen(interaction)

    async def _handle_remove_pinch(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await remove_pinch(self.user_id, self.selected_lineup_index)
        await self.update_screen(interaction, refresh_lineups=True)

    async def _handle_rename_lineup(self, interaction: discord.Interaction):
        modal = LineupRenameModal(self, self.selected_lineup_index)
        await interaction.response.send_modal(modal)

    async def _handle_clear_lineup(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_clearing_confirmation = True
        await self.update_screen(interaction)

    async def _confirm_clear_action(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await clear_lineup(self.user_id, self.selected_lineup_index)
        self.is_clearing_confirmation = False
        await self.update_screen(interaction, refresh_lineups=True)

    async def _cancel_clear_action(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_clearing_confirmation = False
        await self.update_screen(interaction)

    @staticmethod
    def _check_card_availability(card: dict) -> tuple[bool, bool, datetime | None]:
        now = datetime.now(timezone.utc)
        is_on_trip = card["is_on_trip"]
        exhausted_until = card["exhausted_until"]
        is_exhausted = exhausted_until is not None and exhausted_until > now
        return is_on_trip, is_exhausted, exhausted_until

    def _get_screen_payload(self) -> tuple[str, discord.Embed, list[discord.File]]:
        content = self.build_content()
        embed = self.build_embed()
        attachments = self._get_target_card_attachments()
        return content, embed, attachments