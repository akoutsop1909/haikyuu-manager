import asyncio
import discord

from database import get_inventory, get_user_cards, train_card, redeem_drink, increase_resonance
from engine.data_loader import TRAINING_CONFIG, ITEM_METADATA
from engine.game_logic import get_level_cost
from ui.utils import lock_view_ui, create_card_embed, format_number, PositionFilterSelectMenu, CardSelectMenu, BaseCardRosterView

# Load training configurations & item metadata shortcuts
MAX_LVL = TRAINING_CONFIG["max_level"]
MAX_RES = TRAINING_CONFIG["max_resonance"]
REDEEM_VOUCHER_COST = TRAINING_CONFIG["drink_redeem_cost"]
RES_DRINK_COSTS = TRAINING_CONFIG["resonance_drink_cost_by_rarity"]

BALL_PLURAL = ITEM_METADATA["ball"]["plural"]
BALL_EMOJI = ITEM_METADATA["ball"]["emoji"]
DRINK_SINGULAR = ITEM_METADATA["drink"]["singular"]
DRINK_PLURAL = ITEM_METADATA["drink"]["plural"]
DRINK_EMOJI = ITEM_METADATA["drink"]["emoji"]
VOUCHER_PLURAL = ITEM_METADATA["voucher"]["plural"]
VOUCHER_EMOJI = ITEM_METADATA["voucher"]["emoji"]


class TrainScreenView(BaseCardRosterView):
    def __init__(self, user_id: int, user_cards: list[dict], inventory, selected_card_id: str | None = None):
        super().__init__(user_id, user_cards, selected_card_id)
        self.inventory = inventory
        self._target_card = None
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int, selected_card_id: str | None = None):
        user_cards, inventory = await asyncio.gather(
            get_user_cards(user_id),
            get_inventory(user_id)
        )

        view = cls(user_id, user_cards, inventory, selected_card_id)
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def build_embed(self) -> discord.Embed:
        target_card = self._target_card
        current_lvl = target_card["level"]
        current_res = target_card["resonance"]
        rarity = target_card["rarity"]

        embed = create_card_embed(target_card, extra_stats=target_card["scaled_stats"], show_quote=False)

        if current_lvl < MAX_LVL:
            # Costs cap at MAX_LVL even when fewer than 5 or 10 levels remain
            cost_1 = get_level_cost(current_lvl, 1, rarity)
            cost_5 = get_level_cost(current_lvl, 5, rarity)
            cost_10 = get_level_cost(current_lvl, 10, rarity)
            cost_max = get_level_cost(current_lvl, MAX_LVL - current_lvl, rarity)

            cost_text = (
                f"• +1 Level: {BALL_EMOJI} **{format_number(cost_1)}**\n"
                f"• +5 Levels: {BALL_EMOJI} **{format_number(cost_5)}**\n"
                f"• +10 Levels: {BALL_EMOJI} **{format_number(cost_10)}**\n"
                f"• To MAX (Lv.{MAX_LVL}): {BALL_EMOJI} **{format_number(cost_max)}**"
            )
            embed.add_field(name="🆙 Level-Up Costs", value=cost_text, inline=False)
        else:
            embed.add_field(name="🆙 Max Level Reached", value="This player is already maxed out!", inline=False)

        if current_res < MAX_RES:
            res_line = f"• +1 Resonance: {DRINK_EMOJI} **{RES_DRINK_COSTS[rarity]}**"
        else:
            res_line = f"• Max Resonance Reached! (★{MAX_RES})"

        redeem_line = f"• Redeem **1** {DRINK_EMOJI} {DRINK_SINGULAR}: {VOUCHER_EMOJI} **{REDEEM_VOUCHER_COST}**"
        res_text = f"{res_line}\n{redeem_line}"

        embed.add_field(name="🌟 Resonance & Redeeming", value=res_text, inline=False)

        embed.set_footer(
            text=
            f"Balance: {BALL_EMOJI} {format_number(self.inventory.practice_balls)}  •  "
            f"{DRINK_EMOJI} {format_number(self.inventory.sports_drinks)}  •  "
            f"{VOUCHER_EMOJI} {format_number(self.inventory.drink_vouchers)}"
        )

        return embed

    def _setup_components(self):
        filtered_cards, page_cards, max_pages, page_info = self._setup_pagination()
        target_card = self._get_target_card(filtered_cards)
        self._target_card = target_card  # Cache for build_embed and action handlers

        is_max_level = target_card["level"] >= MAX_LVL
        is_max_resonance = target_card["resonance"] >= MAX_RES

        # Row 0: Position Filter
        self.add_item(PositionFilterSelectMenu(self.user_cards, self.selected_position, row=0))

        # Row 1: Cards Dropdown
        self.add_item(CardSelectMenu(page_cards, self.selected_card_id, page_info, row=1))

        # Row 2: Level-Up Actions
        btn_1 = discord.ui.Button(label="+1 Lv", style=discord.ButtonStyle.primary, row=2, disabled=is_max_level)
        btn_5 = discord.ui.Button(label="+5 Lv", style=discord.ButtonStyle.primary, row=2, disabled=is_max_level)
        btn_10 = discord.ui.Button(label="+10 Lv", style=discord.ButtonStyle.primary, row=2, disabled=is_max_level)
        btn_max = discord.ui.Button(label="Train MAX", style=discord.ButtonStyle.success, row=2, disabled=is_max_level)

        btn_1.callback = lambda i: self._handle_train(i, levels=1)
        btn_5.callback = lambda i: self._handle_train(i, levels=5)
        btn_10.callback = lambda i: self._handle_train(i, levels=10)
        btn_max.callback = lambda i: self._handle_train(i, max_mode=True)

        self.add_item(btn_1)
        self.add_item(btn_5)
        self.add_item(btn_10)
        self.add_item(btn_max)

        # Row 3: Resonance & Redeem Actions
        btn_resonance = discord.ui.Button(label="+1 Resonance", style=discord.ButtonStyle.primary, row=3)
        btn_redeem_drink = discord.ui.Button(label=f"Redeem {DRINK_SINGULAR}", style=discord.ButtonStyle.secondary, emoji=DRINK_EMOJI, row=3)

        btn_resonance.disabled = is_max_resonance
        btn_resonance.callback = self._handle_resonance
        btn_redeem_drink.callback = self._handle_redeem_drink

        self.add_item(btn_resonance)
        self.add_item(btn_redeem_drink)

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

    async def update_screen(
        self,
        interaction: discord.Interaction,
        refresh_cards: bool = False,
        refresh_inventory: bool = False,
    ):
        if refresh_cards and refresh_inventory:
            self.user_cards, self.inventory = await asyncio.gather(
                get_user_cards(self.user_id),
                get_inventory(self.user_id),
            )
        elif refresh_cards:
            self.user_cards = await get_user_cards(self.user_id)
        elif refresh_inventory:
            self.inventory = await get_inventory(self.user_id)

        self._setup_components()
        content, embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_train(self, interaction: discord.Interaction, levels: int = 1, max_mode: bool = False):
        target_card = self._target_card
        current_lvl = target_card["level"]
        rarity = target_card["rarity"]

        cost_one_level = get_level_cost(current_lvl, 1, rarity)

        if self.inventory.practice_balls < cost_one_level:
            await interaction.response.send_message(
                f"❌ You don't have enough {BALL_EMOJI} **{BALL_PLURAL}** to train this player!",
                ephemeral=True
            )
            return

        await lock_view_ui(self, interaction)
        await train_card(self.user_id, self.selected_card_id, levels, max_mode)
        await self.update_screen(interaction, refresh_cards=True, refresh_inventory=True)

    async def _handle_resonance(self, interaction: discord.Interaction):
        target_card = self._target_card
        rarity = target_card["rarity"]

        if self.inventory.sports_drinks < RES_DRINK_COSTS[rarity]:
            drink_label = DRINK_SINGULAR if RES_DRINK_COSTS[rarity] == 1 else DRINK_PLURAL
            await interaction.response.send_message(
                f"❌ You need at least {DRINK_EMOJI} **{RES_DRINK_COSTS[rarity]}** {drink_label} to increase Resonance for this player!",
                ephemeral=True
            )
            return

        await lock_view_ui(self, interaction)
        await increase_resonance(self.user_id, self.selected_card_id)
        await self.update_screen(interaction, refresh_cards=True, refresh_inventory=True)

    async def _handle_redeem_drink(self, interaction: discord.Interaction):
        if self.inventory.drink_vouchers < REDEEM_VOUCHER_COST:
            await interaction.response.send_message(
                f"❌ You need at least {VOUCHER_EMOJI} **{REDEEM_VOUCHER_COST}** {VOUCHER_PLURAL} to redeem **1** {DRINK_SINGULAR}!",
                ephemeral=True
            )
            return

        await lock_view_ui(self, interaction)
        await redeem_drink(self.user_id)
        await self.update_screen(interaction, refresh_inventory=True)

    def _get_screen_payload(self) -> tuple[str, discord.Embed, list[discord.File]]:
        content = "🏋️ **Player Training**"
        embed = self.build_embed()
        attachments = self._get_target_card_attachments()
        return content, embed, attachments