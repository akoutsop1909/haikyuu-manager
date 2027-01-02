import asyncio
import discord

from database import get_user_cards, get_tokyo_trip_unlocks, get_totc_moment_unlocks, get_story_stages
from engine.data_loader import CARDS_BY_ID, COLLECTION_CONFIG, TOKYO_TRIP_CONFIG, TOTC_CONFIG, STORY_ARCS_BY_KEY
from ui.utils import add_card_metadata_fields, create_card_embed, get_card_image_file, get_banner_file, lock_view_ui

RARITY_ORDER = {"SSR": 0, "SR": 1, "R": 2}
SCHOOL_EMOJIS = {
    "Karasuno": "🐦‍⬛",
    "Aoba Johsai": "👑",
    "Date Tech": "🧱",
    "Nekoma": "🐈",
    "Shiratorizawa": "🦅",
}

CATALOG_CARDS: list[dict] = sorted(
    CARDS_BY_ID.values(),
    key=lambda c: (RARITY_ORDER.get(c["rarity"], 9), c["name"]),
)

CARDS_BY_SCHOOL: dict[str, list[dict]] = {}
for _card in CATALOG_CARDS:
    CARDS_BY_SCHOOL.setdefault(_card["school"], []).append(_card)

SCHOOLS: list[str] = sorted(CARDS_BY_SCHOOL.keys())

BANNERS_MOMENTS = [
    ("scout", "Scout"),
    ("scout_fail", "Scout Fail"),
    ("tokyo_trip", "Tokyo Trip"),
    ("tokyo_trip_complete", "Tokyo Trip Complete"),
]

STORY_MOMENTS = [
    ("summer_interhigh", "Arc 1: Summer Interhigh"),
    ("tokyo_expedition", "Arc 2: Tokyo Expedition"),
    ("spring_tournament", "Arc 3: Spring Tournament"),
    ("miyagi_training_camp", "Arc 4: Miyagi Training Camp"),
    ("tokyo_nationals", "Arc 5: Tokyo Nationals"),
]

TOTC_MOMENTS = [
    ("aoba_johsai", "Aoba Johsai"),
    ("date_tech", "Date Tech"),
    ("fukurodani", "Fukurodani"),
    ("inarizaki", "Inarizaki"),
    ("johzenji", "Johzenji"),
    ("karasuno", "Karasuno"),
    ("nekoma", "Nekoma"),
    ("nohebi", "Nohebi"),
    ("shiratorizawa", "Shiratorizawa"),
    ("wakutani", "Wakutani"),
]

SECRET_MOMENTS = [
    ("collection_all_complete", "All Moments Complete"),
]

ALL_MOMENTS = [
    *BANNERS_MOMENTS,
    *STORY_MOMENTS,
    *TOTC_MOMENTS,
    *SECRET_MOMENTS,
]
MOMENT_LABELS = dict(ALL_MOMENTS)

MOMENT_CATEGORIES = {
    **{key: "banners" for key, _ in BANNERS_MOMENTS},
    **{key: "story" for key, _ in STORY_MOMENTS},
    **{key: "totc" for key, _ in TOTC_MOMENTS},
    **{key: "banners" for key, _ in SECRET_MOMENTS},
}

TOKYO_TRIP_MIN_R_SR = TOKYO_TRIP_CONFIG["min_r_sr_owned"]
TOKYO_TRIP_RARITIES = tuple(TOKYO_TRIP_CONFIG["allowed_rarities"])
TOKYO_TRIP_MAX_DURATION = TOKYO_TRIP_CONFIG["max_duration_hours"]
TOTC_MAX_POINTS = TOTC_CONFIG["milestones"][-1]["points"]


class SchoolSelectMenu(discord.ui.Select):
    def __init__(self, schools: list[str], cards_by_school: dict[str, list[dict]], owned_by_school: dict[str, int],
                 selected_school: str, row: int = 0):
        options = []
        for school in schools:
            school_cards = cards_by_school.get(school, [])
            owned_count = owned_by_school.get(school, 0)
            options.append(
                discord.SelectOption(
                    label=f"{school} ({owned_count}/{len(school_cards)})",
                    value=school,
                    default=(school == selected_school),
                    emoji=SCHOOL_EMOJIS.get(school, "🏫"),
                )
            )
        super().__init__(placeholder="Select School...", min_values=1, max_values=1, options=options, row=row)

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_school = self.values[0]
        await self.view.update_screen(interaction)

class CollectionCardSelectMenu(discord.ui.Select):
    def __init__(self, cards: list[dict], owned_by_id: dict[str, dict], selected_card_id: str, row: int = 1):
        options = []
        for card in cards:
            cid = card["id"]
            owned = owned_by_id.get(cid)

            options.append(
                discord.SelectOption(
                    label=card["name"],
                    description=f"{card['rarity']} | Pos: {card['position']}",
                    value=cid,
                    default=(cid == selected_card_id),
                    emoji="✅" if owned else "🔒",
                )
            )

        super().__init__(placeholder="Select a player...", min_values=1, max_values=1, options=options, row=row)

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_card_id = self.values[0]
        await self.view.update_screen(interaction)

class MomentSelectMenu(discord.ui.Select):
    def __init__(self, selected_moment: str, unlocked_by_key: dict[str, bool], row: int = 0):
        options = []
        for key, label in ALL_MOMENTS:
            is_unlocked = unlocked_by_key.get(key, True)
            options.append(
                discord.SelectOption(
                    label=label,
                    value=key,
                    default=(key == selected_moment),
                    emoji="✅" if is_unlocked else "🔒",
                )
            )
        super().__init__(placeholder="Select a moment...", min_values=1, max_values=1, options=options, row=row)

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_banner = self.values[0]
        await self.view.update_screen(interaction)

class CollectionScreenView(discord.ui.View):
    def __init__(self, user_id: int, owned_cards: list[dict], selected_school: str | None = None,
                 tokyo_trip_unlocks: dict[str, bool] | None = None,
                 story_stages: dict[str, int] | None = None,
                 totc_moment_unlocks: set[str] | None = None):
        super().__init__(timeout=600)
        self.user_id = user_id
        self._moment_unlocks: dict[str, bool] | None = None
        self.tokyo_trip_unlocks = tokyo_trip_unlocks or {}
        self.story_stages = story_stages or {}
        self.totc_moment_unlocks = totc_moment_unlocks or set()
        self.owned_by_id = {c["id"]: c for c in owned_cards}
        self._selected_card: dict | None = None
        self.owned_by_school = {
            school: sum(1 for c in school_cards if c["id"] in self.owned_by_id)
            for school, school_cards in CARDS_BY_SCHOOL.items()
        }
        self.total_owned = sum(self.owned_by_school.values())
        self.selected_school = selected_school or SCHOOLS[0]
        school_cards = CARDS_BY_SCHOOL[self.selected_school]
        self.selected_card_id = school_cards[0]["id"]
        self.state = "card_view"  # States: "card_view", "moments"
        self.selected_banner = ALL_MOMENTS[0][0]
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int):
        owned_cards, tokyo_trip_unlocks, story_stages, totc_moment_unlocks = await asyncio.gather(
            get_user_cards(user_id),
            get_tokyo_trip_unlocks(user_id),
            get_story_stages(user_id),
            get_totc_moment_unlocks(user_id),
        )

        view = cls(
            user_id=user_id,
            owned_cards=owned_cards,
            tokyo_trip_unlocks=tokyo_trip_unlocks,
            story_stages=story_stages,
            totc_moment_unlocks=totc_moment_unlocks,
        )
        view._selected_card = view._resolve_selected_card() if view.state == "card_view" else None
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def build_embed(self, card: dict | None = None, is_unlocked: bool = True) -> discord.Embed:
        if self.state == "card_view":
            return self._build_card_embed(card)
        return self._build_moments_embed(is_unlocked)

    def _build_card_embed(self, card: dict) -> discord.Embed:
        embed = create_card_embed(card, extra_stats=card["base_stats"], show_level_info=False, show_quote=True)
        add_card_metadata_fields(embed, card)
        embed.set_footer(text=f"Total Players Collected: {self.total_owned}/{len(CATALOG_CARDS)}")
        return embed

    def _build_moments_embed(self, is_unlocked: bool) -> discord.Embed:
        unlocked_count = sum(1 for v in self._moment_unlocks.values() if v)
        template = COLLECTION_CONFIG[self.selected_banner]
        embed = discord.Embed(
            title=f"🖼️ {MOMENT_LABELS[self.selected_banner]} ({'Unlocked' if is_unlocked else 'Locked'})",
            description=template.format(
                min_r_sr_owned=TOKYO_TRIP_MIN_R_SR,
                rarities="/".join(TOKYO_TRIP_RARITIES),
                max_duration_hours=TOKYO_TRIP_MAX_DURATION,
                totc_max_points=TOTC_MAX_POINTS,
            ),
            color=discord.Color.from_rgb(155, 89, 182),
        )
        embed.set_footer(text=f"Total Moments Collected: {unlocked_count}/{len(ALL_MOMENTS)}")
        return embed

    def _setup_components(self):
        self.clear_items()

        if self.state == "card_view":
            school_cards = CARDS_BY_SCHOOL[self.selected_school]

            # Row 0: School Selector
            self.add_item(SchoolSelectMenu(SCHOOLS, CARDS_BY_SCHOOL, self.owned_by_school, self.selected_school, row=0))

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
            unlocked = self._moment_unlocks or {}

            # Row 0: Moment Selector
            self.add_item(MomentSelectMenu(self.selected_banner, unlocked, row=0))

            # Row 1: Card View (Players) toggle & Back buttons
            btn_toggle = discord.ui.Button(label="Players", style=discord.ButtonStyle.primary, emoji="🤾🏻", row=1)
            btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=1)

            btn_toggle.callback = self._handle_open_cards
            btn_back.callback = self._handle_back

            self.add_item(btn_toggle)
            self.add_item(btn_back)

    async def update_screen(self, interaction: discord.Interaction):
        self._moment_unlocks = self._build_moment_unlocks() if self.state == "moments" else None
        self._selected_card = self._resolve_selected_card() if self.state == "card_view" else None
        try:
            self._setup_components()
            content, embed, attachments = self._get_screen_payload()
        finally:
            self._moment_unlocks = None
            self._selected_card = None

        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_open_cards(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "card_view"
        await self.update_screen(interaction)

    async def _handle_open_moments(self, interaction: discord.Interaction):
        await lock_view_ui(self, interaction)
        self.state = "moments"
        await self.update_screen(interaction)

    async def _handle_back(self, interaction: discord.Interaction):
        from ui.gacha import UserHomeView
        await lock_view_ui(self, interaction)
        home_view = UserHomeView(self.user_id, check_registration=False)
        embed = await home_view.build_embed(interaction)
        await interaction.edit_original_response(content=None, embed=embed, view=home_view, attachments=[])

    def _resolve_selected_card(self) -> dict:
        school_cards = CARDS_BY_SCHOOL[self.selected_school]
        selected = next((c for c in school_cards if c["id"] == self.selected_card_id), school_cards[0])
        self.selected_card_id = selected["id"]
        return selected

    def _build_moment_unlocks(self) -> dict[str, bool]:
        tokyo_trip_unlocked = (
            sum(1 for card in self.owned_by_id.values() if card["rarity"] in TOKYO_TRIP_RARITIES)
            >= TOKYO_TRIP_MIN_R_SR
        )

        unlocks: dict[str, bool] = {
            "scout": True,
            "scout_fail": True,
            "tokyo_trip": tokyo_trip_unlocked,
            "tokyo_trip_complete": self.tokyo_trip_unlocks["tokyo_trip_completed_full"],
        }

        for arc_key, stages in STORY_ARCS_BY_KEY.items():
            unlocks[arc_key] = self.story_stages.get(arc_key, 1) > len(stages)

        for team_key, _ in TOTC_MOMENTS:
            unlocks[team_key] = team_key in self.totc_moment_unlocks

        unlocks["collection_all_complete"] = all(unlocks.values())

        return unlocks

    def _get_screen_payload(self) -> tuple[str, discord.Embed, list[discord.File]]:
        if self.state == "card_view":
            card = self._selected_card
            content = "🎴 **Collection — Players**"
            embed = self.build_embed(card)
            image_file = get_card_image_file(card, locked=card["id"] not in self.owned_by_id)
            attachments = [image_file] if image_file else []
        else:
            unlocked = self._moment_unlocks or {}
            is_unlocked = unlocked.get(self.selected_banner, True)
            banner_key = self.selected_banner if is_unlocked else "collection_moment_locked"
            category = MOMENT_CATEGORIES.get(self.selected_banner, "banners") if is_unlocked else "banners"

            image_file = get_banner_file(banner_key, category=category)
            content = "🎴 **Collection — Moments**"
            embed = self.build_embed(card=None, is_unlocked=is_unlocked)
            if image_file:
                embed.set_image(url=f"attachment://{image_file.filename}")
            attachments = [image_file] if image_file else []

        return content, embed, attachments