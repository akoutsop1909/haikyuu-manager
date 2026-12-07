import discord

from database import get_inventory, perform_scout
from engine.data_loader import SCOUT_CONFIG, ITEM_METADATA
from ui.utils import lock_view_ui, create_card_embed, get_card_image_file, get_banner_file, format_resonance_stars, \
    format_resonance_badge, format_number

# Load scout configurations & item metadata shortcuts
COST_PER_PULL = SCOUT_CONFIG["cost_per_pull"]
COST_10X = COST_PER_PULL * 10
WEIGHTS = SCOUT_CONFIG["rarity_weights"]
TOTAL_WEIGHT = sum(WEIGHTS.values())
RATES_STR = " • ".join(
    f"{rarity}: {weight / TOTAL_WEIGHT * 100:.0f}%"
    for rarity, weight in WEIGHTS.items()
)

COIN_PLURAL = ITEM_METADATA["coin"]["plural"]
COIN_EMOJI = ITEM_METADATA["coin"]["emoji"]
VOUCHER_SINGULAR = ITEM_METADATA["voucher"]["singular"]
VOUCHER_PLURAL = ITEM_METADATA["voucher"]["plural"]
VOUCHER_EMOJI = ITEM_METADATA["voucher"]["emoji"]


class ScoutSelectMenu(discord.ui.Select):
    def __init__(self, pulled_cards: list):
        self.pulled_cards = pulled_cards

        # "summary" resets back to the 10x list; numeric strings index into pulled_cards
        options = [
            discord.SelectOption(
                label="📋 Show Pull Summary",
                description="View the full 10x pull summary",
                value="summary",
            )
        ]
        for idx, card in enumerate(pulled_cards):
            label = f"{idx + 1}. {card['name']}"
            desc = f"{card['rarity']} | Pos: {card['position']} | {card['school']}"
            options.append(discord.SelectOption(label=label, description=desc, value=str(idx)))

        super().__init__(placeholder="Select a player to view details...", min_values=1, max_values=1, options=options, row=0)

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)

        val = self.values[0]
        if val == "summary":
            self.view.state = "results"
            self.view.selected_card_data = None
        else:
            self.view.state = "inspect"
            self.view.selected_card_data = self.pulled_cards[int(val)]

        await self.view.update_screen(interaction)

class ScoutScreenView(discord.ui.View):
    def __init__(self, user_id: int, pulled_cards: list[dict] | None = None, inventory=None):
        super().__init__(timeout=600)
        self.user_id = user_id
        self.inventory = inventory
        self.failed_cost = 0
        self.pulled_cards = pulled_cards  # Populated on x10 pulls to power the result dropdown
        self.state = "scout"  # States: "scout", "results", "inspect", "failed"
        self.selected_card_data: dict | None = None
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int) -> tuple["ScoutScreenView", str | None, discord.Embed, list[discord.File]]:
        inventory = await get_inventory(user_id)
        view = cls(user_id, inventory=inventory)
        embed, attachments = view._get_screen_payload()
        return view, None, embed, attachments

    def build_embed(self) -> discord.Embed:
        # State 1: Inspecting a specific card (keeps its own embed color)
        if self.state == "inspect":
            embed = create_card_embed(self.selected_card_data, show_level_info=False)
            embed.add_field(
                name="Status",
                value=self._format_pull_status(self.selected_card_data, compact=False),
                inline=False,
            )

        # State 2: Failed Scout
        elif self.state == "failed":
            embed = discord.Embed(
                title="🔍 Scout Failed",
                description=(
                    f"Not enough {COIN_PLURAL} for this scout!\n\n"
                    f"• Required: {COIN_EMOJI} **{self.failed_cost:,}**\n"
                    f"• Your Balance: {COIN_EMOJI} **{self.inventory.scout_coins:,}**"
                ),
            )

        # State 3: x10 Summary View Content
        elif self.state == "results":
            results_formatted = []
            for idx, c in enumerate(self.pulled_cards, 1):
                status_tag = self._format_pull_status(c, compact=True)
                line = f"`{idx:02d}.` **[{c['position']}]** {c['name']} *({c['rarity']})* `{status_tag}`"
                results_formatted.append(line)

            embed = discord.Embed(
                title="🔍 Scout Results (x10 Pull)",
                description="\n".join(results_formatted) +
                    "\n\n👇 Select a player from the dropdown below to view details!",
            )

        # State 4: Default Main Scout Menu Content
        elif self.state == "scout":
            embed = discord.Embed(
                title="🔍 Player Scouting",
                description=(
                    "Scout elite players across schools to build your dream lineup!\n\n"
                    f"• Scout x1: {COIN_EMOJI} **{COST_PER_PULL:,}**\n"
                    f"• Scout x10: {COIN_EMOJI} **{COST_10X:,}**\n\n"
                    f"🎲 **Drop Rates:** {RATES_STR}"
                ),
            )

        if self.state != "inspect":
            embed.color = discord.Color.gold()

        embed.set_footer(text=f"Balance: {COIN_EMOJI} {format_number(self.inventory.scout_coins)}")
        return embed

    def _setup_components(self):
        self.clear_items()

        # Row 0: Dropdown Menu (active whenever pulled cards exist)
        if self.pulled_cards:
            self.add_item(ScoutSelectMenu(self.pulled_cards))

        # Row 1: Scout Buttons (Always available)
        btn_scout_1 = discord.ui.Button(label="Scout x1", style=discord.ButtonStyle.primary, row=1)
        btn_scout_10 = discord.ui.Button(label="Scout x10", style=discord.ButtonStyle.success, row=1)

        btn_scout_1.callback = self._on_scout_1
        btn_scout_10.callback = self._on_scout_10

        self.add_item(btn_scout_1)
        self.add_item(btn_scout_10)

        # Row 2: Back Button (Returns to Main Menu / UserHomeView)
        btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=2)
        btn_back.callback = self._handle_back
        self.add_item(btn_back)

    async def _on_scout_1(self, interaction: discord.Interaction):
        await self._handle_scout(interaction, count=1)

    async def _on_scout_10(self, interaction: discord.Interaction):
        await self._handle_scout(interaction, count=10)

    async def update_screen(self, interaction: discord.Interaction):
        self._setup_components()
        embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(embed=embed, view=self, attachments=attachments)

    async def _handle_back(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        from ui.gacha import UserHomeView  # Lazy import to avoid circular dependency with ui.gacha
        home_view = UserHomeView(self.user_id, check_registration=False)
        embed = await home_view.build_embed(interaction)
        await interaction.edit_original_response(content=None, embed=embed, view=home_view, attachments=[])

    async def _handle_scout(self, interaction: discord.Interaction, count: int):
        await lock_view_ui(self, interaction)
        cost = count * COST_PER_PULL

        if self.inventory.scout_coins < cost:
            self.state = "failed"
            self.pulled_cards = None
            self.selected_card_data = None
            self.failed_cost = cost
            await self.update_screen(interaction)
            return

        pulled_cards = await perform_scout(self.user_id, count)

        if count == 1:
            self.state = "inspect"
            self.pulled_cards = None  # Skip the dropdown on x1 pulls and inspect directly
            self.selected_card_data = pulled_cards[0]
        else:
            self.state = "results"
            self.pulled_cards = pulled_cards

        # Update cached inventory for spent coins
        self.inventory.scout_coins = max(0, self.inventory.scout_coins - cost)
        await self.update_screen(interaction)

    @staticmethod
    def _format_pull_status(card: dict, compact: bool = False) -> str:
        if card["status"] == "NEW":
            return "NEW" if compact else "🆕 NEW PLAYER!"
        elif card["status"] == "DUPLICATE":
            res = card.get("new_resonance", 0)
            if compact:
                return f"{format_resonance_badge(res)}"
            return f"🌟 Duplicate (Resonance: {format_resonance_stars(res)})"
        elif card["status"] == "OVERFLOW":
            count = card.get("drink_vouchers", 0)
            if compact:
                return f"+{count}{VOUCHER_EMOJI}"
            voucher_label = VOUCHER_SINGULAR if count == 1 else VOUCHER_PLURAL
            return f"{VOUCHER_EMOJI} Max Resonance (+{count} {voucher_label})"
        return ""

    def _get_screen_payload(self) -> tuple[discord.Embed, list[discord.File]]:
        embed = self.build_embed()

        if self.state == "inspect":
            image_file = get_card_image_file(self.selected_card_data)
            return embed, [image_file] if image_file else []

        elif self.state == "results":
            return embed, []  # x10 summary is text-only and uses no image attachment

        banner_name = "scout_fail" if self.state == "failed" else "scout"
        banner_file = get_banner_file(banner_name)
        if banner_file:
            embed.set_image(url=f"attachment://{banner_file.filename}")
        return embed, [banner_file] if banner_file else []