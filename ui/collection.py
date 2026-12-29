import discord

from database import get_user_cards
from engine.data_loader import CARDS_BY_ID
from ui.utils import add_card_metadata_fields, create_card_embed, format_resonance_badge, get_card_image_file, lock_view_ui

RARITY_ORDER = {"SSR": 0, "SR": 1, "R": 2}


def _all_catalog_cards() -> list[dict]:
    cards = list(CARDS_BY_ID.values())
    cards.sort(key=lambda c: (RARITY_ORDER.get(c.get("rarity", ""), 9), c.get("name", "")))
    return cards


class SchoolSelectMenu(discord.ui.Select):
    def __init__(self, schools: list[str], selected_school: str, row: int = 0):
        options = [
            discord.SelectOption(
                label=school,
                value=school,
                default=(school == selected_school),
                emoji="🏫",
            )
            for school in schools[:25]
        ]
        super().__init__(
            placeholder="Filter by School...",
            min_values=1,
            max_values=1,
            options=options,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_school = self.values[0]
        self.view.current_page = 0
        school_cards = self.view.get_school_cards()
        self.view.selected_card_id = school_cards[0]["id"] if school_cards else None
        await self.view.update_screen(interaction)


class CollectionCardSelectMenu(discord.ui.Select):
    def __init__(
        self,
        cards: list[dict],
        owned_by_id: dict[str, dict],
        selected_card_id: str | None,
        row: int = 1,
    ):
        options = []
        for card in cards[:25]:
            cid = card["id"]
            owned = owned_by_id.get(cid)
            if owned:
                status = f"Lv.{owned['level']} • {format_resonance_badge(owned['resonance'])}"
                emoji = "✅"
            else:
                status = "Unowned"
                emoji = "🔒"

            options.append(
                discord.SelectOption(
                    label=card["name"][:100],
                    description=f"{card['rarity']} | Pos: {card['position']} | {status}"[:100],
                    value=cid,
                    default=(cid == selected_card_id),
                    emoji=emoji,
                )
            )

        super().__init__(
            placeholder="Select a player...",
            min_values=1,
            max_values=1,
            options=options,
            disabled=(len(cards) == 0),
            row=row,
        )

    async def callback(self, interaction: discord.Interaction):
        await lock_view_ui(self.view, interaction)
        self.view.selected_card_id = self.values[0]
        await self.view.update_screen(interaction)


class CollectionScreenView(discord.ui.View):
    def __init__(self, user_id: int, owned_cards: list[dict], selected_school: str | None = None):
        super().__init__(timeout=600)
        self.user_id = user_id
        self.owned_by_id = {c["id"]: c for c in owned_cards}
        self.catalog_cards = _all_catalog_cards()
        self.schools = sorted({c["school"] for c in CARDS_BY_ID.values()})
        self.selected_school = selected_school or (self.schools[0] if self.schools else "")
        self.current_page = 0
        school_cards = self.get_school_cards()
        self.selected_card_id = school_cards[0]["id"]
        self._setup_components()

    @classmethod
    async def create(cls, user_id: int):
        owned_cards = await get_user_cards(user_id)
        view = cls(user_id=user_id, owned_cards=owned_cards)
        content, embed, attachments = view._get_screen_payload()
        return view, content, embed, attachments

    def get_school_cards(self) -> list[dict]:
        return [c for c in self.catalog_cards if c.get("school") == self.selected_school]

    def _get_selected_card(self, cards: list[dict]) -> dict | None:
        match = next((c for c in cards if c["id"] == self.selected_card_id), None)
        return match or cards[0]

    def build_embed(self, card: dict | None) -> discord.Embed:
        owned = self.owned_by_id.get(card["id"])
        embed = create_card_embed(
            card,
            extra_stats=owned["scaled_stats"] if owned else card.get("base_stats"),
            show_level_info=bool(owned),
            show_quote=False,
        )
        if owned:
            embed.description = f"*Owned: Lv.{owned['level']} • {format_resonance_badge(owned['resonance'])}*"
        else:
            embed.description = "*Not yet collected (showing base stats)*"

        add_card_metadata_fields(embed, card)

        school_cards = self.get_school_cards()
        owned_in_school = sum(1 for c in school_cards if c["id"] in self.owned_by_id)
        total_owned = sum(1 for c in self.catalog_cards if c["id"] in self.owned_by_id)
        embed.set_footer(
            text=f"{self.selected_school}: {owned_in_school}/{len(school_cards)}  •  Total Collection: {total_owned}/{len(self.catalog_cards)}"
        )
        return embed

    def _setup_components(self):
        self.clear_items()
        school_cards = self.get_school_cards()

        selected = self._get_selected_card(school_cards)
        self.selected_card_id = selected["id"] if selected else None

        self.add_item(SchoolSelectMenu(self.schools, self.selected_school, row=0))
        self.add_item(
            CollectionCardSelectMenu(
                cards=school_cards,
                owned_by_id=self.owned_by_id,
                selected_card_id=self.selected_card_id,
                row=1,
            )
        )

        btn_back = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=2)
        btn_back.callback = self._handle_back
        self.add_item(btn_back)

    async def update_screen(self, interaction: discord.Interaction):
        self._setup_components()
        content, embed, attachments = self._get_screen_payload()
        await interaction.edit_original_response(content=content, embed=embed, view=self, attachments=attachments)

    async def _handle_back(self, interaction: discord.Interaction):
        from ui.gacha import UserHomeView
        await lock_view_ui(self, interaction)
        home_view = UserHomeView(self.user_id, check_registration=False)
        embed = await home_view.build_embed(interaction)
        await interaction.edit_original_response(content=None, embed=embed, view=home_view, attachments=[])

    def _get_screen_payload(self) -> tuple[str, discord.Embed, list[discord.File]]:
        school_cards = self.get_school_cards()
        card = self._get_selected_card(school_cards)
        embed = self.build_embed(card)
        image_file = get_card_image_file(card)
        attachments = [image_file] if image_file else []
        return "📚 **Card Collection**", embed, attachments