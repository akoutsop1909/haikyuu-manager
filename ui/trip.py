import asyncio
from datetime import datetime, timezone
import discord

from database import get_user_cards, get_lineups, get_trip_squads, add_to_trip_squad, clear_trip_squad, \
    get_tokyo_trip_start, start_tokyo_trip, claim_tokyo_trip
from engine.data_loader import TOKYO_TRIP_CONFIG, ITEM_METADATA, STARTING_SLOTS, ALL_SLOTS
from engine.game_logic import calculate_tokyo_trip_rewards
from ui.utils import lock_view_ui, create_card_embed, get_card_image_file, get_banner_file, PositionFilterSelectMenu, \
    CardSelectMenu, BaseCardRosterView

PREVIEW_TRIP_START = datetime.min.replace(tzinfo=timezone.utc)

# Load Tokyo trip configurations & item metadata shortcuts
TOKYO_TRIP_MIN_OWNED = TOKYO_TRIP_CONFIG["min_r_sr_owned"]
TOKYO_TRIP_MAX_PLAYERS = TOKYO_TRIP_CONFIG["max_players"]
TOKYO_TRIP_MAX_SQUADS = TOKYO_TRIP_CONFIG["max_squads"]
DEFAULT_SQUAD_NAME = TOKYO_TRIP_CONFIG["default_squad_name_format"]
ALLOWED_RARITIES = tuple(TOKYO_TRIP_CONFIG["allowed_rarities"])
RARITY_LABEL = "/".join(ALLOWED_RARITIES)
REWARDS_CONFIG = TOKYO_TRIP_CONFIG["rewards_by_rarity"]
R_R = REWARDS_CONFIG["R"]
SR_R = REWARDS_CONFIG["SR"]
INTERVAL_HOURS = TOKYO_TRIP_CONFIG["milestone_interval_hours"]
EXHAUSTION_HOURS = TOKYO_TRIP_CONFIG["exhaustion_hours"]
MAX_DURATION_HOURS = TOKYO_TRIP_CONFIG["max_duration_hours"]
MAX_DURATION_BONUS_VOUCHERS = TOKYO_TRIP_CONFIG["max_duration_bonus_vouchers"]

COIN_PLURAL = ITEM_METADATA["coin"]["plural"]
COIN_EMOJI = ITEM_METADATA["coin"]["emoji"]
BALL_PLURAL = ITEM_METADATA["ball"]["plural"]
BALL_EMOJI = ITEM_METADATA["ball"]["emoji"]
VOUCHER_SINGULAR = ITEM_METADATA["voucher"]["singular"]
VOUCHER_PLURAL = ITEM_METADATA["voucher"]["plural"]
VOUCHER_EMOJI = ITEM_METADATA["voucher"]["emoji"]


class TripSquadSelectMenu(discord.ui.Select):
    def __init__(self, current_squad: int = 1, squad_names: dict[int, str] = None):
        squad_names = squad_names or {}
        options = []

        for i in range(1, TOKYO_TRIP_MAX_SQUADS + 1):
            name = squad_names.get(i, DEFAULT_SQUAD_NAME.format(i))
            options.append(
                discord.SelectOption(
                    label=name,
                    value=str(i),
                    default=(current_squad == i),
                    emoji="🚌"
                )
            )

        super().__init__(placeholder="Select Trip Squad...", min_values=1, max_values=1, options=options, row=0)

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        await lock_view_ui(view, interaction)
        view.current_squad_number = int(self.values[0])
        view.is_clearing_confirmation = False
        view.is_slot_selection_mode = False
        await view.update_screen(interaction)

class TripScreenView(BaseCardRosterView):
    def __init__(self, user_id: int, user_cards: list[dict], all_user_cards: list[dict] | None = None,
                 selected_card_id: str | None = None, is_active_trip: bool = False,
                 trip_start: datetime | None = None,
                 has_full_lineup: bool = True, has_met_requirement: bool = True,
                 trip_squads: dict[int, dict] | None = None,
                 assigned_card_ids: set[str] | None = None):
        super().__init__(user_id, user_cards, selected_card_id)
        self.trip_squads = trip_squads or {}
        self.current_squad_number = 1
        self.all_user_cards = all_user_cards  # Full card list for unlock checks & squad slot lookups
        self._all_cards_by_id = {c["id"]: c for c in (self.all_user_cards or [])}  # O(1) full-roster lookup; refreshed only on full DB reload
        self.assigned_card_ids = assigned_card_ids
        self._filtered_cards_cache: list[dict] = []
        self._squad_info_cache: dict | None = None
        self.has_full_lineup = has_full_lineup
        self.has_met_requirement = has_met_requirement
        self.trip_start = trip_start
        self._active_rewards = None
        self.is_active_trip = is_active_trip
        self.is_slot_selection_mode = False
        self.is_early_claim_confirmation = False
        self.is_clearing_confirmation = False
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int, selected_card_id: str | None = None):
        data = await cls._fetch_trip_data(user_id)
        view = cls(
            user_id,
            data["user_cards"],
            all_user_cards=data["all_user_cards"],
            selected_card_id=selected_card_id,
            is_active_trip=data["is_active_trip"],
            trip_start=data.get("trip_start"),
            has_full_lineup=data["has_full_lineup"],
            has_met_requirement=data["has_met_requirement"],
            trip_squads=data["trip_squads"],
            assigned_card_ids=data["assigned_card_ids"]
        )
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def get_filtered_cards(self) -> list[dict]:
        cards = super().get_filtered_cards()
        return [c for c in cards if c.get("rarity") in ALLOWED_RARITIES]

    def build_content(self, squad_info: dict | None = None) -> str | None:
        if self.is_active_trip or not squad_info:
            return None

        squad_name = self._get_current_squad_name()
        squad_str = f"🚌 **Tokyo Training Camp ({squad_name})**\n" + "\n".join(squad_info["slot_lines"])

        warnings = []
        if squad_info["has_exhausted"]:
            warnings.append("exhausted")
        if squad_info["has_lineup_conflict"]:
            warnings.append("on a lineup")

        warning_str = f"\n\n⚠️ *Some squad players are {' or '.join(warnings)}! Clear or swap them out before sending.*" if warnings else ""

        rewards = calculate_tokyo_trip_rewards(PREVIEW_TRIP_START, squad_info["selected_cards"])
        reward_preview = (
            f"\n\n**Trip Rules & Rewards:**\n"
            f"• Rewards per Rarity:\n"
            f"  ▫️ R: +{R_R['scout_coins']} {COIN_EMOJI}   +{R_R['practice_balls']} {BALL_EMOJI}\n"
            f"  ▫️ SR: +{SR_R['scout_coins']} {COIN_EMOJI}   +{SR_R['practice_balls']} {BALL_EMOJI}\n"
            f"• Rewards (every {INTERVAL_HOURS}h, max {rewards.max_milestones}): "
            f"+{rewards.coins_per_milestone:,} {COIN_EMOJI}   +{rewards.balls_per_milestone:,} {BALL_EMOJI}\n"
            f"• Max Duration Bonus ({MAX_DURATION_HOURS}h): +{MAX_DURATION_BONUS_VOUCHERS} {VOUCHER_EMOJI}\n"
            f"• Exhaustion: {EXHAUSTION_HOURS}h upon claim\n"
            f"*(Note: Lineup and exhausted players are hidden)*"
        )
        return squad_str + warning_str + reward_preview

    def build_embed(self, filtered_cards: list[dict] | None = None, rewards = None) -> discord.Embed:
        # State 1: Active Trip
        if self.is_active_trip:
            squad_name = self._get_current_squad_name()

            player_lines = [f"• {c['name']} ({c['rarity']})" for c in self.user_cards]
            players_list_str = "\n".join(player_lines)

            description = (
                "Training wrapped up. Time for a well-earned barbecue!"
                if rewards.max_duration_ts is None
                else "Your squad is giving it their all out there!"
            )

            embed = discord.Embed(
                title=f"🚌 Tokyo Training Camp - {squad_name}",
                description=description,
            )
            embed.add_field(
                name=f"Players ({len(self.user_cards)}/{TOKYO_TRIP_MAX_PLAYERS})",
                value=players_list_str,
                inline=False,
            )

            voucher_label = VOUCHER_SINGULAR if MAX_DURATION_BONUS_VOUCHERS == 1 else VOUCHER_PLURAL
            if rewards.max_duration_ts is None:
                progress_value = "All milestones complete! Rewards are ready to claim."
                rewards_value = (
                    f"{COIN_EMOJI} **{rewards.scout_coins:,}** {COIN_PLURAL}\n"
                    f"{BALL_EMOJI} **{rewards.practice_balls:,}** {BALL_PLURAL}\n"
                    f"{VOUCHER_EMOJI} **{MAX_DURATION_BONUS_VOUCHERS}** {voucher_label}"
                )
            else:
                progress_value = (
                    f"Milestones: {rewards.current_milestones}/{rewards.max_milestones}\n"
                    f"Next milestone: <t:{rewards.next_milestone_ts}:R>\n"
                    f"Next gain: +{rewards.coins_per_milestone:,} {COIN_EMOJI} | +{rewards.balls_per_milestone:,} {BALL_EMOJI}\n"
                    f"{VOUCHER_EMOJI} +{MAX_DURATION_BONUS_VOUCHERS} {voucher_label}: <t:{rewards.max_duration_ts}:R>"
                )
                rewards_value = (
                    f"{COIN_EMOJI} **{rewards.scout_coins:,}** {COIN_PLURAL}\n"
                    f"{BALL_EMOJI} **{rewards.practice_balls:,}** {BALL_PLURAL}"
                )

            embed.add_field(name="Progress", value=progress_value, inline=True)
            embed.add_field(name="Current Rewards", value=rewards_value, inline=True)

            bottom_notice = (
                f"Claiming always leaves your squad exhausted for {EXHAUSTION_HOURS} hours. "
                "If you claim before the first milestone, you won't get any rewards!"
            )
            embed.add_field(name="Claiming Rules", value=bottom_notice, inline=False)

        # State 2: Locked (Requirement not met)
        elif not self.has_met_requirement:
            _, total_owned = self._check_unlock_requirement(self.all_user_cards)
            embed = discord.Embed(
                title="🔒 Tokyo Training Camp Locked",
                description=(
                    "Tokyo powerhouse schools won't send an invite to a small roster. "
                    "Scout more players to build up your team and earn your spot.\n\n"
                    f"*(Progress: {total_owned}/{TOKYO_TRIP_MIN_OWNED} {RARITY_LABEL} players)*"
                ),
            )

        # State 3: Missing a complete lineup
        elif not self.has_full_lineup:
            embed = discord.Embed(
                title="⚠️ Incomplete Starting Lineup",
                description=(
                    "You can't leave the club short-handed! Fill all 7 starting positions "
                    "on at least one lineup before sending anyone away on a trip."
                ),
            )

        # State 4: No available players at all across any position
        elif not self.user_cards:
            embed = discord.Embed(
                title="⚠️ No Players Available",
                description=(
                    "Every qualified player is either on a lineup or exhausted! Free up some "
                    f"slots or scout more {RARITY_LABEL} players to put a trip squad together."
                ),
            )

        else:
            # State 5: Default card preview (Normal Selection)
            target_card = self._get_target_card(filtered_cards)
            return create_card_embed(target_card, extra_stats=target_card["scaled_stats"], show_quote=False)

        embed.color = discord.Color.teal()
        return embed

    def _setup_components(self):
        self.clear_items()
        self._filtered_cards_cache = []
        self._squad_info_cache = None

        # State 1: Active Trip
        if self.is_active_trip:
            if self.is_early_claim_confirmation:
                btn_confirm_early_claim = discord.ui.Button(label="Yes, End Trip Early", style=discord.ButtonStyle.danger, emoji="⚠️", row=0)
                btn_cancel_early_claim = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌", row=0)

                btn_confirm_early_claim.callback = self._confirm_early_claim_action
                btn_cancel_early_claim.callback = self._cancel_early_claim_action

                self.add_item(btn_confirm_early_claim)
                self.add_item(btn_cancel_early_claim)
            else:
                btn_claim = discord.ui.Button(label="Claim Rewards", style=discord.ButtonStyle.success, emoji="🎁", row=0)
                btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=0)

                btn_claim.callback = self._handle_claim_rewards
                btn_back.callback = self._handle_back

                self.add_item(btn_claim)
                self.add_item(btn_back)
            return

        # States 2, 3 & 4: Locked, incomplete lineup, or no available players
        if not self.has_met_requirement or not self.has_full_lineup or not self.user_cards:
            btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=0)
            btn_back.callback = self._handle_back
            self.add_item(btn_back)
            return

        # State 5: Normal Squad Building UI
        available_positions = {c.get("position") for c in self.user_cards if c.get("position")}
        if self.selected_position != "ALL" and self.selected_position not in available_positions:
            self.selected_position = "ALL"

        filtered_cards, page_cards, max_pages, page_info = self._setup_pagination()
        self._filtered_cards_cache = filtered_cards
        self._squad_info_cache = self._get_squad_validation_info()
        info = self._squad_info_cache

        squad_names_map = {num: data.get("squad_name", DEFAULT_SQUAD_NAME.format(num)) for num, data in self.trip_squads.items()}
        is_squad_empty = info["is_empty"]
        is_send_disabled = is_squad_empty or info["has_exhausted"] or info["has_lineup_conflict"]

        # Row 0: Tokyo Squad Dropdown
        self.add_item(TripSquadSelectMenu(self.current_squad_number, squad_names_map))

        # Row 1: Position Filter Dropdown
        self.add_item(PositionFilterSelectMenu(self.user_cards, self.selected_position, row=1))

        # Row 2: Cards Dropdown
        self.add_item(CardSelectMenu(page_cards, self.selected_card_id, page_info, row=2))

        if not self.is_slot_selection_mode:
            if self.is_clearing_confirmation:
                # Row 3: Confirmation buttons for clearing the squad
                btn_confirm_clear = discord.ui.Button(label="Yes, Clear Squad", style=discord.ButtonStyle.danger, emoji="🗑️", row=3)
                btn_cancel_clear = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌", row=3)

                btn_confirm_clear.callback = self._confirm_clear_action
                btn_cancel_clear.callback = self._cancel_clear_action

                self.add_item(btn_confirm_clear)
                self.add_item(btn_cancel_clear)

            else:
                # Row 3: Action Buttons (Edit, Clear, Send)
                btn_edit = discord.ui.Button(label="Edit", style=discord.ButtonStyle.primary, emoji="📋", row=3)
                btn_clear = discord.ui.Button(
                    label="Clear", style=discord.ButtonStyle.danger, emoji="🗑️", row=3, disabled=is_squad_empty
                )
                btn_send = discord.ui.Button(
                    label="Send", style=discord.ButtonStyle.success, emoji="🚌", row=3, disabled=is_send_disabled
                )

                btn_edit.callback = self._handle_enter_slot_selection
                btn_clear.callback = self._handle_clear_squad
                btn_send.callback = self._handle_start_trip

                self.add_item(btn_edit)
                self.add_item(btn_clear)
                self.add_item(btn_send)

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
            # Row 3: Slot Buttons 1 to 3
            for i in range(1, 4):
                btn_slot = discord.ui.Button(label=f"Slot {i}", style=discord.ButtonStyle.primary, row=3)
                btn_slot.callback = lambda inter, idx=i: self._handle_select_slot(inter, idx)
                self.add_item(btn_slot)

            # Row 4: Slot Buttons 4 & 5 and Cancel Button
            for i in range(4, TOKYO_TRIP_MAX_PLAYERS + 1):
                btn_slot = discord.ui.Button(label=f"Slot {i}", style=discord.ButtonStyle.primary, row=4)
                btn_slot.callback = lambda inter, idx=i: self._handle_select_slot(inter, idx)
                self.add_item(btn_slot)

            btn_cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌", row=4)
            btn_cancel.callback = self._handle_cancel_slot_selection
            self.add_item(btn_cancel)

    async def update_screen(
            self,
            interaction: discord.Interaction,
            fetch_db: bool = False,
            refresh_squads: bool = False,
    ):
        if fetch_db:
            data = await self._fetch_trip_data(self.user_id)
            self.user_cards = data["user_cards"]
            self.all_user_cards = data["all_user_cards"]
            self._all_cards_by_id = {c["id"]: c for c in (self.all_user_cards or [])}
            self.is_active_trip = data["is_active_trip"]
            self.trip_start = data.get("trip_start")
            self.has_full_lineup = data["has_full_lineup"]
            self.has_met_requirement = data["has_met_requirement"]
            self.assigned_card_ids = data["assigned_card_ids"]
            self.trip_squads = data["trip_squads"]
        elif refresh_squads:
            self.trip_squads = await get_trip_squads(self.user_id)

        self._setup_components()
        content, embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_claim_rewards(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)

        # Trigger confirmation if max duration has not been reached yet
        if self._active_rewards.max_duration_ts is not None:
            self.is_early_claim_confirmation = True
            await self.update_screen(interaction)
            return

        await claim_tokyo_trip(self.user_id)
        self.is_early_claim_confirmation = False
        await self.update_screen(interaction, fetch_db=True)

    async def _confirm_early_claim_action(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await claim_tokyo_trip(self.user_id)
        self.is_early_claim_confirmation = False
        await self.update_screen(interaction, fetch_db=True)

    async def _cancel_early_claim_action(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_early_claim_confirmation = False
        await self.update_screen(interaction)

    async def _handle_enter_slot_selection(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_slot_selection_mode = True
        await self.update_screen(interaction)

    async def _handle_select_slot(self, interaction: discord.Interaction, slot_index: int):
        await lock_view_ui(self, interaction)
        slot_key = f"slot_{slot_index}"
        await add_to_trip_squad(self.user_id, self.current_squad_number, slot_key, self.selected_card_id)
        await self.update_screen(interaction, refresh_squads=True)

    async def _handle_cancel_slot_selection(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_slot_selection_mode = False
        await self.update_screen(interaction)

    async def _handle_clear_squad(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_clearing_confirmation = True
        await self.update_screen(interaction)

    async def _confirm_clear_action(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await clear_trip_squad(self.user_id, self.current_squad_number)
        self.is_clearing_confirmation = False
        await self.update_screen(interaction, refresh_squads=True)

    async def _cancel_clear_action(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.is_clearing_confirmation = False
        await self.update_screen(interaction)

    async def _handle_start_trip(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        await start_tokyo_trip(self.user_id, self.current_squad_number)
        await self.update_screen(interaction, fetch_db=True)

    @staticmethod
    def _check_unlock_requirement(user_cards: list[dict]) -> tuple[bool, int]:
        total_owned = sum(1 for c in user_cards if c["rarity"] in ALLOWED_RARITIES)
        return total_owned >= TOKYO_TRIP_MIN_OWNED, total_owned

    def _get_current_squad_name(self) -> str:
        data = self.trip_squads.get(self.current_squad_number, {})
        return data.get("squad_name", DEFAULT_SQUAD_NAME.format(self.current_squad_number))

    @staticmethod
    async def _fetch_trip_data(user_id: int) -> dict:
        trip_start, user_cards, trip_squads = await asyncio.gather(
            get_tokyo_trip_start(user_id),
            get_user_cards(user_id),
            get_trip_squads(user_id),
        )

        if trip_start is not None:
            return {
                "user_cards": [c for c in user_cards if c.get("is_on_trip", False)],
                "all_user_cards": user_cards,
                "is_active_trip": True,
                "trip_start": trip_start,
                "has_full_lineup": True,
                "has_met_requirement": True,
                "trip_squads": trip_squads,
                "assigned_card_ids": set(),
            }

        has_met_requirement, _ = TripScreenView._check_unlock_requirement(user_cards)
        has_full_lineup = False
        assigned_card_ids: set[str] = set()
        filtered_user_cards: list[dict] = []

        if has_met_requirement:
            lineups = await get_lineups(user_id)
            for lineup_data in lineups.values():
                if all(lineup_data.get(slot) for slot in STARTING_SLOTS):
                    has_full_lineup = True
                for key in ALL_SLOTS:
                    card_id = lineup_data.get(key)
                    if card_id:
                        assigned_card_ids.add(card_id)

            if has_full_lineup:
                now_utc = datetime.now(timezone.utc)
                filtered_user_cards = [
                    c for c in user_cards
                    if c.get("rarity") in ALLOWED_RARITIES
                       and c["id"] not in assigned_card_ids
                       and (not c.get("exhausted_until") or c["exhausted_until"] <= now_utc)
                ]

        return {
            "user_cards": filtered_user_cards,
            "all_user_cards": user_cards,
            "is_active_trip": False,
            "trip_start": None,
            "has_full_lineup": has_full_lineup,
            "has_met_requirement": has_met_requirement,
            "trip_squads": trip_squads,
            "assigned_card_ids": assigned_card_ids,
        }

    def _get_squad_validation_info(self) -> dict:
        squad_data = self.trip_squads.get(self.current_squad_number, {})
        now_utc = datetime.now(timezone.utc)

        slot_lines = []
        selected_cards = []
        has_exhausted = False
        has_lineup_conflict = False
        has_any_slot = False

        for i in range(1, TOKYO_TRIP_MAX_PLAYERS + 1):
            slot_id = squad_data.get(f"slot_{i}")
            card = self._all_cards_by_id.get(slot_id) if slot_id else None
            if not card:
                slot_lines.append(f"Slot {i}: *Empty*")
                continue

            has_any_slot = True

            exhausted_until = card.get("exhausted_until")
            is_exhausted = bool(exhausted_until and exhausted_until > now_utc)
            is_on_lineup = slot_id in self.assigned_card_ids

            if is_exhausted:
                has_exhausted = True
                slot_lines.append(f"Slot {i}: {card['name']} ({card['rarity']}) - ⚠️ *Exhausted*")
            elif is_on_lineup:
                has_lineup_conflict = True
                slot_lines.append(f"Slot {i}: {card['name']} ({card['rarity']}) - ⚠️ *On Lineup*")
            else:
                selected_cards.append(card)
                slot_lines.append(f"Slot {i}: {card['name']} ({card['rarity']})")

        return {
            "selected_cards": selected_cards,
            "slot_lines": slot_lines,
            "has_exhausted": has_exhausted,
            "has_lineup_conflict": has_lineup_conflict,
            "is_empty": not has_any_slot,
        }

    def _get_screen_payload(self) -> tuple[str | None, discord.Embed, list[discord.File]]:
        filtered_cards = self._filtered_cards_cache
        squad_info = self._squad_info_cache
        self._active_rewards = calculate_tokyo_trip_rewards(self.trip_start, self.user_cards) if self.is_active_trip else None

        content = self.build_content(squad_info=squad_info)
        embed = self.build_embed(filtered_cards, rewards=self._active_rewards)

        if self.is_active_trip or not self.user_cards:
            banner_key = (
                "tokyo_trip_complete"
                if self._active_rewards and self._active_rewards.max_duration_ts is None
                else "tokyo_trip"
            )
            banner_file = get_banner_file(banner_key)
            if banner_file:
                embed.set_image(url=f"attachment://{banner_file.filename}")
            attachments = [banner_file] if banner_file else []
        else:
            target_card = self._get_target_card(filtered_cards) if filtered_cards else None
            image_file = get_card_image_file(target_card) if target_card else None
            attachments = [image_file] if image_file else []

        return content, embed, attachments