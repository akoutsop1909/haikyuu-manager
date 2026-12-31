import asyncio
import discord

from database import get_user_cards, get_collection_unlocks
from engine.data_loader import CARDS_BY_ID, COLLECTION_CONFIG, TOKYO_TRIP_CONFIG
from ui.utils import add_card_metadata_fields, create_card_embed, format_resonance_badge, get_card_image_file, \
    get_banner_file, lock_view_ui

RARITY_ORDER = {"SSR": 0, "SR": 1, "R": 2}
SCHOOL_EMOJIS = {
    "Karasuno": "🐦‍⬛",
    "Aoba Johsai": "👑",
    "Date Tech": "🧱",
    "Nekoma": "🐈",
    "Shiratorizawa": "🦅",
}

MOMENT_BANNERS = [
    ("scout", "Scout"),
    ("scout_fail", "Scout Fail"),
    ("tokyo_trip", "Tokyo Trip"),
    ("tokyo_trip_complete", "Tokyo Trip Complete"),
]

TOKYO_TRIP_MIN_R_SR = TOKYO_TRIP_CONFIG["min_r_sr_owned"]
TOKYO_TRIP_RARITIES = set(TOKYO_TRIP_CONFIG["allowed_rarities"])


class SchoolSelectMenu(discord.ui.Select):
    def __init__(
        self,
        schools: list[str],
        catalog_cards: list[dict],
        owned_by_id: dict[str, dict],
        selected_school: str,
        row: int = 0,
    ):
        options = []
        for school in schools:
            school_cards = [c for c in catalog_cards if c.get("school") == school]
            owned_count = sum(1 for c in school_cards if c["id"] in owned_by_id)
            options.append(
                discord.SelectOption(
                    label=f"{school} ({owned_count}/{len(school_cards)})",
                    value=school,
                    default=(school == selected_school),
                    emoji=SCHOOL_EMOJIS.get(school, "🏫"),
                )
            )
        super().__init__(
            placeholder="Select School...",
            min_values=1,
            max_values=1,
            options=options,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_school = self.values[0]
        self.view.current_page = 0
        self.view.selected_card_id = next(
            (c["id"] for c in self.view.catalog_cards if c["school"] == self.view.selected_school),
            None,
        )
        await self.view.update_screen(interaction)


class CollectionCardSelectMenu(discord.ui.Select):
    def __init__(self, cards: list[dict], owned_by_id: dict[str, dict], selected_card_id: str | None, row: int = 1):
        options = []
        for card in cards:
            cid = card["id"]
            owned = owned_by_id.get(cid)
            status = (
                f"Lv.{owned['level']} • {format_resonance_badge(owned['resonance'])}"
                if owned
                else "Not Owned"
            )
            options.append(
                discord.SelectOption(
                    label=card["name"],
                    description=f"{card['rarity']} | Pos: {card['position']} | {status}",
                    value=cid,
                    default=(cid == selected_card_id),
                    emoji="✅" if owned else "🔒",
                )
            )

        super().__init__(
            placeholder="Select a player...",
            min_values=1,
            max_values=1,
            options=options,
            disabled=not cards,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_card_id = self.values[0]
        await self.view.update_screen(interaction)

class MomentSelectMenu(discord.ui.Select):
    def __init__(self, selected_banner: str, unlocked_by_key: dict[str, bool], row: int = 0):
        options = []
        for key, label in MOMENT_BANNERS:
            is_unlocked = unlocked_by_key.get(key, True)
            options.append(
                discord.SelectOption(
                    label=label,
                    value=key,
                    default=(key == selected_banner),
                    emoji="✅" if is_unlocked else "🔒",
                )
            )
        super().__init__(
            placeholder="Select a moment...",
            min_values=1,
            max_values=1,
            options=options,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_banner = self.values[0]
        await self.view.update_screen(interaction)


class CollectionScreenView(discord.ui.View):
    def __init__(self, user_id: int, owned_cards: list[dict], selected_school: str | None = None,
                 collection_unlocks: dict[str, bool] | None = None):
        super().__init__(timeout=600)
        self.user_id = user_id
        self.owned_by_id = {c["id"]: c for c in owned_cards}
        self.collection_unlocks = collection_unlocks or {}
        self.catalog_cards = sorted(CARDS_BY_ID.values(), key=lambda c: (RARITY_ORDER.get(c["rarity"], 9), c["name"]))
        self.schools = sorted({c["school"] for c in CARDS_BY_ID.values()})
        self.selected_school = selected_school or (self.schools[0] if self.schools else "")
        self.current_page = 0
        school_cards = [c for c in self.catalog_cards if c["school"] == self.selected_school]
        self.selected_card_id = school_cards[0]["id"]
        self.state = "card_view"  # States: "card_view", "moments"
        self.selected_banner = MOMENT_BANNERS[0][0]
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int):
        owned_cards, collection_unlocks = await asyncio.gather(
            get_user_cards(user_id),
            get_collection_unlocks(user_id),
        )

        view = cls(user_id=user_id, owned_cards=owned_cards, collection_unlocks=collection_unlocks)
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def _get_selected_card(self, cards: list[dict]) -> dict | None:
        match = next((c for c in cards if c["id"] == self.selected_card_id), None)
        return match or cards[0]

    def build_embed(self, card: dict | None, banner_filename: str | None = None, is_locked: bool = False) -> discord.Embed:
        # State 1: Card View
        if self.state == "card_view":
            total_owned = sum(1 for c in self.catalog_cards if c["id"] in self.owned_by_id)
            embed = create_card_embed(
                card,
                extra_stats=card.get("base_stats"),
                show_level_info=False,
                show_quote=True,
            )
            add_card_metadata_fields(embed, card)
            embed.set_footer(text=f"Total Players Collected: {total_owned}/{len(self.catalog_cards)}")
            return embed

        # State 2: Moments
        elif self.state == "moments":
            label = dict(MOMENT_BANNERS).get(self.selected_banner, self.selected_banner)
            embed = discord.Embed(
                title="🖼️ Moments",
                description=f"**{label}**" + ("\n🔒 *Locked*" if is_locked else ""),
                color=discord.Color.blurple(),
            )
            if is_locked:
                template = COLLECTION_CONFIG.get("moment_hints", {}).get(self.selected_banner)
                if template:
                    embed.add_field(
                        name="How to Unlock",
                        value=template.format(
                            min_r_sr_owned=TOKYO_TRIP_CONFIG["min_r_sr_owned"],
                            rarities="/".join(TOKYO_TRIP_CONFIG["allowed_rarities"]),
                            max_duration_hours=TOKYO_TRIP_CONFIG["max_duration_hours"],
                        ),
                        inline=False,
                    )
            if banner_filename:
                embed.set_image(url=f"attachment://{banner_filename}")
            return embed

        return discord.Embed()

    def _setup_components(self):
        self.clear_items()

        if self.state == "card_view":
            school_cards = [c for c in self.catalog_cards if c["school"] == self.selected_school]
            selected = self._get_selected_card(school_cards)
            self.selected_card_id = selected["id"] if selected else None

            # Row 0: School Selector
            self.add_item(SchoolSelectMenu(self.schools, self.catalog_cards, self.owned_by_id, self.selected_school, row=0))

            # Row 1: Cards Dropdown
            self.add_item(CollectionCardSelectMenu(cards=school_cards, owned_by_id=self.owned_by_id,
                                                   selected_card_id=self.selected_card_id, row=1))

            # Row 2: Moments toggle & Back buttons
            btn_toggle = discord.ui.Button(label="Moments", style=discord.ButtonStyle.primary, emoji="🖼️", row=2)
            btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=2)

            btn_toggle.callback = self._handle_open_moments
            btn_back.callback = self._handle_back

            self.add_item(btn_toggle)
            self.add_item(btn_back)

        elif self.state == "moments":
            unlocked_by_key = self._build_moment_unlocks()

            # Row 0: Moment Selector
            self.add_item(MomentSelectMenu(self.selected_banner, unlocked_by_key, row=0))

            # Row 1: Card View toggle & Back buttons
            btn_toggle = discord.ui.Button(label="Card View", style=discord.ButtonStyle.primary, emoji="🃏", row=1)
            btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=1)

            btn_toggle.callback = self._handle_back_to_cards
            btn_back.callback = self._handle_back

            self.add_item(btn_toggle)
            self.add_item(btn_back)

    async def update_screen(self, interaction: discord.Interaction):
        self._setup_components()
        content, embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_open_moments(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "moments"
        await self.update_screen(interaction)

    async def _handle_back_to_cards(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "card_view"
        await self.update_screen(interaction)

    async def _handle_back(self, interaction: discord.Interaction):
        from ui.gacha import UserHomeView
        await lock_view_ui(self, interaction)
        home_view = UserHomeView(self.user_id, check_registration=False)
        embed = await home_view.build_embed(interaction)
        await interaction.edit_original_response(content=None, embed=embed, view=home_view, attachments=[])

    def _build_moment_unlocks(self) -> dict[str, bool]:
        tokyo_trip_unlocked = (
            sum(
                1
                for card in self.catalog_cards
                if card["id"] in self.owned_by_id and card["rarity"] in TOKYO_TRIP_RARITIES
            )
            >= TOKYO_TRIP_MIN_R_SR
        )
        tokyo_trip_complete_unlocked = (
                tokyo_trip_unlocked
                and self.collection_unlocks.get("tokyo_trip_completed_full", False)
        )

        return {
            "scout": True,
            "scout_fail": True,
            "tokyo_trip": tokyo_trip_unlocked,
            "tokyo_trip_complete": tokyo_trip_complete_unlocked,
            # future moments: "moment_key": bool(...)
        }

    def _get_screen_payload(self) -> tuple[str, discord.Embed, list[discord.File]]:
        if self.state == "card_view":
            card = self._get_selected_card([c for c in self.catalog_cards if c["school"] == self.selected_school])
            content = "📚 **Collection — Card View**"
            embed = self.build_embed(card)
            image_file = get_card_image_file(card, locked=card["id"] not in self.owned_by_id)
        else:
            is_unlocked = self._build_moment_unlocks().get(self.selected_banner, True)
            banner_key = self.selected_banner if is_unlocked else "collection_moment_locked"
            image_file = get_banner_file(banner_key, category="banners")
            content = "📚 **Collection — Moments**"
            embed = self.build_embed(
                card=None,
                banner_filename=image_file.filename if image_file else None,
                is_locked=not is_unlocked,
            )

        return content, embed, [image_file] if image_file else []